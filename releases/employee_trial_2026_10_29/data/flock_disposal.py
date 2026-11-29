"""Explicit Disposal entry using the existing continuity lock and transaction."""
import datetime as dt
import json
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd

from data.producer_identity import text
from data.repositories.base import RepositoryError
from data.repositories.continuity import changed_attributes, stable_id
from data.record_safety import create_once, read_record, history_audit
from data.validation import validate_flock_transaction


DISPOSAL_READ_ONLY = ('Disposal transactions cannot be edited or deleted here. '
                      'Use Record Review & History to review and correct the recorded disposal.')


def _metadata(repo, tx, transaction_id):
    rows = repo._history_rows('RECORD_REVISION', 'ENTITY_ID', transaction_id, tx)
    for row in rows.to_dict('records'):
        after = row.get('AFTER_DATA')
        after = json.loads(after) if isinstance(after, str) else after
        metadata = (after or {}).get('_DISPOSAL')
        if row.get('ENTITY_TYPE') == 'FLOCK_TRANSACTION' and metadata:
            if metadata.get('FLOCK_TRANSACTION_ID') == transaction_id:
                return metadata
    raise RepositoryError('The latest Disposal has no structured plant/method receipt. Use Record Review & History; no values were guessed.')


def record_disposal(repo, record, request_id, plant, method, actor):
    """One atomic request: activity + metadata + Flock revision + explicit END."""
    record = dict(record)
    if record.get('TRANSACTION_TYPE') != 'Disposal' or record.get('FLOCK_TRANSACTION_ID'):
        raise RepositoryError('Create a new Disposal on Flock Transactions.')
    if not request_id or not isinstance(actor, dict) or not text(actor.get('user_id')) or not text(actor.get('email')):
        raise RepositoryError('An authenticated recorder and stable Disposal request are required.')
    plant, method = text(plant), text(method)
    if len(plant or '') > 255 or len(method or '') > 100:
        raise RepositoryError('Disposal Plant allows 255 characters; Disposal Method allows 100 characters.')
    stamp = pd.to_datetime(record.get('TRANSACTION_DATE'), errors='coerce')
    if stamp is None or pd.isna(stamp):
        raise RepositoryError('Transaction Date is required and must be valid.')
    record['TRANSACTION_DATE'] = stamp.date()
    transaction_id = stable_id('record-create', 'FLOCK_TRANSACTION', request_id)
    metadata = dict(FLOCK_TRANSACTION_ID=transaction_id, DISPOSAL_PLANT=plant, DISPOSAL_METHOD=method)
    with repo._continuity_transaction() as tx:
        prior_scope = getattr(repo._continuity_local, 'disposal_entry', False)
        repo._continuity_local.disposal_entry = True
        try:
            errors = validate_flock_transaction(repo, record)
            if errors:
                raise RepositoryError(' '.join(errors))
            record['QUANTITY'] = int(Decimal(str(record['QUANTITY'])))
            receipt = repo._history_rows('RECORD_REVISION', 'REVISION_ID',
                                        stable_id('record-create-revision', 'FLOCK_TRANSACTION', request_id), tx)
            result = create_once(repo, 'FLOCK_TRANSACTION', record, request_id, actor, disposal_metadata=metadata)
            if not receipt.empty:
                return result  # The owning transaction committed every stage together.
            rows = repo.get_flock_transactions(flock_id=record['FLOCK_ID'])
            rows = rows[rows.TRANSACTION_TYPE.eq('Disposal')].copy()
            quantities = pd.to_numeric(rows.QUANTITY, errors='coerce')
            if quantities.isna().any() or (quantities <= 0).any() or (quantities % 1 != 0).any():
                raise RepositoryError('An existing Disposal has an unusable quantity; review history before entering another.')
            dates = pd.to_datetime(rows.TRANSACTION_DATE, errors='coerce')
            if dates.isna().any():
                raise RepositoryError('An existing Disposal has no usable date; review history.')
            latest = rows.loc[dates.eq(dates.max())].copy()
            if len(latest) > 1:
                created = pd.to_datetime(latest.CREATED_AT, errors='coerce', utc=True)
                if created.isna().any():
                    raise RepositoryError('Latest Disposal order is unknown: Created On is missing.')
                latest = latest.loc[created.eq(created.max())]
            candidates = [_metadata(repo, tx, row['FLOCK_TRANSACTION_ID']) for row in latest.to_dict('records')]
            if len({(m['DISPOSAL_PLANT'], m['DISPOSAL_METHOD']) for m in candidates}) != 1:
                raise RepositoryError('Latest Disposals have the same date and Created On but different plant/method. Review history; no value was guessed.')
            chosen = candidates[0]
            flock = read_record(repo, 'FLOCK', record['FLOCK_ID'], tx)
            changes = changed_attributes(flock, dict(BIRDS_DISPOSED=sum(int(Decimal(str(v))) for v in rows.QUANTITY),
                                                     DISPOSAL_PLANT=chosen['DISPOSAL_PLANT'], DISPOSAL_METHOD=chosen['DISPOSAL_METHOD']))
            reason = 'Disposal transaction ' + transaction_id
            if changes:
                repo.revise_record('FLOCK', flock['FLOCK_ID'], changes, reason, request_id,
                                   actor=actor, expected_updated_at=flock['UPDATED_AT'])
            # Re-read between the field revision and lifecycle write, as on Flock edit.
            read_record(repo, 'FLOCK', flock['FLOCK_ID'], tx)
            history = repo.get_flock_events(flock['FLOCK_ID'])
            active = history[~history.EVENT_ID.isin(set(history.SUPERSEDES_EVENT_ID.dropna()))] if not history.empty else history
            ends = active[active.EVENT_TYPE.eq('END')] if not active.empty else active
            if len(ends) > 1:
                raise RepositoryError('More than one active END exists. Use Record Review & History.')
            event_id = repo.record_flock_event(flock['FLOCK_ID'], 'END',
                                    dt.datetime.combine(dates.max().date(), dt.time(12), ZoneInfo('America/Halifax')),
                                    reason, request_id, actor=actor['user_id'],
                                    supersedes_event_id=ends.iloc[0].EVENT_ID if len(ends) else None)
            history_audit(repo, tx, 'FLOCK_EVENT', event_id, request_id, actor, reason, 'CREATE', None,
                          dict(FLOCK_ID=flock['FLOCK_ID'], EVENT_TYPE='END', FLOCK_TRANSACTION_ID=transaction_id),
                          disposal_metadata=metadata)
            return result
        finally:
            repo._continuity_local.disposal_entry = prior_scope
