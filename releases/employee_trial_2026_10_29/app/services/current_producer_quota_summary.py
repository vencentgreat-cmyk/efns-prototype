"""Current producer components over confirmed positions and shared flock inventory."""
from decimal import Decimal

import pandas as pd

from data.confirmed_quota_position import confirmed_quota_position, quota_position_components, SIGNS
from data.position_evidence import day, guid, known_sum, records
from data.producer_identity import text
from data.quota_types import quota_type_key
from app.services.flock_current_report import mortality_rate
from app.services.producer_report_visibility import producer_inventory, zero_producer, hidden_components
from app.services.flock_age_report import utilization
from app.services.flock_reports import without_confirmed_test_account
from app.services.report_producers import flock_sources

COLUMNS = ['Reg No', 'Producer', 'Owned Quota', 'Lease In', 'Lease Out', 'Quota Credits', 'Total', 'Inventory', 'Util.']
MEASURES = ['Owned Quota', 'Lease In', 'Lease Out', 'Quota Credits', 'Total', 'Inventory']
BASIS_NOTE = ('Quota and Inventory use the selected Quota Type. For non-Egg types, Util. can differ '
              'from Flock Status, which uses an Egg Production quota basis.')
LEASE_NOTE = ('Lease Out is shown as a positive amount and subtracted: Total = Owned Quota + Lease In - Lease Out. '
              'The confirmed position already includes leases; they are not added twice.')

CREDIT_TYPES = frozenset({'Credit Program', 'Quota Credit Usage'})
CREDITS_NOTE = ('Quota Credits: quota credit records, if any, are not counted because '
                'their direction is not defined in the quota rules.')


def _quota_credits(registrations, transactions, owner, when, inactive_ids, rules):
    credit_regs = [row for row in registrations if guid(row.get('ACCOUNT_ID')) == guid(owner)]
    # Undefined directions mean unknown, including when source rows exist.
    # Do not map these types to allocation types or infer their signs here.
    if not credit_regs or not CREDIT_TYPES.issubset(SIGNS):
        return None
    position = confirmed_quota_position(credit_regs, transactions, owner, 'Quota Credit',
                                        when, inactive_ids, rules)
    return quota_position_components(position, transactions)['Total']


def build_current_producer_quota_summary(accounts, registrations, quota_transactions, flocks,
        flock_transactions, as_of_date, quota_type='Egg Production', mortality='0.4', *,
        inactive_transaction_ids, rules, account_ids=None, account_id=None):
    when = day(as_of_date)
    mortality_rate(mortality)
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
    credit_regs = [row for row in reg_rows if quota_type_key(row.get('QUOTA_TYPE')) == 'Quota Credit']
    credit_rows = [row for row in tx_rows if text(row.get('TRANSACTION_TYPE')) in CREDIT_TYPES]
    inventory, inventory_notes = producer_inventory(flocks, flock_transactions, when, quota_type, mortality, owners)
    def order(row):
        value = text(row.get('REGISTRATION_NUMBER')) or ''
        return ((0, Decimal(value)) if value.isdecimal() else (1, value.casefold()) if value else (2, ''), guid(row['ACCOUNT_ID']))
    output, notes, hidden, hidden_ids = [], [BASIS_NOTE, LEASE_NOTE], [], set()
    for owner in sorted(owner_rows, key=order):
        identity = guid(owner['ACCOUNT_ID'])
        position = confirmed_quota_position(reg_rows, tx_rows, owner['ACCOUNT_ID'], quota_type,
                                            when, inactive_transaction_ids, rules)
        components = quota_position_components(position, tx_rows)
        credits = _quota_credits(credit_regs, credit_rows, owner['ACCOUNT_ID'], when, inactive_transaction_ids, rules)
        values = inventory.get(identity, [])
        birds = known_sum(values) if values else Decimal(0)
        label = text(owner.get('REGISTRATION_NUMBER')) or text(owner.get('ORGANIZATION_NAME')) or 'Producer'
        reasons = [*position['reasons'], *inventory_notes.get(identity, [])]
        if values.count(None): reasons.append(f'Inventory excludes {values.count(None)} flock(s) without known Inventory.')
        if components['Owned Quota'] is None and position['net_position'] is not None:
            reasons.append('Lease components have inconsistent signs; component amounts are unknown.')
        if components['Total'] == 0: reasons.append('Util. unavailable because Total is zero.')
        notes.extend(label+': '+reason for reason in dict.fromkeys(reasons))
        if credits == 0 and zero_producer([components['Total']], values):
            hidden_ids.add(identity)
            review = hidden_components(text(owner.get('REGISTRATION_NUMBER')) or '', quota_type, components)
            if review: hidden.append(review)
        output.append({'Reg No': text(owner.get('REGISTRATION_NUMBER')) or '',
            'Producer': text(owner.get('ORGANIZATION_NAME')) or '', **components, 'Quota Credits': credits,
            'Inventory': birds, 'Util.': utilization(birds, components['Total'])})
    visible = [row for row, owner in zip(output, sorted(owner_rows, key=order)) if guid(owner['ACCOUNT_ID']) not in hidden_ids]
    if output:
        total = {column: known_sum([row[column] for row in output]) for column in MEASURES}
        visible.append({'Reg No': '', 'Producer': 'Total', **total,
                       'Util.': utilization(total['Inventory'], total['Total'])})
        if any(row[column] is None for row in output for column in MEASURES):
            notes.append('The Total row sums known values only; unknown producer values are excluded from each measure.')
    for row in visible:
        for column in MEASURES:
            value = row[column]
            if value is not None and value == int(value): row[column] = int(value)
    result = pd.DataFrame(visible, columns=COLUMNS, dtype=object).where(lambda f: f.notna(), '—')
    if not CREDIT_TYPES.issubset(SIGNS):
        notes.append(CREDITS_NOTE)
    elif output and not credit_regs and not credit_rows and all(row['Quota Credits'] is None for row in output):
        notes.append('Quota Credits: no quota credit records are present in the data.')
    result.attrs['hidden_zero_producers'] = hidden
    result.attrs['notes'] = list(dict.fromkeys(notes))
    return result
