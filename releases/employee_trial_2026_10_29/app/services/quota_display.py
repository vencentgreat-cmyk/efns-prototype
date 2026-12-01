"""Lossless quota-count presentation; identifiers, money and rates are untouched."""
from decimal import Decimal, InvalidOperation
import pandas as pd

QUOTA_COUNT_COLUMNS = frozenset({
    'BIRD_COUNT', 'BIRDS_DISPOSED', 'QUANTITY', 'FACILITY_QUOTA', 'NUMBER_OF_SAMPLES',
    'NUMBER_OF_CAGES', 'BIRDS_HOUSED', 'Quantity', 'Birds Disposed', 'Facility Quota',
    'Number of Samples', 'Number of Cages', 'Birds Housed', 'Counted', 'Inventory',
    'Up. Flocks', 'Placed', 'Disposed',
    'QUOTA_COUNT', 'Quota Count', 'Quota', 'Issuance', 'Account Total', 'Quota Bird Count',
    'Bird Count', 'Quota Count Adjust', 'Running Balance', 'Current Quota',
    'NFPMC Allocation', 'Issuance for Province', 'Current Quantity',
    'Returned Amount', 'Recorded quantity', 'Egg Production', 'Non Commercial Pullet Quota',
    'Commercial Pullet Grower', 'Special Permit', 'Pullet Grower',
})


def _number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def quota_count_text(value, *, grouped=False, missing='—'):
    """Omit only a wholly zero fractional part; never round a stored fraction."""
    amount = _number(value)
    if amount is None:
        return missing if value is None or pd.isna(value) else str(value)
    result = format(amount, ',f' if grouped else 'f')
    return result.partition('.')[0] if amount == amount.to_integral_value() else result


def _whole_count_values(values):
    result = []
    for value in values:
        amount = _number(value)
        if amount is None:
            if value is None or pd.isna(value) or str(value).strip().casefold() in {
                    '', '—', 'unknown', 'not established', 'none', 'nan', 'nat', '<na>'}:
                result.append(None)
                continue
            return None  # Preserve invalid source text rather than guessing a number.
        if amount != amount.to_integral_value():
            return None
        result.append(int(amount))
    return result


def quota_display_frame(frame, *, grouped=False, extra_columns=()):
    """Native whole counts sort numerically; fractional columns stay lossless text."""
    result = frame.copy(deep=True)
    for column in (QUOTA_COUNT_COLUMNS | set(extra_columns)).intersection(result.columns):
        values = _whole_count_values(result[column])
        if values is None:
            result[column] = result[column].map(lambda value: quota_count_text(value, grouped=grouped, missing=''))
        else:
            try:
                result[column] = pd.array(values, dtype='Int64')
            except (OverflowError, TypeError):
                result[column] = pd.Series([Decimal(value) if value is not None else None
                                            for value in values], index=result.index, dtype=object)
    return result


def quota_column_config(frame, column_config=None, *, extra_columns=(), grouped=False):
    """Whole-number formatting without converting sortable numbers into strings."""
    import streamlit as st
    result = dict(column_config or {})
    for column in (QUOTA_COUNT_COLUMNS | set(extra_columns)).intersection(frame.columns):
        existing = result.get(column)
        if column in result and existing is None:
            continue  # Preserve explicitly hidden columns.
        label = existing if isinstance(existing, str) else (existing or {}).get('label', column)
        result[column] = (st.column_config.NumberColumn(label, format='localized' if grouped else '%d')
                          if _whole_count_values(frame[column]) is not None
                          else st.column_config.TextColumn(label))
    return result


def quota_export_frame(frame):
    """Keep whole counts numeric; preserve original fractions and missing values."""
    def whole(value):
        amount = _number(value)
        return int(amount) if amount is not None and amount == amount.to_integral_value() else value
    result = frame.copy(deep=True)
    for column in QUOTA_COUNT_COLUMNS.intersection(result.columns):
        result[column] = pd.Series([whole(value) for value in result[column]], index=result.index, dtype=object)
    return result
