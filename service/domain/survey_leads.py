"""Manage heat-pump survey leads and protect request versions from stale publication."""
import json

from ..codec import encode
from ..errors import ServiceError
from .validation import instant, integer, labels, number_map, one_of, span, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS survey_leads_revisions (
            request_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0),
            audience TEXT NOT NULL,
            market TEXT NOT NULL,
            valid_from INTEGER NOT NULL,
            valid_until INTEGER NOT NULL CHECK(valid_until > valid_from),
            units INTEGER NOT NULL CHECK(units > 0),
            status TEXT NOT NULL CHECK(status IN ('open','paused','closed')),
            criteria TEXT NOT NULL,
            PRIMARY KEY(request_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS survey_leads_revisions_audience
        ON survey_leads_revisions(audience, request_id, revision)
    """)


def validate_criteria(criteria):
    postcode = token(criteria["postcode"], "postcode")
    if not postcode.isalnum() or not 3 <= len(postcode) <= 8:
        raise ValueError("postcode requires three to eight compact characters")
    return {
        "postcode": postcode,
        "required_certificates": labels(criteria["required_certificates"], "required_certificates", 8),
        "system": token(criteria["system"], "system"),
        "power_kw": integer(criteria["power_kw"], "power_kw", 1, 200),
        "deadline": instant(criteria["deadline"], "deadline"),
        "budget": integer(criteria["budget"], "budget", 0, 100000),
        "allow_stale_capacity": one_of(criteria.get("allow_stale_capacity", "no"),
                                       "allow_stale_capacity", ("yes", "no")),
    }


def from_row(row):
    result = dict(row)
    result["criteria"] = json.loads(result["criteria"])
    return result


def get(db, request_id, revision=None):
    if revision is None:
        row = db.execute("SELECT * FROM survey_leads_revisions WHERE request_id=? "
                         "ORDER BY revision DESC LIMIT 1", (request_id,)).fetchone()
    else:
        row = db.execute("SELECT * FROM survey_leads_revisions WHERE request_id=? AND revision=?",
                         (request_id, revision)).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_request", f"No survey lead version for {request_id}")
    return from_row(row)


def authorize(request, audience):
    if request["audience"] != audience:
        raise ServiceError(404, "unknown_request", "No matching request for the current audience")
    return request


def require_live(request, observed_at):
    if request["status"] != "open":
        raise ServiceError(409, "request_inactive", "The request is no longer accepting recommendations")
    if not request["valid_from"] <= observed_at < request["valid_until"]:
        raise ServiceError(409, "request_out_of_window", "The request is outside its open interval")


def publish(db, data):
    request_id = token(data["request_id"], "request_id")
    revision = integer(data["revision"], "revision", 1, 1000000)
    audience = token(data["audience"], "audience")
    market = token(data["market"], "market")
    valid_from = instant(data["valid_from"], "valid_from")
    valid_until = instant(data["valid_until"], "valid_until")
    if valid_until <= valid_from or valid_until - valid_from > 86400 * 180:
        raise ValueError("Request interval must be positive and at most 180 days")
    units = integer(data["units"], "units", 1, 100)
    status = one_of(data.get("status", "open"), "status", ("open", "paused", "closed"))
    criteria = validate_criteria(data["criteria"])
    incoming = dict(request_id=request_id, revision=revision, audience=audience, market=market,
                    valid_from=valid_from, valid_until=valid_until, units=units, status=status,
                    criteria=criteria)
    head = db.execute(
        "SELECT * FROM survey_leads_revisions WHERE request_id=? ORDER BY revision DESC LIMIT 1",
        (request_id,),
    ).fetchone()
    previous = authorize(from_row(head), audience) if head else None
    if previous == incoming:
        return {**previous, "changed": False}
    expected = previous["revision"] + 1 if previous else 1
    if revision != expected:
        raise ServiceError(409, "request_version_conflict", f"Expected revision {expected}")
    if previous and previous["status"] == "closed":
        raise ServiceError(409, "closed_request", "Closed requests cannot be reopened")
    db.execute("INSERT INTO survey_leads_revisions VALUES(?,?,?,?,?,?,?,?,?)",
               (request_id, revision, audience, market, valid_from, valid_until, units, status,
                encode(criteria)))
    return {**incoming, "changed": True}


def read(db, data):
    request_id = token(data["request_id"], "request_id")
    audience = token(data["audience"], "audience")
    revision = data.get("revision")
    if revision is not None:
        revision = integer(revision, "revision", 1, 1000000)
    return authorize(get(db, request_id, revision), audience)


def account_queue(db, data):
    audience = token(data["audience"], "audience")
    observed_at = instant(data["as_of"], "as_of")
    rows = db.execute("""
        SELECT r.* FROM survey_leads_revisions r
        WHERE r.audience=? AND r.status='open'
          AND r.valid_from<=? AND ?<r.valid_until
          AND r.revision=(SELECT max(p.revision) FROM survey_leads_revisions p WHERE p.request_id=r.request_id)
        ORDER BY r.valid_until, r.request_id
    """, (audience, observed_at, observed_at))
    return {"audience": audience, "open_requests": [from_row(row) for row in rows]}


def changes(db, data):
    vendor = read(db, {key: data[key] for key in ("request_id", "audience")})
    older = integer(data["from_revision"], "from_revision", 1, vendor["revision"])
    previous = authorize(get(db, vendor["request_id"], older), vendor["audience"])
    changes = {}
    fields = ("market", "valid_from", "valid_until", "units", "status")
    for field in fields:
        if previous[field] != vendor[field]:
            changes[field] = {"before": previous[field], "after": vendor[field]}
    for field, new in vendor["criteria"].items():
        old = previous["criteria"].get(field)
        if old != new:
            changes[f"criteria.{field}"] = {"before": old, "after": new}
    return {"request_id": vendor["request_id"], "from_revision": older,
            "revision": vendor["revision"], "changes": changes}
