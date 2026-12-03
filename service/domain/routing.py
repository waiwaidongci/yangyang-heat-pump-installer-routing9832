"""Build and explain a durable survey referral shortlist with live supply and policy versions."""
import json
from collections import Counter

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import installer_roster as supply, survey_leads as profiles, visit_receipts as feedback
from . import preference
from .validation import instant, integer, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS routing_decisions(
            decision_id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            audience TEXT NOT NULL,
            as_of INTEGER NOT NULL,
            valid_until INTEGER NOT NULL CHECK(valid_until > as_of),
            candidates TEXT NOT NULL,
            exclusions TEXT NOT NULL,
            digest TEXT NOT NULL,
            preferred_item_id TEXT,
            preferred_withdrawn_at INTEGER,
            FOREIGN KEY(request_id, request_revision)
                REFERENCES survey_leads_revisions(request_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS routing_decisions_request
        ON routing_decisions(request_id, audience, as_of)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS routing_decision_candidates(
            decision_id TEXT NOT NULL REFERENCES routing_decisions(decision_id),
            item_id TEXT NOT NULL,
            item_revision INTEGER NOT NULL,
            prefix TEXT NOT NULL,
            system TEXT NOT NULL,
            PRIMARY KEY(decision_id, item_id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS routing_decision_candidates_supply
        ON routing_decision_candidates(item_id, decision_id)
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(routing_decisions)")}
    for name, definition in (("preferred_item_id", "TEXT"),
                             ("preferred_withdrawn_at", "INTEGER")):
        if name not in columns:
            db.execute(f"ALTER TABLE routing_decisions ADD COLUMN {name} {definition}")


from math import exp


DAY = 86400


def postcode_specificity(postcode, prefixes):
    return max((len(prefix) for prefix in prefixes if postcode.startswith(prefix)), default=0)


def dispatch_window(spec, deadline, now):
    survey_at = max(spec["available"][0], now + spec["lead_days"] * DAY)
    if survey_at >= spec["available"][1] or survey_at > deadline:
        return None
    return survey_at


def measure(spec, criteria, now):
    if spec["minimum_kw"] > spec["maximum_kw"]:
        return "contradictory_load_range"
    if criteria["system"] not in spec["systems"]:
        return "system_unsupported"
    if not set(criteria["required_certificates"]) <= set(spec["certifications"]):
        return "missing_certification"
    if not spec["minimum_kw"] <= criteria["power_kw"] <= spec["maximum_kw"]:
        return "load_out_of_range"
    prefix_length = postcode_specificity(criteria["postcode"], spec["postcode_prefixes"])
    if not prefix_length:
        return "outside_coverage"
    if spec["quote_floor"] > criteria["budget"]:
        return "quote_floor"
    visit = dispatch_window(spec, criteria["deadline"], now)
    if visit is None:
        return "missed_deadline"
    age = now - spec["last_capacity_update"]
    if age < 0:
        return "future_capacity_report"
    stale = age > DAY * 14
    if stale and criteria["allow_stale_capacity"] == "no":
        return "outdated_capacity"
    recency = round(30 * exp(-age / (DAY * 7)))
    spare_days = max(0, (criteria["deadline"] - visit) // DAY)
    return {
        "components": {"postcode": prefix_length * 8, "capacity_recency": recency,
                       "deadline_slack": min(spare_days, 21),
                       "quote_headroom": min(20, (criteria["budget"] - spec["quote_floor"]) // 400)},
        "details": {"survey_at": visit, "postcode_specificity": prefix_length,
                    "capacity_confirmation_required": stale},
    }


def coverage_check(db, data):
    item = supply.read(db, data)
    criteria = profiles.read(db, data)["criteria"]
    return {"item_id": item["item_id"],
            "prefix_length": postcode_specificity(criteria["postcode"], item["spec"]["postcode_prefixes"]),
            "missing_certificates": sorted(set(criteria["required_certificates"]) - set(item["spec"]["certifications"]))}


def require_retained_details(previous, current, now):
    if any(previous.get(key) != current.get(key) for key in ('postcode_specificity', 'capacity_confirmation_required')):
        raise ServiceError(409, "decision_details_changed", "The saved recommendation must be regenerated")



def available_units(db, item, now):
    used = db.execute("""
        SELECT coalesce(sum(units),0) FROM referral_slots_ledger
        WHERE item_id=? AND (
            state='committed' OR
            (state='held' AND expires_at>? AND item_revision=?)
        )
    """, (item["item_id"], now, item["revision"])).fetchone()[0]
    return max(0, item["capacity"] - used)


def evaluate(db, request, now):
    candidates = []
    exclusions = Counter()
    criteria = request["criteria"]
    for item in supply.latest(db, request["market"]):
        if item["status"] != "available":
            exclusions[item["status"]] += 1
            continue
        remaining = available_units(db, item, now)
        if remaining < request["units"]:
            exclusions["capacity"] += 1
            continue
        assessment = measure(item["spec"], criteria, now)
        if isinstance(assessment, str):
            exclusions[assessment] += 1
            continue
        components = assessment["components"]
        components["operating_history"] = feedback.adjustment(db, item, now)
        prefix = criteria["postcode"][:assessment["details"]["postcode_specificity"]]
        counts = preference.counts_for(db, item["item_id"], prefix, criteria["system"], now)
        candidates.append({"item_id": item["item_id"], "item_revision": item["revision"],
                           "score": sum(components.values()), "remaining": remaining,
                           "components": components, "details": assessment["details"],
                           "fulfilment": preference.snapshot(counts), "_counts": counts})
    candidates = preference.rank(candidates)
    for candidate in candidates:
        del candidate["_counts"]
    return candidates, dict(exclusions)


def read(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    row = db.execute(
        "SELECT * FROM routing_decisions WHERE decision_id=? AND audience=?", (identity, audience)
    ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_decision", f"No survey referral shortlist for that audience")
    decision = dict(row)
    decision["candidates"] = json.loads(decision["candidates"])
    decision["exclusions"] = json.loads(decision["exclusions"])
    return public_result(decision)


def public_result(decision):
    result = {key: value for key, value in decision.items() if key not in {"audience", "digest"}}
    result["item_ids"] = [candidate["item_id"] for candidate in result["candidates"]]
    result["preferred_item_id"] = decision.get("preferred_item_id")
    result["samples"] = {candidate["item_id"]: candidate["fulfilment"]["samples"]
                         for candidate in result["candidates"]
                         if "fulfilment" in candidate}
    result["intervals"] = {candidate["item_id"]: candidate["fulfilment"]["interval"]
                           for candidate in result["candidates"]
                           if "fulfilment" in candidate}
    return result


def issue(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    request_id = token(data["request_id"], "request_id")
    now = instant(data["as_of"], "as_of")
    limit = integer(data.get("limit", 5), "limit", 1, 25)
    expected = data.get("request_revision")
    if expected is not None:
        expected = integer(expected, "request_revision", 1, 1000000)
    criteria_key = payload_hash([audience, request_id, now, limit, expected])
    stored = db.execute("SELECT audience,digest FROM routing_decisions WHERE decision_id=?",
                        (identity,)).fetchone()
    if stored:
        if tuple(stored) != (audience, criteria_key):
            raise ServiceError(409, "decision_conflict", "Decision identifiers cannot be reused")
        return read(db, data)
    request = profiles.authorize(profiles.get(db, request_id), audience)
    profiles.require_live(request, now)
    if expected is not None and expected != request["revision"]:
        raise ServiceError(409, "stale_request", "Refresh the survey lead first")
    candidates, exclusions = evaluate(db, request, now)
    expiry = min(now + 750, request["valid_until"])
    preferred = next((candidate["item_id"] for candidate in candidates if candidate["preferred"]), None)
    candidates = candidates[:limit]
    preferred = preferred if preferred in {candidate["item_id"] for candidate in candidates} else None
    db.execute("INSERT INTO routing_decisions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (identity, request_id, request["revision"], audience, now, expiry,
                encode(candidates), encode(exclusions), criteria_key, preferred, None))
    preference.record_candidates(db, identity, candidates, request["criteria"])
    return read(db, data)


def diagnose(db, data):
    request = profiles.read(db, data)
    now = instant(data["as_of"], "as_of")
    profiles.require_live(request, now)
    candidates, exclusions = evaluate(db, request, now)
    return {"request_revision": request["revision"], "eligible": len(candidates),
            "leading_score": candidates[0]["score"] if candidates else None,
            "exclusions": exclusions}


def decision_drift(db, data):
    old = read(db, data)
    request = profiles.authorize(profiles.get(db, old["request_id"]), data["audience"])
    now = instant(data["as_of"], "as_of")
    if now < old["as_of"]:
        raise ValueError("Drift checks cannot precede the original decision")
    profiles.require_live(request, now)
    candidates, _ = evaluate(db, request, now)
    versions = {x["item_id"]: x["item_revision"] for x in candidates}
    stale = [item["item_id"] for item in old["candidates"]
             if versions.get(item["item_id"]) != item["item_revision"]]
    return {"decision_id": old["decision_id"], "request_changed": old["request_revision"] != request["revision"],
            "stale_items": stale, "expired": now >= old["valid_until"]}
