"""Urgent C regression cases: local pages, synthetic records only."""
import datetime as dt
import pytest

from data.business_time import halifax_today
from tests.test_staff_workflows import chain
from tests.test_review_integrated import new_transaction_page


@pytest.mark.parametrize('kind', ['Count', 'Removal'])
@pytest.mark.parametrize('offset', [-1, 1])
def test_non_today_entry_clears_stale_confirmation_and_saves_activity(chain, tmp_path, monkeypatch, kind, offset):
    r, _, _, _, _, fid, _ = chain
    app = new_transaction_page(r, tmp_path, monkeypatch)
    app.selectbox(key='flock_tx_form_type').select(kind).run()
    app.number_input(key='flock_tx_form_quantity').set_value(2)
    app.checkbox(key='flock_tx_form_apply_'+fid).check().run()
    app.date_input(key='flock_tx_form_date').set_value(halifax_today()+dt.timedelta(days=offset)).run()
    box = app.checkbox(key='flock_tx_form_apply_'+fid)
    assert not box.disabled and not box.value
    assert not app.session_state['flock_tx_form_quantity_intent']
    assert any("A Count replaces it; a Removal takes birds off it." in x.value for x in app.caption)
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    assert len(r.get_flock_transactions(fid)) == 1 and r.get_flock(fid)['BIRD_COUNT'] == 10
    assert any('Bird Count was not changed' in x.value for x in app.info)


def test_current_quantity_applies_once_and_new_form_resets_date(chain, tmp_path, monkeypatch):
    r, _, _, _, _, fid, _ = chain
    app = new_transaction_page(r, tmp_path, monkeypatch)
    app.number_input(key='flock_tx_form_quantity').set_value(7)
    app.checkbox(key='flock_tx_form_apply_'+fid).check()
    app.text_input(key='flock_tx_form_quantity_reason').input('Synthetic confirmed observation')
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    app.run()
    assert r.get_flock(fid)['BIRD_COUNT'] == 7 and len(r.get_flock_transactions(fid)) == 1
    app.button(key='flock_tx_record_back').click().run()
    app.button(key='flock_tx_list_new').click().run()
    app.selectbox(key='flock_tx_form_flock').select(next(v for v in app.selectbox(key='flock_tx_form_flock').options if v.startswith('DEV_TEST flock'))).run()
    app.date_input(key='flock_tx_form_date').set_value(halifax_today()-dt.timedelta(days=3)).run()
    app.button(key='flock_tx_record_cancel').click().run()
    app.button(key='flock_tx_list_new').click().run()
    app.selectbox(key='flock_tx_form_flock').select(next(v for v in app.selectbox(key='flock_tx_form_flock').options if v.startswith('DEV_TEST flock'))).run()
    assert app.date_input(key='flock_tx_form_date').value == halifax_today()
    assert not app.checkbox(key='flock_tx_form_apply_'+fid).value


def test_failed_current_save_does_not_leave_activity_retry_stuck(chain, tmp_path, monkeypatch):
    r, _, _, _, _, fid, _ = chain
    app = new_transaction_page(r, tmp_path, monkeypatch)
    app.number_input(key='flock_tx_form_quantity').set_value(7)
    app.checkbox(key='flock_tx_form_apply_'+fid).check()
    from data.repositories.base import RepositoryError
    def rejected_quantity(*args, **kwargs):
        raise RepositoryError('Synthetic current quantity save failure')
    with monkeypatch.context() as failure:
        failure.setattr(r, 'record_current_flock_quantity', rejected_quantity)
        app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and app.error and r.get_flock_transactions(fid).empty
    assert not app.session_state['flock_tx_form_quantity_intent']
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    assert len(r.get_flock_transactions(fid)) == 1 and r.get_flock(fid)['BIRD_COUNT'] == 10
    assert any('Bird Count was not changed' in x.value for x in app.info)


@pytest.mark.parametrize('kind', ['Delivery', 'Sale'])
def test_delivery_sale_remain_activity_only(chain, tmp_path, monkeypatch, kind):
    r, _, _, _, _, fid, _ = chain
    app = new_transaction_page(r, tmp_path, monkeypatch)
    app.selectbox(key='flock_tx_form_type').select(kind).run()
    assert not app.checkbox
    app.number_input(key='flock_tx_form_quantity').set_value(2)
    app.button(key='flock_tx_record_save').click().run()
    assert not app.exception and not app.error
    assert len(r.get_flock_transactions(fid)) == 1 and r.get_flock(fid)['BIRD_COUNT'] == 10
    assert any('Bird Count was not changed' in x.value for x in app.info)
    # Retained DEV-style Disposal rows remain readable, but cannot be newly entered.
    import pandas as pd
    row = r.get_flock_transactions(fid).iloc[0].to_dict()
    r._flock_transactions = pd.concat([r._flock_transactions, pd.DataFrame([dict(row, FLOCK_TRANSACTION_ID='synthetic-retained-disposal', TRANSACTION_TYPE='Disposal')])], ignore_index=True)
    app.session_state['_efns_record_6_Flock_Transactions_view']='list'
    app.session_state['_efns_record_6_Flock_Transactions_id']=None
    app.switch_page('app/pages/6_Flock_Transactions.py').run()
    assert not app.exception and not app.error
    assert len(app.dataframe[0].value)==2
    app.session_state['_efns_record_6_Flock_Transactions_view']='detail'
    app.session_state['_efns_record_6_Flock_Transactions_id']='synthetic-retained-disposal'
    app.run()
    assert not app.exception and not app.error
    assert any('Disposal' in block.value for block in app.markdown)
    app.button(key='flock_tx_record_back').click().run()
    app.button(key='flock_tx_list_new').click().run()
    app.selectbox(key='flock_tx_form_flock').select(next(v for v in app.selectbox(key='flock_tx_form_flock').options if v.startswith('DEV_TEST flock'))).run()
    assert app.selectbox(key='flock_tx_form_type').options == ['Count','Delivery','Removal','Sale']
