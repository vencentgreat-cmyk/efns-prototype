"""Snowflake repository backed only by the shared SQL executor contract."""

from __future__ import annotations

from data.quota_types import quota_type_filter
from data.producer_identity import text as optional_reference
from data.business_time import advance_version_sql

from data.archive_scope import archive_checked_import
from data.dashboard_metrics import recent_quota_transaction_count

import json
import io
import os
import re
import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Optional
import uuid


import pandas as pd


from data.connection import ConnectorExecutor, SqlExecutor, create_executor
from data.repositories.continuity import ContinuityRepository
from data.repositories.correction_review import CorrectionReviewRepository
from data.repositories.flock_supplement import FlockSupplementRepository
from data.repositories.flock_date_repair import FlockDateRepairRepository
from data.repositories.controlled_supplements import ControlledSupplementRepository
from data.source_evidence import evidence_json
from data.repositories.base import (
    BaseRepository,
    ConcurrencyError,
    MigrationDataError,
    RepositoryError,
    migration_commit_failure_details,
)
from data.validation import (
    normalize_optional_account_links,
    parse_optional_coordinate,
    normalize_flock_dates,
    validate_farm_location,
    validate_flock,
    validate_quota_registration,
    validate_quota_transaction,
    validate_salmonella_test,
)


MODEL = {
    "ACCOUNT": ("ACCOUNT_ID", "REGISTRATION_NUMBER ORGANIZATION_NAME ADDRESS_LINE1 ADDRESS_LINE2 ADDRESS_LINE3 CITY PROVINCE POSTAL_CODE COUNTRY_REGION LATITUDE LONGITUDE CONTACT_NAME CONTACT_PHONE CONTACT_EMAIL FAX WEBSITE LICENCE_NUMBER PARENT_ACCOUNT_ID GRADING_STATION_ACCOUNT_ID PULLET_GROWER_ACCOUNT_ID PROVINCE_OF_REGISTRATION SPENT_FOWL_PLANS SPENT_FOWL_PLANS_ACCOUNT_ID DEFAULT_ON_REPORTS NO_SVG DESCRIPTION PRODUCER_ROLE BREEDER_ROLE HATCHERY_ROLE PULLET_GROWER_ROLE GRADER_ROLE PROCESSOR_BREAKER_ROLE DISPOSAL_PLANT_ROLE UNREGULATED_ROLE PROV_BOARD_EFC_ROLE GOVERNMENT_ROLE VENDOR_ROLE RESEARCH_EXEMPT_ROLE SHIPPER_ROLE OTHER_ROLE STATUS"),
    "CONTACT": ("CONTACT_ID", "ACCOUNT_ID FULL_NAME FIRST_NAME MIDDLE_NAME LAST_NAME JOB_TITLE EMAIL PHONE MOBILE_PHONE FAX ADDRESS_LINE1 ADDRESS_LINE2 CITY PROVINCE POSTAL_CODE COUNTRY_REGION EIMS_CONTACT_NUMBER LANGUAGE_PREFERENCE PRIME_CONTACT STATUS"),
    "FARM_LOCATION": ("FARM_LOCATION_ID", "ACCOUNT_ID LOCATION_NAME ADDRESS_1 ADDRESS_2 CITY PROVINCE POSTAL_CODE PHONE FAX EIMS_LOCATION_ID STATUS"),
    "FACILITY": ("FACILITY_ID", "ACCOUNT_ID FARM_LOCATION_ID FACILITY_NAME FACILITY_TYPE HOUSING_SYSTEM STATUS ACTIVATION_DATE CONSTRUCTION_DATE RENOVATION_DATE CLOSURE_DATE DESTRUCTION_DATE INACTIVE_DATE FACILITY_QUOTA MANURE_DISPOSAL COMMENTS"),
    "FACILITY_DETAIL": ("FACILITY_DETAIL_ID", "FACILITY_ID DETAIL_NAME DETAIL_TYPE STATUS COMMENTS EIMS_FACILITY_DETAIL_ID BIRD_COLOUR BIRDS_HOUSED CAGE_BRAND DATE_INSTALLED HEIGHT HIGHEST_BIRDS_PER_CAGE LENGTH NUMBER_OF_CAGES SQUARE_INCHES WIDTH"),
    "FLOCK": ("FLOCK_ID", "FLOCK_NUMBER ACCOUNT_ID FACILITY_ID FACILITY_DETAIL_ID QUOTA_ID FLOCK_QUOTA_TYPE STATUS CREATE_DELIVERY_TRANSACTION PERMIT_NUMBER PERMIT_DATE HATCH_DATE DATE_ORDERED BIRD_COUNT EGG_COLOUR BIRD_STRAIN PLACEMENT_DATE EST_DISPOSAL DISPOSAL_DATE BIRDS_DISPOSED BREEDER HATCHERY PULLET_GROWER DISPOSAL_PLANT DISPOSAL_METHOD COMMENTS"),
    "FLOCK_TRANSACTION": ("FLOCK_TRANSACTION_ID", "FLOCK_ID TRANSACTION_TYPE QUANTITY TRANSACTION_DATE NOTES COUNT_SOURCE_LABEL"),
    "QUOTA_REGISTRATION": ("QUOTA_ID", "REGISTRATION_NUMBER ACCOUNT_ID QUOTA_NAME QUOTA_TYPE STATUS EFFECTIVE_DATE END_DATE COMMENTS"),
    "QUOTA_TRANSACTION": ("QUOTA_TRANSACTION_ID", "TRANSACTION_TYPE QUOTA_ID EFFECTIVE_DATE END_DATE QUOTA_COUNT OWNER_ACCOUNT_ID RELATED_ACCOUNT_ID RELATED_QUOTA_ID RELATED_TRANSACTION_ID PRICE QUOTA_LEASE_TYPE COMMENTS TRANSACTION_METHOD LEASE_STATUS"),
    "SALMONELLA_TEST": ("SALMONELLA_TEST_ID", "FLOCK_ID ACCOUNT_ID PERMIT_NUMBER TESTING_DATE INSPECTOR NUMBER_OF_SAMPLES TEST_RESULT TEST_TYPE DATE_RESULT_SENT DATE_RECEIVED CASE_FILE_NUMBER INVOICE_NUMBER INVOICE_DATE COMMENTS"),
    "SALMONELLA_TEST_SAMPLE": ("SALMONELLA_TEST_SAMPLE_ID", "SALMONELLA_TEST_ID SAMPLE_REFERENCE TEST_AREA SEROTYPE PHAGE STATUS COMMENTS"),
    "QUOTA_ALLOCATION": ("QUOTA_ALLOCATION_ID", "ALLOCATION_COUNT COMMENTS EFFECTIVE_DATE EIMS_ALLOCATION_ID PROVINCE QUOTA_TYPE STATUS"),
    "DIM_EFC_DATE": ("DAY", "EFC_YEAR EFC_WEEK_NUMBER EFC_WEEK EFC_WEEK_LABEL EFC_LONG_NAME EFC_PERIOD EFC_PERIOD_ALIAS EFC_QUARTER ELEMENT_CODE ELEMENT_CODES PREVIOUS_QUARTER PREV_YEAR PREV_WEEK PREV_QUARTER DATE_VALUE MONTH_NUMBER MONTH_TEXT DAYS_IN_MONTH YEAR_NUMBER YEAR_MONTH QUARTER_NUMBER DAYS_IN_QUARTER YEAR_QUARTER DAY_STRING"),
}
PRODUCTION_COLUMNS = "PRODUCER_ACCOUNT_ID GRADER_ACCOUNT_ID FACILITY_ID FLOCK_ID GRADER_NAME PRODUCER_NUMBER GRADER_NUMBER BARN_IDENTITY SOURCE_WEEK_CODE REPORTING_YEAR REPORTING_WEEK MARKETING_TYPE HOUSING_SYSTEM EGG_TYPE EGG_COLOUR FLOCK_AGE NET_WEIGHT NET_BOXES NET_PER_BOX JUMBO EXTRA_LARGE LARGE MEDIUM SMALL PEEWEE GRADE_B GRADE_C CRACKS NEST_RUN NEST_RUN_25_PLUS NEST_RUN_24_PLUS NEST_RUN_23_PLUS NEST_RUN_22_PLUS NEST_RUN_21_PLUS NEST_RUN_20_PLUS NEST_RUN_19_PLUS NEST_RUN_18_PLUS NEST_RUN_17_PLUS OTHER_LEVIABLE OTHER_NON_LEVIABLE FARM_GATE_SALES ON_FARM_CONSUMPTION SUBTOTAL REJECTS LEAKERS TOTAL TOTAL_RECEIVED REJECTED LOSS LEGACY_REJECT_LOSS_TOTAL TOTAL_ACCEPTED SOURCE_TYPE MATCH_STATUS SOURCE_ROW_NUMBER MATCH_CONFIRMED_AT MATCH_CONFIRMED_BY".split()
PRODUCTION_INTEGER_COLUMNS = frozenset({
    "REPORTING_YEAR", "REPORTING_WEEK", "FLOCK_AGE", "SOURCE_ROW_NUMBER",
})
PRODUCTION_DECIMAL_COLUMNS = frozenset({
    "NET_WEIGHT", "NET_BOXES", "NET_PER_BOX", "JUMBO", "EXTRA_LARGE",
    "LARGE", "MEDIUM", "SMALL", "PEEWEE", "GRADE_B", "GRADE_C",
    "CRACKS", "NEST_RUN", "NEST_RUN_25_PLUS", "NEST_RUN_24_PLUS",
    "NEST_RUN_23_PLUS", "NEST_RUN_22_PLUS", "NEST_RUN_21_PLUS",
    "NEST_RUN_20_PLUS", "NEST_RUN_19_PLUS", "NEST_RUN_18_PLUS",
    "NEST_RUN_17_PLUS", "OTHER_LEVIABLE", "OTHER_NON_LEVIABLE",
    "FARM_GATE_SALES", "ON_FARM_CONSUMPTION", "SUBTOTAL", "REJECTS",
    "LEAKERS", "TOTAL", "TOTAL_RECEIVED", "REJECTED", "LOSS",
    "LEGACY_REJECT_LOSS_TOTAL", "TOTAL_ACCEPTED",
})
IMPORT_BATCH_COLUMNS = "FILENAME SOURCE FILE_HASH FILE_SIZE_BYTES WORKSHEET_NAME REPORTING_YEAR REPORTING_WEEK SOURCE_RECORD_COUNT ROW_COUNT ERROR_COUNT STATUS NOTES".split()
IMPORT_BATCH_COLUMNS += ["SOURCE_FILE_ID"]
PRODUCTION_COLUMNS += ["SOURCE_FILE_ID", "RAW_ROW_ID", "MATCH_METHOD", "MATCH_BASIS"]
RAW_ROW_COLUMNS = "RAW_ROW_ID IMPORT_ID SOURCE_ROW_NUMBER RAW_DATA VALIDATION_STATUS MATCH_STATUS VALIDATION_MESSAGES".split()
RAW_ROW_COLUMNS += ["SOURCE_FILE_ID"]
RAW_ROW_COLUMNS += ["TARGET_ENTITY","TARGET_ID"]
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
UTC_NOW_NTZ = "CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ"
DATE_FIELDS = {
    "FACILITY": frozenset({"ACTIVATION_DATE", "CONSTRUCTION_DATE", "RENOVATION_DATE", "CLOSURE_DATE", "DESTRUCTION_DATE", "INACTIVE_DATE"}),
    "FACILITY_DETAIL": frozenset({"DATE_INSTALLED"}),
    "FLOCK": frozenset({"PERMIT_DATE", "HATCH_DATE", "DATE_ORDERED", "PLACEMENT_DATE", "EST_DISPOSAL", "DISPOSAL_DATE"}),
    "FLOCK_TRANSACTION": frozenset({"TRANSACTION_DATE"}),
    "QUOTA_REGISTRATION": frozenset({"EFFECTIVE_DATE", "END_DATE"}),
    "QUOTA_TRANSACTION": frozenset({"EFFECTIVE_DATE", "END_DATE"}),
    "SALMONELLA_TEST": frozenset({"TESTING_DATE", "DATE_RESULT_SENT", "DATE_RECEIVED", "INVOICE_DATE"}),
    "QUOTA_ALLOCATION": frozenset({"EFFECTIVE_DATE"}),
    "DIM_EFC_DATE": frozenset({"DAY", "DATE_VALUE"}),
}
_NULL_DATE_TEXT = frozenset({"", "none", "nat", "null"})
_NULL_NUMERIC_TEXT = frozenset({"", "none", "nan", "nat", "null"})
_NUMERIC_TEXT = re.compile(
    r"^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$"
)


def normalize_date_bind(value, field: str = "Date") -> dt.date | None:
    """Return a Snowflake DATE-compatible value without stringifying nulls."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in _NULL_DATE_TEXT:
            return None
        try:
            # Existing repository callers may supply ISO strings. Convert them
            # to a typed date so Connector and Snowpark bind the same value.
            return dt.date.fromisoformat(text)
        except ValueError as exc:
            raise RepositoryError(f"{field.replace('_', ' ').title()} must be a valid ISO date.") from exc
    raise RepositoryError(f"{field.replace('_', ' ').title()} must be a date value.")


def normalize_timestamp_bind(value, field: str = "Timestamp") -> str | None:
    """Return a Connector/Snowpark-compatible UTC-naive TIMESTAMP_NTZ bind."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    try:
        converted = pd.Timestamp(value)
    except (TypeError, ValueError) as exc:
        raise RepositoryError(f"{field.replace('_', ' ').title()} is not a valid timestamp.") from exc
    if converted.tzinfo is not None:
        converted = converted.tz_convert("UTC").tz_localize(None)
    return converted.isoformat()


def _is_missing_bind(value) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def normalize_migration_identifier_bind(value) -> str | None:
    """Return a type-stable VARCHAR bind for migration lineage identifiers."""
    if _is_missing_bind(value):
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)


def normalize_numeric_bind(
    value,
    field: str,
    source_row: int,
    *,
    integer: bool,
) -> int | Decimal | None:
    """Return a typed Snowflake NUMBER bind or a safe field/row error."""
    if _is_missing_bind(value):
        return None
    if isinstance(value, bool):
        raise RepositoryError(f"{field} has an invalid numeric value at source row {source_row}.")
    if isinstance(value, str):
        text = value.strip()
        if text.casefold() in _NULL_NUMERIC_TEXT:
            return None
        if not _NUMERIC_TEXT.fullmatch(text):
            raise RepositoryError(f"{field} has an invalid numeric value at source row {source_row}.")
        value = text.replace(",", "")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RepositoryError(
            f"{field} has an invalid numeric value at source row {source_row}."
        ) from exc
    if not number.is_finite():
        if number.is_nan():
            return None
        raise RepositoryError(f"{field} has an invalid numeric value at source row {source_row}.")
    if integer:
        if number != number.to_integral_value():
            raise RepositoryError(f"{field} must be a whole number at source row {source_row}.")
        return int(number)
    return number


def _source_row_number(item: dict, ordinal: int) -> int:
    value = item.get("SOURCE_ROW_NUMBER")
    try:
        if _is_missing_bind(value):
            return ordinal
        number = Decimal(str(value).replace(",", ""))
        return int(number) if number == number.to_integral_value() else ordinal
    except (InvalidOperation, TypeError, ValueError):
        return ordinal


class _LegacyCursorExecutor(SqlExecutor):
    def intake_transaction(self):
        # Offline __new__/_cursor adapter only; real application construction
        # uses ConnectorExecutor/SnowparkExecutor and their bounded protocol.
        return self.transaction()
    """Compatibility adapter for existing offline cursor-based test doubles."""

    runtime_name = "Offline cursor double"

    def __init__(self, cursor_context):
        self.cursor_context = cursor_context
        self.cursor = None

    def query(self, sql, params=None):
        self.cursor.execute(sql, tuple(params or ()))
        rows = self.cursor.fetchall() if hasattr(self.cursor, "fetchall") else []
        columns = [column[0] for column in (getattr(self.cursor, "description", None) or [])]
        return pd.DataFrame.from_records(rows, columns=columns)

    def execute(self, sql, params=None):
        self.cursor.execute(sql, tuple(params or ()))
        return int(getattr(self.cursor, "rowcount", -1))

    def executemany(self, sql, rows, *, batch_size=500):
        del batch_size
        values = list(rows)
        self.cursor.executemany(sql, values)
        return len(values)

    def commit(self): pass
    def rollback(self): pass

    def transaction(self):
        repository_executor = self

        class Context:
            def __enter__(inner):
                inner.context = repository_executor.cursor_context(True)
                repository_executor.cursor = inner.context.__enter__()
                return repository_executor

            def __exit__(inner, *args):
                repository_executor.cursor = None
                return inner.context.__exit__(*args)

        return Context()


class SnowflakeRepository(ControlledSupplementRepository, FlockDateRepairRepository, FlockSupplementRepository, CorrectionReviewRepository, ContinuityRepository, BaseRepository):
    def __init__(self, executor: SqlExecutor | None = None):
        self._init_continuity()
        self.executor = executor or create_executor()
        self.database = self._identifier(os.getenv("SNOWFLAKE_DATABASE", "EFNS_DEV"), "database")
        self.schema_raw = self._identifier(os.getenv("SNOWFLAKE_SCHEMA_RAW", "RAW"), "RAW schema")
        self.schema_core = self._identifier(os.getenv("SNOWFLAKE_SCHEMA_CORE", "CORE"), "CORE schema")
        self.schema_reporting = self._identifier(os.getenv("SNOWFLAKE_SCHEMA_REPORTING", "REPORTING"), "REPORTING schema")

    @staticmethod
    def _identifier(value: str, label: str) -> str:
        if not _IDENTIFIER.fullmatch(value or ""):
            raise RepositoryError(f"Invalid Snowflake {label} identifier in configuration.")
        return value

    def _executor(self) -> SqlExecutor:
        # Compatibility for offline callers that construct with __new__ and a
        # fake _connect function; normal application code always injects or
        # creates an executor in __init__.
        executor = getattr(self, "executor", None)
        if executor is None and "_cursor" in getattr(self, "__dict__", {}) and callable(self.__dict__["_cursor"]):
            executor = _LegacyCursorExecutor(self.__dict__["_cursor"])
            self.executor = executor
        if executor is None and callable(getattr(self, "_connect", None)):
            executor = ConnectorExecutor(self._connect)
            self.executor = executor
        if executor is None:
            executor = create_executor()
            self.executor = executor
        return executor

    @property
    def runtime_name(self) -> str:
        return self._executor().runtime_name

    def check_connection(self) -> None:
        self._executor().check_connection()

    def _table(self, table: str, schema: str | None = None) -> str:
        if table == 'MIGRATION_CORRECTION_DECISION':
            return f"{self.database}.{schema or self.schema_raw}.{table}"
        if table not in MODEL and table not in {"SALMONELLA_TEST_SAMPLE", "IMPORT_BATCH", "IMPORT_RAW_ROW", "PRODUCTION_RECORD", "VW_PRODUCTION_SUMMARY", "MIGRATION_BATCH", "MIGRATION_FILE", "MIGRATION_RAW_ROW", "MIGRATION_ID_MAP", "MIGRATION_ERROR", "MIGRATION_RECONCILIATION", "MIGRATION_CORRECTION_BATCH", "MIGRATION_CORRECTION_ROW"}:
            raise RepositoryError("Unsupported Snowflake table identifier.")
        return f"{self.database}.{schema or self.schema_core}.{table}"

    def _query(self, sql, params=None):
        from data.business_time import precise_version_sql
        sql=precise_version_sql(sql)
        return self._executor().query(sql, params)

    def _one(self, table, column, value, schema=None):
        frame = self._query(f"SELECT * FROM {self._table(table, schema)} WHERE {column} = %s", (value,))
        if len(frame)>1:raise RepositoryError('Record identity is duplicated; no single-record operation accepted.')
        return frame.iloc[0].to_dict() if not frame.empty else None

    @staticmethod
    def _normalize_date_fields(table: str, record: dict) -> dict:
        normalized = dict(record)
        for field in DATE_FIELDS.get(table, ()):
            if field in normalized:
                normalized[field] = normalize_date_bind(normalized[field], field)
        return normalized

    def _upsert_with_executor(
        self,
        executor: SqlExecutor,
        table: str,
        record: dict,
    ) -> str:
        record = self._normalize_date_fields(table, record)

        target_schema = self.schema_core
        target_table = self._table(table, target_schema)

        key, allowed_text = MODEL[table]
        expected = normalize_timestamp_bind(
            record.get("EXPECTED_UPDATED_AT"),
            "EXPECTED_UPDATED_AT",
        )
        supplied_id = record.get(key)
        entity_id = supplied_id or str(uuid.uuid4())
        allowed = allowed_text.split()
        values = {
            name: record[name]
            for name in allowed
            if name in record
        }

        if not values:
            raise RepositoryError(
                f"No writable fields supplied for {table}."
            )

        lock = " AND UPDATED_AT = %s" if expected is not None else ""

        update_sql = (
            f"UPDATE {target_table} SET "
            + ", ".join(f"{name} = %s" for name in values)
            + f", UPDATED_AT = {advance_version_sql(UTC_NOW_NTZ)} "
            + f"WHERE {key} = %s{lock}"
        )

        update_params = [*values.values(), entity_id]
        if expected is not None:
            update_params.append(expected)

        columns = [key, *values]
        insert_sql = (
            f"INSERT INTO {target_table} "
            f"({', '.join(columns)}, CREATED_AT, UPDATED_AT) "
            f"VALUES "
            f"({', '.join(['%s'] * len(columns))}, "
            f"{UTC_NOW_NTZ}, {UTC_NOW_NTZ})"
        )

        existing = pd.DataFrame()
        if supplied_id is not None:
            reference_columns = ", FACILITY_ID, DISPOSAL_DATE" if table == "FLOCK" else ""
            existing = executor.query(
                f"SELECT CREATED_AT, UPDATED_AT{reference_columns} "
                f"FROM {target_table} "
                f"WHERE {key} = %s",
                (entity_id,),
            )
            if table == "FLOCK" and not existing.empty:
                for field in ("FACILITY_ID", "DISPOSAL_DATE"):
                    if field in record and field in existing.columns:
                        from data.producer_identity import text
                        if text(existing.iloc[0][field]) != text(record[field]):
                            raise RepositoryError("Use an explicit movement/end event instead of overwriting Flock history.")

        if existing.empty:
            if expected is not None:
                raise ConcurrencyError(
                    "This record no longer exists. "
                    "Return to the list and reload."
                )

            inserted = executor.execute(
                insert_sql,
                (entity_id, *values.values()),
            )

            if inserted == 0:
                raise RepositoryError(
                    f"Snowflake did not insert the new "
                    f"{table.replace('_', ' ').title()} record."
                )

            if inserted < 0:
                confirmed = executor.query(
                    f"SELECT CREATED_AT, UPDATED_AT "
                    f"FROM {target_table} "
                    f"WHERE {key} = %s",
                    (entity_id,),
                )
                if confirmed.empty:
                    raise RepositoryError(
                        f"Snowflake could not confirm the new "
                        f"{table.replace('_', ' ').title()} record."
                    )

            return entity_id

        affected = executor.execute(
            update_sql,
            tuple(update_params),
        )

        if expected is not None and affected < 0:
            raise RepositoryError(
                "The active Snowflake runtime did not report an "
                "affected-row count; the protected update was not accepted."
            )

        if affected == 0:
            if expected is not None:
                raise ConcurrencyError(
                    "This record changed after it was opened. "
                    "Reload it before saving again."
                )

            raise RepositoryError(
                f"Snowflake did not update the "
                f"{table.replace('_', ' ').title()} record."
            )

        if affected!=1:raise RepositoryError('Update did not affect exactly one record; nothing accepted.')
        return entity_id

    def _upsert(self, table: str, record: dict, *, _business=False) -> str:
        if _business:
            with self._continuity_transaction() as tx:
                from data.record_safety import validate_parents_in_transaction
                validate_parents_in_transaction(self,table,record,tx)
                return self._upsert_with_executor(tx,table,record)
        # Primitive SQL-contract callers own their validation/serialization.
        # All employee-facing typed writers opt into the business boundary.
        with self._executor().transaction() as tx:
            return self._upsert_with_executor(tx,table,record)

    def _delete(self, table, key, entity_id, references=()):
        with self._continuity_transaction() as tx:
            from data.record_safety import guard_references
            guard_references(self,table,entity_id,tx)
            for ref_table, ref_col in references:
                schema = self.schema_core
                existing = tx.query(f"SELECT 1 AS FOUND FROM {self._table(ref_table, schema)} WHERE {ref_col} = %s LIMIT 1", (entity_id,))
                if not existing.empty:
                    raise RepositoryError(f"This {table.replace('_', ' ').title()} still has related records and cannot be deleted.")
            affected = tx.execute(f"DELETE FROM {self._table(table)} WHERE {key} = %s", (entity_id,))
            if affected > 1:
                raise RepositoryError('Delete affected multiple records with the same identity; transaction rolled back.')
            if affected >= 0:
                return affected > 0
            remaining = tx.query(
                f"SELECT 1 AS FOUND FROM {self._table(table)} WHERE {key} = %s LIMIT 1",
                (entity_id,),
            )
            return remaining.empty

    def _filtered(self, table, filters, schema=None):
        conditions, params = [], []
        for column, value in filters:
            if value is not None and value != "":
                if isinstance(value, (tuple, list, set, frozenset)):
                    values = tuple(value)
                    if not values:
                        conditions.append("1 = 0")
                    else:
                        conditions.append(f"{column} IN ({', '.join(['%s'] * len(values))})")
                        params.extend(values)
                else:
                    conditions.append(f"{column} = %s")
                    params.append(value)
        sql = f"SELECT * FROM {self._table(table, schema)}"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)

    def get_accounts(self, statuses=None, role_field=None, keyword=None):
        from data.constants import ACCOUNT_ROLE_FIELDS
        conditions, params = [], []
        if statuses is not None:
            conditions.append(f"STATUS IN ({', '.join(['%s'] * len(statuses))})"); params.extend(statuses)
        if role_field:
            if role_field not in {field for field, _ in ACCOUNT_ROLE_FIELDS}:
                raise RepositoryError("Unknown Account role view.")
            conditions.append(f"COALESCE({role_field}, FALSE) = TRUE")
        if keyword:
            conditions.append("(ORGANIZATION_NAME ILIKE %s OR REGISTRATION_NUMBER ILIKE %s OR CITY ILIKE %s OR CONTACT_PHONE ILIKE %s OR CONTACT_EMAIL ILIKE %s)")
            params.extend([f"%{keyword}%"] * 5)
        sql = f"SELECT DISTINCT * FROM {self._table('ACCOUNT')}"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)
    def get_account(self, account_id): return self._one("ACCOUNT", "ACCOUNT_ID", account_id)
    def find_accounts_by_registration_number(self, registration_number): return self._query(f"SELECT * FROM {self._table('ACCOUNT')} WHERE UPPER(TRIM(REGISTRATION_NUMBER)) = UPPER(TRIM(%s))", (registration_number,))
    def upsert_account(self, record):
        record = normalize_optional_account_links(record)
        for field in ("LATITUDE", "LONGITUDE"):
            if field in record:
                record[field] = parse_optional_coordinate(record[field], field)
        account_id = record.get("ACCOUNT_ID")
        registration = str(record.get("REGISTRATION_NUMBER") or "").strip()
        if registration:
            matches = self.find_accounts_by_registration_number(registration)
            if not matches.empty and any(matches["ACCOUNT_ID"].astype(str) != str(account_id)):
                raise RepositoryError("Registration Number is already used by another Account.")
        for field in ("PARENT_ACCOUNT_ID", "GRADING_STATION_ACCOUNT_ID", "PULLET_GROWER_ACCOUNT_ID"):
            if account_id and record.get(field) == account_id:
                raise RepositoryError("Account cannot reference itself in an Account lookup.")
            if record.get(field) and self.get_account(record[field]) is None:
                raise RepositoryError(f"{field} must reference an existing Account.")
        from data.account_relationships import validate_spent_fowl_link
        record = validate_spent_fowl_link(self, record)
        return self._upsert("ACCOUNT",record,_business=True)
    def delete_account(self, value): return self._delete("ACCOUNT", "ACCOUNT_ID", value, (("ACCOUNT", "SPENT_FOWL_PLANS_ACCOUNT_ID"), ("ACCOUNT", "PARENT_ACCOUNT_ID"), ("ACCOUNT", "GRADING_STATION_ACCOUNT_ID"), ("ACCOUNT", "PULLET_GROWER_ACCOUNT_ID"), ("FARM_LOCATION", "ACCOUNT_ID"), ("FACILITY", "ACCOUNT_ID"), ("FLOCK", "ACCOUNT_ID"), ("QUOTA_REGISTRATION", "ACCOUNT_ID"), ("SALMONELLA_TEST", "ACCOUNT_ID")))

    def get_contacts(self, account_id=None, statuses=None, keyword=None):
        conditions, params = [], []
        if account_id:
            conditions.append("ACCOUNT_ID = %s"); params.append(account_id)
        if statuses is not None:
            conditions.append(f"STATUS IN ({', '.join(['%s'] * len(statuses))})"); params.extend(statuses)
        if keyword:
            conditions.append("(FULL_NAME ILIKE %s OR EMAIL ILIKE %s OR PHONE ILIKE %s OR JOB_TITLE ILIKE %s)")
            params.extend([f"%{keyword}%"] * 4)
        sql = f"SELECT * FROM {self._table('CONTACT')}"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)

    def get_farm_locations(self, farm_location_id=None, account_id=None, statuses=None, keyword=None):
        conditions, params = [], []
        if farm_location_id: conditions.append("fl.FARM_LOCATION_ID = %s"); params.append(farm_location_id)
        if account_id: conditions.append("fl.ACCOUNT_ID = %s"); params.append(account_id)
        if statuses is not None:
            conditions.append(f"fl.STATUS IN ({', '.join(['%s'] * len(statuses))})"); params.extend(statuses)
        if keyword:
            conditions.append("(fl.LOCATION_NAME ILIKE %s OR a.ORGANIZATION_NAME ILIKE %s OR fl.CITY ILIKE %s OR fl.POSTAL_CODE ILIKE %s OR fl.PHONE ILIKE %s)")
            params.extend([f"%{keyword}%"] * 5)
        sql = f"SELECT DISTINCT fl.* FROM {self._table('FARM_LOCATION')} fl JOIN {self._table('ACCOUNT')} a ON a.ACCOUNT_ID = fl.ACCOUNT_ID"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)
    def get_farm_location(self, value): return self._one("FARM_LOCATION", "FARM_LOCATION_ID", value)
    def upsert_farm_location(self, record):
        errors = validate_farm_location(self, record)
        if errors: raise RepositoryError(" ".join(errors))
        return self._upsert("FARM_LOCATION",record,_business=True)
    def delete_farm_location(self, value): return self._delete("FARM_LOCATION", "FARM_LOCATION_ID", value)

    def get_facilities(self, account_id=None, statuses=None): return self._filtered("FACILITY", (("ACCOUNT_ID", account_id), ("STATUS", statuses)))
    def upsert_facility(self, record):
        with self._continuity_transaction():
            self.check_facility_ownership(record)
            return self._upsert("FACILITY",record,_business=True)
    def delete_facility(self, value):
        self.check_facility_history(value)
        return self._delete("FACILITY", "FACILITY_ID", value, (("FACILITY_DETAIL", "FACILITY_ID"), ("FLOCK", "FACILITY_ID")))
    def get_facility_details(self, facility_id=None, account_id=None, statuses=None):
        if account_id:
            conditions, params = ["f.ACCOUNT_ID = %s"], [account_id]
            if facility_id: conditions.append("fd.FACILITY_ID = %s"); params.append(facility_id)
            if statuses is not None: conditions.append(f"fd.STATUS IN ({', '.join(['%s'] * len(statuses))})"); params.extend(statuses)
            return self._query(f"SELECT DISTINCT fd.* FROM {self._table('FACILITY_DETAIL')} fd JOIN {self._table('FACILITY')} f ON f.FACILITY_ID = fd.FACILITY_ID WHERE " + " AND ".join(conditions), tuple(params))
        return self._filtered("FACILITY_DETAIL", (("FACILITY_ID", facility_id), ("STATUS", statuses)))
    def get_facility_detail(self, value): return self._one("FACILITY_DETAIL", "FACILITY_DETAIL_ID", value)
    def upsert_facility_detail(self, record): return self._upsert("FACILITY_DETAIL",record,_business=True)
    def delete_facility_detail(self, value): return self._delete("FACILITY_DETAIL", "FACILITY_DETAIL_ID", value, (("FLOCK", "FACILITY_DETAIL_ID"),))

    def get_flocks(self, account_id=None, facility_id=None, facility_detail_id=None, statuses=None): return self._filtered("FLOCK", (("ACCOUNT_ID", account_id), ("FACILITY_ID", facility_id), ("FACILITY_DETAIL_ID", facility_detail_id), ("STATUS", statuses)))
    def get_flock(self, flock_id): return self._one("FLOCK", "FLOCK_ID", flock_id)
    def upsert_flock(self, record):
        record = normalize_flock_dates(record)
        if record.get('HATCH_DATE') is None: raise RepositoryError('Hatch Date is required.')
        with self._continuity_transaction():
            self.check_flock_reference_change(record)
            errors = validate_flock(self, record)
            if errors: raise RepositoryError(" ".join(errors))
            return self._upsert("FLOCK",record,_business=True)
    def delete_flock(self, value):
        if not self.get_flock_events(value).empty: raise RepositoryError("Flock cannot be deleted while business history exists.")
        return self._delete("FLOCK", "FLOCK_ID", value, (("FLOCK_TRANSACTION", "FLOCK_ID"), ("SALMONELLA_TEST", "FLOCK_ID"), ("PRODUCTION_RECORD", "FLOCK_ID")))

    def get_flock_transactions(self, flock_id=None, account_id=None, transaction_type=None, date_from=None, date_to=None):
        join = f" JOIN {self._table('FLOCK')} f ON f.FLOCK_ID = ft.FLOCK_ID" if account_id else ""
        conditions, params = [], []
        for column, operator, value in (("ft.FLOCK_ID", "=", flock_id), ("f.ACCOUNT_ID", "=", account_id), ("ft.TRANSACTION_TYPE", "=", transaction_type), ("ft.TRANSACTION_DATE", ">=", date_from), ("ft.TRANSACTION_DATE", "<=", date_to)):
            if value is not None: conditions.append(f"{column} {operator} %s"); params.append(value)
        sql = f"SELECT DISTINCT ft.* FROM {self._table('FLOCK_TRANSACTION')} ft{join}"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)
    def upsert_flock_transaction(self, record):
        self._guard_applied_quantity_transaction(record.get('FLOCK_TRANSACTION_ID'))
        record = self._normalize_date_fields("FLOCK_TRANSACTION", record)
        from data.validation import validate_flock_transaction, prepare_count_type
        from data.record_safety import read_record
        before = read_record(self, 'FLOCK_TRANSACTION', record['FLOCK_TRANSACTION_ID']) if record.get('FLOCK_TRANSACTION_ID') else None
        record = prepare_count_type(record, before)
        errors = validate_flock_transaction(self, record)
        if errors: raise RepositoryError(' '.join(errors))
        return self._upsert("FLOCK_TRANSACTION",record,_business=True)
    def delete_flock_transaction(self, value):
        self._guard_applied_quantity_transaction(value)
        return self._delete("FLOCK_TRANSACTION", "FLOCK_TRANSACTION_ID", value)

    def get_quota_registrations(self, account_id=None, status=None, quota_type=None, active_only=False, statuses=None):
        filters = [("ACCOUNT_ID", account_id), ("STATUS", status), ("QUOTA_TYPE", quota_type_filter(quota_type)), ("STATUS", statuses)]
        if not active_only: return self._filtered("QUOTA_REGISTRATION", filters)
        conditions, params = ["STATUS = %s", "(EFFECTIVE_DATE IS NULL OR EFFECTIVE_DATE <= CURRENT_DATE())", "(END_DATE IS NULL OR END_DATE >= CURRENT_DATE())"], ["Active"]
        for column, value in filters:
            if isinstance(value, (tuple, list)):
                conditions.append(f"{column} IN ({', '.join(['%s'] * len(value))})"); params.extend(value)
            elif value is not None: conditions.append(f"{column} = %s"); params.append(value)
        return self._query(f"SELECT * FROM {self._table('QUOTA_REGISTRATION')} WHERE " + " AND ".join(conditions), tuple(params))
    def get_quota_registration(self, value): return self._one("QUOTA_REGISTRATION", "QUOTA_ID", value)
    def upsert_quota_registration(self, record):
        record = self._normalize_date_fields("QUOTA_REGISTRATION", record)
        errors = validate_quota_registration(self, record)
        if errors: raise RepositoryError(" ".join(errors))
        return self._upsert("QUOTA_REGISTRATION",record,_business=True)
    def delete_quota_registration(self, value): return self._delete("QUOTA_REGISTRATION", "QUOTA_ID", value, (("QUOTA_TRANSACTION", "QUOTA_ID"), ("FLOCK", "QUOTA_ID")))

    def get_quota_transactions(self, account_id=None, quota_id=None, quota_type=None, transaction_type=None, date_from=None, date_to=None):
        join = f" JOIN {self._table('QUOTA_REGISTRATION')} qr ON qr.QUOTA_ID = qt.QUOTA_ID" if quota_type else ""
        conditions, params = [], []
        if account_id: conditions.append("(qt.OWNER_ACCOUNT_ID = %s OR qt.RELATED_ACCOUNT_ID = %s)"); params += [account_id, account_id]
        for column, operator, value in (("qt.QUOTA_ID", "=", quota_id), ("qt.TRANSACTION_TYPE", "=", transaction_type), ("qt.EFFECTIVE_DATE", ">=", date_from), ("qt.EFFECTIVE_DATE", "<=", date_to)):
            if value is not None: conditions.append(f"{column} {operator} %s"); params.append(value)
        if quota_type:
            aliases = quota_type_filter(quota_type)
            if isinstance(aliases, tuple):
                conditions.append(f"qr.QUOTA_TYPE IN ({', '.join(['%s'] * len(aliases))})"); params.extend(aliases)
            else:
                conditions.append('qr.QUOTA_TYPE = %s'); params.append(aliases)
        sql = f"SELECT qt.* FROM {self._table('QUOTA_TRANSACTION')} qt{join}"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        from data.quota_lease_adjustments import attach_adjustments
        return attach_adjustments(self, self._query(sql, tuple(params) if params else None))
    def upsert_quota_transaction(self, record):
        from data.quota_leases import is_lease
        from data.quota_lease_persistence import save_new_lease, reject_saved_lease
        if is_lease(record):return save_new_lease(self,record)
        reject_saved_lease(self,record.get('QUOTA_TRANSACTION_ID'))
        record = self._normalize_date_fields("QUOTA_TRANSACTION", record)
        if record.get("EFFECTIVE_DATE") is None:
            raise RepositoryError("Effective Date is required.")
        errors = validate_quota_transaction(self, record)
        if errors: raise RepositoryError(" ".join(errors))
        stored = dict(record); stored["OWNER_ACCOUNT_ID"] = self.get_quota_registration(record["QUOTA_ID"])["ACCOUNT_ID"]
        return self._upsert("QUOTA_TRANSACTION", stored)
    def get_quota_transaction(self, value): return self._one("QUOTA_TRANSACTION", "QUOTA_TRANSACTION_ID", value)
    def get_quota_summary(self, as_of_date, quota_type, account_id=None, status="Active"):
        aliases = quota_type_filter(quota_type)
        values = aliases if isinstance(aliases, tuple) else (aliases,)
        predicate = f"qr.QUOTA_TYPE IN ({', '.join(['%s'] * len(values))})" if len(values)>1 else 'qr.QUOTA_TYPE = %s'
        conditions = [predicate, "(qr.EFFECTIVE_DATE IS NULL OR qr.EFFECTIVE_DATE <= %s)", "(qr.END_DATE IS NULL OR qr.END_DATE >= %s)"]
        params = [*values, as_of_date, as_of_date]
        if account_id: conditions.append("qr.ACCOUNT_ID = %s"); params.append(account_id)
        if status: conditions.append("qr.STATUS = %s"); params.append(status)
        sql = f"""
WITH ranked_location AS (
  SELECT fl.*, ROW_NUMBER() OVER (
    PARTITION BY fl.ACCOUNT_ID
    ORDER BY IFF(fl.STATUS = 'Active', 0, 1), fl.FARM_LOCATION_ID
  ) AS LOCATION_RANK
  FROM {self._table('FARM_LOCATION')} fl
)
SELECT DISTINCT qr.QUOTA_ID, qr.ACCOUNT_ID,
       a.REGISTRATION_NUMBER, a.ORGANIZATION_NAME AS ACCOUNT_NAME,
       fl.ADDRESS_1 AS ADDRESS, fl.CITY, fl.PROVINCE, fl.POSTAL_CODE,
       COALESCE(fl.PHONE, a.CONTACT_PHONE) AS PHONE, a.FAX,
       a.PRODUCER_ROLE, CAST(NULL AS NUMBER(18,2)) AS ISSUANCE
FROM {self._table('QUOTA_REGISTRATION')} qr
JOIN {self._table('ACCOUNT')} a ON a.ACCOUNT_ID = qr.ACCOUNT_ID
LEFT JOIN ranked_location fl ON fl.ACCOUNT_ID = qr.ACCOUNT_ID AND fl.LOCATION_RANK = 1
WHERE {" AND ".join(conditions)}
ORDER BY ACCOUNT_NAME, REGISTRATION_NUMBER, QUOTA_ID
"""
        return self._query(sql, tuple(params))
    def delete_quota_transaction(self, value):
        from data.quota_lease_persistence import reject_saved_lease
        reject_saved_lease(self,value)
        return self._delete("QUOTA_TRANSACTION", "QUOTA_TRANSACTION_ID", value, (("QUOTA_TRANSACTION", "RELATED_TRANSACTION_ID"),))

    def get_quota_allocations(self, quota_type=None, province=None, statuses=None):
        return self._filtered(
            "QUOTA_ALLOCATION",
            (("QUOTA_TYPE", quota_type_filter(quota_type)), ("PROVINCE", province), ("STATUS", statuses)),
        )

    def get_salmonella_tests(self, account_id=None, facility_id=None, flock_id=None, permit_number=None, test_result=None, inspector=None, case_number=None, invoice_number=None, date_from=None, date_to=None):
        join = f" JOIN {self._table('FLOCK')} f ON f.FLOCK_ID = st.FLOCK_ID" if facility_id else ""
        conditions, params = [], []
        for column, value in (("st.ACCOUNT_ID", account_id), ("f.FACILITY_ID", facility_id), ("st.FLOCK_ID", flock_id), ("st.PERMIT_NUMBER", permit_number), ("st.TEST_RESULT", test_result), ("st.INSPECTOR", inspector), ("st.CASE_FILE_NUMBER", case_number), ("st.INVOICE_NUMBER", invoice_number)):
            if value: conditions.append(f"{column} = %s"); params.append(value)
        for operator, value in ((">=", date_from), ("<=", date_to)):
            if value is not None: conditions.append(f"st.TESTING_DATE {operator} %s"); params.append(value)
        sql = f"SELECT st.* FROM {self._table('SALMONELLA_TEST')} st{join}"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql, tuple(params) if params else None)
    def get_salmonella_test(self, value): return self._one("SALMONELLA_TEST", "SALMONELLA_TEST_ID", value)
    def upsert_salmonella_test(self, record):
        record = self._normalize_date_fields("SALMONELLA_TEST", record)
        errors = validate_salmonella_test(self, record)
        if errors: raise RepositoryError(" ".join(errors))
        return self._upsert("SALMONELLA_TEST",record,_business=True)
    def delete_salmonella_test(self, value): return self._delete("SALMONELLA_TEST", "SALMONELLA_TEST_ID", value, (("SALMONELLA_TEST_SAMPLE", "SALMONELLA_TEST_ID"),))
    def get_salmonella_test_samples(self, test_id=None): return self._filtered("SALMONELLA_TEST_SAMPLE", (("SALMONELLA_TEST_ID", test_id),))

    def _insert_batch(self, executor, import_id, record):
        values = {key: record[key] for key in IMPORT_BATCH_COLUMNS if key in record}; columns = ["IMPORT_ID", *values]
        sql = f"INSERT INTO {self._table('IMPORT_BATCH', self.schema_raw)} ({', '.join(columns)}, UPLOAD_TIMESTAMP, CREATED_AT, UPDATED_AT) VALUES ({', '.join(['%s'] * len(columns))}, {UTC_NOW_NTZ}, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})"
        affected = executor.execute(sql, (import_id, *values.values()))
        if affected == 0:
            raise RepositoryError("Snowflake did not create the Import Batch record.")

    def create_import_batch(self, record):
        import_id = record.get("IMPORT_ID") or str(uuid.uuid4())
        with self._executor().transaction() as tx: self._insert_batch(tx, import_id, record)
        return import_id
    def get_import_batches(self): return self._filtered("IMPORT_BATCH", (), self.schema_raw)
    def find_import_by_hash(self, file_hash): return self._one("IMPORT_BATCH", "FILE_HASH", file_hash, self.schema_raw) if file_hash else None

    def _insert_raw(self, executor, import_id, rows):
        sql = f"INSERT INTO {self._table('IMPORT_RAW_ROW', self.schema_raw)} (RAW_ROW_ID, IMPORT_ID, SOURCE_ROW_NUMBER, RAW_DATA, VALIDATION_STATUS, MATCH_STATUS, VALIDATION_MESSAGES, SOURCE_FILE_ID, TARGET_ENTITY, TARGET_ID, CREATED_AT, UPDATED_AT) SELECT %s, %s, %s, PARSE_JSON(%s), %s, %s, PARSE_JSON(%s), %s, %s, %s, {UTC_NOW_NTZ}, {UTC_NOW_NTZ}"
        params = [(row.get("RAW_ROW_ID") or str(uuid.uuid4()), import_id, row.get("SOURCE_ROW_NUMBER", index), evidence_json(row.get("RAW_DATA", row.get("ROW_DATA", row))), row.get("VALIDATION_STATUS", "PENDING"), row.get("MATCH_STATUS", "UNMATCHED"), evidence_json(row.get("VALIDATION_MESSAGES", row.get("MESSAGES", []))), row.get("SOURCE_FILE_ID"),row.get("TARGET_ENTITY"),row.get("TARGET_ID")) for index, row in enumerate(rows, 1)]
        return executor.executemany(sql, params) if params else 0
    def insert_raw_rows(self, import_id, rows):
        with self._executor().transaction() as tx: return self._insert_raw(tx, import_id, rows)
    def get_raw_rows(self, import_id): return self._query(f"SELECT * FROM {self._table('IMPORT_RAW_ROW', self.schema_raw)} WHERE IMPORT_ID = %s ORDER BY SOURCE_ROW_NUMBER", (import_id,))

    def find_migration_by_hash(self, package_hash):
        return self._one("MIGRATION_BATCH", "PACKAGE_HASH", package_hash, self.schema_raw) if package_hash else None

    def get_migration_batches(self):
        return self._query(f"SELECT * FROM {self._table('MIGRATION_BATCH', self.schema_raw)} ORDER BY CREATED_AT DESC")

    def get_migration_raw_rows(self, batch_id):
        return self._query(
            f"SELECT * FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s ORDER BY SOURCE_ENTITY, SOURCE_ROW_NUMBER",
            (batch_id,),
        )

    def get_migration_reconciliation(self, batch_id):
        from data.migration import migration_reconciliation_counts
        return migration_reconciliation_counts(self._query(
            f"SELECT * FROM {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s ORDER BY SOURCE_ENTITY",
            (batch_id,),
        ))

    def get_migration_commit_errors(self, batch_id):
        return self._query(
            "SELECT CREATED_AT, SOURCE_ENTITY, FIELD_NAME, ERROR_MESSAGE "
            f"FROM {self._table('MIGRATION_ERROR', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND ERROR_CATEGORY = %s "
            "ORDER BY CREATED_AT DESC",
            (batch_id, "COMMIT"),
        )

    def stage_migration_file(self, batch_id, filename, content):
        from data.migration import migration_stage_path
        path = migration_stage_path(batch_id, filename)
        self._executor().put_stream(io.BytesIO(bytes(content)), path)
        return path

    def prepare_migration_batch(self, batch, files, raw_rows):
        from data.migration_identity import scoped_raw_rows
        batch_id = batch["MIGRATION_BATCH_ID"]
        raw_rows = scoped_raw_rows(batch_id, raw_rows, allow_unassigned=True)
        with self._executor().transaction() as tx:
            if batch.get("PACKAGE_HASH"):
                existing = tx.query(
                    f"SELECT MIGRATION_BATCH_ID FROM {self._table('MIGRATION_BATCH', self.schema_raw)} WHERE PACKAGE_HASH = %s LIMIT 1",
                    (batch["PACKAGE_HASH"],),
                )
                if not existing.empty:
                    raise RepositoryError("This exact migration package has already been prepared.")
            tx.execute(
                f"INSERT INTO {self._table('MIGRATION_BATCH', self.schema_raw)} "
                f"(MIGRATION_BATCH_ID, PACKAGE_HASH, SCHEMA_VERSION, STATUS, SOURCE_FILE_COUNT, SOURCE_ROW_COUNT, READY_ROW_COUNT, REJECTED_ROW_COUNT, CREATED_BY, CREATED_AT, UPDATED_AT) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})",
                (batch_id, batch.get("PACKAGE_HASH"), batch.get("SCHEMA_VERSION"), batch.get("STATUS", "READY"),
                 len(files), len(raw_rows), sum(r.get("VALIDATION_STATUS") == "READY" for r in raw_rows),
                 sum(r.get("VALIDATION_STATUS") == "REJECTED" for r in raw_rows), batch.get("CREATED_BY")),
            )
            file_sql = (
                f"INSERT INTO {self._table('MIGRATION_FILE', self.schema_raw)} "
                f"(MIGRATION_FILE_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, FILE_HASH, FILE_SIZE_BYTES, SOURCE_ROW_COUNT, STAGE_PATH, CREATED_AT) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ})"
            )
            tx.executemany(file_sql, [(
                str(uuid.uuid4()), batch_id, row["SOURCE_FILENAME"], row["SOURCE_ENTITY"], row["FILE_HASH"],
                row.get("FILE_SIZE_BYTES"), row.get("SOURCE_ROW_COUNT"), row.get("STAGE_PATH"),
            ) for row in files])
            raw_sql = (
                f"INSERT INTO {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
                f"(MIGRATION_RAW_ROW_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, SOURCE_ID, TARGET_ID, RAW_DATA, NORMALIZED_DATA, VALIDATION_STATUS, MATCH_STATUS, VALIDATION_MESSAGES, CREATED_AT, UPDATED_AT) "
                f"SELECT %s, %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), PARSE_JSON(%s), %s, %s, PARSE_JSON(%s), {UTC_NOW_NTZ}, {UTC_NOW_NTZ}"
            )
            tx.executemany(raw_sql, [(
                row["MIGRATION_RAW_ROW_ID"], batch_id, row["SOURCE_FILENAME"], row["SOURCE_ENTITY"],
                row["SOURCE_ROW_NUMBER"],
                normalize_migration_identifier_bind(row.get("SOURCE_ID")),
                normalize_migration_identifier_bind(row.get("TARGET_ID")),
                json.dumps(row.get("RAW_DATA"), default=str), json.dumps(row.get("NORMALIZED_DATA"), default=str),
                row["VALIDATION_STATUS"], row.get("MATCH_STATUS"), json.dumps(row.get("VALIDATION_MESSAGES", []), default=str),
            ) for row in raw_rows])
            reconciliation = {}
            error_rows = []
            for row in raw_rows:
                entity = row["SOURCE_ENTITY"]
                counts = reconciliation.setdefault(entity, {"source": 0, "ready": 0, "rejected": 0})
                counts["source"] += 1
                if row["VALIDATION_STATUS"] == "READY":
                    counts["ready"] += 1
                elif row["VALIDATION_STATUS"] == "REJECTED":
                    counts["rejected"] += 1
                for message in row.get("VALIDATION_MESSAGES", []):
                    field = str(message).split(" ", 1)[0].rstrip(".")
                    error_rows.append((
                        str(uuid.uuid4()), batch_id, row["SOURCE_FILENAME"], entity,
                        row["SOURCE_ROW_NUMBER"], field, str(message),
                        "EXCLUDED_BY_CONTRACT" if row["VALIDATION_STATUS"] == "EXCLUDED" else "VALIDATION",
                    ))
            if error_rows:
                tx.executemany(
                    f"INSERT INTO {self._table('MIGRATION_ERROR', self.schema_raw)} "
                    "(MIGRATION_ERROR_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, "
                    "SOURCE_ROW_NUMBER, FIELD_NAME, ERROR_MESSAGE, ERROR_CATEGORY, CREATED_AT) "
                    f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ})",
                    error_rows,
                )
            tx.executemany(
                f"INSERT INTO {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
                "(MIGRATION_RECONCILIATION_ID, MIGRATION_BATCH_ID, SOURCE_ENTITY, SOURCE_ROWS, "
                "READY_ROWS, REJECTED_ROWS, INSERTED_ROWS, CREATED_AT, UPDATED_AT) "
                f"VALUES (%s, %s, %s, %s, %s, %s, 0, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})",
                [
                    (str(uuid.uuid4()), batch_id, entity, values["source"], values["ready"], values["rejected"])
                    for entity, values in reconciliation.items()
                ],
            )
            map_sql = (
                f"INSERT INTO {self._table('MIGRATION_ID_MAP', self.schema_raw)} "
                f"(MIGRATION_ID_MAP_ID, MIGRATION_BATCH_ID, SOURCE_ENTITY, SOURCE_ID, TARGET_ID, STATUS, MIGRATION_RAW_ROW_ID, CREATED_AT, UPDATED_AT) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})"
            )
            ready = [row for row in raw_rows if row["VALIDATION_STATUS"] == "READY" and row.get("TARGET_ID")]
            tx.executemany(map_sql, [(
                str(uuid.uuid4()), batch_id, row["SOURCE_ENTITY"],
                normalize_migration_identifier_bind(row.get("SOURCE_ID")),
                normalize_migration_identifier_bind(row["TARGET_ID"]), "READY", row["MIGRATION_RAW_ROW_ID"],
            ) for row in ready])
        return batch_id

    @staticmethod
    def _frame_records(frame: pd.DataFrame) -> list[dict]:
        return [
            {str(key).upper(): value for key, value in row.items()}
            for row in frame.to_dict("records")
        ]

    def _migration_retry_status(self, batch_id, executor=None):
        from data.migration import load_mapping_for_version

        query = executor or self._executor()
        batch_frame = query.query(
            f"SELECT * FROM {self._table('MIGRATION_BATCH', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s LIMIT 1",
            (batch_id,),
        )
        if batch_frame.empty:
            return {
                "batch_id": batch_id, "status": "MISSING", "complete": False,
                "retryable": False, "issues": ["Migration batch was not found."],
                "missing_files": [],
            }
        batch = self._frame_records(batch_frame)[0]
        contract = load_mapping_for_version(batch.get("SCHEMA_VERSION"))
        expected_files = {
            spec["filename"]: entity for entity, spec in contract["entities"].items()
        }
        file_rows = self._frame_records(query.query(
            f"SELECT SOURCE_FILENAME, SOURCE_ENTITY, FILE_HASH, SOURCE_ROW_COUNT, STAGE_PATH "
            f"FROM {self._table('MIGRATION_FILE', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
            (batch_id,),
        ))
        raw_summary = self._frame_records(query.query(
            "SELECT SOURCE_ENTITY, SOURCE_FILENAME, COUNT(*) AS SOURCE_ROWS, "
            "COALESCE(COUNT_IF(VALIDATION_STATUS = 'READY'), 0) AS READY_ROWS, "
            "COALESCE(COUNT_IF(VALIDATION_STATUS = 'REJECTED'), 0) AS REJECTED_ROWS, "
            "COALESCE(COUNT_IF(VALIDATION_STATUS = 'EXCLUDED'), 0) AS EXCLUDED_ROWS "
            f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s GROUP BY SOURCE_ENTITY, SOURCE_FILENAME",
            (batch_id,),
        ))
        reconciliation = self._frame_records(query.query(
            "SELECT SOURCE_ENTITY, SOURCE_ROWS, READY_ROWS, REJECTED_ROWS, INSERTED_ROWS "
            f"FROM {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s",
            (batch_id,),
        ))
        missing_maps = query.query(
            "SELECT COUNT(*) AS MISSING_COUNT FROM ("
            "SELECT MIGRATION_RAW_ROW_ID, SOURCE_ENTITY, SOURCE_ID, TARGET_ID "
            f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = 'READY' AND TARGET_ID IS NOT NULL"
            ") expected LEFT JOIN "
            f"{self._table('MIGRATION_ID_MAP', self.schema_raw)} mapped "
            "ON mapped.MIGRATION_BATCH_ID = %s AND mapped.SOURCE_ENTITY = expected.SOURCE_ENTITY "
            "AND mapped.MIGRATION_RAW_ROW_ID = expected.MIGRATION_RAW_ROW_ID "
            "AND mapped.SOURCE_ID IS NOT DISTINCT FROM expected.SOURCE_ID AND mapped.TARGET_ID = expected.TARGET_ID "
            "WHERE mapped.MIGRATION_ID_MAP_ID IS NULL",
            (batch_id, batch_id),
        )
        orphan_maps = query.query(
            "SELECT COUNT(*) AS ORPHAN_COUNT FROM "
            f"{self._table('MIGRATION_ID_MAP', self.schema_raw)} mapped LEFT JOIN ("
            "SELECT MIGRATION_RAW_ROW_ID, SOURCE_ENTITY, SOURCE_ID, TARGET_ID "
            f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = 'READY' AND TARGET_ID IS NOT NULL"
            ") expected ON mapped.SOURCE_ENTITY = expected.SOURCE_ENTITY "
            "AND mapped.MIGRATION_RAW_ROW_ID = expected.MIGRATION_RAW_ROW_ID "
            "AND mapped.SOURCE_ID IS NOT DISTINCT FROM expected.SOURCE_ID AND mapped.TARGET_ID = expected.TARGET_ID "
            "WHERE mapped.MIGRATION_BATCH_ID = %s AND expected.SOURCE_ENTITY IS NULL",
            (batch_id, batch_id),
        )
        missing_errors = query.query(
            "SELECT COUNT(*) AS MISSING_COUNT FROM ("
            "SELECT DISTINCT SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER "
            f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = 'REJECTED'"
            ") rejected LEFT JOIN "
            f"{self._table('MIGRATION_ERROR', self.schema_raw)} errors "
            "ON errors.MIGRATION_BATCH_ID = %s "
            "AND errors.SOURCE_FILENAME = rejected.SOURCE_FILENAME "
            "AND errors.SOURCE_ENTITY = rejected.SOURCE_ENTITY "
            "AND errors.SOURCE_ROW_NUMBER = rejected.SOURCE_ROW_NUMBER "
            "WHERE errors.MIGRATION_ERROR_ID IS NULL",
            (batch_id, batch_id),
        )

        issues: list[str] = []
        file_names = [str(row.get("SOURCE_FILENAME")) for row in file_rows]
        missing_files = sorted(set(expected_files) - set(file_names))
        unexpected_files = sorted(set(file_names) - set(expected_files))
        if missing_files:
            issues.append("Missing migration files: " + ", ".join(missing_files) + ".")
        if unexpected_files:
            issues.append("Unexpected migration files: " + ", ".join(unexpected_files) + ".")
        if len(file_names) != len(set(file_names)):
            issues.append("Duplicate migration file metadata is present.")
        if any(not str(row.get("STAGE_PATH") or "").strip() for row in file_rows):
            issues.append("One or more migration files are missing their preserved stage path.")

        summary_by_entity = {
            str(row.get("SOURCE_ENTITY")): row for row in raw_summary
        }
        source_rows = sum(int(row.get("SOURCE_ROWS") or 0) for row in raw_summary)
        ready_rows = sum(int(row.get("READY_ROWS") or 0) for row in raw_summary)
        rejected_rows = sum(int(row.get("REJECTED_ROWS") or 0) for row in raw_summary)
        for field, actual in (
            ("SOURCE_ROW_COUNT", source_rows),
            ("READY_ROW_COUNT", ready_rows),
            ("REJECTED_ROW_COUNT", rejected_rows),
        ):
            if int(batch.get(field) or 0) != actual:
                issues.append(f"{field} does not match the saved RAW rows.")
        if int(batch.get("SOURCE_FILE_COUNT") or 0) != len(expected_files):
            issues.append("SOURCE_FILE_COUNT does not match the migration contract.")

        reconciliation_by_entity = {
            str(row.get("SOURCE_ENTITY")): row for row in reconciliation
        }
        for entity, spec in contract["entities"].items():
            summary = summary_by_entity.get(entity, {})
            expected = (
                int(summary.get("SOURCE_ROWS") or 0),
                int(summary.get("READY_ROWS") or 0),
                int(summary.get("REJECTED_ROWS") or 0),
            )
            if summary and str(summary.get("SOURCE_FILENAME")) != spec["filename"]:
                issues.append(f"RAW rows for {entity} use an unexpected source filename.")
            file_matches = [row for row in file_rows if row.get("SOURCE_FILENAME") == spec["filename"]]
            if file_matches and (
                str(file_matches[0].get("SOURCE_ENTITY")) != entity
                or int(file_matches[0].get("SOURCE_ROW_COUNT") or 0) != expected[0]
            ):
                issues.append(f"{spec['filename']} metadata does not match its RAW rows.")
            saved = reconciliation_by_entity.get(entity)
            if not saved:
                issues.append(f"Missing reconciliation for {entity}.")
            elif tuple(int(saved.get(field) or 0) for field in ("SOURCE_ROWS", "READY_ROWS", "REJECTED_ROWS")) != expected:
                issues.append(f"Reconciliation does not match RAW rows for {entity}.")
        unexpected_entities = sorted(set(summary_by_entity) - set(contract["entities"]))
        if unexpected_entities:
            issues.append("Unexpected RAW entities: " + ", ".join(unexpected_entities) + ".")

        def scalar(frame, column):
            if frame.empty:
                return 0
            values = {str(key).upper(): value for key, value in frame.iloc[0].to_dict().items()}
            return int(values.get(column) or 0)

        if scalar(missing_maps, "MISSING_COUNT"):
            issues.append("One or more Ready RAW rows are missing ID mappings.")
        if scalar(orphan_maps, "ORPHAN_COUNT"):
            issues.append("One or more ID mappings do not match the saved RAW rows.")
        if scalar(missing_errors, "MISSING_COUNT"):
            issues.append("One or more rejected RAW rows are missing error details.")

        status = str(batch.get("STATUS") or "").upper()
        complete = not issues
        return {
            "batch_id": batch_id, "status": status, "complete": complete,
            "retryable": status == "FAILED" and complete, "issues": issues,
            "missing_files": missing_files, "source_rows": source_rows,
            "ready_rows": ready_rows, "rejected_rows": rejected_rows,
            "excluded_rows": sum(int(row.get("EXCLUDED_ROWS") or 0) for row in raw_summary),
        }

    def get_migration_retry_status(self, batch_id):
        return self._migration_retry_status(batch_id)

    def repair_migration_batch(self, batch, files, raw_rows):
        from data.migration_identity import scoped_raw_rows
        raw_rows = scoped_raw_rows(batch["MIGRATION_BATCH_ID"], raw_rows, allow_unassigned=True)
        from data.migration import load_mapping_for_version

        batch_id = batch["MIGRATION_BATCH_ID"]
        with self._executor().transaction() as tx:
            batch_frame = tx.query(
                f"SELECT * FROM {self._table('MIGRATION_BATCH', self.schema_raw)} "
                "WHERE MIGRATION_BATCH_ID = %s LIMIT 1",
                (batch_id,),
            )
            if batch_frame.empty:
                raise RepositoryError("Migration batch was not found.")
            stored = self._frame_records(batch_frame)[0]
            if str(stored.get("STATUS") or "").upper() != "FAILED":
                raise RepositoryError("Only a failed migration batch can be repaired for retry.")
            if stored.get("PACKAGE_HASH") != batch.get("PACKAGE_HASH") or stored.get("SCHEMA_VERSION") != batch.get("SCHEMA_VERSION"):
                raise RepositoryError("The uploaded package does not match the failed migration batch.")
            contract = load_mapping_for_version(stored.get("SCHEMA_VERSION"))
            expected_names = {spec["filename"] for spec in contract["entities"].values()}
            if {row["SOURCE_FILENAME"] for row in files} != expected_names:
                raise RepositoryError("Repair requires the same complete historical migration package.")

            existing_files = {
                row["SOURCE_FILENAME"]: row for row in self._frame_records(tx.query(
                    "SELECT SOURCE_FILENAME, SOURCE_ENTITY, FILE_HASH, SOURCE_ROW_COUNT, STAGE_PATH "
                    f"FROM {self._table('MIGRATION_FILE', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
                    (batch_id,),
                ))
            }
            missing_file_rows = []
            for row in files:
                current = existing_files.get(row["SOURCE_FILENAME"])
                if current and (
                    current.get("SOURCE_ENTITY") != row.get("SOURCE_ENTITY")
                    or current.get("FILE_HASH") != row.get("FILE_HASH")
                    or int(current.get("SOURCE_ROW_COUNT") or 0) != int(row.get("SOURCE_ROW_COUNT") or 0)
                ):
                    raise RepositoryError(f"Saved metadata conflicts with {row['SOURCE_FILENAME']}.")
                if not current:
                    if not row.get("STAGE_PATH"):
                        raise RepositoryError(f"{row['SOURCE_FILENAME']} must be staged before repair.")
                    missing_file_rows.append((
                        str(uuid.uuid4()), batch_id, row["SOURCE_FILENAME"], row["SOURCE_ENTITY"],
                        row["FILE_HASH"], row.get("FILE_SIZE_BYTES"), row.get("SOURCE_ROW_COUNT"),
                        row.get("STAGE_PATH"),
                    ))
            if missing_file_rows:
                tx.executemany(
                    f"INSERT INTO {self._table('MIGRATION_FILE', self.schema_raw)} "
                    "(MIGRATION_FILE_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, FILE_HASH, "
                    f"FILE_SIZE_BYTES, SOURCE_ROW_COUNT, STAGE_PATH, CREATED_AT) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ})",
                    missing_file_rows,
                )

            existing_raw = {
                row["MIGRATION_RAW_ROW_ID"]: row for row in self._frame_records(tx.query(
                    "SELECT MIGRATION_RAW_ROW_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, "
                    "SOURCE_ID, TARGET_ID, RAW_DATA, NORMALIZED_DATA, VALIDATION_STATUS, MATCH_STATUS, VALIDATION_MESSAGES "
                    f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
                    (batch_id,),
                ))
            }

            def canonical(value):
                if value is None or _is_missing_bind(value):
                    return None
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except (TypeError, ValueError):
                        pass
                return json.dumps(value, sort_keys=True, default=str)

            missing_raw = []
            for row in raw_rows:
                source_id = normalize_migration_identifier_bind(row.get("SOURCE_ID"))
                target_id = normalize_migration_identifier_bind(row.get("TARGET_ID"))
                current = existing_raw.get(row["MIGRATION_RAW_ROW_ID"])
                if current:
                    expected = {
                        "SOURCE_FILENAME": row["SOURCE_FILENAME"], "SOURCE_ENTITY": row["SOURCE_ENTITY"],
                        "SOURCE_ROW_NUMBER": row["SOURCE_ROW_NUMBER"], "SOURCE_ID": source_id,
                        "TARGET_ID": target_id, "VALIDATION_STATUS": row["VALIDATION_STATUS"],
                        "MATCH_STATUS": row.get("MATCH_STATUS"),
                    }
                    if any(str(current.get(field)) != str(value) for field, value in expected.items()):
                        raise RepositoryError("Saved RAW metadata conflicts with the uploaded migration package.")
                    for field in ("RAW_DATA", "NORMALIZED_DATA", "VALIDATION_MESSAGES"):
                        if canonical(current.get(field)) != canonical(row.get(field)):
                            raise RepositoryError("Saved RAW values conflict with the uploaded migration package.")
                    continue
                missing_raw.append((
                    row["MIGRATION_RAW_ROW_ID"], batch_id, row["SOURCE_FILENAME"], row["SOURCE_ENTITY"],
                    row["SOURCE_ROW_NUMBER"], source_id, target_id,
                    json.dumps(row.get("RAW_DATA"), default=str),
                    json.dumps(row.get("NORMALIZED_DATA"), default=str), row["VALIDATION_STATUS"],
                    row.get("MATCH_STATUS"), json.dumps(row.get("VALIDATION_MESSAGES", []), default=str),
                ))
            if missing_raw:
                tx.executemany(
                    f"INSERT INTO {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
                    "(MIGRATION_RAW_ROW_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, "
                    "SOURCE_ID, TARGET_ID, RAW_DATA, NORMALIZED_DATA, VALIDATION_STATUS, MATCH_STATUS, "
                    f"VALIDATION_MESSAGES, CREATED_AT, UPDATED_AT) SELECT %s, %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), PARSE_JSON(%s), %s, %s, PARSE_JSON(%s), {UTC_NOW_NTZ}, {UTC_NOW_NTZ}",
                    missing_raw,
                )

            existing_maps = {
                str(row["MIGRATION_RAW_ROW_ID"])
                for row in self._frame_records(tx.query(
                    "SELECT MIGRATION_RAW_ROW_ID, SOURCE_ENTITY, SOURCE_ID, TARGET_ID "
                    f"FROM {self._table('MIGRATION_ID_MAP', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
                    (batch_id,),
                ))
            }
            missing_maps = []
            for row in raw_rows:
                if row.get("VALIDATION_STATUS") != "READY" or row.get("TARGET_ID") is None:
                    continue
                source_id = normalize_migration_identifier_bind(row.get("SOURCE_ID"))
                target_id = normalize_migration_identifier_bind(row.get("TARGET_ID"))
                pair = str(row["MIGRATION_RAW_ROW_ID"])
                if pair not in existing_maps:
                    missing_maps.append((
                        str(uuid.uuid4()), batch_id, row["SOURCE_ENTITY"], source_id, target_id, "READY", pair,
                    ))
                    existing_maps.add(pair)
            if missing_maps:
                tx.executemany(
                    f"INSERT INTO {self._table('MIGRATION_ID_MAP', self.schema_raw)} "
                    "(MIGRATION_ID_MAP_ID, MIGRATION_BATCH_ID, SOURCE_ENTITY, SOURCE_ID, TARGET_ID, STATUS, MIGRATION_RAW_ROW_ID, CREATED_AT, UPDATED_AT) "
                    f"VALUES (%s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})",
                    missing_maps,
                )

            existing_errors = {
                (row.get("SOURCE_FILENAME"), row.get("SOURCE_ENTITY"), int(row.get("SOURCE_ROW_NUMBER")), row.get("ERROR_MESSAGE"))
                for row in self._frame_records(tx.query(
                    "SELECT SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, ERROR_MESSAGE "
                    f"FROM {self._table('MIGRATION_ERROR', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
                    (batch_id,),
                ))
            }
            missing_errors = []
            for row in raw_rows:
                for message in row.get("VALIDATION_MESSAGES", []):
                    key = (row["SOURCE_FILENAME"], row["SOURCE_ENTITY"], int(row["SOURCE_ROW_NUMBER"]), str(message))
                    if key not in existing_errors:
                        missing_errors.append((
                            str(uuid.uuid4()), batch_id, row["SOURCE_FILENAME"], row["SOURCE_ENTITY"],
                            row["SOURCE_ROW_NUMBER"], str(message).split(" ", 1)[0].rstrip("."), str(message),
                            "EXCLUDED_BY_CONTRACT" if row["VALIDATION_STATUS"] == "EXCLUDED" else "VALIDATION",
                        ))
                        existing_errors.add(key)
            if missing_errors:
                tx.executemany(
                    f"INSERT INTO {self._table('MIGRATION_ERROR', self.schema_raw)} "
                    "(MIGRATION_ERROR_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, "
                    f"FIELD_NAME, ERROR_MESSAGE, ERROR_CATEGORY, CREATED_AT) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW_NTZ})",
                    missing_errors,
                )

            reconciliation = {
                row["SOURCE_ENTITY"]: row for row in self._frame_records(tx.query(
                    "SELECT SOURCE_ENTITY, SOURCE_ROWS, READY_ROWS, REJECTED_ROWS "
                    f"FROM {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s",
                    (batch_id,),
                ))
            }
            for entity in contract["entity_order"]:
                entity_rows = [row for row in raw_rows if row["SOURCE_ENTITY"] == entity]
                values = (
                    len(entity_rows),
                    sum(row["VALIDATION_STATUS"] == "READY" for row in entity_rows),
                    sum(row["VALIDATION_STATUS"] == "REJECTED" for row in entity_rows),
                )
                if entity in reconciliation:
                    tx.execute(
                        f"UPDATE {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
                        f"SET SOURCE_ROWS = %s, READY_ROWS = %s, REJECTED_ROWS = %s, UPDATED_AT = {UTC_NOW_NTZ} "
                        "WHERE MIGRATION_BATCH_ID = %s AND SOURCE_ENTITY = %s",
                        (*values, batch_id, entity),
                    )
                else:
                    tx.execute(
                        f"INSERT INTO {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
                        "(MIGRATION_RECONCILIATION_ID, MIGRATION_BATCH_ID, SOURCE_ENTITY, SOURCE_ROWS, READY_ROWS, "
                        f"REJECTED_ROWS, INSERTED_ROWS, CREATED_AT, UPDATED_AT) VALUES (%s, %s, %s, %s, %s, %s, 0, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})",
                        (str(uuid.uuid4()), batch_id, entity, *values),
                    )
            tx.execute(
                f"UPDATE {self._table('MIGRATION_BATCH', self.schema_raw)} SET UPDATED_AT = {UTC_NOW_NTZ} "
                "WHERE MIGRATION_BATCH_ID = %s AND STATUS = %s",
                (batch_id, "FAILED"),
            )
            status = self._migration_retry_status(batch_id, tx)
            if not status["complete"]:
                raise RepositoryError("The failed migration batch is still incomplete: " + " ".join(status["issues"]))
        return batch_id

    @staticmethod
    def _variant_dict(value):
        if isinstance(value, dict):
            return dict(value)
        if value is None:
            return None
        parsed = json.loads(value) if isinstance(value, str) else dict(value)
        if parsed is None:
            return None
        if not isinstance(parsed, dict):
            raise RepositoryError("Persisted migration normalized data must be a JSON object.")
        return parsed

    @classmethod
    def _migration_entity_records(cls, rows, entity, spec):
        records = []
        allows_lineage_only_rows = bool(spec.get("deduplicate_by"))
        for row in rows:
            if row.get("SOURCE_ENTITY") != entity:
                continue
            normalized = cls._variant_dict(row.get("NORMALIZED_DATA"))
            if normalized is None:
                if allows_lineage_only_rows:
                    continue
                raise MigrationDataError(
                    entity,
                    "NORMALIZE",
                    row.get("SOURCE_ROW_NUMBER") or 0,
                    "a Ready lineage row has no normalized object.",
                )
            records.append(normalized)
        return records

    def _insert_migration_core(self, tx, table, records, schema=None, *, require_insert_count=False):
        key, allowed_text = MODEL[table]
        allowed = allowed_text.split()
        normalized = [
            self._normalize_date_fields(table, self._variant_dict(record))
            for record in records if record is not None
        ]
        if not normalized: return 0
        target = self._table(table, schema)
        existing_frame = tx.query(f"SELECT {key} FROM {target}")
        existing_ids = set(existing_frame[key].astype(str)) if key in existing_frame else set()
        normalized = [row for row in normalized if str(row.get(key)) not in existing_ids]
        if not normalized: return 0
        columns = [key, *allowed]
        sql = (
            f"INSERT INTO {target} ({', '.join(columns)}, CREATED_AT, UPDATED_AT) "
            f"SELECT {', '.join(['%s'] * len(columns))}, {UTC_NOW_NTZ}, {UTC_NOW_NTZ} "
            f"WHERE NOT EXISTS (SELECT 1 FROM {target} WHERE {key} = %s)"
        )
        params = [tuple([row.get(key), *[row.get(column) for column in allowed], row.get(key)]) for row in normalized]
        affected = tx.executemany(sql, params)
        if require_insert_count and affected != len(params):
            raise ConcurrencyError('Target identity changed during correction commit; the transaction must roll back.')
        return len(params)

    def commit_migration_batch(self, batch_id):
        from data.migration import load_mapping_for_version, normalize_production_period_fields
        batch = self._one("MIGRATION_BATCH", "MIGRATION_BATCH_ID", batch_id, self.schema_raw)
        if not batch: raise RepositoryError("Migration batch was not found.")
        if str(batch.get("STATUS", "")).upper() == "COMMITTED":
            return {"batch_id": batch_id, "counts": {}, "idempotent": True}
        retry_status = self.get_migration_retry_status(batch_id)
        if not retry_status["complete"]:
            raise RepositoryError("Migration batch is incomplete: " + " ".join(retry_status["issues"]))
        if str(batch.get("STATUS", "")).upper() not in {"READY", "PARTIAL", "FAILED"}:
            raise RepositoryError("Migration batch status is not eligible for commit.")
        try:
            counts = {}
            with self._continuity_transaction() as tx:
                rows = tx.query(
                    f"SELECT SOURCE_ENTITY, SOURCE_ROW_NUMBER, NORMALIZED_DATA FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = %s ORDER BY SOURCE_ENTITY, SOURCE_ROW_NUMBER",
                    (batch_id, "READY"),
                )
                contract = load_mapping_for_version(batch.get("SCHEMA_VERSION"))
                saved_rows = rows.to_dict("records")
                for entity in contract["entity_order"]:
                    records = self._migration_entity_records(
                        saved_rows,
                        entity,
                        contract["entities"][entity],
                    )
                    from data.archive_scope import reject_archived_import
                    reject_archived_import(self,records)
                    if entity == "PRODUCTION_RECORD":
                        existing_batch = tx.query(f"SELECT IMPORT_ID FROM {self._table('IMPORT_BATCH', self.schema_raw)} WHERE IMPORT_ID = %s", (batch_id,))
                        if existing_batch.empty:
                            self._insert_batch(tx, batch_id, {"FILENAME": "EIMS migration", "SOURCE": "EIMS_MIGRATION", "STATUS": "Validated", "SOURCE_RECORD_COUNT": len(records)})
                        production_records = [
                            normalize_production_period_fields(record)
                            for record in records
                        ]
                        existing = tx.query(f"SELECT PRODUCTION_ID FROM {self._table('PRODUCTION_RECORD')}")
                        existing_ids = set(existing["PRODUCTION_ID"].astype(str)) if "PRODUCTION_ID" in existing else set()
                        pending = [record for record in production_records if str(record.get("PRODUCTION_ID")) not in existing_ids]
                        counts[entity] = self._insert_production(tx, pending, batch_id)
                    else:
                        counts[entity] = self._insert_migration_core(tx, entity, records)
                    tx.execute(
                        f"UPDATE {self._table('MIGRATION_RECONCILIATION', self.schema_raw)} "
                        f"SET INSERTED_ROWS = %s, UPDATED_AT = {UTC_NOW_NTZ} "
                        "WHERE MIGRATION_BATCH_ID = %s AND SOURCE_ENTITY = %s",
                        (counts[entity], batch_id, entity),
                    )
                tx.execute(f"UPDATE {self._table('MIGRATION_ID_MAP', self.schema_raw)} SET STATUS = %s, UPDATED_AT = {UTC_NOW_NTZ} WHERE MIGRATION_BATCH_ID = %s", ("COMMITTED", batch_id))
                tx.execute(f"UPDATE {self._table('MIGRATION_BATCH', self.schema_raw)} SET STATUS = %s, COMMITTED_AT = {UTC_NOW_NTZ}, UPDATED_AT = {UTC_NOW_NTZ} WHERE MIGRATION_BATCH_ID = %s", ("COMMITTED", batch_id))
            return {"batch_id": batch_id, "counts": counts, "idempotent": False}
        except Exception as primary:
            try:
                entity, operation, message = migration_commit_failure_details(primary)
                with self._executor().transaction() as tx:
                    tx.execute(f"UPDATE {self._table('MIGRATION_BATCH', self.schema_raw)} SET STATUS = %s, COMMITTED_AT = NULL, UPDATED_AT = {UTC_NOW_NTZ} WHERE MIGRATION_BATCH_ID = %s", ("FAILED", batch_id))
                    tx.execute(
                        f"INSERT INTO {self._table('MIGRATION_ERROR', self.schema_raw)} "
                        "(MIGRATION_ERROR_ID, MIGRATION_BATCH_ID, SOURCE_FILENAME, SOURCE_ENTITY, "
                        "SOURCE_ROW_NUMBER, FIELD_NAME, ERROR_CATEGORY, ERROR_MESSAGE, CREATED_AT) "
                        f"VALUES (%s, %s, %s, %s, 0, %s, %s, %s, {UTC_NOW_NTZ})",
                        (
                            str(uuid.uuid4()), batch_id, "__MIGRATION_COMMIT__", entity,
                            operation, "COMMIT", message,
                        ),
                    )
            except Exception:
                if hasattr(primary, "add_note"):
                    primary.add_note(
                        "The migration failure-status/error update also failed; the original operation error is preserved."
                    )
            raise

    def _historical_correction_context(self):
        key_fields = {
            "ACCOUNT": "ACCOUNT_ID",
            "FACILITY": "FACILITY_ID",
            "FLOCK": "FLOCK_ID",
            "FLOCK_TRANSACTION": "FLOCK_TRANSACTION_ID",
            "QUOTA_REGISTRATION": "QUOTA_ID",
            "QUOTA_TRANSACTION": "QUOTA_TRANSACTION_ID",
            "SALMONELLA_TEST": "SALMONELLA_TEST_ID",
        }
        existing_ids = {}
        for entity, key in key_fields.items():
            frame = self._query(f"SELECT {key} FROM {self._table(entity)}")
            existing_ids[entity] = set(frame[key].dropna().astype(str)) if key in frame else set()
        quotas = self._query(
            f"SELECT QUOTA_ID, ACCOUNT_ID FROM {self._table('QUOTA_REGISTRATION')}"
        )
        quota_accounts = {
            str(row.QUOTA_ID): row.ACCOUNT_ID for row in quotas.itertuples()
        }
        return existing_ids, quota_accounts

    def preview_historical_corrections(self, batch_id):
        from data.historical_corrections import build_historical_correction_preview

        batch = self._one("MIGRATION_BATCH", "MIGRATION_BATCH_ID", batch_id, self.schema_raw)
        if not batch or str(batch.get("STATUS", "")).upper() != "COMMITTED":
            raise RepositoryError("Historical corrections require a committed migration batch.")
        existing_ids, quota_accounts = self._historical_correction_context()
        correction_batches = self._query(
            f"SELECT * FROM {self._table('MIGRATION_CORRECTION_BATCH', self.schema_raw)} "
            "WHERE ORIGINAL_MIGRATION_BATCH_ID = %s",
            (batch_id,),
        )
        correction_history = self._query(
            f"SELECT * FROM {self._table('MIGRATION_CORRECTION_ROW', self.schema_raw)} "
            "WHERE ORIGINAL_MIGRATION_BATCH_ID = %s",
            (batch_id,),
        )
        rejected_rows = self._query(
            f"SELECT * FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = 'REJECTED'",
            (batch_id,),
        )
        return build_historical_correction_preview(
            batch_id,
            rejected_rows,
            existing_ids,
            quota_accounts=quota_accounts,
            correction_batches=correction_batches.to_dict("records"),
            correction_history=correction_history.to_dict("records"),
        )

    def get_historical_correction_status(self, batch_id):
        frame = self._query(
            f"SELECT * FROM {self._table('MIGRATION_CORRECTION_BATCH', self.schema_raw)} "
            "WHERE ORIGINAL_MIGRATION_BATCH_ID = %s ORDER BY UPDATED_AT DESC LIMIT 1",
            (batch_id,),
        )
        return frame.iloc[0].to_dict() if not frame.empty else None

    def commit_historical_corrections(self, batch_id):
        if self._review_read('MIGRATION_CORRECTION_DECISION',batch_id):
            raise RepositoryError('Manual decisions require the revalidated review-token commit workflow.')
        from data.migration_identity import validate_correction_sources
        preview = self.preview_historical_corrections(batch_id)
        source_sql = (
            "SELECT MIGRATION_BATCH_ID, MIGRATION_RAW_ROW_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, SOURCE_ID "
            f"FROM {self._table('MIGRATION_RAW_ROW', self.schema_raw)} "
            "WHERE MIGRATION_BATCH_ID = %s AND VALIDATION_STATUS = 'REJECTED'"
        )
        validate_correction_sources(batch_id, preview.rows, self._query(source_sql, (batch_id,)))
        existing_batch = self._one(
            "MIGRATION_CORRECTION_BATCH",
            "MIGRATION_CORRECTION_BATCH_ID",
            preview.correction_batch_id,
            self.schema_raw,
        )
        if existing_batch and str(existing_batch.get("STATUS", "")).upper() in {"COMMITTED", "COMMITTED_WITH_PENDING"}:
            return {
                "correction_batch_id": preview.correction_batch_id,
                "counts": {},
                "pending_count": len(preview.pending_rows),
                "idempotent": True,
            }
        counts: dict[str, int] = {}
        with self._continuity_transaction() as tx:
            from data.archive_scope import reject_archived_import
            reject_archived_import(self,preview.core_rows)
            sources = tx.query(source_sql, (batch_id,))
            validate_correction_sources(batch_id, preview.rows, sources)
            if existing_batch is None:
                tx.execute(
                    f"INSERT INTO {self._table('MIGRATION_CORRECTION_BATCH', self.schema_raw)} "
                    "(MIGRATION_CORRECTION_BATCH_ID, ORIGINAL_MIGRATION_BATCH_ID, STATUS, "
                    "READY_ROW_COUNT, PENDING_ROW_COUNT, CREATED_AT, UPDATED_AT) "
                    f"SELECT %s, %s, %s, %s, %s, {UTC_NOW_NTZ}, {UTC_NOW_NTZ} "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {self._table('MIGRATION_CORRECTION_BATCH', self.schema_raw)} "
                    "WHERE MIGRATION_CORRECTION_BATCH_ID = %s)",
                    (
                        preview.correction_batch_id, batch_id, "PREVIEWED",
                        len(preview.core_rows), len(preview.pending_rows),
                        preview.correction_batch_id,
                    ),
                )
            existing_rows = tx.query(
                f"SELECT MIGRATION_CORRECTION_ROW_ID FROM {self._table('MIGRATION_CORRECTION_ROW', self.schema_raw)} "
                "WHERE MIGRATION_CORRECTION_BATCH_ID = %s",
                (preview.correction_batch_id,),
            )
            stored_ids = set(existing_rows.get("MIGRATION_CORRECTION_ROW_ID", pd.Series(dtype=str)).astype(str))
            pending_tracking = [
                row for row in preview.rows
                if row["DISPOSITION"] != "ALREADY_COMMITTED"
                and row["MIGRATION_CORRECTION_ROW_ID"] not in stored_ids
            ]
            if pending_tracking:
                sql = (
                    f"INSERT INTO {self._table('MIGRATION_CORRECTION_ROW', self.schema_raw)} "
                    "(MIGRATION_CORRECTION_ROW_ID, MIGRATION_CORRECTION_BATCH_ID, ORIGINAL_MIGRATION_BATCH_ID, "
                    "MIGRATION_RAW_ROW_ID, SOURCE_FILENAME, SOURCE_ENTITY, SOURCE_ROW_NUMBER, SOURCE_ID, TARGET_ID, "
                    "DISPOSITION, RELATION_STATUS, REASON, CORRECTED_DATA, CREATED_AT, UPDATED_AT) "
                    f"SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), {UTC_NOW_NTZ}, {UTC_NOW_NTZ} "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {self._table('MIGRATION_CORRECTION_ROW', self.schema_raw)} "
                    "WHERE MIGRATION_CORRECTION_ROW_ID = %s)"
                )
                tx.executemany(sql, [(
                    row["MIGRATION_CORRECTION_ROW_ID"], row["MIGRATION_CORRECTION_BATCH_ID"],
                    row["ORIGINAL_MIGRATION_BATCH_ID"], row["MIGRATION_RAW_ROW_ID"],
                    row["SOURCE_FILENAME"], row["SOURCE_ENTITY"], row["SOURCE_ROW_NUMBER"],
                    row["SOURCE_ID"], row["TARGET_ID"], row["DISPOSITION"],
                    row["RELATION_STATUS"], row["REASON"],
                    json.dumps(row["CORRECTED_DATA"], default=str),
                    row["MIGRATION_CORRECTION_ROW_ID"],
                ) for row in pending_tracking])
            for entity in ("QUOTA_REGISTRATION", "FLOCK_TRANSACTION", "QUOTA_TRANSACTION", "SALMONELLA_TEST"):
                records = [
                    row["CORRECTED_DATA"] for row in preview.core_rows
                    if row["SOURCE_ENTITY"] == entity
                ]
                counts[entity] = self._insert_migration_core(tx, entity, records)
            tx.execute(
                f"UPDATE {self._table('MIGRATION_CORRECTION_BATCH', self.schema_raw)} "
                f"SET STATUS = %s, COMMITTED_AT = {UTC_NOW_NTZ}, UPDATED_AT = {UTC_NOW_NTZ} "
                "WHERE MIGRATION_CORRECTION_BATCH_ID = %s",
                ("COMMITTED_WITH_PENDING" if preview.pending_rows else "COMMITTED", preview.correction_batch_id),
            )
        return {
            "correction_batch_id": preview.correction_batch_id,
            "counts": counts,
            "pending_count": len(preview.pending_rows),
            "idempotent": False,
        }

    def cleanup_synthetic_migration(self, batch_id):
        raise RepositoryError(
            "Automatic migration cleanup is disabled: a DEV batch prefix does not prove synthetic provenance."
        )

    def _insert_production(self, executor, records, import_id):
        rows = records.to_dict("records") if isinstance(records, pd.DataFrame) else list(records)
        columns = ["PRODUCTION_ID", "IMPORT_ID", *PRODUCTION_COLUMNS]
        sql = f"INSERT INTO {self._table('PRODUCTION_RECORD')} ({', '.join(columns)}, CREATED_AT, UPDATED_AT) VALUES ({', '.join(['%s'] * len(columns))}, {UTC_NOW_NTZ}, {UTC_NOW_NTZ})"
        params = []
        for ordinal, row in enumerate(rows, 1):
            item = dict(row); item.setdefault("SOURCE_TYPE", "EIMS_IMPORT"); item.setdefault("MATCH_STATUS", "UNMATCHED")
            source_row = _source_row_number(item, ordinal)
            bound_values = []
            for column in PRODUCTION_COLUMNS:
                value = item.get(column)
                if column in PRODUCTION_INTEGER_COLUMNS:
                    value = normalize_numeric_bind(value, column, source_row, integer=True)
                elif column in PRODUCTION_DECIMAL_COLUMNS:
                    value = normalize_numeric_bind(value, column, source_row, integer=False)
                elif _is_missing_bind(value):
                    value = None
                bound_values.append(value)
            production_id = item.get("PRODUCTION_ID")
            if _is_missing_bind(production_id) or not str(production_id).strip():
                production_id = str(uuid.uuid4())
            params.append((production_id, import_id, *bound_values))
        return executor.executemany(sql, params) if params else 0
    @archive_checked_import
    def insert_production_records(self, records, import_id):
        with self._continuity_transaction() as tx: return self._insert_production(tx, records, import_id)

    @archive_checked_import
    def import_production_bundle(self, batch, raw_rows, records, allow_duplicate=False):
        import_id, file_hash = batch.get("IMPORT_ID") or str(uuid.uuid4()), batch.get("FILE_HASH")
        with self._continuity_transaction() as tx:
            if file_hash and not allow_duplicate:
                existing = tx.query(f"SELECT IMPORT_ID FROM {self._table('IMPORT_BATCH', self.schema_raw)} WHERE FILE_HASH = %s LIMIT 1", (file_hash,))
                if not existing.empty: raise RepositoryError("This exact file has already been imported.")
            self._insert_batch(tx, import_id, batch)
            self._insert_raw(tx, import_id, raw_rows)
            count = self._insert_production(tx, records, import_id)
            updated = tx.execute(f"UPDATE {self._table('IMPORT_BATCH', self.schema_raw)} SET ROW_COUNT = %s, STATUS = %s, UPDATED_AT = {UTC_NOW_NTZ} WHERE IMPORT_ID = %s", (count, "Committed", import_id))
            if updated == 0:
                raise RepositoryError("Snowflake did not finalize the Import Batch record.")
        return import_id, count

    @archive_checked_import
    def import_flock_quota_batch(self, batch, quota_records, flock_records):
        """Recheck and commit one mixed Flock and Quota batch transactionally."""
        import_id = batch.get("IMPORT_ID") or str(uuid.uuid4())
        file_hash = batch.get("FILE_HASH")
        created_count = 0
        updated_count = 0
        with self._continuity_transaction() as tx:
            if file_hash:
                existing = tx.query(
                    f"SELECT IMPORT_ID FROM {self._table('IMPORT_BATCH', self.schema_raw)} WHERE FILE_HASH = %s LIMIT 1",
                    (file_hash,),
                )
                if not existing.empty:
                    raise RepositoryError("This exact file has already been imported.")

            quota_ids: dict[str, str] = {}
            for source in quota_records:
                record = dict(source)
                action = record.pop("ACTION")
                registration = str(record.get("REGISTRATION_NUMBER") or "").strip()
                if action not in {"CREATE", "UPDATE"}:
                    raise RepositoryError("Unsupported quota import action.")
                if not registration.startswith("DEV_DEMO_"):
                    raise RepositoryError("Quota import is restricted to DEV_DEMO_ identifiers.")
                matches = tx.query(
                    f"SELECT * FROM {self._table('QUOTA_REGISTRATION')} WHERE UPPER(TRIM(REGISTRATION_NUMBER)) = UPPER(TRIM(%s))",
                    (registration,),
                )
                if action == "CREATE" and not matches.empty:
                    raise RepositoryError("Registration Number already exists and cannot be created.")
                if action == "UPDATE" and len(matches) != 1:
                    raise RepositoryError("Registration Number does not resolve to one existing record.")
                if action == "UPDATE" and str(matches.iloc[0]["QUOTA_ID"]) != str(record.get("QUOTA_ID")):
                    raise RepositoryError("Quota target changed after validation.")
                account = tx.query(
                    f"SELECT ACCOUNT_ID FROM {self._table('ACCOUNT')} WHERE ACCOUNT_ID = %s",
                    (record.get("ACCOUNT_ID"),),
                )
                if account.empty:
                    raise RepositoryError("Account no longer exists.")
                quota_id = self._upsert_with_executor(tx, "QUOTA_REGISTRATION", record)
                quota_ids[registration.casefold()] = quota_id
                created_count += int(action == "CREATE")
                updated_count += int(action == "UPDATE")

            for source in flock_records:
                record = dict(source)
                action = record.pop("ACTION")
                quota_registration = str(record.pop("QUOTA_REGISTRATION_NUMBER", "") or "").strip()
                if quota_registration and quota_registration.casefold() in quota_ids:
                    record["QUOTA_ID"] = quota_ids[quota_registration.casefold()]
                record = normalize_flock_dates(record)
                flock_number = str(record.get("FLOCK_NUMBER") or "").strip()
                if action not in {"CREATE", "UPDATE"}:
                    raise RepositoryError("Unsupported flock import action.")
                if not flock_number.startswith("DEV_DEMO_"):
                    raise RepositoryError("Flock import is restricted to DEV_DEMO_ identifiers.")
                matches = tx.query(
                    f"SELECT FLOCK_ID FROM {self._table('FLOCK')} WHERE UPPER(TRIM(FLOCK_NUMBER)) = UPPER(TRIM(%s))",
                    (flock_number,),
                )
                if action == "CREATE" and not matches.empty:
                    raise RepositoryError("Flock Number already exists and cannot be created.")
                if action == "UPDATE" and len(matches) != 1:
                    raise RepositoryError("Flock Number does not resolve to one existing record.")
                if action == "UPDATE" and str(matches.iloc[0]["FLOCK_ID"]) != str(record.get("FLOCK_ID")):
                    raise RepositoryError("Flock target changed after validation.")
                if record.get("HATCH_DATE") is None:
                    raise RepositoryError("Hatch Date is required.")
                permit = str(record.get("PERMIT_NUMBER") or "").strip()
                permit_matches = tx.query(
                    f"SELECT FLOCK_ID FROM {self._table('FLOCK')} WHERE UPPER(TRIM(PERMIT_NUMBER)) = UPPER(TRIM(%s))",
                    (permit,),
                )
                if record.get("FLOCK_ID") and not permit_matches.empty:
                    permit_matches = permit_matches[permit_matches["FLOCK_ID"].astype(str) != str(record["FLOCK_ID"])]
                if not permit_matches.empty:
                    raise RepositoryError("Permit Number is already used by another Flock.")
                facility = tx.query(
                    f"SELECT ACCOUNT_ID FROM {self._table('FACILITY')} WHERE FACILITY_ID = %s",
                    (record.get("FACILITY_ID"),),
                )
                if facility.empty or str(facility.iloc[0]["ACCOUNT_ID"]) != str(record.get("ACCOUNT_ID")):
                    raise RepositoryError("Facility no longer belongs to the selected Account.")
                detail_id = record.get("FACILITY_DETAIL_ID")
                if optional_reference(detail_id):
                    detail = tx.query(
                        f"SELECT FACILITY_ID FROM {self._table('FACILITY_DETAIL')} WHERE FACILITY_DETAIL_ID = %s",
                        (detail_id,),
                    )
                    if detail.empty or str(detail.iloc[0]["FACILITY_ID"]) != str(record.get("FACILITY_ID")):
                        raise RepositoryError("Facility Detail no longer belongs to the selected Facility.")
                quota_id = record.get("QUOTA_ID")
                if optional_reference(quota_id):
                    quota = tx.query(
                        f"SELECT ACCOUNT_ID FROM {self._table('QUOTA_REGISTRATION')} WHERE QUOTA_ID = %s",
                        (quota_id,),
                    )
                    if quota.empty or str(quota.iloc[0]["ACCOUNT_ID"]) != str(record.get("ACCOUNT_ID")):
                        raise RepositoryError("Quota Registration no longer belongs to the selected Account.")
                self._upsert_with_executor(tx, "FLOCK", record)
                created_count += int(action == "CREATE")
                updated_count += int(action == "UPDATE")

            total_count = len(quota_records) + len(flock_records)
            self._insert_batch(
                tx,
                import_id,
                {
                    **batch,
                    "SOURCE": "Flock & Quota Import",
                    "WORKSHEET_NAME": "Batch Import",
                    "SOURCE_RECORD_COUNT": total_count,
                    "ROW_COUNT": total_count,
                    "ERROR_COUNT": int(batch.get("ERROR_COUNT", 0)),
                    "STATUS": "Committed",
                },
            )
        return {
            "import_id": import_id,
            "batch_id": batch.get("BATCH_ID"),
            "filename": batch.get("FILENAME"),
            "file_hash": file_hash,
            "total_count": len(quota_records) + len(flock_records),
            "quota_count": len(quota_records),
            "flock_count": len(flock_records),
            "created_count": created_count,
            "updated_count": updated_count,
            "rejected_count": int(batch.get("ERROR_COUNT", 0)),
            "status": "Committed",
        }

    @archive_checked_import
    def import_operational_flock_quota_batch(self, batch, records_by_entity, raw_rows):
        """Recheck parents and commit accepted daily rows in one transaction."""
        import_id = batch.get("IMPORT_ID") or str(uuid.uuid4())
        file_hash = batch.get("FILE_HASH")
        prepared = batch.get("_PREPARED_IMPORT_ID")
        if prepared and prepared != import_id: raise RepositoryError("Prepared upload identity does not match the commit batch.")
        keys = {
            "QUOTA_REGISTRATION": "QUOTA_ID", "FLOCK": "FLOCK_ID",
            "FLOCK_TRANSACTION": "FLOCK_TRANSACTION_ID",
            "QUOTA_TRANSACTION": "QUOTA_TRANSACTION_ID",
        }
        counts = {entity: 0 for entity in keys}
        created_count = updated_count = 0
        with self._continuity_transaction() as tx:
            if file_hash:
                duplicate = tx.query(
                    f"SELECT IMPORT_ID FROM {self._table('IMPORT_BATCH', self.schema_raw)} "
                    "WHERE FILE_HASH = %s LIMIT 1", (file_hash,),
                )
                if not duplicate.empty and not (prepared == str(duplicate.iloc[0]["IMPORT_ID"])):
                    raise RepositoryError("This exact upload has already been imported.")

            for entity, key in keys.items():
                for source in records_by_entity.get(entity, []):
                    record = dict(source)
                    for reference in ('FACILITY_ID','FACILITY_DETAIL_ID','QUOTA_ID','RELATED_ACCOUNT_ID','RELATED_QUOTA_ID','RELATED_TRANSACTION_ID'):
                        if reference in record:record[reference]=optional_reference(record[reference])
                    action = record.pop("ACTION", "")
                    entity_id = record.get(key)
                    exists = tx.query(
                        f"SELECT * FROM {self._table(entity)} WHERE {key} = %s",
                        (entity_id,),
                    )
                    if len(exists)>1:raise RepositoryError('Target identity is duplicated; nothing committed.')
                    if action not in {"CREATE", "UPDATE"}:
                        raise RepositoryError("Unsupported operational import action.")
                    if action == "CREATE" and not exists.empty:
                        raise RepositoryError("A record selected for creation already exists.")
                    if action == "UPDATE" and exists.empty:
                        raise RepositoryError("A record selected for update no longer exists.")

                    if entity == "QUOTA_REGISTRATION":
                        account = tx.query(
                            f"SELECT ACCOUNT_ID FROM {self._table('ACCOUNT')} WHERE ACCOUNT_ID = %s",
                            (record.get("ACCOUNT_ID"),),
                        )
                        if account.empty:
                            raise RepositoryError("Account no longer exists.")
                    elif entity == "FLOCK":
                        account = tx.query(
                            f"SELECT ACCOUNT_ID FROM {self._table('ACCOUNT')} WHERE ACCOUNT_ID = %s",
                            (record.get("ACCOUNT_ID"),),
                        )
                        if account.empty:
                            raise RepositoryError("Account no longer exists.")
                        if optional_reference(record.get("FACILITY_ID")):
                            facility = tx.query(
                                f"SELECT ACCOUNT_ID FROM {self._table('FACILITY')} WHERE FACILITY_ID = %s",
                                (record["FACILITY_ID"],),
                            )
                            if facility.empty or str(facility.iloc[0]["ACCOUNT_ID"]) != str(record.get("ACCOUNT_ID")):
                                raise RepositoryError("Facility no longer belongs to the selected Account.")
                        if optional_reference(record.get("FACILITY_DETAIL_ID")):
                            detail = tx.query(
                                f"SELECT FACILITY_ID FROM {self._table('FACILITY_DETAIL')} WHERE FACILITY_DETAIL_ID = %s",
                                (record["FACILITY_DETAIL_ID"],),
                            )
                            if detail.empty or str(detail.iloc[0]["FACILITY_ID"]) != str(record.get("FACILITY_ID")):
                                raise RepositoryError("Facility Detail no longer belongs to the selected Facility.")
                        if optional_reference(record.get("QUOTA_ID")):
                            quota = tx.query(
                                f"SELECT ACCOUNT_ID FROM {self._table('QUOTA_REGISTRATION')} WHERE QUOTA_ID = %s",
                                (record["QUOTA_ID"],),
                            )
                            if quota.empty or str(quota.iloc[0]["ACCOUNT_ID"]) != str(record.get("ACCOUNT_ID")):
                                raise RepositoryError("Quota Registration no longer belongs to the selected Account.")
                    elif entity == "FLOCK_TRANSACTION":
                        from data.validation import validate_flock_transaction
                        from data.business_time import same_value
                        from types import SimpleNamespace
                        old=exists.iloc[0].to_dict() if len(exists)==1 else {}
                        if action=='CREATE' or any(not same_value(record.get(k),old.get(k)) for k in ('FLOCK_ID','TRANSACTION_TYPE','QUANTITY','TRANSACTION_DATE')):
                            errors=validate_flock_transaction(SimpleNamespace(get_flock=lambda fid: {'FLOCK_ID':fid}),record)
                            if errors:raise RepositoryError(' '.join(errors))
                        self._guard_applied_quantity_transaction(entity_id)
                        flock = tx.query(
                            f"SELECT FLOCK_ID FROM {self._table('FLOCK')} WHERE FLOCK_ID = %s",
                            (record.get("FLOCK_ID"),),
                        )
                        if flock.empty:
                            raise RepositoryError("Flock no longer exists.")
                    else:
                        quota = tx.query(
                            f"SELECT ACCOUNT_ID FROM {self._table('QUOTA_REGISTRATION')} WHERE QUOTA_ID = %s",
                            (record.get("QUOTA_ID"),),
                        )
                        if len(quota)!=1:
                            raise RepositoryError("Quota Registration no longer exists or is ambiguous.")
                        from types import SimpleNamespace
                        from data.validation import review_daily_quota_transaction
                        validation_repo = SimpleNamespace(
                            get_quota_registration=lambda _id: quota.iloc[0].to_dict(),
                            get_account=lambda identity: {'ACCOUNT_ID':identity})
                        old = exists.iloc[0].to_dict() if action == 'UPDATE' else None
                        record, errors = review_daily_quota_transaction(validation_repo,record,old)
                        if errors:raise RepositoryError(' '.join(errors))
                        record["OWNER_ACCOUNT_ID"] = quota.iloc[0]["ACCOUNT_ID"]
                        for column, parent_table, parent_key, message in (
                            ("RELATED_ACCOUNT_ID", "ACCOUNT", "ACCOUNT_ID", "Related Account"),
                            ("RELATED_QUOTA_ID", "QUOTA_REGISTRATION", "QUOTA_ID", "Related Quota"),
                            ("RELATED_TRANSACTION_ID", "QUOTA_TRANSACTION", "QUOTA_TRANSACTION_ID", "Related Transaction"),
                        ):
                            if record.get(column):
                                parent = tx.query(
                                    f"SELECT {parent_key} FROM {self._table(parent_table)} WHERE {parent_key} = %s",
                                    (record[column],),
                                )
                                if len(parent)!=1:
                                    raise RepositoryError(f"{message} no longer exists.")
                    before_flock = None
                    if entity == 'FLOCK' and action == 'UPDATE':
                        before_flock = tx.query(f"SELECT * FROM {self._table('FLOCK')} WHERE FLOCK_ID=%s",(entity_id,))
                        if len(before_flock) != 1: raise RepositoryError('Flock update identity is missing or ambiguous.')
                    self._upsert_with_executor(tx, entity, record)
                    if before_flock is not None:
                        after_flock = tx.query(f"SELECT * FROM {self._table('FLOCK')} WHERE FLOCK_ID=%s",(entity_id,))
                        if len(after_flock) != 1: raise RepositoryError('Flock update identity is missing or ambiguous.')
                        self.append_operational_flock_revision(tx,batch,before_flock.iloc[0].to_dict(),after_flock.iloc[0].to_dict())
                    counts[entity] += 1
                    created_count += int(action == "CREATE")
                    updated_count += int(action == "UPDATE")

            total_count = sum(counts.values())
            if prepared:
                updated=tx.execute(f"UPDATE {self._table('IMPORT_BATCH',self.schema_raw)} SET STATUS='Committed',ROW_COUNT=%s,ERROR_COUNT=%s,UPDATED_AT={UTC_NOW_NTZ} WHERE IMPORT_ID=%s AND STATUS='Staged'",(total_count,len(raw_rows)-total_count,import_id))
                if updated != 1: raise ConcurrencyError("Operational upload changed concurrently; reload before retrying.")
            else:
                self._insert_batch(tx, import_id, {
                    **batch, "SOURCE": "Daily Flock & Quota Import",
                    "SOURCE_RECORD_COUNT": len(raw_rows), "ROW_COUNT": total_count,
                    "ERROR_COUNT": len(raw_rows) - total_count, "STATUS": "Committed",
                })
                self._insert_raw(tx, import_id, raw_rows)
        return {
            "import_id": import_id, "file_hash": file_hash, "filename": batch.get("FILENAME"),
            "total_count": sum(counts.values()), "created_count": created_count,
            "updated_count": updated_count, "rejected_count": len(raw_rows) - sum(counts.values()),
            "entity_counts": counts, "status": "Committed",
        }

    def get_production_records(self, reporting_year=None, reporting_week=None, grader_number=None, barn_identity=None, egg_colour=None, account_id=None): return self._filtered("VW_PRODUCTION_SUMMARY", (("REPORTING_YEAR", reporting_year), ("REPORTING_WEEK", reporting_week), ("GRADER_NUMBER", grader_number), ("BARN_IDENTITY", barn_identity), ("EGG_COLOUR", egg_colour), ("PRODUCER_ACCOUNT_ID", account_id)), self.schema_reporting)
    def get_production_report_records(self, start_week, end_week):
        fields = list(dict.fromkeys(['PRODUCTION_ID', 'IMPORT_ID', 'SOURCE_FILE_ID', *PRODUCTION_COLUMNS]))
        return self._query(
            f"SELECT {', '.join(fields)} FROM {self._table('PRODUCTION_RECORD')} "
            'WHERE COALESCE(TRY_TO_NUMBER(SOURCE_WEEK_CODE), REPORTING_YEAR * 100 + REPORTING_WEEK) BETWEEN %s AND %s '
            'ORDER BY REPORTING_YEAR, REPORTING_WEEK, PRODUCTION_ID',
            (int(start_week), int(end_week)))
    def get_efc_dates(self, date_from=None, date_to=None):
        conditions, params = [], []
        if date_from is not None: conditions.append("DAY >= %s"); params.append(date_from)
        if date_to is not None: conditions.append("DAY <= %s"); params.append(date_to)
        sql = f"SELECT * FROM {self._table('DIM_EFC_DATE', self.schema_core)}"
        if conditions: sql += " WHERE " + " AND ".join(conditions)
        return self._query(sql + " ORDER BY DAY", tuple(params) if params else None)
    def get_production_summary_metrics(self):
        row = self._query(f"SELECT COUNT(*) PRODUCTION_RECORD_COUNT, SUM(TOTAL_RECEIVED) TOTAL_RECEIVED, SUM(TOTAL_ACCEPTED) TOTAL_ACCEPTED, SUM(REJECTED) TOTAL_REJECTED, SUM(LOSS) TOTAL_LOSS FROM {self._table('VW_PRODUCTION_SUMMARY', self.schema_reporting)}").iloc[0]
        counts = {name: int(self._query(f"SELECT COUNT(*) RECORD_COUNT FROM {self._table(table, schema)}").iloc[0]["RECORD_COUNT"] or 0) for name, schema, table in (("import_count", self.schema_raw, "IMPORT_BATCH"), ("account_count", self.schema_core, "ACCOUNT"), ("flock_count", self.schema_core, "FLOCK"))}
        measurements = {
            label: None if pd.isna(row[field]) else float(row[field])
            for label, field in (
                ("total_received", "TOTAL_RECEIVED"), ("total_accepted", "TOTAL_ACCEPTED"),
                ("total_rejected", "TOTAL_REJECTED"), ("total_loss", "TOTAL_LOSS"),
            )
        }
        return {**counts, "production_record_count": int(row["PRODUCTION_RECORD_COUNT"]), **measurements}
    def get_dashboard_metrics(self):
        production = self.get_production_summary_metrics()
        count = lambda table, condition, params: len(self._query(f"SELECT 1 FROM {self._table(table)} WHERE {condition}", params))
        return {"active_account_count": count("ACCOUNT", "STATUS = %s", ("Active",)), "active_facility_count": count("FACILITY", "STATUS = %s", ("Active",)), "active_flock_count": count("FLOCK", "STATUS = %s", ("Active",)), "active_quota_count": len(self.get_quota_registrations(active_only=True)), "recent_quota_transaction_count": recent_quota_transaction_count(self.get_quota_transactions()), "pending_salmonella_count": len(self.get_salmonella_tests(test_result="Pending")), "attention_salmonella_count": count("SALMONELLA_TEST", "TEST_RESULT IN (%s, %s)", ("Positive", "Inconclusive")), "production_record_count": production["production_record_count"]}
