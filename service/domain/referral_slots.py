"""Reserve and settle survey referral slots with atomic freshness and capacity checks."""
import json

from ..codec import encode
from ..errors import ServiceError
from . import installer_roster as supply, survey_leads as profiles, routing as ranking
from . import preference
from .validation import instant, integer, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS referral_slots_ledger(
            commitment_id TEXT PRIMARY KEY,
            decision_id TEXT NOT NULL REFERENCES routing_decisions(decision_id),
            request_id TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            item_id TEXT NOT NULL,
            item_revision INTEGER NOT NULL,
            audience TEXT NOT NULL,
            units INTEGER NOT NULL CHECK(units > 0),
            decision_details TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('held','committed','released','expired')),
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL CHECK(expires_at > created_at),
            updated_at INTEGER NOT NULL CHECK(updated_at >= created_at),
            FOREIGN KEY(request_id,request_revision) REFERENCES survey_leads_revisions(request_id,revision),
            FOREIGN KEY(item_id,item_revision) REFERENCES installer_roster_revisions(item_id,revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS referral_slots_ledger_supply
        ON referral_slots_ledger(item_id, state, expires_at)
    """)
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS referral_slots_ledger_committed_request
        ON referral_slots_ledger(request_id) WHERE state='committed'
    """)


def lookup(db, commitment_id, audience):
    row = db.execute(
        "SELECT * FROM referral_slots_ledger WHERE commitment_id=? AND audience=?",
        (commitment_id, audience),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_commitment", "No matching commitment for the current audience")
    return details_from(row)


def details_from(row):
    result = dict(row)
    result["decision_details"] = json.loads(result["decision_details"])
    return result


def read(db, data):
    return lookup(db, token(data["commitment_id"], "commitment_id"), token(data["audience"], "audience"))


def live_versions(db, selection, candidate, audience, now):
    request = profiles.authorize(profiles.get(db, selection["request_id"]), audience)
    item = supply.get(db, candidate["item_id"])
    if request["revision"] != selection["request_revision"]:
        raise ServiceError(409, "stale_request", "The current request revision differs from the decision")
    if item["revision"] != candidate["item_revision"] or item["status"] != "available":
        raise ServiceError(409, "stale_supply", "Supply changed after the decision")
    profiles.require_live(request, now)
    assessment = ranking.measure(item["spec"], request["criteria"], now)
    if isinstance(assessment, str):
        raise ServiceError(409, "eligibility_changed", "Candidate is no longer eligible")
    proposed = candidate.get("details", candidate.get("decision_details", {}))
    ranking.require_retained_details(proposed, assessment["details"], now)
    return request, item


def hold(db, data):
    identity = token(data["commitment_id"], "commitment_id")
    audience = token(data["audience"], "audience")
    decision = ranking.read(db, data)
    item_id = token(data["item_id"], "item_id")
    now = instant(data["as_of"], "as_of")
    seconds = integer(data.get("hold_seconds", 180), "hold_seconds", 30, 1200)
    if not decision["as_of"] <= now < decision["valid_until"]:
        raise ServiceError(409, "decision_expired", "The decision is outside its active validity window")
    candidate = next((item for item in decision["candidates"] if item["item_id"] == item_id), None)
    if candidate is None:
        raise ServiceError(409, "unranked_candidate", "Select an item from the saved decision")
    previous = db.execute("SELECT * FROM referral_slots_ledger WHERE commitment_id=?", (identity,)).fetchone()
    if previous:
        if (previous["audience"], previous["decision_id"], previous["item_id"], previous["created_at"],
            previous["expires_at"]) == (audience, decision["decision_id"], item_id, now,
                                        min(now + seconds, decision["valid_until"])):
            return details_from(previous)
        raise ServiceError(409, "commitment_conflict", "Commitment identifiers cannot be reassigned")
    request, item = live_versions(db, decision, candidate, audience, now)
    active = db.execute(
        "SELECT 1 FROM referral_slots_ledger WHERE request_id=? AND (state='committed' OR "
        "(state='held' AND expires_at>? AND request_revision=?)) LIMIT 1",
        (request["request_id"], now, request["revision"]),
    ).fetchone()
    if active:
        raise ServiceError(409, "request_reserved", "The request already has an active commitment")
    if ranking.available_units(db, item, now) < request["units"]:
        raise ServiceError(409, "exhausted_supply", "Refresh the decision before reserving")
    expires = min(now + seconds, decision["valid_until"])
    db.execute("INSERT INTO referral_slots_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (identity, decision["decision_id"], request["request_id"], request["revision"],
                item_id, item["revision"], audience, request["units"], encode(candidate["details"]),
                "held", now, expires, now))
    return lookup(db, identity, audience)


def transition(db, data, target):
    record = read(db, data)
    now = instant(data["as_of"], "as_of")
    if now < record["updated_at"]:
        raise ValueError("State transitions cannot move backwards in time")
    previous_state = record["state"]
    if previous_state == target:
        return record
    if previous_state not in {"held", "committed"} or previous_state == "committed" and target != "released":
        raise ServiceError(409, "invalid_transition", f"Cannot change {previous_state} to {target}")
    if target == "committed":
        if now >= record["expires_at"]:
            raise ServiceError(409, "commitment_expired", "The hold has expired")
        live_versions(db, record, record, record["audience"], now)
    if target == "released" and previous_state == "committed":
        reported = db.execute(
            "SELECT 1 FROM visit_receipts_events WHERE commitment_id=? UNION ALL "
            "SELECT 1 FROM visit_receipt_corrections WHERE commitment_id=? LIMIT 1",
            (record["commitment_id"], record["commitment_id"]),
        ).fetchone()
        if reported:
            raise ServiceError(409, "commitment_settled", "A reported commitment cannot be released")
    db.execute("UPDATE referral_slots_ledger SET state=?,updated_at=? WHERE commitment_id=?",
               (target, now, record["commitment_id"]))
    reviews = []
    if target == "committed":
        reviews = preference.review_item(db, record["item_id"], now)
    result = lookup(db, record["commitment_id"], record["audience"])
    if reviews:
        result["reviews"] = reviews
    return result


def commit(db, data):
    return transition(db, data, "committed")


def release(db, data):
    return transition(db, data, "released")


def expire(db, data):
    now = instant(data["as_of"], "as_of")
    audience = token(data["audience"], "audience")
    result = db.execute("UPDATE referral_slots_ledger SET state='expired',updated_at=? "
                        "WHERE audience=? AND state='held' AND expires_at<=?",
                        (now, audience, now))
    return {"expired": result.rowcount, "through": now}


def operation_board(db, data):
    """Show effective state even before the background expiry sweep updates a hold."""
    audience = token(data["audience"], "audience")
    now = instant(data["as_of"], "as_of")
    limit = integer(data.get("limit", 50), "limit", 1, 100)
    rows = db.execute("""
        SELECT b.*, s.revision AS current_supply_revision,
               r.revision AS current_request_revision
        FROM referral_slots_ledger b
        JOIN installer_roster_revisions s ON b.item_id=s.item_id
        JOIN survey_leads_revisions r ON b.request_id=r.request_id
        WHERE b.audience=?
          AND s.revision=(SELECT max(v.revision) FROM installer_roster_revisions v WHERE v.item_id=b.item_id)
          AND r.revision=(SELECT max(v.revision) FROM survey_leads_revisions v WHERE v.request_id=b.request_id)
        ORDER BY b.created_at DESC,b.commitment_id LIMIT ?
    """, (audience, limit))
    report = []
    for row in rows:
        record = details_from(row)
        effective_state = record["state"]
        if effective_state == "held":
            if record["expires_at"] <= now:
                effective_state = "expired"
            elif (record["item_revision"] != record["current_supply_revision"]
                  or record["request_revision"] != record["current_request_revision"]):
                effective_state = "stale"
        record["effective_state"] = effective_state
        report.append(record)
    return {"audience": audience, "at": now, "commitments": report}
