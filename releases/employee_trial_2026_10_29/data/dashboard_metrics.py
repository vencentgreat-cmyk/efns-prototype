"""Shared dashboard date scope; callers retain their existing archive filtering."""
import datetime as dt

from data.business_time import halifax_today
from data.position_evidence import day


def recent_quota_transaction_count(transactions):
    today = halifax_today()
    cutoff = today - dt.timedelta(days=30)
    dates = transactions.get('EFFECTIVE_DATE', [])
    return sum(when is not None and cutoff <= when <= today
               for when in map(day, dates))
