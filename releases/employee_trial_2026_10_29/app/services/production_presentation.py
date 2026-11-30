"""Pure Production presentation: source Dozens calculations stay unchanged."""
from decimal import Decimal, ROUND_HALF_UP, localcontext

import pandas as pd

from app.services.production_reports import AMOUNTS, production_table_frame
from data.position_evidence import known_sum, number

DOZENS_PER_BOX = 15
BOXES_CAPTION = ('In Boxes: 1 box = 15 dozens; each value, including totals, is rounded half up '
                 'to a whole number from its own Dozens value. Totals may differ from the sum of displayed components.')
UNITS = ('Dozens', 'Boxes')


def boxes_from_dozens(value):
    """Presentation only: independently convert each source figure, half up."""
    value = number(value)
    if value is None:
        return None
    with localcontext() as context:
        context.prec = max(28, len(value.as_tuple().digits) + abs(value.as_tuple().exponent) + 4)
        rounded = (value / DOZENS_PER_BOX).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        return int(rounded)


def _sum(rows, column):
    return known_sum([number(row.get(column)) for row in rows])


def production_units_frame(frame, unit='Dozens'):
    """Every displayed figure comes from its own unchanged Dozens figure."""
    if unit not in UNITS:
        raise ValueError('Unit of Measure must be Dozens or Boxes.')
    if unit == 'Dozens':
        return frame.copy(deep=True)
    result = frame.copy(deep=True)
    for column in AMOUNTS:
        if column in result:
            result[column] = pd.Series([boxes_from_dozens(value) for value in result[column]],
                                       index=result.index, dtype=object)
    result = result.where(result.notna(), '')
    result.attrs = frame.attrs.copy()
    return result


def production_week_totals(frame):
    """One row for each observed production week; never invent missing weeks."""
    data = frame.loc[frame['Row Type'].eq('Data')].to_dict('records')
    rows = []
    for week in sorted({row['Week'] for row in data}):
        scoped = [row for row in data if row['Week'] == week]
        total = dict.fromkeys(frame.columns, '')
        total.update({'Row Type': 'Week Total', 'Week': week})
        total.update({column: _sum(scoped, column) for column in AMOUNTS})
        rows.append(total)
    return pd.DataFrame(rows, columns=frame.columns, dtype=object).where(lambda f: f.notna(), '')


def production_report_view(frame, unit='Dozens', *, weekly_totals_only=False, include_week_totals=True):
    """Keep existing rows/order; append a weekly block only when requested."""
    result = frame.copy(deep=True)
    if unit not in UNITS:
        raise ValueError('Unit of Measure must be Dozens or Boxes.')
    if result.empty:
        result.attrs['unit'] = unit
        return result
    weekly = production_week_totals(result)
    if weekly_totals_only:
        grand = result.loc[result['Row Type'].isin(['Grand Total', 'Grader Total'])].copy()
        grand['Row Type'] = 'Grand Total'
        result = pd.concat([weekly, grand], ignore_index=True)
    elif include_week_totals and not result['Row Type'].eq('Week Total').any():
        final = result['Row Type'].isin(['Grand Total', 'Grader Total'])
        heading = pd.DataFrame([dict(dict.fromkeys(result.columns, ''), **{'Row Type': 'Week Totals'})], dtype=object)
        result = pd.concat([result.loc[~final], heading, weekly, result.loc[final]], ignore_index=True)
    result = production_units_frame(result, unit)
    result.attrs = {**frame.attrs, 'unit': unit, 'weekly_totals_only': weekly_totals_only}
    return result


def production_view_metadata(metadata, unit='Dozens', *, weekly_totals_only=False):
    """Unit/run wording only; retained source diagnostics stay in Dozens."""
    if unit not in UNITS:
        raise ValueError('Unit of Measure must be Dozens or Boxes.')
    result = {**metadata, 'unit': unit}
    result['headers'] = ['In '+unit if line in {'In Dozens', 'In Boxes'} else line
                         for line in metadata['headers']]
    if weekly_totals_only:
        result['headers'] = [*result['headers'], 'Weekly totals only']
    if unit == 'Boxes':
        result['unit_caption'] = BOXES_CAPTION
    return result


def production_csv_frame(frame):
    """CSV keeps its first header row; only Boxes quantity labels gain units."""
    result = production_table_frame(frame)
    if frame.attrs.get('unit', 'Dozens') != 'Boxes':
        return result
    return result.rename(columns={column: column+' (Boxes)' for column in AMOUNTS
                                  if column in result})
