"""Disposal form receipts and reporting around the atomic server workflow."""
from data.repositories.base import RepositoryError


FLOCK_ACTIVITY_FIELDS = ('BIRD_COUNT', 'BIRDS_DISPOSED', 'DISPOSAL_DATE', 'DISPOSAL_PLANT', 'DISPOSAL_METHOD')


class DisposalEventSaveError(RepositoryError):
    """The Disposal save was not confirmed; retain its request for review/retry."""


def save_disposal_transaction(repo, record, plant, method, prefix='flock_tx_form_'):
    """Reuse form receipts; the server commits every Disposal stage atomically."""
    from app.services.form_safety import request_for, finish_request
    request = request_for(prefix, dict(record=record, plant=plant, method=method))
    try:
        result = repo.record_flock_disposal(record, request, plant, method)
    except Exception as exc:
        raise DisposalEventSaveError('Disposal save was NOT confirmed. The existing transaction rolls back row, Flock fields and END together on failure. Retry the same request or review Record Review & History; do not start a new entry blindly. '+str(exc)) from exc
    finish_request(prefix, result)
    return result
