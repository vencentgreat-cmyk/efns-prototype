"""Synthetic Flock archive/restore integration; no live repository."""
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from app.services.archive_visibility import ArchiveReadView
from app.services.flock_reports import build_flock_status_report
from data.archive_scope import reject_archived_import
from data.business_time import halifax_today
from data.repositories.base import RepositoryError
from tests.auth_support import authenticated_app
from tests.test_staff_workflows import chain


@pytest.mark.parametrize('entrypoint,prefix', [('streamlit_app.py','app/pages'), ('app/Home.py','pages')])
def test_flock_archive_restore_visibility_and_history(chain,tmp_path,monkeypatch,entrypoint,prefix):
    raw,account,_,facility,_,flock,_ = chain
    today = halifax_today()
    raw._flocks.loc[raw._flocks.FLOCK_ID.eq(flock),'PLACEMENT_DATE'] = today
    raw._flock_transactions = pd.DataFrame([dict(FLOCK_TRANSACTION_ID='synthetic-count',
        FLOCK_ID=flock,TRANSACTION_TYPE='Count',TRANSACTION_DATE=today,QUANTITY=Decimal('10.00'))])
    app = authenticated_app(Path(__file__).resolve().parents[1]/entrypoint,tmp_path,monkeypatch)
    app.session_state['_base_repo'] = raw
    app.session_state['_efns_record_5_Flocks_view'] = 'detail'
    app.session_state['_efns_record_5_Flocks_id'] = flock
    app.switch_page(prefix+'/5_Flocks.py').run()
    assert not app.exception and not app.error
    assert any('Latest Count observation' in item.value and ' · 10' in item.value
               and '10.00' not in item.value for item in app.markdown)
    protected = app.session_state.repo
    def status_rows(reader):
        return build_flock_status_report(reader.get_flocks(),reader.get_flock_transactions(),
            reader.get_accounts(),reader.get_facilities(),{account:100},today)[0]
    before = status_rows(protected)
    assert not before.empty
    with pytest.raises(RepositoryError,match='confirm'):
        protected.revise_record('FLOCK',flock,{'STATUS':'Archived'},'', 'unconfirmed',
                                expected_updated_at=raw.get_flock(flock)['UPDATED_AT'])
    app.button(key='flock_archive_open').click().run()
    assert any('1 Active flock' in item.value for item in app.warning)
    assert app.button(key='flock_archive_save').disabled
    app.checkbox(key='flock_archive_confirm').check().run()
    assert app.button(key='flock_archive_save').disabled
    app.checkbox(key='flock_archive_flocks').check().run()
    app.text_input(key='flock_archive_comment').set_value('Synthetic archive review').run()
    app.button(key='flock_archive_save').click().run()
    assert not app.exception and not app.error
    assert raw.get_flock(flock)['STATUS'] == 'Archived'
    assert raw.get_flock(flock)['BIRD_COUNT'] == 10
    assert protected.get_flocks().empty and protected.get_flock(flock) is None
    assert protected.get_flock_transactions().empty
    assert flock in protected.get_flocks(statuses=('Archived',)).FLOCK_ID.tolist()
    assert status_rows(protected).empty
    pd.testing.assert_frame_equal(status_rows(ArchiveReadView(protected)),before)
    with pytest.raises(RepositoryError,match='archived'):
        reject_archived_import(raw,[{'FLOCK_ID':flock}])
    revisions = raw.get_record_revisions_for('FLOCK',flock)
    assert len(revisions) == 1 and 'Synthetic archive review' in revisions.iloc[0].REASON
    assert len(raw._migration_review_audit) == 1
    app.button(key='flock_archive_open').click().run()
    assert app.button(key='flock_archive_save').disabled
    app.checkbox(key='flock_archive_confirm').check().run()
    app.button(key='flock_archive_save').click().run()
    assert not app.exception and not app.error
    assert raw.get_flock(flock)['STATUS'] == 'Active'
    assert flock in protected.get_flocks().FLOCK_ID.tolist()
    pd.testing.assert_frame_equal(status_rows(protected),before)
    assert len(raw.get_record_revisions_for('FLOCK',flock)) == 2
    assert len(raw._migration_review_audit) == 2
