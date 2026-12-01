"""Producer report scope: stable identities, friendly labels and source projection."""
import pandas as pd
from data.position_evidence import guid
from data.producer_identity import text
from app.services.selector_options import unique_identity_options


def selected_ids(account_ids=None, account_id=None):
    """An empty multiselection means all; scalar compatibility is retained."""
    values = account_ids if account_ids is not None else ([account_id] if account_id else [])
    if isinstance(values, str): values = [values]
    return {guid(value) for value in values if guid(value)} or None


def select_rows(frame, field, identities):
    if identities is None or frame is None: return frame
    return frame.loc[frame.get(field, pd.Series(index=frame.index,dtype=object)).map(guid).isin(identities)].copy()


def flock_sources(flocks, transactions, accounts, account_ids=None, account_id=None):
    identities = selected_ids(account_ids, account_id)
    if identities is None: return flocks, transactions, accounts
    flocks = select_rows(flocks, 'ACCOUNT_ID', identities)
    transactions = select_rows(transactions, 'FLOCK_ID', set(flocks.get('FLOCK_ID', pd.Series(dtype=object)).map(guid)))
    return flocks, transactions, select_rows(accounts,'ACCOUNT_ID',identities)


def producer_options(accounts, *, with_registration=False):
    # Export parameter text retains its existing wording independently of selectors.
    return unique_identity_options((((f"{text(row.get('ORGANIZATION_NAME')) or 'Unnamed Account'} · {text(row.get('REGISTRATION_NUMBER')) or 'No registration number'}"
        if with_registration else text(row.get('ORGANIZATION_NAME')) or 'Unnamed Account'), row['ACCOUNT_ID'])
        for row in accounts.to_dict('records')), reserved_labels=('All',))


def producer_line(accounts, account_ids=None):
    identities = selected_ids(account_ids)
    if identities is None: return 'Producers: All'
    names = [label for label, identity in producer_options(accounts, with_registration=True).items() if guid(identity) in identities]
    names = sorted(names,key=str.casefold)
    shown, length = [], 0
    for name in names:
        if shown and (len(shown) == 4 or length + len(name) > 180): break
        shown.append(name); length += len(name)
    suffix = f" (+{len(names)-len(shown)} more)" if len(shown)<len(names) else ''
    return 'Producers: '+('; '.join(shown) or 'No matching Accounts')+suffix


def provincial_snapshot(flocks, transactions, accounts, quotas, report_date, mortality, quota_type, *, observations=None):
    """Province metrics without building all province detail/subtotal rows.

    The shared observation, eligibility, inventory and summary functions remain
    the sole calculation rules. Province metrics necessarily read all producers.
    """
    from bisect import bisect_right
    from app.services.flock_current_report import (day, mortality_rate, prepare_observations,
        flock_is_in_current_report, flock_inventory)
    from app.services.flock_age_report import flock_report_summary
    date, rate = day(report_date), mortality_rate(mortality)
    if date is None: raise ValueError('Report date is required.')
    observations = prepare_observations(transactions) if observations is None else observations
    inventories, owners = [], set()
    for flock in flocks.to_dict('records'):
        if text(flock.get('FLOCK_QUOTA_TYPE')) == 'Special Permit' or not flock_is_in_current_report(flock,date,quota_type): continue
        dates, values = observations.get(str(flock['FLOCK_ID']),([],[]))
        index = bisect_right(dates,date)-1
        latest, observation, counted, _ = values[index] if index>=0 else (None,None,None,'')
        inventory, _, _ = flock_inventory(flock,date,rate,latest,observation,counted)
        inventories.append(inventory); owners.add(str(flock.get('ACCOUNT_ID')))
    return flock_report_summary(inventories,owners,accounts,quotas)


def preserve_province(summary, province):
    for name in ('NFPMC Allocation','Issuance for Province','Provincial Utilization'):
        summary[name] = province[name]
    summary['Notes'] = '; '.join(filter(None,[summary.get('Notes'),'NFPMC Allocation, Issuance for Province and Provincial Utilization use all producers; Inventory Birds and producer count use the selection.']))
    return summary
