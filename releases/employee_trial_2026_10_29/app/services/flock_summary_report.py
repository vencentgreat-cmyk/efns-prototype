"""Weekly snapshots with one prepared observation index per report run."""
import datetime as dt
from bisect import bisect_right
from decimal import Decimal

import pandas as pd

from data.position_evidence import day, guid
from data.quota_types import quota_type_key
from app.services.producer_report_visibility import zero_producer, selected_positions, hidden_components
from app.services.flock_reports import without_confirmed_test_account
from app.services.flock_current_report import (text, quantity, flock_is_in_current_report,
    prepare_observations, flock_inventory, mortality_rate, day as flock_day)
from app.services.flock_age_report import (known_total, utilization, build_flock_age_quotas,
    flock_report_summary)
from data.efc_calendar import (INVENTORY_AS_OF_WEEK_DAY, WEEKLY_INVENTORY_CAPTION,
    synthetic_efc_calendar, efc_weeks, resolve_production_week, default_flock_summary_weeks)


def build_flock_summary_report(flocks, transactions, accounts, facilities, calendar,
                               start_week, end_week, mortality='0.4',
                               quota_type='Egg Production', group_by_producer=False, today=None,
                               *, registrations=None, quota_transactions=None,
                               inactive_transaction_ids=None, rules=None, account_ids=None, account_id=None):
    """Evaluate prepared flock observations and confirmed quotas at each Friday.

    Source tables are read by the caller once. No full Status/Age builder is
    called in the weekly loop, and no write-path validation is bypassed.
    """
    from data.business_time import halifax_today
    current = day(halifax_today() if today is None else today)
    if current is None:
        raise ValueError('A valid current date is required for Flock Summary.')
    weeks = efc_weeks(calendar, start_week, end_week)
    rate = mortality_rate(mortality)
    for frame, key in ((flocks, 'FLOCK_ID'), (accounts, 'ACCOUNT_ID')):
        if not frame.empty and (frame[key].isna().any() or frame[key].duplicated().any()):
            raise ValueError('Missing or duplicate report parent identity: ' + key)
    if not facilities.empty and facilities.FACILITY_ID.duplicated().any():
        raise ValueError('Duplicate Facility identity')
    kinds = sorted({'Egg Production', *(quota_type_key(v) or 'Not specified'
        for v in flocks.get('FLOCK_QUOTA_TYPE', []) if text(v) != 'Special Permit')})
    from app.services.report_producers import selected_ids, flock_sources, provincial_snapshot
    identities = selected_ids(account_ids,account_id)
    original_owners = set(accounts.get('ACCOUNT_ID', pd.Series(dtype=object)).map(str))
    flocks, accounts, _ = without_confirmed_test_account(flocks, accounts, {})
    province_flocks, province_transactions, province_accounts = flocks, transactions, accounts
    flocks, transactions, accounts = flock_sources(flocks,transactions,accounts,account_ids,account_id)
    owners = {str(row['ACCOUNT_ID']): row for row in accounts.to_dict('records')}
    excluded_owners = original_owners - set(province_accounts.get('ACCOUNT_ID',pd.Series(dtype=object)).map(str))
    prepared_flocks = []
    for flock in flocks.to_dict('records'):
        kind = quota_type_key(flock.get('FLOCK_QUOTA_TYPE')) or 'Not specified'
        if text(flock.get('FLOCK_QUOTA_TYPE')) == 'Special Permit':
            continue
        # Parse immutable dates once; shared eligibility and inventory helpers
        # remain the sole source of lifecycle and placement rules.
        for field in ('PLACEMENT_DATE', 'HATCH_DATE', 'EST_DISPOSAL', 'DISPOSAL_DATE'):
            flock[field] = flock_day(flock.get(field))
        prepared_flocks.append((flock, kind))
    observations = prepare_observations(transactions)
    province_observations = prepare_observations(province_transactions) if identities is not None and not group_by_producer else None
    # Reuse plain quota rows across snapshots and per-owner resolution rather
    # than serializing the quota transaction DataFrame for every position.
    quota_rows = quota_transactions.to_dict('records') if isinstance(quota_transactions, pd.DataFrame) else quota_transactions
    columns = ['Week', 'Week Ending Date', *(['Reg No', 'Account', 'Quota', 'Util.']
        if group_by_producer else ['NFPMC Allocation', 'Issuance', 'Utilization %']),
        'Total Inventory', *kinds]
    output, notes, in_progress = [], [WEEKLY_INVENTORY_CAPTION], False
    hidden = []
    has_reference_inventory = False
    registration_rows = registrations.to_dict('records') if isinstance(registrations, pd.DataFrame) else registrations
    for code, (begin, _) in sorted(weeks.items()):
        planned = begin + dt.timedelta(days=(INVENTORY_AS_OF_WEEK_DAY - begin.weekday()) % 7)
        as_of = min(planned, current)
        snapshot_note = 'as of today (week in progress)' if planned > current else ''
        groups, inventories, references = {}, [], {}
        for flock, kind in prepared_flocks:
            selected = flock_is_in_current_report(flock, as_of, quota_type)
            reference = (quota_type != 'All' and kind != quota_type_key(quota_type)
                and flock_is_in_current_report(flock, as_of, text(flock.get('FLOCK_QUOTA_TYPE'))))
            if not selected and not reference:
                continue
            dates, values = observations.get(str(flock['FLOCK_ID']), ([], []))
            index = bisect_right(dates, as_of) - 1
            latest, observation, counted, _note = values[index] if index >= 0 else (None, None, None, '')
            inventory, _upcoming, _notes = flock_inventory(flock, as_of, rate, latest, observation, counted)
            identity = str(flock.get('ACCOUNT_ID'))
            if selected:
                inventories.append(inventory)
                groups.setdefault(identity, {}).setdefault(kind, []).append(inventory)
            elif reference:
                references.setdefault(identity, {}).setdefault(kind, []).append(inventory)
        if not groups:
            continue
        if None in inventories:
            notes.append('Some flock Inventory values are unavailable; totals sum known inventory only.')
        quotas = {}
        if registrations is not None and quota_rows is not None:
            quotas, _count, reasons = build_flock_age_quotas(registrations, quota_rows,
                province_accounts, as_of, inactive_transaction_ids, rules or {})
            quotas = {identity: value for identity, value in quotas.items() if identity not in excluded_owners}
            notes.extend(reason for identity, values in reasons.items() if identity not in excluded_owners for reason in values)
        summary = flock_report_summary(inventories, groups, accounts, quotas)
        if identities is not None and not group_by_producer:
            province = provincial_snapshot(province_flocks,province_transactions,province_accounts,quotas,as_of,mortality,quota_type,observations=province_observations)
            for name in ('NFPMC Allocation','Issuance for Province','Provincial Utilization'): summary[name] = province[name]
        totals = {identity: {kind: known_total(values) for kind, values in types.items()}
                  for identity, types in groups.items()}
        ordered_owners = sorted(totals, key=lambda identity: (
            min(kinds.index(kind) for kind in totals[identity]), identity))
        targets = [(identity, totals[identity]) for identity in ordered_owners] if group_by_producer else [('', {
            kind: known_total([values.get(kind, Decimal(0)) for values in totals.values()])
            for kind in kinds})]
        for identity, values in targets:
            if group_by_producer and all(value == 0 for items in groups[identity].values() for value in items):
                selected_quotas, components = selected_positions(registration_rows, quota_rows, identity,
                    quota_type, as_of, inactive_transaction_ids, rules or {})
                if zero_producer(selected_quotas, [value for items in groups[identity].values() for value in items]):
                    for kind, component in components:
                        review = hidden_components(text(owners.get(identity, {}).get('REGISTRATION_NUMBER')), kind, component)
                        if review: hidden.append(dict(review, Week=code))
                    continue
            inventory = known_total(list(values.values())) if group_by_producer else summary['Inventory Birds']
            row = {'Week': code, 'Week Ending Date': as_of.isoformat(), 'As-of Note': snapshot_note,
                   'Total Inventory': inventory, **{kind: values.get(kind, Decimal(0)) for kind in kinds}}
            for kind in kinds:
                if quota_type == 'All' or kind == quota_type_key(quota_type):
                    continue
                source = [references.get(identity, {}).get(kind, [])] if group_by_producer else [types.get(kind, []) for types in references.values()]
                reference_values = [value for values in source for value in values]
                row[kind] = known_total(reference_values) if reference_values else Decimal(0)
                has_reference_inventory = has_reference_inventory or any(value is None or value != 0 for value in reference_values)
            if group_by_producer:
                owner, quota = owners.get(identity, {}), quantity(quotas.get(identity))
                row.update({'Reg No': text(owner.get('REGISTRATION_NUMBER')),
                    'Account': text(owner.get('ORGANIZATION_NAME')), 'Quota': quota,
                    'Util.': utilization(inventory, quota)})
            else:
                row.update({'NFPMC Allocation': summary['NFPMC Allocation'],
                    'Issuance': summary['Issuance for Province'],
                    'Utilization %': summary['Provincial Utilization']})
            output.append(row)
            in_progress = in_progress or bool(snapshot_note)
    if in_progress:
        columns.insert(2, 'As-of Note')
        notes.append(f'Snapshots with Friday later than today are as of today (week in progress): {current.isoformat()}.')
    result = pd.DataFrame(output, columns=columns, dtype=object).where(lambda frame: frame.notna(), '—')
    if identities is not None and not group_by_producer:
        notes.append('NFPMC Allocation, Issuance and Utilization % are provincial; Total Inventory and quota-type inventory columns use only selected producers.')
    if has_reference_inventory:
        notes.append('Other quota-type columns are reference inventory and are not included in Total Inventory.')
    result.attrs['hidden_zero_producers'] = hidden
    result.attrs['notes'] = list(dict.fromkeys(notes))
    return result
