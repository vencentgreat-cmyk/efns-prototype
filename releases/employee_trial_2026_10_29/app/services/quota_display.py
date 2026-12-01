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


def quota_display_frame(frame):
    result = frame.copy(deep=True)
    for column in QUOTA_COUNT_COLUMNS.intersection(result.columns):
        result[column] = result[column].map(lambda value: quota_count_text(value, missing=''))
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
