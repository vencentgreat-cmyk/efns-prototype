"""Flock changing values are transaction-managed; synthetic page acceptance."""
import datetime as dt
from pathlib import Path
import pandas as pd
import pytest

from tests.test_staff_workflows import chain
from tests.test_flock_form_legacy import form_chain, new_form
from tests.test_flocks_accounts_legacy_labels import open_page, ENTRIES
from tests.test_review_integrated import new_transaction_page
from tests.test_review_findings import editing
from data.repositories.base import RepositoryError


def disposal_form(chain, tmp_path, monkeypatch):
    repo, _, _, _, _, flock, _ = chain
    repo._flocks = repo._flocks.astype(object)
    repo._flocks.loc[repo._flocks.FLOCK_ID.eq(flock), 'BIRD_COUNT'] = 2000
    app = new_transaction_page(repo, tmp_path, monkeypatch)
    app.selectbox(key='flock_tx_form_type').select('Disposal').run()
    app.number_input(key='flock_tx_form_quantity').set_value(1901)
    app.date_input(key='flock_tx_form_date').set_value(dt.date(2026, 11, 21))
    app.text_area(key='flock_tx_form_notes').input('Synthetic disposal entry')
    return repo, flock, app


def test_exact_disposal_scenario_uses_transactions_with_revision_audit_and_one_end(chain, tmp_path, monkeypatch):
    repo, flock, app = disposal_form(chain, tmp_path, monkeypatch)
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    saved = repo.get_flock(flock)
    assert saved['BIRDS_DISPOSED'] == 1901 and saved['BIRD_COUNT'] == 2000 and saved['STATUS'] == 'Active'
    assert pd.Timestamp(saved['DISPOSAL_DATE']).date() == dt.date(2026, 11, 21)
    assert len(repo.get_flock_events(flock)) == 1
    revisions = repo.get_record_revisions_for('FLOCK', flock)
    assert len(revisions) == 1 and revisions.iloc[0].CHANGE_KIND == 'QUANTITY_CORRECTION'
    assert len(repo._migration_review_audit) == 3


@pytest.mark.parametrize('entry,prefix', ENTRIES)
def test_existing_flock_has_readonly_values_and_old_widget_state_cannot_rewrite_them(form_chain, tmp_path, monkeypatch, entry, prefix):
    repo, _, _, flock = form_chain
    protected = dict(BIRD_COUNT=10, BIRDS_DISPOSED=2, DISPOSAL_DATE=dt.date(2026, 11, 21),
                     DISPOSAL_PLANT='Synthetic stored plant', DISPOSAL_METHOD='Synthetic stored method')
    repo._flocks = repo._flocks.astype(object)
    for field, value in protected.items():
        repo._flocks.loc[repo._flocks.FLOCK_ID.eq(flock), field] = value
    app = open_page(form_chain, tmp_path, monkeypatch, entry, prefix, 'flock')
    app.session_state['_efns_record_5_Flocks_view'] = 'edit'
    app.session_state['_efns_record_5_Flocks_id'] = flock
    app.run()
    assert not app.exception
    for label in ('Bird Count', 'Birds Disposed', 'Disposal Date', 'Disposal Plant', 'Disposal Method'):
        assert any('**'+label+'**' in block.value for block in app.markdown)
    assert any(block.value == 'Change these on Flock Transactions (Count, Removal or Disposal).' for block in app.caption)
    keys = {widget.key for group in (app.text_input, app.number_input, app.date_input, app.selectbox) for widget in group}
    assert not keys.intersection({'flock_form_birds_text','flock_form_birds','flock_form_disposal','flock_form_disposed_text'})
    # Simulate stale pre-deployment widgets and their old capture mappings.
    for field in protected:
        key = 'flock_form_stale_'+field
        app.session_state[key] = 'tampered value'
        app.session_state['flock_form___review']['fields'][field] = [key]
        app.session_state['flock_form___review']['widgets'][key] = 'old value'
    app.text_area(key='flock_form_comments').input('Synthetic other field correction')
    app.text_input(key='flock_form_revision_reason').input('Synthetic note correction')
    app.button(key='flock_record_save').click().run()
    assert not app.exception and not app.error
    saved = repo.get_flock(flock)
    for field, value in protected.items():
        assert saved[field] == value
    assert saved['COMMENTS'] == 'Synthetic other field correction'
    revisions = repo.get_record_revisions_for('FLOCK', flock)
    assert len(revisions) == len(repo._migration_review_audit) == 1
    assert revisions.iloc[0].REASON == 'Synthetic note correction'


@pytest.mark.parametrize('entry,prefix', ENTRIES)
def test_new_flock_keeps_initial_bird_count_and_has_no_disposal_inputs(form_chain, tmp_path, monkeypatch, entry, prefix):
    repo, _, _, _ = form_chain
    app = new_form(form_chain, tmp_path, monkeypatch, entry, prefix)
    assert not any(widget.label in {'Disposal Date','Birds Disposed','Disposal Plant','Disposal Method'}
                   for group in (app.text_input, app.number_input, app.date_input, app.selectbox) for widget in group)
    app.text_input(key='flock_form_permit').input('SYN INITIAL COUNT')
    app.number_input(key='flock_form_birds').set_value(22)
    app.button(key='flock_record_save').click().run()
    assert not app.exception and not app.error
    saved = repo.get_flock(app.session_state['_efns_record_5_Flocks_id'])
    assert saved['BIRD_COUNT'] == 22 and pd.isna(saved.get('DISPOSAL_DATE'))


def test_facility_movement_guard_is_retained(chain, tmp_path, monkeypatch):
    repo, _, _, _, _, flock, _ = chain
    app = editing(repo, '5_Flocks.py', '5_Flocks', 'flock', flock, tmp_path, monkeypatch)
    app.selectbox(key='flock_form_facility').select('Unassigned')
    app.text_input(key='flock_form_revision_reason').input('Synthetic attempted movement')
    app.button(key='flock_record_save').click().run()
    assert not app.exception and app.error
    assert any('Record Review & History' in block.value for block in app.error)
    assert repo.get_flock_events(flock).empty


def test_unconfirmed_end_has_no_success_or_partial_rows_and_retries_same_request(chain, tmp_path, monkeypatch):
    repo, flock, app = disposal_form(chain, tmp_path, monkeypatch)
    original = repo.record_flock_event
    def fail(*args, **kwargs):
        raise RepositoryError('Use chronological business events; a correction must not invalidate later movements.')
    monkeypatch.setattr(repo, 'record_flock_event', fail)
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and app.error and not app.success
    assert any('NOT confirmed' in block.value and 'Use chronological business events' in block.value for block in app.error)
    assert repo.get_flock_transactions(flock).empty and repo.get_record_revisions().empty
    assert pd.isna(repo.get_flock(flock).get('BIRDS_DISPOSED'))
    request = app.session_state['_efns_request_flock_tx_form_']['id']
    monkeypatch.setattr(repo, 'record_flock_event', original)
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    assert app.session_state['_efns_request_flock_tx_form_']['id'] == request
    assert len(repo.get_flock_transactions(flock)) == len(repo.get_flock_events(flock)) == 1


def test_old_flock_edit_disposal_path_is_not_present():
    root = Path(__file__).resolve().parents[1]
    assert 'save_flock_edit' not in (root/'app/pages/5_Flocks.py').read_text(encoding='utf-8')
    assert 'def save_flock_edit' not in (root/'app/services/flock_disposal_entry.py').read_text(encoding='utf-8')


def test_existing_activity_cannot_be_relabelled_disposal(chain, tmp_path, monkeypatch):
    from tests.test_flock_disposal_transactions import ACTOR
    repo, _, _, _, _, flock, _ = chain
    transaction = repo.upsert_flock_transaction(dict(FLOCK_ID=flock, TRANSACTION_TYPE='Count', QUANTITY=2, TRANSACTION_DATE=dt.date(2026,11,21)))
    before = repo.get_flock_transactions(flock).iloc[0].to_dict()
    app = editing(repo, '6_Flock_Transactions.py', '6_Flock_Transactions', 'flock_tx', transaction, tmp_path, monkeypatch)
    assert 'Disposal' not in app.selectbox(key='flock_tx_form_type').options
    with pytest.raises(RepositoryError, match='cannot be converted'):
        repo.revise_record('FLOCK_TRANSACTION', transaction, {'TRANSACTION_TYPE':'Disposal'}, 'Unsafe conversion',
                           'convert-disposal', actor=ACTOR, expected_updated_at=before['UPDATED_AT'])
    assert repo.get_flock_events(flock).empty and repo.get_record_revisions().empty
    # An ordinary supported type correction retains its existing behavior.
    repo.revise_record('FLOCK_TRANSACTION', transaction, {'TRANSACTION_TYPE':'Delivery'}, 'Synthetic ordinary correction',
                       'convert-delivery', actor=ACTOR, expected_updated_at=before['UPDATED_AT'])
    assert repo.get_flock_transactions(flock).iloc[0].TRANSACTION_TYPE == 'Delivery'
