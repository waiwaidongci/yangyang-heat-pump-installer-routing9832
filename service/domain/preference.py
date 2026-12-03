"""Fulfilment-driven preferred installer for survey referrals.

A shortlist ranks installers by base score. Fulfilment can override that
order: the candidate whose *lower* completion-rate bound exceeds every
opponent's *upper* bound moves to the front; everyone else keeps the base
order. Samples are the installers' confirmed appointments in the sixty days
before the shortlist was issued that match the lead's postcode prefix and
system. An appointment without a receipt is unknown, so it counts as
completed for the upper bound and as not completed for the lower bound. An
installer with no sample occupies ``[0, 1]``.

The original candidates and their sample basis (item, prefix, system,
issuance time) are stored with the shortlist, so a late correction or a
confirmation posted with an earlier business timestamp is recomputed against
those originals. Both events are ordered by posting (the single writer
transaction), which is what "in posting order" means for concurrent
corrections and confirmations. Only the latest posted outcome per
appointment counts.
"""
import json
from fractions import Fraction

DAY = 86400
WINDOW = 60 * DAY
COMPLETED = "survey_completed"


def matched_prefix(postcode, prefixes):
    return max((prefix for prefix in prefixes if postcode.startswith(prefix)),
               key=len, default="")


def sample_ids(db, item_id, prefix, system, as_of):
    """Confirmed appointments for one installer, prefix and system at ``as_of``."""
    rows = db.execute(
        "SELECT commitment_id,request_id,request_revision,item_revision "
        "FROM referral_slots_ledger "
        "WHERE item_id=? AND state='committed' AND updated_at>=? AND updated_at<=? "
        "ORDER BY updated_at,commitment_id",
        (item_id, as_of - WINDOW, as_of),
    ).fetchall()
    requests = {}
    specs = {}
    selected = []
    for row in rows:
        request_key = (row["request_id"], row["request_revision"])
        if request_key not in requests:
            stored = db.execute(
                "SELECT criteria FROM survey_leads_revisions WHERE request_id=? AND revision=?",
                request_key,
            ).fetchone()
            requests[request_key] = json.loads(stored["criteria"]) if stored else None
        criteria = requests[request_key]
        if criteria is None or criteria["system"] != system:
            continue
        spec_key = (item_id, row["item_revision"])
        if spec_key not in specs:
            stored = db.execute(
                "SELECT spec FROM installer_roster_revisions WHERE item_id=? AND revision=?",
                spec_key,
            ).fetchone()
            specs[spec_key] = json.loads(stored["spec"]) if stored else None
        spec = specs[spec_key]
        if spec is None:
            continue
        if matched_prefix(criteria["postcode"], spec["postcode_prefixes"]) != prefix:
            continue
        selected.append(row["commitment_id"])
    return selected


def latest_outcomes(db, commitment_ids):
    """Code of the latest posted outcome per appointment (absent when None)."""
    if not commitment_ids:
        return {}
    marks = ",".join("?" for _ in commitment_ids)
    outcomes = {}
    for row in db.execute(
        "SELECT commitment_id,code,posted_sequence FROM visit_receipts_events "
        f"WHERE commitment_id IN ({marks})", tuple(commitment_ids),
    ):
        outcomes[row["commitment_id"]] = (row["posted_sequence"], row["code"])
    for row in db.execute(
        "SELECT commitment_id,code,posted_sequence FROM visit_receipt_corrections "
        f"WHERE commitment_id IN ({marks})", tuple(commitment_ids),
    ):
        previous = outcomes.get(row["commitment_id"])
        if previous is None or previous[0] < row["posted_sequence"]:
            outcomes[row["commitment_id"]] = (row["posted_sequence"], row["code"])
    return {commitment: code for commitment, (_, code) in outcomes.items()}


def count(commitment_ids, outcomes):
    codes = {}
    completed = 0
    unreported = 0
    for commitment in commitment_ids:
        code = outcomes.get(commitment)
        if code is None:
            unreported += 1
            continue
        codes[code] = codes.get(code, 0) + 1
        if code == COMPLETED:
            completed += 1
    samples = len(commitment_ids)
    return {"samples": samples, "completed": completed,
            "failed": samples - completed - unreported,
            "unreported": unreported, "codes": codes}


def bounds(counts):
    """Exact lower and upper completion-rate bounds."""
    samples = counts["samples"]
    if samples == 0:
        return Fraction(0), Fraction(1)
    return (Fraction(counts["completed"], samples),
            Fraction(counts["completed"] + counts["unreported"], samples))


def snapshot(counts):
    """Public, JSON-safe samples and completion-rate interval."""
    lower, upper = bounds(counts)
    low = round(float(lower), 6)
    high = round(float(upper), 6)
    return {
        "samples": counts["samples"],
        "completed": counts["completed"],
        "failed": counts["failed"],
        "unreported": counts["unreported"],
        "codes": dict(counts["codes"]),
        "lower": low,
        "upper": high,
        "interval": [low, high],
    }


def counts_for(db, item_id, prefix, system, as_of):
    samples = sample_ids(db, item_id, prefix, system, as_of)
    return count(samples, latest_outcomes(db, samples))


def dominant(entries):
    """Item whose lower bound strictly exceeds every opponent's upper bound.

    A lone candidate has no opponent to beat, so it is never promoted by
    fulfilment; it already leads the base order.
    """
    if len(entries) < 2:
        return None
    for index, (item_id, counts) in enumerate(entries):
        lower, _ = bounds(counts)
        if all(lower > bounds(other)[1]
               for position, (_, other) in enumerate(entries) if position != index):
            return item_id
    return None


def rank(candidates, promotion=True):
    """Promote the fulfilment-dominant candidate; others keep base order."""
    ordered = sorted(candidates, key=lambda candidate: (-candidate["score"], candidate["item_id"]))
    preferred = None
    if promotion:
        preferred = dominant([(candidate["item_id"], candidate["_counts"])
                              for candidate in ordered])
    for candidate in ordered:
        candidate["preferred"] = candidate["item_id"] == preferred
    if preferred is None:
        return ordered
    first = next(candidate for candidate in ordered if candidate["item_id"] == preferred)
    return [first] + [candidate for candidate in ordered if candidate["item_id"] != preferred]


def record_candidates(db, decision_id, candidates, criteria):
    """Freeze each candidate's sample basis with the shortlist."""
    for candidate in candidates:
        prefix = criteria["postcode"][:candidate["details"]["postcode_specificity"]]
        db.execute(
            "INSERT INTO routing_decision_candidates"
            "(decision_id,item_id,prefix,system,item_revision) VALUES(?,?,?,?,?)",
            (decision_id, candidate["item_id"], prefix, criteria["system"],
             candidate["item_revision"]),
        )


def review_decision(db, decision_id, observed_at):
    """Recompute a stored shortlist from its original candidates and samples.

    A preferred candidate whose promotion no longer holds is retired: its
    unconfirmed reservations are released so the slot is available again.
    Confirmed bookings keep their capacity and their receipts still count.
    """
    from ..codec import encode

    row = db.execute("SELECT * FROM routing_decisions WHERE decision_id=?",
                     (decision_id,)).fetchone()
    if row is None:
        return None
    decision = dict(row)
    candidates = json.loads(decision["candidates"])
    basis = {entry["item_id"]: entry for entry in db.execute(
        "SELECT item_id,prefix,system,item_revision FROM routing_decision_candidates "
        "WHERE decision_id=? ORDER BY item_id", (decision_id,),
    )}
    if not basis:
        return None
    for candidate in candidates:
        entry = basis[candidate["item_id"]]
        counts = counts_for(db, candidate["item_id"], entry["prefix"],
                            entry["system"], decision["as_of"])
        candidate["fulfilment"] = snapshot(counts)
        candidate["_counts"] = counts

    ordered = rank(candidates, promotion=decision["preferred_withdrawn_at"] is None)
    for candidate in ordered:
        del candidate["_counts"]
    previous = decision["preferred_item_id"]
    current = next((candidate["item_id"] for candidate in ordered if candidate["preferred"]), None)
    released = 0
    if previous is not None and previous != current:
        # Unconfirmed reservations for the retired candidate free their slot.
        # Confirmed bookings stay committed: they keep their capacity and
        # their receipts still count.
        released = db.execute(
            "UPDATE referral_slots_ledger SET state='released',updated_at=max(created_at,?) "
            "WHERE decision_id=? AND item_id=? AND state='held' AND expires_at>?",
            (observed_at, decision_id, previous, observed_at),
        ).rowcount
        # A failed promotion disables the old shortlist's preferred choice
        # for good; it is not re-promoted by a later flapping correction.
        db.execute(
            "UPDATE routing_decisions SET candidates=?,preferred_item_id=?,preferred_withdrawn_at=? "
            "WHERE decision_id=?",
            (encode(ordered), current, observed_at, decision_id),
        )
        withdrawn = previous
    else:
        db.execute("UPDATE routing_decisions SET candidates=?,preferred_item_id=? WHERE decision_id=?",
                   (encode(ordered), current, decision_id))
        withdrawn = None
    intervals = {candidate["item_id"]: candidate["fulfilment"]["interval"] for candidate in ordered}
    samples = {candidate["item_id"]: candidate["fulfilment"]["samples"] for candidate in ordered}
    return {
        "decision_id": decision_id,
        "samples": samples,
        "intervals": intervals,
        "preferred_item_id": current,
        "withdrawn_item_id": withdrawn,
        "released": released,
    }


def review_item(db, item_id, observed_at):
    """Recompute shortlists where this installer is a candidate.

    Only a candidate's own samples affect a shortlist's comparison, so only
    shortlists that include this installer need recomputation. A shortlist
    that promoted it, or that could promote it once its new outcome lands,
    is among them.
    """
    identities = [row["decision_id"] for row in db.execute(
        "SELECT DISTINCT decision_id FROM routing_decision_candidates WHERE item_id=? "
        "ORDER BY decision_id", (item_id,),
    )]
    reviews = [review_decision(db, decision_id, observed_at) for decision_id in identities]
    return [review for review in reviews if review is not None]
