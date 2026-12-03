"""Selected-type producer visibility, independent of display names and totals."""
from bisect import bisect_right
import pandas as pd

from data.position_evidence import guid, number, records
from data.quota_types import quota_type_key
from data.constants import QUOTA_TYPES
from data.confirmed_quota_position import confirmed_quota_position, quota_position_components
from app.services.flock_current_report import (prepare_observations, mortality_rate,
    flock_inventory, flock_is_in_current_report)
from data.producer_identity import text


def zero_producer(quota_values, inventory_values):
    """Hide only confirmed zeros; missing evidence is not a zero observation."""
    quotas = [number(value) for value in quota_values]
    inventory = [number(value) for value in inventory_values]
    return bool(quotas) and all(value == 0 for value in quotas) and all(value == 0 for value in inventory)


def _review_amount(value):
    if value is None:
        return None
    return int(value) if value == int(value) else str(value)


def hidden_components(registration, quota_type, components):
    fields = ('Owned Quota', 'Lease In', 'Lease Out')
    if any(components.get(field) not in (None, 0) for field in fields):
        return {'Reg No': registration, 'Quota Type': quota_type,
                **{field: _review_amount(components.get(field)) for field in fields}}
    return None


def selected_positions(registrations, transactions, owner, quota_type, when, inactive_ids, rules):
    """All means each registered type independently, never a net across types."""
    if registrations is None or transactions is None:
        return [None], []
    regs, tx = records(registrations), records(transactions)
    kinds = sorted({*QUOTA_TYPES, *(quota_type_key(row.get('QUOTA_TYPE')) for row in regs
        if guid(row.get('ACCOUNT_ID')) == guid(owner) and text(row.get('QUOTA_TYPE')))}) if quota_type == 'All' else [quota_type]
    positions = [(kind, confirmed_quota_position(regs, tx, owner, kind, when, inactive_ids, rules)) for kind in kinds]
    return [position['net_position'] for _, position in positions], [
        (kind, quota_position_components(position, tx)) for kind, position in positions]


def producer_inventory(flocks, transactions, when, quota_type, mortality='0.4', account_ids=None):
    """Reuse the report observation and inventory helpers, prepared once."""
    owners = None if account_ids is None else {guid(value) for value in account_ids}
    rows = [row for row in records(flocks) if owners is None or guid(row.get('ACCOUNT_ID')) in owners]
    flock_ids = {str(row.get('FLOCK_ID')) for row in rows}
    activity = [row for row in records(transactions) if str(row.get('FLOCK_ID')) in flock_ids]
    observations, rate = prepare_observations(pd.DataFrame(activity)), mortality_rate(mortality)
    inventory, notes_by_owner = {}, {}
    for flock in rows:
        if text(flock.get('FLOCK_QUOTA_TYPE')) == 'Special Permit' or not flock_is_in_current_report(flock, when, quota_type):
            continue
        dates, values = observations.get(str(flock['FLOCK_ID']), ([], []))
        index = bisect_right(dates, when) - 1
        latest, observation, counted, observation_note = values[index] if index >= 0 else (None, None, None, '')
        value, _, notes = flock_inventory(flock, when, rate, latest, observation, counted)
        owner = guid(flock.get('ACCOUNT_ID'))
        inventory.setdefault(owner, []).append(value)
        for note in [observation_note, *notes]:
            if note:
                notes_by_owner.setdefault(owner, []).append('Permit '+(text(flock.get('PERMIT_NUMBER')) or 'unavailable')+': '+note)
    return inventory, notes_by_owner
