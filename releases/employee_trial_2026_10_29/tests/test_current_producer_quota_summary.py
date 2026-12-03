"""Synthetic balanced-transfer parity for Current Producer Quota Summary."""
import datetime as dt
import pandas as pd

from app.services.current_producer_quota_summary import build_current_producer_quota_summary
from app.services.flock_age_report import build_flock_age_quotas
from app.services.flock_reports import build_flock_status_report
from data.quota_position import load_rules


def test_balanced_transfer_preserves_province_and_matches_status_quota():
    when = dt.date(2026, 11, 29)
    accounts = pd.DataFrame([dict(ACCOUNT_ID=owner, ORGANIZATION_NAME='Producer '+str(i),
        REGISTRATION_NUMBER=str(i), PRODUCER_ROLE=True) for i,owner in enumerate(('USER_A','USER_B'),1)])
    registrations = pd.DataFrame([dict(QUOTA_ID=owner, ACCOUNT_ID=owner,
        QUOTA_TYPE='Egg Production', STATUS='Active') for owner in accounts.ACCOUNT_ID])
    baseline = [dict(QUOTA_TRANSACTION_ID=owner+'-base', QUOTA_ID=owner, OWNER_ACCOUNT_ID=owner,
        TRANSACTION_TYPE='Base', QUOTA_COUNT=amount, EFFECTIVE_DATE='2026-01-01')
        for owner,amount in [('USER_A',100),('USER_B',80)]]
    # Both historical two-row leases and a new-method single-row lease already
    # affect net_position. The component display must not add those effects twice.
    baseline += [dict(QUOTA_TRANSACTION_ID=owner+'-legacy', QUOTA_ID=owner, OWNER_ACCOUNT_ID=owner,
        RELATED_ACCOUNT_ID=other, TRANSACTION_TYPE=kind, QUOTA_COUNT=3,
        EFFECTIVE_DATE='2026-03-01', END_DATE='2026-12-31')
        for owner,other,kind in [('USER_A','USER_B','Lease (In)'),('USER_B','USER_A','Lease (Out)')]]
    baseline.append(dict(QUOTA_TRANSACTION_ID='single-lease', QUOTA_ID='USER_A', OWNER_ACCOUNT_ID='USER_A',
        RELATED_ACCOUNT_ID='USER_B', TRANSACTION_METHOD='Lease', TRANSACTION_TYPE='Lease (Out)',
        QUOTA_COUNT=7, EFFECTIVE_DATE='2026-03-01', END_DATE='2026-12-31'))
    moved = baseline + [dict(QUOTA_TRANSACTION_ID=owner+'-transfer', QUOTA_ID=owner,
        OWNER_ACCOUNT_ID=owner, RELATED_ACCOUNT_ID=other, TRANSACTION_TYPE=kind,
        QUOTA_COUNT=20, EFFECTIVE_DATE='2026-04-01', QUOTA_LEASE_TYPE='Non One Time Credit')
        for owner,other,kind in [('USER_A','USER_B','Sale'),('USER_B','USER_A','Purchase')]]
    flocks = pd.DataFrame([dict(FLOCK_ID='f'+str(i), FLOCK_NUMBER=str(i), PERMIT_NUMBER=str(i),
        ACCOUNT_ID=owner, FLOCK_QUOTA_TYPE='Egg Production', STATUS='Active',
        HATCH_DATE='2025-01-01', PLACEMENT_DATE='2025-06-01', EST_DISPOSAL='2027-01-01',
        DISPOSAL_DATE=None) for i,owner in enumerate(accounts.ACCOUNT_ID,1)])
    counts = pd.DataFrame([dict(FLOCK_TRANSACTION_ID='c'+str(i), FLOCK_ID='f'+str(i),
        TRANSACTION_TYPE='Count', TRANSACTION_DATE=when, QUANTITY=quantity)
        for i,quantity in [(1,50),(2,40)]])
    rules = load_rules()
    before = build_current_producer_quota_summary(accounts, registrations, pd.DataFrame(baseline),
        flocks, counts, when, inactive_transaction_ids=set(), rules=rules)
    after = build_current_producer_quota_summary(accounts, registrations, pd.DataFrame(moved),
        flocks, counts, when, inactive_transaction_ids=set(), rules=rules)
    assert before.Total.tolist() == [96,84,180]
    assert after.Total.tolist() == [76,104,180]
    assert [a-b for a,b in zip(after.Total.iloc[:2],before.Total.iloc[:2])] == [-20,20]
    assert after['Owned Quota'].tolist() == [80,100,180]
    assert after['Lease In'].tolist() == [3,7,10] and after['Lease Out'].tolist() == [7,3,10]
    assert all(after.Total == after['Owned Quota']+after['Lease In']-after['Lease Out'])
    for rows, expected in [(baseline,before),(moved,after)]:
        quotas,_,_ = build_flock_age_quotas(registrations,pd.DataFrame(rows),accounts,when,set(),rules)
        status, summary = build_flock_status_report(flocks,counts,accounts,pd.DataFrame(),quotas,when)
        totals = status.loc[status['Permit No'].eq('Total')].set_index('Reg No')
        assert expected.Total.iloc[:2].tolist() == [quotas[owner] for owner in accounts.ACCOUNT_ID]
        assert expected.Total.iloc[:2].tolist() == [totals.loc[str(i),'Quota'] for i in (1,2)]
        assert expected.Inventory.iloc[:2].tolist() == [totals.loc[str(i),'Inventory'] for i in (1,2)]
        assert expected['Util.'].iloc[:2].tolist() == [totals.loc[str(i),'Util.'] for i in (1,2)]
        assert summary['NFPMC Allocation'] == summary['Issuance for Province'] == expected.Total.iloc[-1] == 180

def test_zero_visibility_uses_identity_selected_type_and_retains_component_totals():
    from app.services.report_center import build_quota_summary
    from tests.test_report_center import user
    from types import SimpleNamespace
    owners = ['empty', 'live', 'other', 'leased', 'unknown']
    accounts = pd.DataFrame([dict(ACCOUNT_ID=owner, ORGANIZATION_NAME='Example Producer',
        REGISTRATION_NUMBER=f'{i:03}') for i,owner in enumerate(owners,1)])
    regs = pd.DataFrame([dict(QUOTA_ID=owner, ACCOUNT_ID=owner, QUOTA_TYPE='Egg Production', STATUS='Active')
        for owner in owners]+[dict(QUOTA_ID='other-pullet', ACCOUNT_ID='other', QUOTA_TYPE='Commercial Pullet Grower', STATUS='Active')])
    tx = pd.DataFrame([dict(QUOTA_TRANSACTION_ID=identity, QUOTA_ID=identity, OWNER_ACCOUNT_ID=owner,
        TRANSACTION_TYPE='Base', QUOTA_COUNT=amount, EFFECTIVE_DATE='2025-01-01')
        for identity,owner,amount in [(owner,owner,10 if owner=='leased' else 0) for owner in owners]
        + [('other-pullet','other',50)]] + [dict(QUOTA_TRANSACTION_ID='lease-out', QUOTA_ID='leased',
        OWNER_ACCOUNT_ID='leased', RELATED_ACCOUNT_ID='other', TRANSACTION_TYPE='Lease (Out)', QUOTA_COUNT=10,
        EFFECTIVE_DATE='2025-01-01', END_DATE='2027-01-01')])
    flocks = pd.DataFrame([dict(FLOCK_ID=owner, ACCOUNT_ID=owner, PERMIT_NUMBER=owner,
        FLOCK_QUOTA_TYPE='Egg Production', STATUS='Active', PLACEMENT_DATE='2025-01-01',
        EST_DISPOSAL='2027-01-01') for owner in owners])
    counts = pd.DataFrame([dict(FLOCK_ID=owner, FLOCK_TRANSACTION_ID=owner, TRANSACTION_TYPE='Count',
        TRANSACTION_DATE='2026-01-02', QUANTITY=None if owner=='unknown' else 4 if owner=='live' else 0)
        for owner in owners])
    when=dt.date(2026,1,2)
    result=build_current_producer_quota_summary(accounts,regs,tx,flocks,counts,when,
        inactive_transaction_ids=set(),rules=load_rules())
    assert result['Reg No'].tolist()==['002','005','']
    assert result['Quota Credits'].tolist()==[0]*3
    assert result.iloc[-1][['Owned Quota','Lease In','Lease Out','Total','Inventory']].tolist()==[10,0,10,0,4]
    assert result.attrs['hidden_zero_producers']==[{'Reg No':'004','Quota Type':'Egg Production',
        'Owned Quota':10,'Lease In':0,'Lease Out':10}]
    assert result.loc[result['Reg No'].eq('005'),'Inventory'].tolist()==['—']
    pullets=build_current_producer_quota_summary(accounts,regs,tx,flocks,counts,when,
        quota_type='Commercial Pullet Grower',inactive_transaction_ids=set(),rules=load_rules())
    assert pullets['Reg No'].tolist()==['003',''] and pullets.Total.tolist()==[50,50]
    repo=SimpleNamespace(_is_memory=True,get_accounts=lambda:accounts,get_quota_registrations=lambda:regs,
        get_quota_transactions=lambda:tx,get_flocks=lambda:flocks,get_flock_transactions=lambda:counts)
    summary,metrics=build_quota_summary(repo,user=user(),as_of_date=when,quota_type='Egg Production')
    assert summary['Reg No'].tolist()==['','002','005'] and metrics['total_issuance']==0
    assert summary.attrs['hidden_zero_producers']==[{'Reg No':'004','Quota Type':'Egg Production',
        'Owned Quota':10,'Lease In':0,'Lease Out':10}]
    assert 'Quota Credits' not in summary.columns
    # Unknown quota never becomes an inferred zero.
    tx.loc[tx.QUOTA_TRANSACTION_ID.eq('empty'),'QUOTA_COUNT']=None
    unknown=build_current_producer_quota_summary(accounts,regs,tx,flocks,counts,when,
        inactive_transaction_ids=set(),rules=load_rules())
    assert '001' in unknown['Reg No'].tolist()

def test_missing_credit_registration_is_confirmed_zero_and_does_not_emit_unknown_notes():
    from app.services.current_producer_quota_summary import COLUMNS, CREDITS_NOTE
    accounts=pd.DataFrame([dict(ACCOUNT_ID='USER_A',REGISTRATION_NUMBER='001',ORGANIZATION_NAME='Example Producer')])
    regs=pd.DataFrame([dict(QUOTA_ID='egg',ACCOUNT_ID='USER_A',QUOTA_TYPE='Egg Production',STATUS='Active')])
    activity=pd.DataFrame([dict(QUOTA_TRANSACTION_ID='base',QUOTA_ID='egg',OWNER_ACCOUNT_ID='USER_A',
        TRANSACTION_TYPE='Base',QUOTA_COUNT=100,EFFECTIVE_DATE='2025-01-01')])
    args=(pd.DataFrame(),pd.DataFrame(),dt.date(2026,1,2))
    options=dict(inactive_transaction_ids=set(),rules=load_rules())
    result=build_current_producer_quota_summary(accounts,regs,activity,*args,**options)
    assert list(result)==COLUMNS and list(result)[4:7]==['Lease Out','Quota Credits','Total']
    assert result['Reg No'].tolist()==['001','']
    assert result['Quota Credits'].tolist()==[0,0] and result.Total.tolist()==[100,100]
    assert CREDITS_NOTE not in result.attrs['notes']
    assert not any('unknown producer values' in note for note in result.attrs['notes'])
    empty=build_current_producer_quota_summary(accounts,regs,activity.iloc[:0],*args,**options)
    assert empty['Reg No'].tolist()==[''] and empty['Quota Credits'].tolist()==[0]
    assert empty.Total.tolist()==empty.Inventory.tolist()==[0]
    assert not any('unknown producer values' in note for note in empty.attrs['notes'])


def test_manual_credit_base_adjustments_and_exports_do_not_change_total_or_utilization():
    from io import BytesIO
    from pypdf import PdfReader
    from app.services.current_producer_quota_summary import CREDITS_NOTE
    from app.services.report_center import build_quota_summary, build_quota_summary_details, report_csv, report_xlsx
    from app.services.report_pdf import render_report_pdf
    from tests.test_report_center import user
    from types import SimpleNamespace
    accounts=pd.DataFrame([dict(ACCOUNT_ID=owner,REGISTRATION_NUMBER=f'{i:03}',ORGANIZATION_NAME='Example Producer '+str(i))
        for i,owner in enumerate(('USER_A','USER_B'),1)])
    regs=pd.DataFrame([dict(QUOTA_ID=owner+kind,ACCOUNT_ID=owner,QUOTA_TYPE=kind,STATUS='Active')
        for owner in accounts.ACCOUNT_ID for kind in ('Egg Production','Commercial Pullet Grower','Quota Credit')])
    activity=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=row.QUOTA_ID,QUOTA_ID=row.QUOTA_ID,
        OWNER_ACCOUNT_ID=row.ACCOUNT_ID,TRANSACTION_TYPE='Base',QUOTA_COUNT=100 if row.ACCOUNT_ID=='USER_A' else 0,
        EFFECTIVE_DATE='2025-01-01') for row in regs.itertuples() if row.QUOTA_TYPE!='Quota Credit'])
    credits=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=identity,QUOTA_ID=owner+'Quota Credit',OWNER_ACCOUNT_ID=owner,
        TRANSACTION_TYPE=kind,QUOTA_COUNT=amount,EFFECTIVE_DATE=when)
        for identity,owner,kind,amount,when in [('credit-base','USER_A','Base',10,'2026-01-01'),
            ('credit-adjust','USER_A','Adjustment',-4,'2026-01-02'),('credit-b','USER_B','Base',5,'2026-01-01'),
            ('inactive','USER_A','Adjustment',20,'2026-01-01'),('future','USER_A','Adjustment',30,'2027-01-01')]])
    combined=pd.concat([activity,credits],ignore_index=True)
    saved=[frame.copy(deep=True) for frame in (accounts,regs,combined)]
    args=(pd.DataFrame(),pd.DataFrame(),dt.date(2026,1,2))
    for kind in ('Egg Production','Commercial Pullet Grower'):
        options=dict(quota_type=kind,inactive_transaction_ids={'inactive'},rules=load_rules())
        baseline=build_current_producer_quota_summary(accounts,regs.loc[regs.QUOTA_TYPE.ne('Quota Credit')],activity,*args,**options)
        result=build_current_producer_quota_summary(accounts,regs,combined,*args,**options)
        old_rows=result.loc[result['Reg No'].isin(baseline['Reg No'])].reset_index(drop=True)
        pd.testing.assert_frame_equal(old_rows.drop(columns='Quota Credits'),baseline.drop(columns='Quota Credits'))
        assert result['Quota Credits'].tolist()==[6,5,11]
        assert result.Total.tolist()==[100,0,100] and result['Reg No'].tolist()==['001','002','']
        assert CREDITS_NOTE not in result.attrs['notes']
        assert not any('unknown producer values' in note for note in result.attrs['notes'])
        csv=pd.read_csv(BytesIO(report_csv(user(),result)),keep_default_na=False)
        book=pd.read_excel(BytesIO(report_xlsx(user(),result)),keep_default_na=False)
        assert csv['Quota Credits'].tolist()==book['Quota Credits'].tolist()==[6,5,11]
        pdf=render_report_pdf('Current Producer Quota Summary',['Synthetic parameters'],result,
            notes=result.attrs['notes'],report_id='current-producer-quota-summary')
        text=' '.join(' '.join(page.extract_text().split()) for page in PdfReader(BytesIO(pdf)).pages)
        assert 'Quota Credits' in text and 'direction is not defined' not in text
        earlier=build_current_producer_quota_summary(accounts,regs,combined,pd.DataFrame(),pd.DataFrame(),
            dt.date(2026,1,1),**options)
        assert earlier['Quota Credits'].tolist()==[10,5,15]
    # Registration-only credits must not alter the existing quota summaries.
    def repo(registrations,transactions):
        return SimpleNamespace(_is_memory=True,get_accounts=lambda:accounts,get_quota_registrations=lambda:registrations,
            get_quota_transactions=lambda:transactions,get_flocks=pd.DataFrame,get_flock_transactions=pd.DataFrame)
    # Mark the synthetic inactive adjustment as inactive by omitting it for these
    # mock read-path comparisons, whose verified memory evidence is all Active.
    for builder in (build_quota_summary,build_quota_summary_details):
        options=dict(user=user(),as_of_date=dt.date(2026,1,2),quota_type='Egg Production')
        before,_=builder(repo(regs.loc[regs.QUOTA_TYPE.ne('Quota Credit')],activity),**options)
        after,_=builder(repo(regs,combined.loc[combined.QUOTA_TRANSACTION_ID.ne('inactive')]),**options)
        pd.testing.assert_frame_equal(before,after)
        assert 'Quota Credits' not in after
    from app.services.producer_report_visibility import selected_positions
    positions,_=selected_positions(regs,combined,'USER_B','All',dt.date(2026,1,2),{'inactive'},load_rules())
    assert positions==[0,0,0]  # Only the three production types, not credit 5.
    from app.services.flock_summary_report import build_flock_summary_report
    from data.efc_calendar import synthetic_efc_calendar
    zero_flock=pd.DataFrame([dict(FLOCK_ID='zero',ACCOUNT_ID='USER_B',FLOCK_QUOTA_TYPE='Egg Production',
        STATUS='Active',PLACEMENT_DATE='2025-01-01',EST_DISPOSAL='2027-01-01')])
    zero_count=pd.DataFrame([dict(FLOCK_ID='zero',FLOCK_TRANSACTION_ID='zero',TRANSACTION_TYPE='Count',
        TRANSACTION_DATE='2026-01-02',QUANTITY=0)])
    common=(zero_flock,zero_count,accounts,pd.DataFrame(),synthetic_efc_calendar(2026),202601,202601)
    options=dict(quota_type='All',group_by_producer=True,inactive_transaction_ids={'inactive'},rules=load_rules())
    before=build_flock_summary_report(*common,registrations=regs.loc[regs.QUOTA_TYPE.ne('Quota Credit')],quota_transactions=activity,**options)
    after=build_flock_summary_report(*common,registrations=regs,quota_transactions=combined,**options)
    pd.testing.assert_frame_equal(before,after)
    assert after.empty and 'Quota Credits' not in after.columns
    legacy=pd.concat([combined,pd.DataFrame([dict(QUOTA_TRANSACTION_ID='legacy',QUOTA_ID='USER_AQuota Credit',
        OWNER_ACCOUNT_ID='USER_A',TRANSACTION_TYPE='Credit Program',QUOTA_COUNT=9,EFFECTIVE_DATE='2026-01-01')])],ignore_index=True)
    partial=build_current_producer_quota_summary(accounts,regs,legacy,*args,
        inactive_transaction_ids={'inactive'},rules=load_rules())
    assert partial['Quota Credits'].tolist()==['—',5,5]
    assert partial.Total.tolist()==[100,0,100]
    assert partial.attrs['notes'].count(CREDITS_NOTE)==1
    assert any('unknown producer values' in note for note in partial.attrs['notes'])
    for actual,expected in zip((accounts,regs,combined),saved):
        pd.testing.assert_frame_equal(actual,expected)


def test_only_unconfirmable_legacy_credit_rows_are_unknown_and_emit_direction_note():
    from app.services.current_producer_quota_summary import CREDITS_NOTE
    accounts=pd.DataFrame([dict(ACCOUNT_ID='USER_A',REGISTRATION_NUMBER='001',ORGANIZATION_NAME='Example Producer')])
    regs=pd.DataFrame([dict(QUOTA_ID=kind,ACCOUNT_ID='USER_A',QUOTA_TYPE=kind,STATUS='Active')
        for kind in ('Egg Production','Quota Credit')])
    tx=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=identity,QUOTA_ID=quota,OWNER_ACCOUNT_ID='USER_A',
        TRANSACTION_TYPE=kind,QUOTA_COUNT=amount,EFFECTIVE_DATE=when)
        for identity,quota,kind,amount,when in [('egg','Egg Production','Base',100,'2025-01-01'),
            ('credit','Quota Credit','Base',10,'2026-01-01'),('legacy','Quota Credit','Credit Program',20,'2026-01-03')]])
    def report(when,inactive=set(),rules=None):
        return build_current_producer_quota_summary(accounts,regs,tx,pd.DataFrame(),pd.DataFrame(),when,
            inactive_transaction_ids=inactive,rules=load_rules() if rules is None else rules)
    before=report(dt.date(2026,1,2))
    assert before['Quota Credits'].tolist()==[10,10] and CREDITS_NOTE not in before.attrs['notes']
    for kind in ('Credit Program','Quota Credit Usage'):
        tx.loc[tx.QUOTA_TRANSACTION_ID.eq('legacy'),'TRANSACTION_TYPE']=kind
        result=report(dt.date(2026,1,3))
        assert result['Quota Credits'].tolist()==['—','—'] and result.Total.tolist()==[100,100]
        assert result.attrs['notes'].count(CREDITS_NOTE)==1
        assert any('unknown producer values' in note for note in result.attrs['notes'])
        inactive=report(dt.date(2026,1,3),{'legacy'})
        assert inactive['Quota Credits'].tolist()==[10,10] and CREDITS_NOTE not in inactive.attrs['notes']
    unconfirmed=report(dt.date(2026,1,2),rules=dict(load_rules(),status='PENDING'))
    assert unconfirmed['Quota Credits'].tolist()==['—','—']
    assert any('Quota rules UNCONFIRMED' in note for note in unconfirmed.attrs['notes'])
    no_state=report(dt.date(2026,1,2),None)
    assert no_state['Quota Credits'].tolist()==['—','—']
    assert any('Transaction state evidence unavailable' in note for note in no_state.attrs['notes'])
