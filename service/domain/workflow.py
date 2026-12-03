"""Register the operator and customer entry points."""
from . import installer_roster as supply
from . import survey_leads as profiles
from . import routing as selection
from . import referral_slots as commitments
from . import visit_receipts as feedback


def configure(db):
    for component in (supply, profiles, selection, commitments, feedback):
        component.configure(db)


ACTIONS = {
    "publish-installer": supply.publish,
    "set-installer-status": supply.supersede,
    "installer-history": supply.history,
    "inspect-supply": supply.read,
    "supply-coverage": supply.operating_summary,
    "publish-lead": profiles.publish,
    "survey-lead": profiles.read,
    "open-requests": profiles.account_queue,
    "request-changes": profiles.changes,
    "route-referral": selection.issue,
    "referral-shortlist": selection.read,
    "decision-drift": selection.decision_drift,
    "eligibility-summary": selection.diagnose,
    "hold-survey": commitments.hold,
    "confirm-referral": commitments.commit,
    "cancel-referral": commitments.release,
    "referral-receipt": commitments.read,
    "expire-holds": commitments.expire,
    "commitment-board": commitments.operation_board,
    "report-survey": feedback.record,
    "correct-survey-receipt": feedback.correct,
    "survey-report": feedback.read,
    "installer-performance": feedback.summary,
    "outcome-timeline": feedback.history,
    "reconcile-outcomes": feedback.reconcile,
    "check-postcode-coverage": selection.coverage_check,
}

REPLAY_ACTIONS = {
    "publish-installer", "publish-lead", "route-referral", "report-survey",
}
