"""One fallback for optional staff reasons; nonblank wording stays unchanged."""

NO_REASON_PROVIDED = "No reason provided"


def normalize_reason(reason):
    return NO_REASON_PROVIDED if reason is None or not str(reason).strip() else reason
