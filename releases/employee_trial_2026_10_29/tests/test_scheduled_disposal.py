"""Scheduled END keeps date-scoped reports and proven positions intact."""
import datetime as dt
from zoneinfo import ZoneInfo
import pytest

from data.business_time import halifax_today
from data.efc_calendar import synthetic_efc_calendar, resolve_production_week
from data.repositories.base import RepositoryError
from app.services.flock_reports import build_flock_status_report
from app.services.flock_summary_report import build_flock_summary_report
from tests.test_staff_workflows import chain
from tests.test_flock_disposal_transactions import dispose
from tests.test_round2 import _app


def test_future_disposal_is_not_ended_before_date_and_reports_drop_it_on_date(chain):
    repo, _, _, facility, _, flock, _ = chain
    year = halifax_today().year+1
    calendar = synthetic_efc_calendar(year)
    start, _ = resolve_production_week(calendar, year*100+1)
    end_day = start+dt.timedelta(days=12)  # Friday of week 2.
    repo._flocks.loc[repo._flocks.FLOCK_ID.eq(flock), 'PLACEMENT_DATE'] = dt.date(2026, 1, 1)
    repo.record_flock_event(flock, 'INITIAL_POSITION', dt.datetime(2026,1,1,12,tzinfo=ZoneInfo('America/Halifax')),
                            'Synthetic initial evidence', 'initial', to_facility_id=facility, actor='staff', position_confirmed=True)
    repo.upsert_flock_transaction(dict(FLOCK_ID=flock, TRANSACTION_TYPE='Count', QUANTITY=10, TRANSACTION_DATE='2026-11-21'))
    dispose(repo, flock, day=end_day)
    for day, included in [(end_day-dt.timedelta(days=1), True), (end_day, False), (end_day+dt.timedelta(days=1), False)]:
        frame, _ = build_flock_status_report(repo.get_flocks(), repo.get_flock_transactions(), repo.get_accounts(), repo.get_facilities(), {}, day, mortality=0)
        assert (not frame.empty) == included
    before = repo.get_flock_position(flock, dt.datetime.combine(end_day-dt.timedelta(days=1), dt.time(23), ZoneInfo('America/Halifax')))
    after = repo.get_flock_position(flock, dt.datetime.combine(end_day, dt.time(23), ZoneInfo('America/Halifax')))
    assert before == {'FACILITY_ID':facility, 'STATUS':'INITIAL_POSITION'}
    assert after['STATUS'] == 'END'
    stock = build_flock_summary_report(repo.get_flocks(), repo.get_flock_transactions(), repo.get_accounts(), repo.get_facilities(),
                                       calendar, year*100+1, year*100+2, mortality=0, today=end_day+dt.timedelta(days=10))
    assert stock.Week.tolist() == [year*100+1] and stock['Total Inventory'].tolist() == [10]
    assert repo.get_flock(flock)['BIRD_COUNT'] == 10 and repo.get_flock(flock)['STATUS'] == 'Active'


def test_later_scheduled_disposal_supersedes_future_end(chain):
    repo, _, _, _, _, flock, _ = chain
    day = halifax_today()+dt.timedelta(days=10)
    dispose(repo, flock, 'future-one', day=day)
    dispose(repo, flock, 'future-two', day=day+dt.timedelta(days=7))
    events = repo.get_flock_events(flock)
    assert len(events) == 2 and events.iloc[1].SUPERSEDES_EVENT_ID == events.iloc[0].EVENT_ID
    assert repo.get_flock(flock)['DISPOSAL_DATE'] == day+dt.timedelta(days=7)


@pytest.mark.parametrize('kind', ['MOVE', 'INITIAL_POSITION'])
def test_future_movement_and_initial_position_still_rejected(chain, kind):
    repo, _, _, facility, _, flock, _ = chain
    with pytest.raises(RepositoryError, match='future'):
        repo.record_flock_event(flock, kind, dt.datetime.combine(halifax_today()+dt.timedelta(days=1), dt.time(12), ZoneInfo('America/Halifax')),
                                'Synthetic evidence', 'future-move', to_facility_id=facility, position_confirmed=True, actor='staff')
    assert repo.get_flock_events(flock).empty


def test_history_date_picker_allows_future_end_but_resets_it_for_move(chain, tmp_path, monkeypatch):
    repo, _, _, _, _, flock, _ = chain
    app = _app(repo, tmp_path, monkeypatch).switch_page('app/pages/21_Record_History.py').run()
    next(w for w in app.selectbox if w.label == 'Business event').select('Actual lifecycle end').run()
    future = halifax_today()+dt.timedelta(days=10)
    next(w for w in app.date_input if w.label == 'Business date').set_value(future).run()
    assert not app.exception and next(w for w in app.date_input if w.label == 'Business date').value == future
    next(w for w in app.selectbox if w.label == 'Business event').select('Move to another Facility').run()
    assert not app.exception and next(w for w in app.date_input if w.label == 'Business date').value == halifax_today()
