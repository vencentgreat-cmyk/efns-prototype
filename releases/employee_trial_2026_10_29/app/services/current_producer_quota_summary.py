"""Current producer components over confirmed positions and shared flock inventory."""
from bisect import bisect_right
from decimal import Decimal

import pandas as pd

from data.confirmed_quota_position import confirmed_quota_position, quota_position_components
from data.position_evidence import day, guid, known_sum, records
from data.producer_identity import text
from data.quota_types import quota_type_key
from app.services.flock_current_report import (prepare_observations, mortality_rate,
    flock_inventory, flock_is_in_current_report)
from app.services.flock_age_report import utilization
from app.services.flock_reports import without_confirmed_test_account
from app.services.report_producers import flock_sources

COLUMNS = ['Reg No', 'Producer', 'Owned Quota', 'Lease In', 'Lease Out', 'Total', 'Inventory', 'Util.']
MEASURES = ['Owned Quota', 'Lease In', 'Lease Out', 'Total', 'Inventory']
BASIS_NOTE = ('Quota and Inventory use the selected Quota Type. For non-Egg types, Util. can differ '
              'from Flock Status, which uses an Egg Production quota basis.')
LEASE_NOTE = ('Lease Out is shown as a positive amount and subtracted: Total = Owned Quota + Lease In - Lease Out. '
              'The confirmed position already includes leases; they are not added twice.')


def build_current_producer_quota_summary(accounts, registrations, quota_transactions, flocks,
        flock_transactions, as_of_date, quota_type='Egg Production', mortality='0.4', *,
        inactive_transaction_ids, rules, account_ids=None, account_id=None):
    when, rate = day(as_of_date), mortality_rate(mortality)
    if when is None:
        raise ValueError('A valid As of Date is required.')
    flocks, accounts, _ = without_confirmed_test_account(flocks, accounts, {})
    flocks, flock_transactions, accounts = flock_sources(flocks, flock_transactions, accounts, account_ids, account_id)
    for frame, key in ((accounts, 'ACCOUNT_ID'), (flocks, 'FLOCK_ID')):
        values = frame.get(key, pd.Series(index=frame.index, dtype=object)).map(guid)
        if values.isna().any() or values.duplicated().any():
            raise ValueError('Missing or duplicate report identity: '+key)
    reg_rows = records(registrations)
    owners = {guid(r.get('ACCOUNT_ID')) for r in reg_rows
              if quota_type_key(r.get('QUOTA_TYPE')) == quota_type_key(quota_type)
              and (text(r.get('STATUS')) or '').casefold() == 'active'}
    owner_rows = [r for r in records(accounts) if guid(r.get('ACCOUNT_ID')) in owners]
    owners = {guid(r['ACCOUNT_ID']) for r in owner_rows}
    # Keep both parties' original lease row, so the existing resolver can derive
    # the selected lessee's incoming side; no paired CORE row is manufactured.
    tx_rows = [r for r in records(quota_transactions) if guid(r.get('OWNER_ACCOUNT_ID')) in owners
               or guid(r.get('RELATED_ACCOUNT_ID')) in owners]
    observations = prepare_observations(flock_transactions)
    inventory, inventory_notes = {}, {}
    for flock in records(flocks):
        owner = guid(flock.get('ACCOUNT_ID'))
        if (owner not in owners or text(flock.get('FLOCK_QUOTA_TYPE')) == 'Special Permit'
                or not flock_is_in_current_report(flock, when, quota_type)):
            continue
        dates, values = observations.get(str(flock['FLOCK_ID']), ([], []))
        index = bisect_right(dates, when)-1
        latest, observation, counted, observation_note = values[index] if index >= 0 else (None, None, None, '')
        value, _, notes = flock_inventory(flock, when, rate, latest, observation, counted)
        inventory.setdefault(owner, []).append(value)
        for note in [observation_note, *notes]:
            if note:
                inventory_notes.setdefault(owner, []).append('Permit '+(text(flock.get('PERMIT_NUMBER')) or 'unavailable')+': '+note)
    def order(row):
        value = text(row.get('REGISTRATION_NUMBER')) or ''
        return ((0, Decimal(value)) if value.isdecimal() else (1, value.casefold()) if value else (2, ''), guid(row['ACCOUNT_ID']))
    output, notes = [], [BASIS_NOTE, LEASE_NOTE]
    for owner in sorted(owner_rows, key=order):
        identity = guid(owner['ACCOUNT_ID'])
        position = confirmed_quota_position(reg_rows, tx_rows, owner['ACCOUNT_ID'], quota_type,
                                            when, inactive_transaction_ids, rules)
        components = quota_position_components(position, tx_rows)
        values = inventory.get(identity, [])
        birds = known_sum(values) if values else Decimal(0)
        label = text(owner.get('REGISTRATION_NUMBER')) or text(owner.get('ORGANIZATION_NAME')) or 'Producer'
        reasons = [*position['reasons'], *inventory_notes.get(identity, [])]
        if values.count(None): reasons.append(f'Inventory excludes {values.count(None)} flock(s) without known Inventory.')
        if components['Owned Quota'] is None and position['net_position'] is not None:
            reasons.append('Lease components have inconsistent signs; component amounts are unknown.')
        if components['Total'] == 0: reasons.append('Util. unavailable because Total is zero.')
        notes.extend(label+': '+reason for reason in dict.fromkeys(reasons))
        output.append({'Reg No': text(owner.get('REGISTRATION_NUMBER')) or '',
            'Producer': text(owner.get('ORGANIZATION_NAME')) or '', **components,
            'Inventory': birds, 'Util.': utilization(birds, components['Total'])})
    if output:
        total = {column: known_sum([row[column] for row in output]) for column in MEASURES}
        output.append({'Reg No': '', 'Producer': 'Total', **total,
                       'Util.': utilization(total['Inventory'], total['Total'])})
        if any(row[column] is None for row in output[:-1] for column in MEASURES):
            notes.append('The Total row sums known values only; unknown producer values are excluded from each measure.')
    for row in output:
        for column in MEASURES:
            value = row[column]
            if value is not None and value == int(value): row[column] = int(value)
    result = pd.DataFrame(output, columns=COLUMNS, dtype=object).where(lambda f: f.notna(), '—')
    result.attrs['notes'] = list(dict.fromkeys(notes))
    return result
