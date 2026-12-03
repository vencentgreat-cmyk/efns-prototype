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
    assert result['Reg No'].tolist()==['001','002','003','004','005','']
    assert result['Quota Credits'].tolist()==['—']*6
    assert result.iloc[-1][['Owned Quota','Lease In','Lease Out','Total','Inventory']].tolist()==[10,0,10,0,4]
    assert result.attrs['hidden_zero_producers']==[]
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

def test_empty_credit_column_is_unknown_and_does_not_hide_zero_producers():
    from app.services.current_producer_quota_summary import COLUMNS, CREDITS_NOTE
    accounts=pd.DataFrame([dict(ACCOUNT_ID='USER_A',REGISTRATION_NUMBER='001',ORGANIZATION_NAME='Example Producer')])
    regs=pd.DataFrame([dict(QUOTA_ID='egg',ACCOUNT_ID='USER_A',QUOTA_TYPE='Egg Production',STATUS='Active')])
    result=build_current_producer_quota_summary(accounts,regs,pd.DataFrame(),pd.DataFrame(),pd.DataFrame(),
        dt.date(2026,1,2),inactive_transaction_ids=set(),rules=load_rules())
    assert list(result)==COLUMNS
    assert list(result)[4:7]==['Lease Out','Quota Credits','Total']
    assert result['Reg No'].tolist()==['001','']
    assert result['Quota Credits'].tolist()==['—','—']
    assert result.Total.tolist()==[0,0] and result.Inventory.tolist()==[0,0]
    assert result['Util.'].tolist()==['—','—']
    assert result.attrs['notes'].count(CREDITS_NOTE)==1


def test_credit_source_records_remain_unknown_without_defined_directions_and_do_not_change_totals():
    from io import BytesIO
    from pypdf import PdfReader
    from app.services.current_producer_quota_summary import CREDITS_NOTE
    from app.services.report_center import report_csv, report_xlsx
    from app.services.report_pdf import render_report_pdf
    from tests.test_report_center import user
    accounts=pd.DataFrame([dict(ACCOUNT_ID=owner,REGISTRATION_NUMBER=f'{i:03}',ORGANIZATION_NAME='Example Producer '+str(i))
        for i,owner in enumerate(('USER_A','USER_B'),1)])
    regs=pd.DataFrame([dict(QUOTA_ID=owner+kind,ACCOUNT_ID=owner,QUOTA_TYPE=kind,STATUS='Active')
        for owner in accounts.ACCOUNT_ID for kind in ('Egg Production','Commercial Pullet Grower','Quota Credit')])
    activity=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=row.QUOTA_ID,QUOTA_ID=row.QUOTA_ID,
        OWNER_ACCOUNT_ID=row.ACCOUNT_ID,TRANSACTION_TYPE='Base',QUOTA_COUNT=100 if row.ACCOUNT_ID=='USER_A' else 0,
        EFFECTIVE_DATE='2025-01-01') for row in regs.itertuples() if row.QUOTA_TYPE!='Quota Credit'])
    credits=pd.DataFrame([dict(QUOTA_TRANSACTION_ID=identity,QUOTA_ID='USER_AQuota Credit',OWNER_ACCOUNT_ID='USER_A',
        TRANSACTION_TYPE=kind,QUOTA_COUNT=amount,EFFECTIVE_DATE=when)
        for identity,kind,amount,when in [('program','Credit Program',10,'2026-01-01'),
            ('usage','Quota Credit Usage',4,'2026-01-02'),('inactive','Credit Program',20,'2026-01-01'),
            ('future','Credit Program',30,'2027-01-01')]])
    combined=pd.concat([activity,credits],ignore_index=True)
    saved=[frame.copy(deep=True) for frame in (accounts,regs,combined)]
    for kind in ('Egg Production','Commercial Pullet Grower'):
        options=dict(quota_type=kind,inactive_transaction_ids={'inactive'},rules=load_rules())
        args=(pd.DataFrame(),pd.DataFrame(),dt.date(2026,1,2))
        baseline=build_current_producer_quota_summary(accounts,regs.loc[regs.QUOTA_TYPE.ne('Quota Credit')],activity,*args,**options)
        result=build_current_producer_quota_summary(accounts,regs,combined,*args,**options)
        pd.testing.assert_frame_equal(result.drop(columns='Quota Credits'),baseline.drop(columns='Quota Credits'))
        assert result['Quota Credits'].tolist()==['—','—','—']
        assert result.Total.tolist()==[100,0,100]
        assert result['Reg No'].tolist()==['001','002','']
        assert result.attrs['notes'].count(CREDITS_NOTE)==1
        csv=pd.read_csv(BytesIO(report_csv(user(),result)),keep_default_na=False)
        book=pd.read_excel(BytesIO(report_xlsx(user(),result)),keep_default_na=False)
        assert csv['Quota Credits'].tolist()==book['Quota Credits'].tolist()==['—']*3
        pdf=render_report_pdf('Current Producer Quota Summary',['Synthetic parameters'],result,
            notes=result.attrs['notes'],report_id='current-producer-quota-summary')
        text=' '.join(' '.join(page.extract_text().split()) for page in PdfReader(BytesIO(pdf)).pages)
        assert 'Quota Credits' in text and 'direction is not defined' in text
    for actual,expected in zip((accounts,regs,combined),saved):
        pd.testing.assert_frame_equal(actual,expected)
