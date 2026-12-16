from utilities.choices import ChoiceSet


class BoardStateChoices(ChoiceSet):
    key = "Board.state"

    ONBOARDING = "onboarding"
    ACTIVE = "active"
    PENDING = "pending"
    UNMANAGED = "unmanaged"

    CHOICES = [
        (ONBOARDING, "Onboarding", "blue"),
        (ACTIVE, "Active", "green"),
        (PENDING, "Pending", "orange"),
        (UNMANAGED, "Unmanaged", "gray"),
    ]


class CheckStatusChoices(ChoiceSet):
    key = "CheckResult.status"

    PASS = "pass"
    DRIFT = "drift"
    FAIL = "fail"
    UNKNOWN = "unknown"

    CHOICES = [
        (PASS, "Pass", "green"),
        (DRIFT, "Drift", "orange"),
        (FAIL, "Fail", "red"),
        (UNKNOWN, "Unknown", "gray"),
    ]


class ProposalStatusChoices(ChoiceSet):
    key = "ProposedChange.status"

    OPEN = "open"
    APPLIED = "applied"
    DISMISSED = "dismissed"
    STALE = "stale"
    OBSOLETE = "obsolete"

    CHOICES = [
        (OPEN, "Open", "blue"),
        (APPLIED, "Applied", "green"),
        (DISMISSED, "Dismissed", "gray"),
        (STALE, "Stale", "orange"),
        (OBSOLETE, "Obsolete", "gray"),
    ]


class ApplyStatusChoices(ChoiceSet):
    key = "Board.apply_status"

    NOT_MANAGED = "not_managed"
    IN_SYNC = "in_sync"
    PENDING = "pending"
    FAILED = "failed"

    CHOICES = [
        (NOT_MANAGED, "Not managed", "gray"),
        (IN_SYNC, "In sync", "green"),
        (PENDING, "Pending", "orange"),
        (FAILED, "Failed", "red"),
    ]
