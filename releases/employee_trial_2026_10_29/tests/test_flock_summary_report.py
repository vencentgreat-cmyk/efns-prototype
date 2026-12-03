"""Synthetic weekly stock invariants; no source exports."""
from datetime import date, timedelta
import pandas as pd
import pytest
from data.efc_calendar import synthetic_efc_calendar, resolve_production_week, default_flock_summary_weeks
from app.services.flock_summary_report import build_flock_summary_report
from app.services.flock_reports import build_flock_status_report
from data.migration import parse_reporting_period
from app.services.production_reports import production_week


def sources():
    accounts = pd.DataFrame([dict(ACCOUNT_ID=k, ORGANIZATION_NAME='Synthetic '+k,
        REGISTRATION_NUMBER=str(i), PRODUCER_ROLE=True) for i,k in enumerate(('a','b'),1)])
    flocks = pd.DataFrame([dict(FLOCK_ID=k,PERMIT_NUMBER=k,FLOCK_NUMBER=k,ACCOUNT_ID=k,
        FACILITY_ID='barn',STATUS='Active',FLOCK_QUOTA_TYPE=t,HATCH_DATE='2025-01-01',
        PLACEMENT_DATE='2025-06-01',EST_DISPOSAL='2027-01-01',DISPOSAL_DATE=None,BIRD_COUNT=90)
        for k,t in [('a','Egg Production'),('b','Commercial Pullet Grower')]])
    activity = pd.DataFrame([dict(FLOCK_TRANSACTION_ID=k,FLOCK_ID=k,TRANSACTION_DATE='2025-12-01',
        TRANSACTION_TYPE='Count',QUANTITY=90,COUNT_SOURCE_LABEL='Producer') for k in ('a','b')])
    return flocks,activity,accounts,pd.DataFrame([dict(FACILITY_ID='barn',FACILITY_NAME='Synthetic barn')])


def test_calendar_mapping_defaults_53_weeks_and_boundary():
    calendar = pd.concat([synthetic_efc_calendar(y) for y in (2022,2023,2026)])
    assert parse_reporting_period('202601') == (2026,1)
    assert production_week({'SOURCE_WEEK_CODE':'202601'}) == 2026*100+1
    assert resolve_production_week(calendar,202601) == (date(2025,12,28),date(2026,1,3))
    assert resolve_production_week(calendar,202253)[1]+timedelta(days=1) == resolve_production_week(calendar,202301)[0]
    assert default_flock_summary_weeks(calendar,date(2025,12,31)) == (202601,202601)
    assert default_flock_summary_weeks(calendar,date(2022,12,31)) == (202201,202253)


@pytest.mark.parametrize('grouped',[False,True])
def test_stock_reuses_status_and_type_columns_and_producers_add_up(grouped):
    f,t,a,b = sources(); calendar = synthetic_efc_calendar(2026)
    result = build_flock_summary_report(f,t,a,b,calendar,202601,202602,quota_type='All',group_by_producer=grouped)
    assert len(result) == (4 if grouped else 2)
    for code,rows in result.groupby('Week'):
        _,summary = build_flock_status_report(f,t,a,b,{},resolve_production_week(calendar,code)[0]+timedelta(days=5),quota_type='All')
        assert sum(rows['Total Inventory']) == summary['Inventory Birds']
        assert all(row['Total Inventory'] == row['Egg Production']+row['Commercial Pullet Grower'] for row in rows.to_dict('records'))
    assert not result.Week.map(str).str.contains('Total').any()
    originals = [x.copy(deep=True) for x in (f,t,a,b)]
    build_flock_summary_report(f,t,a,b,calendar,202601,202601)
    for x,y in zip((f,t,a,b),originals): pd.testing.assert_frame_equal(x,y)


@pytest.mark.parametrize('start,end',[(202602,202601),(202654,202654),('',202601)])
def test_invalid_ranges(start,end):
    with pytest.raises(ValueError): build_flock_summary_report(*sources(),synthetic_efc_calendar(2026),start,end)


def test_empty_and_calendar_gaps():
    f,t,a,b = sources()
    assert build_flock_summary_report(f.iloc[:0],t,a,b,synthetic_efc_calendar(2026),202601,202602).empty
    with pytest.raises(ValueError,match='Sunday-to-Saturday'):
        resolve_production_week(synthetic_efc_calendar(2026).iloc[1:],202601)


@pytest.mark.parametrize('grouped',[False,True])
def test_absent_type_zero_does_not_turn_unknown_stock_into_zero(grouped):
    f,t,a,b=sources()
    f.loc[f.FLOCK_ID.eq('b'),'STATUS']='Inactive'
    t.loc[t.FLOCK_ID.eq('a'),'QUANTITY']=None
    _,summary=build_flock_status_report(f,t,a,b,{},date(2026,1,2))
    assert summary['Inventory Birds'] is None
    result=build_flock_summary_report(f,t,a,b,synthetic_efc_calendar(2026),202601,202601,group_by_producer=grouped)
    assert result['Total Inventory'].tolist()==['—']
    assert result['Commercial Pullet Grower'].tolist()==[0]


def test_partial_known_total_retains_stock_value_and_discloses_excluded_unknown():
    f,t,a,b=sources()
    f.loc[f.FLOCK_ID.eq('b'),'STATUS']='Inactive'
    t.loc[t.FLOCK_ID.eq('a'),'QUANTITY']=None
    extra=dict(f.iloc[0],FLOCK_ID='known',PERMIT_NUMBER='known',FLOCK_NUMBER='known')
    f=pd.concat([f,pd.DataFrame([extra])],ignore_index=True)
    t=pd.concat([t,pd.DataFrame([dict(t.iloc[0],FLOCK_ID='known',FLOCK_TRANSACTION_ID='known',QUANTITY=10)])],ignore_index=True)
    result=build_flock_summary_report(f,t,a,b,synthetic_efc_calendar(2026),202601,202601,mortality='0')
    assert result['Total Inventory'].tolist()==[10]
    assert sum('unavailable' in note for note in result.attrs['notes'])==1

def test_prepared_weekly_inventory_and_confirmed_quota_match_status_at_two_dates(monkeypatch):
    from app.services.flock_age_report import build_flock_age_quotas
    from data.quota_position import load_rules
    import app.services.flock_reports as status_module
    f,t,a,b=sources()
    registrations=pd.DataFrame([dict(QUOTA_ID='q'+identity,ACCOUNT_ID=identity,
        QUOTA_TYPE='Egg Production',STATUS='Active') for identity in ('a','b','test')])
    quota_tx=pd.DataFrame([dict(QUOTA_TRANSACTION_ID='base'+identity,QUOTA_ID='q'+identity,
        OWNER_ACCOUNT_ID=identity,TRANSACTION_TYPE='Base',EFFECTIVE_DATE='2025-01-01',
        CREATED_AT='2025-01-01',QUOTA_COUNT=200) for identity in ('a','b','test')]+[
        dict(QUOTA_TRANSACTION_ID='change',QUOTA_ID='qa',OWNER_ACCOUNT_ID='a',
             TRANSACTION_TYPE='Adjustment',EFFECTIVE_DATE='2026-01-05',QUOTA_COUNT=10),
        dict(QUOTA_TRANSACTION_ID='inactive',QUOTA_ID='qa',OWNER_ACCOUNT_ID='a',
             TRANSACTION_TYPE='Adjustment',EFFECTIVE_DATE='2026-01-05',QUOTA_COUNT=900)])
    # Exercise source ties, Count-over-Delivery, upcoming fallback, unknown
    # inventory, disposal precedence, Special Permit and explicit test exclusion.
    extra=[];activity=[]
    for identity,updates in [('upcoming',dict(PLACEMENT_DATE='2026-03-01')),
            ('unknown',{}),('disposed',dict(DISPOSAL_DATE='2026-01-05',EST_DISPOSAL='2027-01-01')),
            ('special',dict(FLOCK_QUOTA_TYPE='Special Permit')),
            ('test',dict(ACCOUNT_ID='test'))]:
        extra.append(dict(f.iloc[0],FLOCK_ID=identity,PERMIT_NUMBER=identity,FLOCK_NUMBER=identity,**updates))
        if identity not in {'upcoming','unknown'}:
            activity.append(dict(t.iloc[0],FLOCK_ID=identity,FLOCK_TRANSACTION_ID=identity))
    f=pd.concat([f,pd.DataFrame(extra)],ignore_index=True)
    a=pd.concat([a,pd.DataFrame([dict(ACCOUNT_ID='test',ORGANIZATION_NAME='Synthetic test',
        REGISTRATION_NUMBER='pr.12345regis',PRODUCER_ROLE=True)])],ignore_index=True)
    t=pd.concat([t,pd.DataFrame(activity),pd.DataFrame([
        dict(t.iloc[0],FLOCK_TRANSACTION_ID='tie',COUNT_SOURCE_LABEL=''),
        dict(t.iloc[0],FLOCK_TRANSACTION_ID='delivery',TRANSACTION_TYPE='Delivery',QUANTITY=500),
        dict(t.iloc[0],FLOCK_TRANSACTION_ID='later',TRANSACTION_DATE='2026-01-05',QUANTITY=80)])],ignore_index=True)
    calendar=synthetic_efc_calendar(2026);rules=load_rules();inactive={'inactive'}
    options=dict(today=date(2027,1,1),registrations=registrations,quota_transactions=quota_tx,
                 inactive_transaction_ids=inactive,rules=rules)
    for selected in ('All','Egg Production','Commercial Pullet Grower'):
        result=build_flock_summary_report(f,t,a,b,calendar,202601,202602,quota_type=selected,**options)
        grouped=build_flock_summary_report(f,t,a,b,calendar,202601,202602,quota_type=selected,group_by_producer=True,**options)
        for row in result.to_dict('records'):
            as_of=date.fromisoformat(row['Week Ending Date'])
            quotas,_,_=build_flock_age_quotas(registrations,quota_tx,a,as_of,inactive,rules)
            status,summary=build_flock_status_report(f,t,a,b,quotas,as_of,quota_type=selected)
            assert row['Total Inventory']==summary['Inventory Birds']
            assert row['NFPMC Allocation']==summary['NFPMC Allocation']
            assert row['Issuance']==summary['Issuance for Province']
            assert row['Utilization %']==summary['Provincial Utilization']
            assert 'Week Start' not in row and 'As-of Date' not in row
            for kind in ('Egg Production','Commercial Pullet Grower'):
                if selected not in {'All',kind}:continue
                _,expected=build_flock_status_report(f,t,a,b,quotas,as_of,quota_type=kind)
                assert row[kind]==expected['Inventory Birds']
            totals=status.loc[status['Permit No'].eq('Total')].set_index('Reg No')
            for producer in grouped.loc[grouped.Week.eq(row['Week'])].to_dict('records'):
                expected=totals.loc[producer['Reg No']]
                assert producer['Total Inventory']==expected['Inventory']
                assert producer['Quota']==expected['Quota']
                assert producer['Util.']==expected['Util.']
    # Ensure future refactors cannot reintroduce the full builders in the loop.
    def forbidden(*args,**kwargs):
        raise AssertionError('Weekly snapshots must not invoke the full Status builder')
    monkeypatch.setattr(status_module,'build_flock_status_report',forbidden)
    build_flock_summary_report(f,t,a,b,calendar,202601,202602,quota_type='All',**options)

def test_grouped_zero_filter_uses_selected_quota_type_and_all_types_independently():
    from data.quota_position import load_rules
    f,t,a,b=sources()
    t['QUANTITY']=0
    regs=pd.DataFrame([dict(QUOTA_ID=owner+kind,ACCOUNT_ID=owner,QUOTA_TYPE=kind,STATUS='Active')
        for owner,kind in [('a','Egg Production'),('a','Commercial Pullet Grower'),('b','Commercial Pullet Grower')]])
    tx=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=row.QUOTA_ID, QUOTA_ID=row.QUOTA_ID,
        OWNER_ACCOUNT_ID=row.ACCOUNT_ID, TRANSACTION_TYPE='Base', QUOTA_COUNT=50 if row.QUOTA_TYPE=='Commercial Pullet Grower' else 0,
        EFFECTIVE_DATE='2025-01-01') for row in regs.itertuples()])
    options=dict(registrations=regs,quota_transactions=tx,inactive_transaction_ids=set(),rules=load_rules(),mortality='0')
    calendar=synthetic_efc_calendar(2026)
    egg=build_flock_summary_report(f,t,a,b,calendar,202601,202601,group_by_producer=True,**options)
    assert egg.empty
    all_types=build_flock_summary_report(f,t,a,b,calendar,202601,202601,quota_type='All',group_by_producer=True,**options)
    assert set(all_types['Reg No'])=={'1','2'}
    pullets=build_flock_summary_report(f,t,a,b,calendar,202601,202601,quota_type='Commercial Pullet Grower',group_by_producer=True,**options)
    assert pullets['Reg No'].tolist()==['2']
    t.loc[t.FLOCK_ID.eq('a'),'QUANTITY']=4
    live=build_flock_summary_report(f,t,a,b,calendar,202601,202601,group_by_producer=True,**options)
    assert live['Reg No'].tolist()==['1'] and live['Total Inventory'].tolist()==[4]
    t.loc[t.FLOCK_ID.eq('a'),'QUANTITY']=None
    unknown=build_flock_summary_report(f,t,a,b,calendar,202601,202601,group_by_producer=True,**options)
    assert unknown['Reg No'].tolist()==['1'] and unknown['Total Inventory'].tolist()==['—']

@pytest.mark.parametrize('grouped',[False,True])
def test_other_type_reference_inventory_does_not_change_selected_totals(grouped):
    f,t,a,b=sources()
    # A second kind for the same producer, plus the other producer's pullets.
    f=pd.concat([f,pd.DataFrame([dict(f.iloc[1],FLOCK_ID='pullet',ACCOUNT_ID='a')])],ignore_index=True)
    t=pd.concat([t,pd.DataFrame([dict(t.iloc[1],FLOCK_ID='pullet',FLOCK_TRANSACTION_ID='pullet',QUANTITY=12)])],ignore_index=True)
    calendar=synthetic_efc_calendar(2026)
    options=dict(mortality='0',group_by_producer=grouped)
    before=build_flock_summary_report(f.loc[f.FLOCK_QUOTA_TYPE.eq('Egg Production')],t,a,b,calendar,202601,202601,**options)
    after=build_flock_summary_report(f,t,a,b,calendar,202601,202601,**options)
    for column in before:
        assert after[column].tolist()==before[column].tolist()
    assert after['Total Inventory'].tolist()==[90]
    assert after['Commercial Pullet Grower'].tolist()==[12 if grouped else 102]
    assert sum('reference inventory' in note for note in after.attrs['notes'])==1
    all_types=build_flock_summary_report(f,t,a,b,calendar,202601,202601,quota_type='All',**options)
    assert sum(all_types['Total Inventory'])==192
    assert all(row['Total Inventory']==row['Egg Production']+row['Commercial Pullet Grower'] for row in all_types.to_dict('records'))
    assert not any('reference inventory' in note for note in all_types.attrs['notes'])
    f.loc[f.FLOCK_ID.eq('pullet'),'STATUS']='Inactive'
    inactive=build_flock_summary_report(f,t,a,b,calendar,202601,202601,**options)
    assert inactive['Commercial Pullet Grower'].tolist()==[0 if grouped else 90]
    f.loc[f.FLOCK_ID.eq('pullet'),'STATUS']='Active'
    t.loc[t.FLOCK_ID.eq('pullet'),'QUANTITY']=None
    unknown=build_flock_summary_report(f,t,a,b,calendar,202601,202601,**options)
    assert unknown['Total Inventory'].tolist()==[90]
    assert unknown['Commercial Pullet Grower'].tolist()==['—' if grouped else 90]
