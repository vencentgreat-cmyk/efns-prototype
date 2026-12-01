"""Offline contract checks for parameterized Snowflake reads."""

import pandas as pd
import pytest

from data.repositories.base import RepositoryError
from data.repositories.snowflake import SnowflakeRepository


def repository_without_connection():
    repo = SnowflakeRepository.__new__(SnowflakeRepository)
    repo._init_continuity()
    repo.database = "EFNS_DEV"
    repo.schema_core = "CORE"
    repo.schema_raw = "RAW"
    repo.schema_reporting = "REPORTING"
    return repo


def test_flock_filters_are_passed_as_query_parameters():
    repo = repository_without_connection()
    captured = {}

    def query(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return pd.DataFrame()

    repo._query = query
    repo.get_flocks(account_id="account'quoted", facility_id="facility'quoted")

    assert "account'quoted" not in captured["sql"]
    assert "facility'quoted" not in captured["sql"]
    assert captured["sql"].count("%s") == 2
    assert captured["params"] == ("account'quoted", "facility'quoted")


class FakeCursor:
    def __init__(self, fail_executemany=False, duplicate=False):
        self.calls = []
        self.rowcount = 0
        self.description = []
        self.fail_executemany = fail_executemany
        self.duplicate = duplicate
    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        self.description=[]
        self.rowcount = 1 if "RAW.INTAKE_LOCK" in sql else 0 if sql.startswith("UPDATE") else 1
        return self
    def executemany(self, sql, params):
        self.calls.append((sql, list(params)))
        if self.fail_executemany:
            raise RuntimeError("write failed")
    def fetchone(self): return ("prior-import",) if self.duplicate else None
    def fetchall(self):
        if self.calls and self.calls[-1][0].startswith('SHOW PARAMETERS'):
            self.description=[('key',),('value',),('level',)]
            return [('LOCK_TIMEOUT','43200','ACCOUNT')]
        return []
    def close(self): pass


class FakeConnection:
    def __init__(self, **kwargs):
        self.cursor_instance = FakeCursor(**kwargs)
        self.commits = self.rollbacks = 0
    def cursor(self): return self.cursor_instance
    def commit(self): self.commits += 1
    def rollback(self): self.rollbacks += 1


def repository_with_connection(connection):
    repo = repository_without_connection()
    repo._connect = lambda: connection
    return repo


def test_upsert_binds_values_and_commits():
    connection = FakeConnection()
    repo = repository_with_connection(connection)
    result = repo.upsert_account({"ORGANIZATION_NAME": "O'Reilly"})
    sql, params = next(c for c in connection.cursor_instance.calls if c[0].startswith('INSERT INTO EFNS_DEV.CORE.ACCOUNT'))
    assert "O'Reilly" not in sql
    assert sql.startswith("INSERT INTO EFNS_DEV.CORE.ACCOUNT")
    assert params[0] == result
    assert params[1:] == ("O'Reilly",)
    assert connection.commits == 1


def test_import_bundle_rolls_back_all_writes_on_failure():
    connection = FakeConnection(fail_executemany=True)
    repo = repository_with_connection(connection)
    with pytest.raises(RepositoryError):
        repo.import_production_bundle(
            {"FILENAME": "x.xlsx", "FILE_HASH": "abc"},
            [{"SOURCE_ROW_NUMBER": 2, "RAW_DATA": {"A": 1}}],
            pd.DataFrame([{"REPORTING_YEAR": 2026}]),
        )
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_duplicate_import_is_rejected_before_insert():
    connection = FakeConnection(duplicate=True)
    repo = repository_with_connection(connection)
    with pytest.raises(RepositoryError, match="already been imported"):
        repo.import_production_bundle({"FILENAME": "x.xlsx", "FILE_HASH": "abc"}, [], pd.DataFrame())
    assert connection.rollbacks == 1


def test_production_filters_are_pushed_to_sql():
    repo = repository_without_connection(); captured = {}
    repo._query = lambda sql, params=None: captured.update(sql=sql, params=params) or pd.DataFrame()
    repo.get_production_records(reporting_week=5, egg_colour="Brown")
    assert "REPORTING_WEEK = %s" in captured["sql"]
    assert "EGG_COLOUR = %s" in captured["sql"]
    assert captured["params"] == (5, "Brown")


def test_dashboard_recent_quota_scope_matches_repositories_and_archive(monkeypatch):
    import datetime as dt
    from app.services.authorized_repository import AuthorizedRepository
    from data.archive_scope import ArchiveScope
    from data.repositories.mock import MockRepository
    from tests.test_report_center import user

    today = dt.date(2026, 12, 1)
    monkeypatch.setattr('data.dashboard_metrics.halifax_today', lambda: today)
    dates = [today-dt.timedelta(days=31), today-dt.timedelta(days=30),
             today-dt.timedelta(days=1), today, today+dt.timedelta(days=1), None, today]
    transactions = pd.DataFrame({'EFFECTIVE_DATE': dates,
        'OWNER_ACCOUNT_ID': ['visible']*6 + ['archived']})
    mock = MockRepository()
    mock._quota_transactions = transactions
    monkeypatch.setattr(mock, 'get_quota_transactions', lambda **kwargs: transactions.copy())
    snowflake = repository_without_connection()
    monkeypatch.setattr(snowflake, '_query', lambda *args, **kwargs: pd.DataFrame())
    monkeypatch.setattr(snowflake, 'get_production_summary_metrics', lambda: {'production_record_count': 0})
    monkeypatch.setattr(snowflake, 'get_quota_registrations', lambda **kwargs: pd.DataFrame())
    monkeypatch.setattr(snowflake, 'get_quota_transactions', lambda **kwargs: transactions.copy())
    monkeypatch.setattr(snowflake, 'get_salmonella_tests', lambda **kwargs: pd.DataFrame())
    protected = AuthorizedRepository(mock, None, user())
    scope = ArchiveScope(accounts={'archived'}, account_rows=mock._accounts,
                         facility_rows=mock._facilities, flock_rows=mock._flocks)
    monkeypatch.setattr(protected, '_current_archive_scope', lambda: scope)
    assert tuple(repo.get_dashboard_metrics()['recent_quota_transaction_count']
                 for repo in (mock, snowflake, protected)) == (4, 4, 3)
