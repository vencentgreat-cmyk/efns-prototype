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
