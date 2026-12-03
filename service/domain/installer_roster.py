"""Versioned installer capacity snapshots and reservable supply."""
import json

from ..codec import encode
from ..errors import ServiceError
from .validation import instant, integer, labels, number_map, one_of, span, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS installer_roster_revisions (
            item_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0),
            market TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('available','suspended','retired')),
            capacity INTEGER NOT NULL CHECK(capacity >= 0),
            spec TEXT NOT NULL,
            PRIMARY KEY(item_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS installer_roster_revisions_market_status
        ON installer_roster_revisions(market, status, item_id, revision)
    """)


def validate_spec(spec):
    coverage = labels(spec["postcode_prefixes"], "postcode_prefixes", 24)
    if not coverage or any(not prefix.isalnum() or len(prefix) > 8 for prefix in coverage):
        raise ValueError("Postcode coverage must contain compact alphanumeric prefixes")
    qualified = labels(spec["certifications"], "certifications", 12)
    if not qualified:
        raise ValueError("Installers need at least one certification")
    return {
        "postcode_prefixes": coverage, "certifications": qualified,
        "systems": labels(spec["systems"], "systems", 12),
        "available": span(spec["available"], "available"),
        "minimum_kw": integer(spec["minimum_kw"], "minimum_kw", 1, 200),
        "maximum_kw": integer(spec["maximum_kw"], "maximum_kw", 1, 200),
        "lead_days": integer(spec["lead_days"], "lead_days", 0, 120),
        "last_capacity_update": instant(spec["last_capacity_update"], "last_capacity_update"),
        "quote_floor": integer(spec["quote_floor"], "quote_floor", 0, 100000),
    }


def item_for(row):
    item = dict(row)
    item["spec"] = json.loads(item["spec"])
    return item


def get(db, item_id, revision=None):
    if revision is None:
        row = db.execute(
            "SELECT * FROM installer_roster_revisions WHERE item_id=? ORDER BY revision DESC LIMIT 1",
            (item_id,),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM installer_roster_revisions WHERE item_id=? AND revision=?", (item_id, revision)
        ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_supply", f"No installer version for {item_id}")
    return item_for(row)


def current_or_empty(db, item_id):
    try:
        return get(db, item_id)
    except ServiceError as exc:
        if exc.code != "unknown_supply":
            raise
        return None


def publish(db, data):
    item_id = token(data["item_id"], "item_id")
    market = token(data["market"], "market")
    revision = integer(data["revision"], "revision", 1, 1000000)
    capacity = integer(data["capacity"], "capacity", 0, 1000)
    status = one_of(data.get("status", "available"), "status", ("available", "suspended", "retired"))
    spec = validate_spec(data["spec"])
    incoming = dict(item_id=item_id, market=market, revision=revision, status=status,
                    capacity=capacity, spec=spec)
    previous = current_or_empty(db, item_id)
    if previous == incoming:
        return {**previous, "changed": False}
    expected = previous["revision"] + 1 if previous else 1
    if revision != expected:
        raise ServiceError(409, "supply_version_conflict", f"Expected revision {expected}")
    if previous and previous["status"] == "retired":
        raise ServiceError(409, "retired_supply", "Retired supply identifiers cannot be reopened")
    if previous and previous["market"] != market:
        raise ServiceError(409, "market_conflict", "Market reassignment requires a new identifier")
    used = db.execute(
        "SELECT coalesce(sum(units),0) FROM referral_slots_ledger WHERE item_id=? AND state='committed'",
        (item_id,),
    ).fetchone()[0]
    if used > capacity:
        raise ServiceError(409, "capacity_conflict", "Capacity would undercut committed units")
    db.execute("INSERT INTO installer_roster_revisions VALUES(?,?,?,?,?,?)",
               (item_id, revision, market, status, capacity, encode(spec)))
    return {**incoming, "changed": True}


def latest(db, market):
    rows = db.execute("""
        SELECT r.* FROM installer_roster_revisions r
        WHERE r.market=? AND r.revision=(
            SELECT max(v.revision) FROM installer_roster_revisions v WHERE v.item_id=r.item_id
        )
        ORDER BY r.item_id
    """, (market,))
    return [item_for(row) for row in rows]


def history(db, data):
    item_id = token(data["item_id"], "item_id")
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    get(db, item_id)
    rows = db.execute(
        "SELECT * FROM installer_roster_revisions WHERE item_id=? ORDER BY revision DESC LIMIT ?", (item_id, limit),
    )
    return {"item_id": item_id, "versions": [item_for(row) for row in rows]}


def read(db, data):
    item_id = token(data["item_id"], "item_id")
    version = data.get("revision")
    if version is not None:
        version = integer(version, "revision", 1, 1000000)
    return get(db, item_id, version)


def supersede(db, data):
    item_id = token(data["item_id"], "item_id")
    expected = integer(data["expected_revision"], "expected_revision", 1, 1000000)
    current = get(db, item_id)
    if current["revision"] != expected:
        raise ServiceError(409, "supply_version_conflict", "Reload the current supply revision")
    status = one_of(data["status"], "status", ("available", "suspended", "retired"))
    if current["status"] == status:
        return {**current, "changed": False}
    return publish(db, {**current, "revision": expected + 1, "status": status})


def operating_summary(db, data):
    market = token(data["market"], "market")
    states = {state: 0 for state in ("available", "suspended", "retired")}
    by_label = {}
    total_capacity = 0
    for item in latest(db, market):
        states[item["status"]] += 1
        if item["status"] == "available":
            total_capacity += item["capacity"]
            for label in item["spec"]["systems"]:
                by_label[label] = by_label.get(label, 0) + item["capacity"]
    return {"market": market, "states": states, "capacity": total_capacity, "coverage": by_label}
