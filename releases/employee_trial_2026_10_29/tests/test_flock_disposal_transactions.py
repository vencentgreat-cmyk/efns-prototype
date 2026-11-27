"""Synthetic Disposal workflow, metadata, rollback and non-observation regressions."""
import datetime as dt
from copy import deepcopy

import pandas as pd
import pytest

from app.services.disposal_choices import legacy_disposal_choices, OTHER_DISPOSAL
from app.services.flock_current_report import build_flock_current_report
from data.flock_disposal import DISPOSAL_READ_ONLY
from data.repositories.base import RepositoryError
from data.validation import DISPOSAL_IMPORT_ERROR
from tests.test_staff_workflows import chain
from tests.test_review_integrated import new_transaction_page
from tests.test_operational_flock_quota_import import csv_upload
from data.operational_flock_quota_import import analyze_operational_files

ACTOR = dict(user_id='staff', email='staff@example.invalid')


def entry(flock, quantity=2, day=dt.date(2026, 11, 21)):
    return dict(FLOCK_ID=flock, TRANSACTION_TYPE='Disposal', QUANTITY=quantity,
                TRANSACTION_DATE=day, NOTES='Plain staff notes')


def dispose(repo, flock, request='disposal-one', quantity=2, day=dt.date(2026, 11, 21), plant='Synthetic plant', method='Synthetic method'):
    return repo.record_flock_disposal(entry(flock, quantity, day), request, plant, method, actor=ACTOR)


def test_disposal_records_plain_notes_metadata_fields_and_one_end(chain):
    repo, _, _, _, _, flock, _ = chain
    transaction = dispose(repo, flock)
    saved = repo.get_flock(flock)
    assert saved['BIRDS_DISPOSED'] == 2 and saved['BIRD_COUNT'] == 10 and saved['STATUS'] == 'Active'
    assert saved['DISPOSAL_PLANT'] == 'Synthetic plant' and saved['DISPOSAL_METHOD'] == 'Synthetic method'
    assert pd.Timestamp(saved['DISPOSAL_DATE']).date() == dt.date(2026, 11, 21)
    assert len(repo.get_flock_events(flock)) == 1
    assert repo.get_flock_transactions(flock).iloc[0].NOTES == 'Plain staff notes'
    revision = repo.get_record_revisions_for('FLOCK_TRANSACTION', transaction).iloc[0]
    metadata = revision.AFTER_DATA['_DISPOSAL']
    assert metadata == dict(FLOCK_TRANSACTION_ID=transaction, DISPOSAL_PLANT='Synthetic plant', DISPOSAL_METHOD='Synthetic method')
    audit = next(row for row in repo._migration_review_audit if row['ENTITY_ID'] == transaction)
    assert audit['DETAILS']['disposal'] == metadata
    assert pd.Timestamp(repo.get_flock_events(flock).iloc[0].EFFECTIVE_AT).hour == 16


def test_two_disposals_sum_and_backdated_entry_retains_latest_names_and_retry(chain):
    repo, _, _, _, _, flock, _ = chain
    first = dispose(repo, flock)
    dispose(repo, flock, 'later', 3, dt.date(2026, 11, 22), 'Later plant', 'Later method')
    dispose(repo, flock, 'older', 4, dt.date(2026, 11, 20), 'Older plant', 'Older method')
    assert dispose(repo, flock) == first
    saved = repo.get_flock(flock)
    assert saved['BIRDS_DISPOSED'] == 9 and saved['BIRD_COUNT'] == 10
    assert saved['DISPOSAL_PLANT'] == 'Later plant' and saved['DISPOSAL_METHOD'] == 'Later method'
    assert pd.Timestamp(saved['DISPOSAL_DATE']).date() == dt.date(2026, 11, 22)
    events = repo.get_flock_events(flock)
    assert len(events) == len(repo.get_flock_transactions(flock)) == 3
    assert len(events[~events.EVENT_ID.isin(set(events.SUPERSEDES_EVENT_ID.dropna()))]) == 1
    with pytest.raises(RepositoryError, match='different'):
        dispose(repo, flock, plant='Changed retry metadata')


def test_same_day_later_created_wins(chain):
    repo, _, _, _, _, flock, _ = chain
    dispose(repo, flock)
    dispose(repo, flock, 'same-day-later', plant='Second plant', method='Second method')
    assert repo.get_flock(flock)['DISPOSAL_PLANT'] == 'Second plant'
    assert repo.get_flock(flock)['BIRDS_DISPOSED'] == 4


@pytest.mark.parametrize('stage', ['revise_record', 'record_flock_event'])
def test_failed_stage_rolls_back_activity_fields_history_audit_and_same_request_retries(chain, monkeypatch, stage):
    repo, _, _, _, _, flock, _ = chain
    before = deepcopy(repo.get_flock(flock))
    original = getattr(repo, stage)
    def fail(*args, **kwargs):
        raise RepositoryError('Synthetic second-stage failure')
    monkeypatch.setattr(repo, stage, fail)
    with pytest.raises(RepositoryError, match='Synthetic second-stage failure'):
        dispose(repo, flock)
    assert repo.get_flock_transactions(flock).empty and repo.get_flock_events(flock).empty
    assert repo.get_record_revisions().empty and not getattr(repo, '_migration_review_audit', [])
    pd.testing.assert_series_equal(pd.Series(repo.get_flock(flock)), pd.Series(before))
    monkeypatch.setattr(repo, stage, original)
    assert dispose(repo, flock) == dispose(repo, flock)
    assert len(repo.get_flock_transactions(flock)) == len(repo.get_flock_events(flock)) == 1


@pytest.mark.parametrize('quantity,day,plant,method', [
    (0, '2026-11-21', None, None), (-1, '2026-11-21', None, None),
    (1.5, '2026-11-21', None, None), (True, '2026-11-21', None, None),
    (1, 'invalid date', None, None), (1, None, None, None),
    (1, '2026-11-21', 'x'*256, None), (1, '2026-11-21', None, 'x'*101)])
def test_invalid_disposal_is_rejected_before_any_commit(chain, quantity, day, plant, method):
    repo, _, _, _, _, flock, _ = chain
    with pytest.raises(RepositoryError):
        dispose(repo, flock, quantity=quantity, day=day, plant=plant, method=method)
    assert repo.get_flock_transactions(flock).empty and repo.get_record_revisions().empty


def test_disposal_edit_delete_and_direct_upsert_are_blocked(chain):
    repo, _, _, _, _, flock, _ = chain
    transaction = dispose(repo, flock)
    before = repo.get_flock_transactions(flock).iloc[0].to_dict()
    calls = [lambda: repo.revise_record('FLOCK_TRANSACTION', transaction, {'NOTES':'Changed'}, 'Correction', 'edit', actor=ACTOR, expected_updated_at=before['UPDATED_AT']),
             lambda: repo.delete_flock_transaction(transaction),
             lambda: repo.upsert_flock_transaction(dict(before, QUANTITY=9))]
    for call in calls:
        with pytest.raises(RepositoryError, match='Record Review & History'):
            call()
    assert repo.get_flock(flock)['BIRDS_DISPOSED'] == 2


def test_shared_choices_use_only_role_accounts_and_other_text_saves(chain, tmp_path, monkeypatch):
    repo, _, _, _, _, flock, _ = chain
    for name, role in [('z plant', True), ('A plant', True), ('Not a plant', False)]:
        repo.upsert_account(dict(ORGANIZATION_NAME=name, DISPOSAL_PLANT_ROLE=role))
    assert legacy_disposal_choices(repo) == ['A plant', 'z plant']
    app = new_transaction_page(repo, tmp_path, monkeypatch)
    app.selectbox(key='flock_tx_form_type').select('Disposal').run()
    app.selectbox(key='flock_tx_form_disposal_plant').select(OTHER_DISPOSAL).run()
    app.text_input(key='flock_tx_form_disposal_plant_other').input('Custom plant')
    app.selectbox(key='flock_tx_form_disposal_method').select(OTHER_DISPOSAL).run()
    app.text_input(key='flock_tx_form_disposal_method_other').input('Custom method')
    app.date_input(key='flock_tx_form_date').set_value(dt.date(2026, 11, 21))
    app.text_area(key='flock_tx_form_notes').input('Plain UI notes')
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    assert repo.get_flock(flock)['DISPOSAL_PLANT'] == 'Custom plant'
    assert repo.get_flock(flock)['DISPOSAL_METHOD'] == 'Custom method'
    assert repo.get_flock_transactions(flock).iloc[0].NOTES == 'Plain UI notes'
    app.button(key='flock_tx_record_edit').click().run()
    assert not app.exception and any(DISPOSAL_READ_ONLY == text.value for text in app.info)


def test_disposal_is_never_an_inventory_observation(chain):
    repo, _, _, _, _, flock, _ = chain
    flocks = repo.get_flocks()
    flocks['PLACEMENT_DATE'] = dt.date(2026, 1, 1)
    counts = pd.DataFrame([dict(FLOCK_ID=flock, TRANSACTION_TYPE='Count', QUANTITY=10, TRANSACTION_DATE='2026-11-01')])
    with_disposal = pd.concat([counts, pd.DataFrame([entry(flock, 9, dt.date(2026, 11, 3))])], ignore_index=True)
    baseline = build_flock_current_report(flocks, counts, repo.get_accounts(), dt.date(2026, 11, 4), mortality=0)
    actual = build_flock_current_report(flocks, with_disposal, repo.get_accounts(), dt.date(2026, 11, 4), mortality=0)
    pd.testing.assert_frame_equal(actual, baseline)


@pytest.mark.parametrize('kind', ['Count', 'Delivery', 'Removal', 'Sale', 'Disposal'])
def test_daily_import_recognizes_but_rejects_disposal_without_core_writes(chain, kind):
    repo, _, _, _, _, flock, _ = chain
    row = dict(Action='CREATE', FLOCK_TRANSACTION_ID='synthetic-import-'+kind, FLOCK_ID=flock,
               TRANSACTION_TYPE=kind, QUANTITY=2, TRANSACTION_DATE='2026-11-21')
    report = analyze_operational_files([csv_upload('synthetic.csv', [row])], 'Flock Transactions', repo)
    if kind == 'Disposal':
        assert not report.ready_rows
        assert DISPOSAL_IMPORT_ERROR in str(report.rows[0].messages)
        with pytest.raises((ValueError, RepositoryError), match='Disposal entries cannot be imported'):
            repo.upsert_flock_transaction(entry(flock))
        assert repo.get_flock_transactions(flock).empty
    else:
        assert len(report.ready_rows) == 1


@pytest.mark.parametrize('version', ['eims_migration_mapping_v1.json', 'eims_migration_mapping_v2.json', 'eims_migration_mapping_v3.json'])
def test_migration_normalizer_rejects_disposal_explicitly(version):
    from data.migration import normalize_migration_row, load_mapping
    from pathlib import Path
    mapping = load_mapping(Path(__file__).resolve().parents[1]/'config'/version)
    fields = mapping['entities']['FLOCK_TRANSACTION'].get('field_map', {})
    source = {fields.get(key, key): value for key, value in dict(FLOCK_TRANSACTION_ID='synthetic', **entry('synthetic-flock')).items()}
    _, messages = normalize_migration_row('FLOCK_TRANSACTION', source, 2, mapping)
    assert DISPOSAL_IMPORT_ERROR in messages


def test_concurrent_disposals_share_existing_continuity_lock(chain):
    from concurrent.futures import ThreadPoolExecutor
    repo, _, _, _, _, flock, _ = chain
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda request: dispose(repo, flock, request), ['session-a', 'session-b']))
    assert len(set(results)) == 2
    assert len(repo.get_flock_transactions(flock)) == 2
    assert repo.get_flock(flock)['BIRDS_DISPOSED'] == 4


def test_mixed_disposal_upload_rejects_all_rows_and_bulk_rolls_back(chain):
    repo, _, _, _, _, flock, _ = chain
    rows = [dict(Action='CREATE', FLOCK_TRANSACTION_ID='synthetic-'+kind, FLOCK_ID=flock,
                 TRANSACTION_TYPE=kind, QUANTITY=2, TRANSACTION_DATE='2026-11-21')
            for kind in ('Count', 'Delivery', 'Disposal')]
    report = analyze_operational_files([csv_upload('mixed.csv', rows)], 'Flock Transactions', repo)
    assert not report.ready_rows and len(report.rejected_rows) == 3
    assert all(DISPOSAL_IMPORT_ERROR in row.messages for row in report.rows)
    assert repo.get_flock_transactions(flock).empty
    records = [dict(row, ACTION=row['Action']) for row in rows]
    for record in records: record.pop('Action')
    with pytest.raises((ValueError, RepositoryError), match='Disposal entries cannot be imported'):
        repo.import_operational_flock_quota_batch(dict(FILE_HASH='synthetic-disposal-mixed', FILENAME='mixed.csv'),
                                                  {'FLOCK_TRANSACTION':records}, [])
    assert repo.get_flock_transactions(flock).empty
