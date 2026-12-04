from __future__ import annotations

import hashlib
import io
import json
import datetime as dt
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import pytest

from data.migration import (
    MigrationSourceFile,
    V3_MAPPING_PATH,
    analyze_migration_files,
    load_mapping,
    migration_stage_path,
    migration_stage_prefix,
    parse_reporting_period,
)
from data.repositories.base import MigrationDataError, migration_commit_failure_details
from data.repositories.mock import MockRepository
from data.repositories.snowflake import SnowflakeRepository
from data.connection import ConnectorExecutor
from scripts.generate_fake_eims_export import generate


EXPECTED_COUNTS = {
    "ACCOUNT": 50, "FARM_LOCATION": 125, "FACILITY": 100, "FACILITY_DETAIL": 150,
    "QUOTA_REGISTRATION": 100, "FLOCK": 500, "FLOCK_TRANSACTION": 2000,
    "QUOTA_TRANSACTION": 300, "SALMONELLA_TEST": 250, "PRODUCTION_RECORD": 5000,
}

HISTORICAL_V1_TOTAL = 8450


def _v3_sources():
    mapping = load_mapping(V3_MAPPING_PATH)
    ids = {name: f"00000000-0000-0000-0000-{index:012d}" for index, name in enumerate(mapping["entity_order"], 1)}
    target_rows = {
        "ACCOUNT": {"ACCOUNT_ID": ids["ACCOUNT"], "ORGANIZATION_NAME": "Synthetic Account", "DEFAULT_ON_REPORTS": "1"},
        "CONTACT": {"CONTACT_ID": ids["CONTACT"], "ACCOUNT_ID": ids["ACCOUNT"], "FULL_NAME": "Synthetic Contact"},
        "FARM_LOCATION": {"FARM_LOCATION_ID": ids["FARM_LOCATION"], "ACCOUNT_ID": ids["ACCOUNT"], "LOCATION_NAME": "Synthetic Location"},
        "FACILITY": {"FACILITY_ID": ids["FACILITY"], "ACCOUNT_ID": ids["ACCOUNT"], "FARM_LOCATION_ID": ids["FARM_LOCATION"], "FACILITY_NAME": "Synthetic Facility"},
        "FACILITY_DETAIL": {"FACILITY_DETAIL_ID": ids["FACILITY_DETAIL"], "FACILITY_ID": ids["FACILITY"]},
        "QUOTA_REGISTRATION": {"QUOTA_ID": ids["QUOTA_REGISTRATION"], "REGISTRATION_NUMBER": "SYN-Q-1", "ACCOUNT_ID": ids["ACCOUNT"], "QUOTA_TYPE": "Layer", "EFFECTIVE_DATE": "2026-01-01T00:00:00Z"},
        "FLOCK": {"FLOCK_ID": ids["FLOCK"], "FLOCK_NUMBER": "SYN-F-1", "ACCOUNT_ID": ids["ACCOUNT"], "FACILITY_ID": ids["FACILITY"], "PERMIT_NUMBER": "SYN-P-1", "HATCH_DATE": "2026-01-02T13:14:15Z", "BIRD_COUNT": "10", "CREATE_DELIVERY_TRANSACTION": "0.0"},
        "FLOCK_TRANSACTION": {"FLOCK_TRANSACTION_ID": ids["FLOCK_TRANSACTION"], "FLOCK_ID": ids["FLOCK"], "TRANSACTION_TYPE": "Placement", "QUANTITY": "10", "TRANSACTION_DATE": "2026-01-03"},
        "QUOTA_TRANSACTION": {"QUOTA_TRANSACTION_ID": ids["QUOTA_TRANSACTION"], "TRANSACTION_TYPE": "Adjustment", "QUOTA_ID": ids["QUOTA_REGISTRATION"], "EFFECTIVE_DATE": "2026-01-04", "QUOTA_COUNT": "-12.5"},
        "SALMONELLA_TEST": {"SALMONELLA_TEST_ID": ids["SALMONELLA_TEST"], "FLOCK_ID": ids["FLOCK"], "ACCOUNT_ID": ids["ACCOUNT"], "PERMIT_NUMBER": "SYN-P-1", "TESTING_DATE": "2026-01-05"},
        "SALMONELLA_TEST_SAMPLE": {"SALMONELLA_TEST_SAMPLE_ID": ids["SALMONELLA_TEST_SAMPLE"], "SALMONELLA_TEST_ID": ids["SALMONELLA_TEST"]},
        "PRODUCTION_RECORD": {"PRODUCTION_ID": ids["PRODUCTION_RECORD"], "PRODUCER_ACCOUNT_ID": ids["ACCOUNT"], "SOURCE_WEEK_CODE": "202601", "TOTAL": "-1.25"},
        "QUOTA_ALLOCATION": {"QUOTA_ALLOCATION_ID": ids["QUOTA_ALLOCATION"], "ALLOCATION_COUNT": "0", "EFFECTIVE_DATE": "2026-01-01", "QUOTA_TYPE": "Layer"},
        "DIM_EFC_DATE": {"DAY": "2026-01-01T00:00:00Z", "ELEMENT_CODE": "A", "DATE_VALUE": "2026-01-01"},
    }
    sources = []
    for entity in mapping["entity_order"]:
        spec = mapping["entities"][entity]
        rows = []
        for target in ([target_rows[entity], {**target_rows[entity], "ELEMENT_CODE": "B"}]
                       if entity == "DIM_EFC_DATE" else [target_rows[entity]]):
            source = {}
            for field, value in target.items():
                source_field = spec.get("field_map", {}).get(field)
                if source_field:
                    source[source_field] = value
                elif field == "FLOCK_NUMBER":
                    source[spec["fallbacks"][field][0]] = value
            rows.append(source)
        content = pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig")
        sources.append(MigrationSourceFile(spec["filename"], content))
    return sources, mapping, ids


def test_v3_named_column_package_preserves_types_relationships_and_date_deduplication():
    sources, mapping, ids = _v3_sources()
    analysis = analyze_migration_files(sources, mapping)
    assert analysis.schema_version == "EFNS-EIMS-DATAVERSE-3"
    assert analysis.ready_count == 15
    assert analysis.rejected_count == 0
    assert analysis.records["ACCOUNT"][0]["ACCOUNT_ID"] == ids["ACCOUNT"]
    assert analysis.records["ACCOUNT"][0]["DEFAULT_ON_REPORTS"] is True
    assert analysis.records["FLOCK"][0]["CREATE_DELIVERY_TRANSACTION"] is False
    assert analysis.records["FLOCK"][0]["HATCH_DATE"].isoformat() == "2026-01-02"
    assert str(analysis.records["QUOTA_TRANSACTION"][0]["QUOTA_COUNT"]) == "-12.5"
    assert analysis.records["QUOTA_TRANSACTION"][0]["OWNER_ACCOUNT_ID"] == ids["ACCOUNT"]
    assert len(analysis.records["DIM_EFC_DATE"]) == 1
    assert analysis.records["DIM_EFC_DATE"][0]["ELEMENT_CODES"] == "A,B"


def test_v3_production_period_accepts_legacy_cyyww_and_preserves_source_code():
    sources, mapping, _ids = _v3_sources()
    production_filename = mapping["entities"]["PRODUCTION_RECORD"]["filename"]
    updated_sources = []
    for source in sources:
        if source.name != production_filename:
            updated_sources.append(source)
            continue
        frame = pd.read_csv(io.BytesIO(source.content), dtype=str, keep_default_na=False)
        frame["efc_productionweek"] = "21841"
        updated_sources.append(MigrationSourceFile(
            source.name, frame.to_csv(index=False).encode("utf-8-sig")
        ))

    analysis = analyze_migration_files(updated_sources, mapping)
    production = analysis.records["PRODUCTION_RECORD"][0]

    assert production["SOURCE_WEEK_CODE"] == "21841"
    assert production["REPORTING_YEAR"] == 2018
    assert production["REPORTING_WEEK"] == 41
    assert parse_reporting_period("19953") == (1999, 53)


def test_failed_batch_retry_normalizes_legacy_saved_production_period_at_commit():
    sources, mapping, _ids = _v3_sources()
    analysis = analyze_migration_files(sources, mapping)
    production_raw = next(
        row for row in analysis.raw_rows if row["SOURCE_ENTITY"] == "PRODUCTION_RECORD"
    )
    production_raw["RAW_DATA"]["EFC_PRODUCTIONWEEK"] = "21841"
    production_raw["NORMALIZED_DATA"]["SOURCE_WEEK_CODE"] = "21841"
    production_raw["NORMALIZED_DATA"]["REPORTING_YEAR"] = 21841
    production_raw["NORMALIZED_DATA"]["REPORTING_WEEK"] = 21841

    repository = MockRepository()
    repository.prepare_migration_batch(
        {
            "MIGRATION_BATCH_ID": analysis.batch_id,
            "PACKAGE_HASH": analysis.package_hash,
            "SCHEMA_VERSION": analysis.schema_version,
            "STATUS": "FAILED",
        },
        analysis.files,
        analysis.raw_rows,
    )

    repository.commit_migration_batch(analysis.batch_id)
    saved = repository._production.iloc[-1]

    assert saved["SOURCE_WEEK_CODE"] == "21841"
    assert saved["REPORTING_YEAR"] == 2018
    assert saved["REPORTING_WEEK"] == 41
    persisted_raw = repository.get_migration_raw_rows(analysis.batch_id)
    persisted_production = persisted_raw[persisted_raw["SOURCE_ENTITY"] == "PRODUCTION_RECORD"].iloc[0]
    assert persisted_production["RAW_DATA"]["EFC_PRODUCTIONWEEK"] == "21841"
    assert persisted_production["NORMALIZED_DATA"]["REPORTING_YEAR"] == 21841


def test_snowflake_retry_skips_only_declared_deduplicated_variant_null_lineage():
    canonical = {
        "SOURCE_ENTITY": "DIM_EFC_DATE",
        "SOURCE_ROW_NUMBER": 2,
        "NORMALIZED_DATA": json.dumps({"DAY": "2026-01-01", "ELEMENT_CODES": "A,B"}),
    }
    duplicate_lineage = {
        "SOURCE_ENTITY": "DIM_EFC_DATE",
        "SOURCE_ROW_NUMBER": 3,
        "NORMALIZED_DATA": "null",
    }

    records = SnowflakeRepository._migration_entity_records(
        [canonical, duplicate_lineage],
        "DIM_EFC_DATE",
        {"deduplicate_by": "DAY"},
    )

    assert records == [{"DAY": "2026-01-01", "ELEMENT_CODES": "A,B"}]


def test_snowflake_retry_rejects_unexpected_ready_variant_null_with_context():
    row = {
        "SOURCE_ENTITY": "PRODUCTION_RECORD",
        "SOURCE_ROW_NUMBER": 24676,
        "NORMALIZED_DATA": "null",
    }

    with pytest.raises(MigrationDataError) as captured:
        SnowflakeRepository._migration_entity_records(
            [row], "PRODUCTION_RECORD", {"deduplicate_by": None}
        )

    assert captured.value.entity == "PRODUCTION_RECORD"
    assert captured.value.operation == "NORMALIZE"
    assert captured.value.source_row == 24676
    entity, operation, message = migration_commit_failure_details(captured.value)
    assert (entity, operation) == ("PRODUCTION_RECORD", "NORMALIZE")
    assert "source row 24676" in message


def test_v3_production_period_rejects_out_of_range_legacy_week():
    sources, mapping, _ids = _v3_sources()
    production_filename = mapping["entities"]["PRODUCTION_RECORD"]["filename"]
    updated_sources = []
    for source in sources:
        if source.name != production_filename:
            updated_sources.append(source)
            continue
        frame = pd.read_csv(io.BytesIO(source.content), dtype=str, keep_default_na=False)
        frame["efc_productionweek"] = "21899"
        updated_sources.append(MigrationSourceFile(
            source.name, frame.to_csv(index=False).encode("utf-8-sig")
        ))

    analysis = analyze_migration_files(updated_sources, mapping)
    production_raw = next(
        row for row in analysis.raw_rows if row["SOURCE_ENTITY"] == "PRODUCTION_RECORD"
    )

    assert production_raw["VALIDATION_STATUS"] == "REJECTED"
    assert "REPORTING_WEEK must be no more than 53." in production_raw["VALIDATION_MESSAGES"]


def test_v3_reconciliation_is_persisted_and_commit_rolls_back_atomically(monkeypatch):
    sources, mapping, _ids = _v3_sources()
    analysis = analyze_migration_files(sources, mapping)
    repository = MockRepository()
    repository.prepare_migration_batch(
        {"MIGRATION_BATCH_ID": analysis.batch_id, "PACKAGE_HASH": analysis.package_hash,
         "SCHEMA_VERSION": analysis.schema_version},
        analysis.files,
        analysis.raw_rows,
    )
    reconciliation = repository.get_migration_reconciliation(analysis.batch_id)
    assert reconciliation["SOURCE_ROWS"].sum() == analysis.ready_count + analysis.rejected_count
    baseline = len(repository.get_accounts())
    monkeypatch.setattr(repository, "insert_production_records", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("rollback")))
    with pytest.raises(RuntimeError, match="rollback"):
        repository.commit_migration_batch(analysis.batch_id)
    assert len(repository.get_accounts()) == baseline


def test_real_additive_sql_is_core_scoped_and_non_destructive():
    sql = Path("sql/12_real_eims_additive_migration.sql").read_text(encoding="utf-8").upper()
    for table in ("CONTACT", "QUOTA_ALLOCATION", "DIM_EFC_DATE"):
        assert f"CREATE TABLE IF NOT EXISTS EFNS_DEV.CORE.{table}" in sql
    assert "CREATE TABLE IF NOT EXISTS EFNS_DEV.RAW.MIGRATION_ERROR" in sql
    assert "CREATE TABLE IF NOT EXISTS EFNS_DEV.RAW.MIGRATION_RECONCILIATION" in sql
    assert "EFNS_DEV.REPORTING.DIM_EFC_DATE" not in sql
    assert "TRUNCATE" not in sql
    assert "DROP TABLE" not in sql


def _sources(directory: Path):
    return [MigrationSourceFile(path.name, path.read_bytes()) for path in sorted(directory.iterdir())]


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    root = tmp_path_factory.mktemp("eims_package")
    manifest = generate(root)
    return root, manifest


def test_generator_is_deterministic_and_manifest_hashes_match(generated, tmp_path):
    root, manifest = generated
    second = generate(tmp_path / "second")
    assert (root / "manifest.json").read_bytes() == (tmp_path / "second" / "manifest.json").read_bytes()
    assert manifest == second
    for dataset in ("clean", "edge_cases"):
        for filename, metadata in manifest["datasets"][dataset]["files"].items():
            content = (root / dataset / filename).read_bytes()
            assert hashlib.sha256(content).hexdigest() == metadata["sha256"]


def test_clean_package_counts_and_relationships(generated):
    root, manifest = generated
    analysis = analyze_migration_files(_sources(root / "clean"))
    counts = {row["SOURCE_ENTITY"]: row["SOURCE_ROWS"] for row in analysis.reconciliation.to_dict("records")}
    assert counts == EXPECTED_COUNTS
    assert analysis.ready_count == sum(EXPECTED_COUNTS.values())
    assert analysis.rejected_count == 0
    assert analysis.errors.empty
    assert manifest["datasets"]["clean"]["package_hash"] == analysis.package_hash


def test_v1_nine_file_package_remains_explicitly_supported(tmp_path):
    from data.migration import load_mapping
    from scripts.generate_fake_eims_export import clean_frames, package_bytes

    mapping = load_mapping(Path("config/eims_migration_mapping_v1.json"))
    files = package_bytes(clean_frames(), mapping)
    analysis = analyze_migration_files([MigrationSourceFile(name, content) for name, content in files.items()])
    assert analysis.schema_version == "EFNS-EIMS-PROVISIONAL-1"
    assert analysis.ready_count == HISTORICAL_V1_TOTAL
    assert analysis.rejected_count == 0


def test_edge_package_quarantines_bad_rows_with_traceable_messages(generated):
    root, _ = generated
    analysis = analyze_migration_files(_sources(root / "edge_cases"))
    assert analysis.rejected_count > 0
    assert {"SOURCE_FILE", "SOURCE_ENTITY", "SOURCE_ROW_NUMBER", "FIELD_MESSAGE"} == set(analysis.errors.columns)
    messages = " ".join(analysis.errors["FIELD_MESSAGE"].tolist())
    for expected in ("Duplicate", "required", "missing or rejected", "valid number", "ISO date", "unknown choice", "at least"):
        assert expected in messages
    assert all(row["NORMALIZED_DATA"] is None for row in analysis.raw_rows if row["VALIDATION_STATUS"] == "REJECTED")


def test_stage_paths_are_scoped_and_reject_traversal():
    assert migration_stage_path("DEV_MIGRATION_abc", "accounts.csv") == "@EFNS_DEV.RAW.EIMS_MIGRATION_FILES/DEV_MIGRATION_abc/accounts.csv"
    assert migration_stage_prefix("DEV_MIGRATION_abc") == "@EFNS_DEV.RAW.EIMS_MIGRATION_FILES/DEV_MIGRATION_abc/"
    with pytest.raises(ValueError): migration_stage_path("REAL_BATCH", "accounts.csv")
    with pytest.raises(ValueError): migration_stage_path("DEV_MIGRATION_abc", "../accounts.csv")


def test_connector_stage_upload_preserves_the_reviewed_filename():
    calls = []

    class Cursor:
        def execute(self, sql, params=()): calls.append((sql, params))
        def close(self): pass

    class Connection:
        def cursor(self): return Cursor()

    ConnectorExecutor(lambda: Connection()).put_stream(
        io.BytesIO(b"synthetic"),
        migration_stage_path("DEV_MIGRATION_abc", "accounts.csv"),
    )
    sql = calls[0][0].replace("\\", "/")
    assert "/accounts.csv' @EFNS_DEV.RAW.EIMS_MIGRATION_FILES/DEV_MIGRATION_abc/" in sql
    assert "OVERWRITE=FALSE" in sql


def test_connector_batches_insert_select_without_native_executemany_rewrite():
    calls = []

    class Cursor:
        rowcount = -1
        def execute(self, sql, params=()): calls.append((sql, params))
        def executemany(self, *_args): raise AssertionError("native rewrite must not be used")
        def close(self): pass

    class Connection:
        def cursor(self): return Cursor()

    executor = ConnectorExecutor(lambda: Connection())
    count = executor.executemany(
        "INSERT INTO EFNS_DEV.RAW.MIGRATION_RAW_ROW (A, B) SELECT %s, PARSE_JSON(%s)",
        [(1, '{}'), (2, '{}')],
        batch_size=10,
    )
    assert count == 2
    assert " UNION ALL SELECT " in calls[0][0]
    assert calls[0][1] == (1, '{}', 2, '{}')


def test_snowflake_migration_raw_identifiers_are_type_stable_varchar_binds():
    class Executor:
        def __init__(self):
            self.bulk_calls = []
            self.commits = 0
            self.rollbacks = 0

        def query(self, _sql, _params=None):
            return pd.DataFrame()

        def execute(self, _sql, _params=None):
            return 1

        def executemany(self, sql, rows, *, batch_size=500):
            del batch_size
            values = list(rows)
            self.bulk_calls.append((sql, values))
            return len(values)

        @contextmanager
        def transaction(self):
            try:
                yield self
                self.commits += 1
            except Exception:
                self.rollbacks += 1
                raise

    executor = Executor()
    repository = SnowflakeRepository.__new__(SnowflakeRepository)
    repository._init_continuity()
    repository.executor = executor
    repository.database = "EFNS_DEV"
    repository.schema_core = "CORE"
    repository.schema_raw = "RAW"
    repository.schema_reporting = "REPORTING"
    guid = "00000000-0000-0000-0000-000000000001"
    efc_day = dt.date(2026, 9, 27)
    rows = [
        {
            "MIGRATION_RAW_ROW_ID": "raw-guid", "SOURCE_FILENAME": "account.csv",
            "SOURCE_ENTITY": "ACCOUNT", "SOURCE_ROW_NUMBER": 2,
            "SOURCE_ID": guid, "TARGET_ID": guid, "RAW_DATA": {"accountid": guid},
            "NORMALIZED_DATA": {"ACCOUNT_ID": guid}, "VALIDATION_STATUS": "READY",
            "MATCH_STATUS": "CONFIRMED", "VALIDATION_MESSAGES": [],
        },
        {
            "MIGRATION_RAW_ROW_ID": "raw-date", "SOURCE_FILENAME": "DateConverter$.csv",
            "SOURCE_ENTITY": "DIM_EFC_DATE", "SOURCE_ROW_NUMBER": 2,
            "SOURCE_ID": efc_day, "TARGET_ID": efc_day, "RAW_DATA": {"Day": efc_day},
            "NORMALIZED_DATA": {"DAY": efc_day}, "VALIDATION_STATUS": "READY",
            "MATCH_STATUS": "CONFIRMED", "VALIDATION_MESSAGES": [],
        },
        {
            "MIGRATION_RAW_ROW_ID": "raw-rejected", "SOURCE_FILENAME": "new_flocks.csv",
            "SOURCE_ENTITY": "FLOCK", "SOURCE_ROW_NUMBER": 3,
            "SOURCE_ID": guid, "TARGET_ID": None, "RAW_DATA": {"new_flocksid": guid},
            "NORMALIZED_DATA": None, "VALIDATION_STATUS": "REJECTED",
            "MATCH_STATUS": "NO_CANDIDATE", "VALIDATION_MESSAGES": ["synthetic rejection"],
        },
    ]

    result = repository.prepare_migration_batch(
        {"MIGRATION_BATCH_ID": "batch-mixed", "PACKAGE_HASH": "hash", "SCHEMA_VERSION": "v3"},
        [], rows,
    )

    raw_sql, raw_params = next(
        call for call in executor.bulk_calls if "MIGRATION_RAW_ROW" in call[0]
    )
    assert "SOURCE_ID, TARGET_ID" in raw_sql
    assert [(row[5], row[6]) for row in raw_params] == [
        (guid, guid), ("2026-09-27", "2026-09-27"), (guid, None),
    ]
    assert all(value is None or isinstance(value, str) for row in raw_params for value in row[5:7])
    assert json.loads(raw_params[1][7])["Day"] == "2026-09-27"
    assert json.loads(raw_params[1][8])["DAY"] == "2026-09-27"
    map_params = next(call[1] for call in executor.bulk_calls if "MIGRATION_ID_MAP" in call[0])
    assert all(value is None or isinstance(value, str) for row in map_params for value in row[3:5])
    assert result == "batch-mixed"
    assert executor.commits == 1
    assert executor.rollbacks == 0


def test_mock_migration_preserves_raw_commits_in_order_and_retries_idempotently(generated):
    root, _ = generated
    analysis = analyze_migration_files(_sources(root / "clean"))
    repository = MockRepository()
    repository.prepare_migration_batch(
        {"MIGRATION_BATCH_ID": analysis.batch_id, "PACKAGE_HASH": analysis.package_hash, "SCHEMA_VERSION": analysis.schema_version},
        analysis.files, analysis.raw_rows,
    )
    assert len(repository.get_migration_raw_rows(analysis.batch_id)) == sum(EXPECTED_COUNTS.values())
    result = repository.commit_migration_batch(analysis.batch_id)
    assert result["counts"] == EXPECTED_COUNTS
    retry = repository.commit_migration_batch(analysis.batch_id)
    assert retry["idempotent"] is True
    with pytest.raises(ValueError, match="cleanup is disabled"):
        repository.cleanup_synthetic_migration(analysis.batch_id)
    assert not repository.get_migration_batches().empty


def test_mock_core_commit_rolls_back_and_marks_batch_failed(generated, monkeypatch):
    root, _ = generated
    analysis = analyze_migration_files(_sources(root / "clean"))
    repository = MockRepository()
    repository.prepare_migration_batch(
        {"MIGRATION_BATCH_ID": analysis.batch_id, "PACKAGE_HASH": analysis.package_hash, "SCHEMA_VERSION": analysis.schema_version},
        analysis.files, analysis.raw_rows,
    )
    initial_accounts = len(repository.get_accounts())

    def fail_production(*_args, **_kwargs):
        raise RuntimeError("synthetic rollback probe")

    monkeypatch.setattr(repository, "insert_production_records", fail_production)
    with pytest.raises(RuntimeError, match="rollback probe"):
        repository.commit_migration_batch(analysis.batch_id)
    assert len(repository.get_accounts()) == initial_accounts
    assert repository.get_migration_batches().iloc[0]["STATUS"] == "FAILED"
    assert repository.get_migration_batches().iloc[0].get("COMMITTED_AT") is None
    assert len(repository.get_migration_raw_rows(analysis.batch_id)) == sum(EXPECTED_COUNTS.values())


def test_failed_migration_retry_skips_existing_targets_and_commits_once(monkeypatch):
    sources, mapping, _ids = _v3_sources()
    analysis = analyze_migration_files(sources, mapping)
    repository = MockRepository()
    repository.prepare_migration_batch(
        {
            "MIGRATION_BATCH_ID": analysis.batch_id,
            "PACKAGE_HASH": analysis.package_hash,
            "SCHEMA_VERSION": analysis.schema_version,
            "STATUS": "PARTIAL",
        },
        analysis.files,
        analysis.raw_rows,
    )
    raw_before = repository.get_migration_raw_rows(analysis.batch_id).to_dict("records")
    errors_before = [dict(row) for row in repository._migration_errors]
    original_insert = repository.insert_production_records

    def fail_production(*_args, **_kwargs):
        raise RuntimeError("synthetic retry probe")

    monkeypatch.setattr(repository, "insert_production_records", fail_production)
    with pytest.raises(RuntimeError, match="retry probe"):
        repository.commit_migration_batch(analysis.batch_id)

    retry_status = repository.get_migration_retry_status(analysis.batch_id)
    assert retry_status["status"] == "FAILED"
    assert retry_status["complete"] is True
    assert retry_status["retryable"] is True
    assert repository.get_migration_batches().iloc[0].get("COMMITTED_AT") is None
    failures = repository.get_migration_commit_errors(analysis.batch_id)
    assert len(failures) == 1
    assert failures.iloc[0]["SOURCE_ENTITY"] == "MIGRATION_BATCH"
    assert failures.iloc[0]["FIELD_NAME"] == "COMMIT"
    assert "retry probe" not in failures.iloc[0]["ERROR_MESSAGE"]

    account = dict(analysis.records["ACCOUNT"][0])
    repository._upsert_frame("_accounts", "ACCOUNT_ID", account)
    monkeypatch.setattr(repository, "insert_production_records", original_insert)
    result = repository.commit_migration_batch(analysis.batch_id)

    assert result["idempotent"] is False
    assert result["counts"]["ACCOUNT"] == 0
    assert sum(repository._accounts["ACCOUNT_ID"].astype(str) == str(account["ACCOUNT_ID"])) == 1
    saved_batch = repository.get_migration_batches().iloc[0]
    assert saved_batch["STATUS"] == "COMMITTED"
    assert saved_batch["COMMITTED_AT"] is not None
    assert repository.get_migration_raw_rows(analysis.batch_id).to_dict("records") == raw_before
    assert repository._migration_errors[:len(errors_before)] == errors_before
    assert len(repository.get_migration_commit_errors(analysis.batch_id)) == 1
    assert repository.commit_migration_batch(analysis.batch_id)["idempotent"] is True


def test_failed_batch_can_restore_only_missing_lineage_before_retry():
    sources, mapping, _ids = _v3_sources()
    analysis = analyze_migration_files(sources, mapping)
    repository = MockRepository()
    repository.prepare_migration_batch(
        {
            "MIGRATION_BATCH_ID": analysis.batch_id,
            "PACKAGE_HASH": analysis.package_hash,
            "SCHEMA_VERSION": analysis.schema_version,
            "STATUS": "FAILED",
        },
        analysis.files,
        analysis.raw_rows,
    )
    missing_entity = "DIM_EFC_DATE"
    missing_filename = load_mapping()["entities"][missing_entity]["filename"]
    repository._migration_files = [
        row for row in repository._migration_files if row["SOURCE_FILENAME"] != missing_filename
    ]
    repository._migration_raw_rows = [
        row for row in repository._migration_raw_rows if row["SOURCE_ENTITY"] != missing_entity
    ]
    repository._migration_id_map = [
        row for row in repository._migration_id_map if row["SOURCE_ENTITY"] != missing_entity
    ]
    repository._migration_reconciliation = [
        row for row in repository._migration_reconciliation if row["SOURCE_ENTITY"] != missing_entity
    ]

    incomplete = repository.get_migration_retry_status(analysis.batch_id)
    with pytest.raises(ValueError, match="incomplete"):
        repository.commit_migration_batch(analysis.batch_id)
    assert incomplete["complete"] is False
    assert incomplete["missing_files"] == [missing_filename]

    repository.repair_migration_batch(
        {
            "MIGRATION_BATCH_ID": analysis.batch_id,
            "PACKAGE_HASH": analysis.package_hash,
            "SCHEMA_VERSION": analysis.schema_version,
        },
        analysis.files,
        analysis.raw_rows,
    )

    repaired = repository.get_migration_retry_status(analysis.batch_id)
    assert repaired["complete"] is True
    assert repaired["retryable"] is True
    assert len(repository._migration_files) == len(analysis.files)
    assert len(repository._migration_raw_rows) == len(analysis.raw_rows)
    assert len({row["MIGRATION_RAW_ROW_ID"] for row in repository._migration_raw_rows}) == len(analysis.raw_rows)
    assert repository.get_migration_batches().iloc[0]["STATUS"] == "FAILED"


def test_snowflake_commit_preserves_initial_error_when_failed_status_write_also_fails():
    from data.migration import load_mapping
    from data.repositories.base import RepositoryOperationError
    from data.repositories.snowflake import SnowflakeRepository

    initial = RepositoryOperationError(
        "INSERT", "ACCOUNT", query_id="01c7704a-0002-dbb1-0003-b706000bc696", error_code="640"
    )

    class Executor:
        def __init__(self):
            self.execute_count = 0

        @contextmanager
        def transaction(self):
            yield self

        def query(self, _sql, _params=None):
            return pd.DataFrame(columns=["SOURCE_ENTITY", "NORMALIZED_DATA"])

        def execute(self, _sql, _params=None):
            self.execute_count += 1
            if self.execute_count == 1:
                raise initial
            raise RuntimeError("secondary failure-status write")

    repository = SnowflakeRepository.__new__(SnowflakeRepository)
    repository._init_continuity()
    repository.executor = Executor()
    repository.database = "EFNS_DEV"
    repository.schema_core = "CORE"
    repository.schema_raw = "RAW"
    repository.schema_reporting = "REPORTING"
    repository._one = lambda *_args, **_kwargs: {
        "STATUS": "READY", "SCHEMA_VERSION": load_mapping()["schema_version"]
    }
    repository.get_migration_retry_status = lambda _batch_id: {
        "complete": True, "issues": [], "status": "READY"
    }

    with pytest.raises(RepositoryOperationError) as captured:
        repository.commit_migration_batch("batch-1")

    assert captured.value is initial
    assert captured.value.query_id == "01c7704a-0002-dbb1-0003-b706000bc696"
    assert captured.value.error_code == "640"
    assert any("original operation error is preserved" in note for note in captured.value.__notes__)


def test_snowflake_commit_persists_sanitized_failure_after_rollback():
    from data.migration import load_mapping
    from data.repositories.base import RepositoryOperationError

    initial = RepositoryOperationError(
        "INSERT", "SALMONELLA_TEST_SAMPLE",
        query_id="01c78479-0002-e2f1-0003-b706000d5f62",
        error_code="3001",
    )

    class Executor:
        def __init__(self):
            self.transaction_number = 0
            self.active_transaction = 0
            self.failure_writes = []

        @contextmanager
        def transaction(self):
            self.transaction_number += 1
            self.active_transaction = self.transaction_number
            try:
                yield self
            finally:
                self.active_transaction = 0

        def query(self, _sql, _params=None):
            return pd.DataFrame(columns=["SOURCE_ENTITY", "NORMALIZED_DATA"])

        def execute(self, sql, params=None):
            if self.active_transaction == 1:
                raise initial
            self.failure_writes.append((sql, params))
            return 1

    executor = Executor()
    repository = SnowflakeRepository.__new__(SnowflakeRepository)
    repository._init_continuity()
    repository.executor = executor
    repository.database = "EFNS_DEV"
    repository.schema_core = "CORE"
    repository.schema_raw = "RAW"
    repository.schema_reporting = "REPORTING"
    repository._one = lambda *_args, **_kwargs: {
        "STATUS": "FAILED", "SCHEMA_VERSION": load_mapping()["schema_version"]
    }
    repository.get_migration_retry_status = lambda _batch_id: {
        "complete": True, "issues": [], "status": "FAILED"
    }

    with pytest.raises(RepositoryOperationError) as captured:
        repository.commit_migration_batch("batch-1")

    assert captured.value is initial
    assert len(executor.failure_writes) == 2
    update_sql, update_params = executor.failure_writes[0]
    insert_sql, insert_params = executor.failure_writes[1]
    assert "COMMITTED_AT = NULL" in update_sql
    assert update_params == ("FAILED", "batch-1")
    assert "MIGRATION_ERROR" in insert_sql
    assert insert_params[1:7] == (
        "batch-1", "__MIGRATION_COMMIT__", "SALMONELLA_TEST_SAMPLE",
        "INSERT", "COMMIT",
        "Snowflake INSERT failed for SALMONELLA_TEST_SAMPLE. Reference: query ID "
        "01c78479-0002-e2f1-0003-b706000d5f62, code 3001. Ask an administrator "
        "to correlate this reference with Snowflake query history.",
    )


def test_snowflake_commit_persists_unexpected_variant_null_context_after_rollback():
    from data.migration import load_mapping

    class Executor:
        def __init__(self):
            self.transaction_number = 0
            self.active_transaction = 0
            self.rolled_back = False
            self.failure_writes = []

        @contextmanager
        def transaction(self):
            self.transaction_number += 1
            self.active_transaction = self.transaction_number
            try:
                yield self
            except Exception:
                if self.active_transaction == 1:
                    self.rolled_back = True
                raise
            finally:
                self.active_transaction = 0

        def query(self, sql, _params=None):
            if "MIGRATION_RAW_ROW" in sql:
                return pd.DataFrame([{
                    "SOURCE_ENTITY": "PRODUCTION_RECORD",
                    "SOURCE_ROW_NUMBER": 24676,
                    "NORMALIZED_DATA": "null",
                }])
            return pd.DataFrame()

        def execute(self, sql, params=None):
            if self.active_transaction == 2:
                self.failure_writes.append((sql, params))
            return 1

    executor = Executor()
    repository = SnowflakeRepository.__new__(SnowflakeRepository)
    repository._init_continuity()
    repository.executor = executor
    repository.database = "EFNS_DEV"
    repository.schema_core = "CORE"
    repository.schema_raw = "RAW"
    repository.schema_reporting = "REPORTING"
    repository._one = lambda *_args, **_kwargs: {
        "STATUS": "FAILED", "SCHEMA_VERSION": load_mapping()["schema_version"]
    }
    repository.get_migration_retry_status = lambda _batch_id: {
        "complete": True, "issues": [], "status": "FAILED"
    }

    with pytest.raises(MigrationDataError, match="source row 24676"):
        repository.commit_migration_batch("batch-1")

    assert executor.rolled_back is True
    assert len(executor.failure_writes) == 2
    _insert_sql, insert_params = executor.failure_writes[1]
    assert insert_params[1:7] == (
        "batch-1", "__MIGRATION_COMMIT__", "PRODUCTION_RECORD",
        "NORMALIZE", "COMMIT",
        "Migration normalize failed for PRODUCTION_RECORD at source row 24676: "
        "a Ready lineage row has no normalized object.",
    )


def test_migration_sql_keeps_stage_and_tables_behind_app_owner():
    sql = Path("sql/11_eims_migration_foundation.sql").read_text(encoding="utf-8").upper()
    assert "ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE')" in sql
    assert "GRANT READ, WRITE ON STAGE EFNS_DEV.RAW.EIMS_MIGRATION_FILES TO ROLE EFNS_DEV_APP_OWNER" in sql
    assert "USE ROLE SYSADMIN" in sql
    assert "USE ROLE SECURITYADMIN" in sql
    assert "USE ROLE ACCOUNTADMIN" in sql
    assert "CREATE OR REPLACE PROCEDURE EFNS_DEV.RAW.CLEANUP_SYNTHETIC_MIGRATION" in sql
    assert "REJECTED_MANUAL_PROVENANCE_REVIEW_REQUIRED" in sql
    assert "DELETE FROM" not in sql
    assert "GRANT USAGE ON PROCEDURE EFNS_DEV.RAW.CLEANUP_SYNTHETIC_MIGRATION(VARCHAR)" in sql
    assert "GRANT DELETE ON TABLE EFNS_DEV.CORE.PRODUCTION_RECORD TO ROLE EFNS_DEV_APP_OWNER" not in sql
    assert "GRANT DELETE ON TABLE EFNS_DEV.RAW.IMPORT_BATCH TO ROLE EFNS_DEV_APP_OWNER" not in sql
    assert "FUTURE" not in sql
    assert "ALL TABLES" not in sql
    for role in ("EFNS_DEV_VIEWER", "EFNS_DEV_EDITOR", "EFNS_DEV_ADMIN", "EFNS_DEV_DEVELOPER"):
        assert f"TO ROLE {role};" not in sql


def test_migration_page_is_permission_guarded_and_navigation_is_internal():
    page = Path("app/pages/17_Migration_Import.py").read_text(encoding="utf-8")
    home = Path("app/Home.py").read_text(encoding="utf-8")
    navigation = Path("app/navigation.py").read_text(encoding="utf-8")
    assert "require_page_permission(Permission.IMPORT_DATA)" in page
    assert "17_Migration_Import.py" in home
    assert 'st.caption("Select a record to view its details.")' in navigation
    combined = page + navigation
    assert "LinkColumn" not in combined
    assert "href=" not in combined
    assert "query_params" not in combined
    assert '"Retry migration"' in page
    assert "get_migration_retry_status" in page
    assert "repair_migration_batch" in page
    assert "get_migration_commit_errors" in page


# These probes use only the existing synthetic named-column package.
def _edit_v3_entity(sources, mapping, entity, edit):
    filename = mapping["entities"][entity]["filename"]
    result = []
    for source in sources:
        if source.name == filename:
            frame = pd.read_csv(io.BytesIO(source.content), dtype=object, keep_default_na=False)
            frame = edit(frame.copy())
            source = MigrationSourceFile(filename, frame.to_csv(index=False).encode("utf-8-sig"))
        result.append(source)
    return result


def test_v3_exclusion_contract_scope_and_unchanged_schema():
    mapping = load_mapping(V3_MAPPING_PATH)
    assert mapping["schema_version"] == "EFNS-EIMS-DATAVERSE-3"
    assert len(mapping["entities"]) == 14
    inactive_entities = {"FLOCK_TRANSACTION", "QUOTA_TRANSACTION", "SALMONELLA_TEST", "PRODUCTION_RECORD"}
    for entity, spec in mapping["entities"].items():
        assert spec["exclude_when"][0] == {"source_field": "scribe_deletedon", "operator": "is_not_null"}
        assert len(spec["exclude_when"]) == (3 if entity in inactive_entities else 1)
        if entity in inactive_entities:
            assert spec["exclude_when"][1:] == [
                {"source_field": "statecode_displayname", "operator": "equals", "value": "Inactive"},
                {"source_field": "statecode", "operator": "equals", "value": 1},
            ]


@pytest.mark.parametrize("entity", ["ACCOUNT", "PRODUCTION_RECORD"])
@pytest.mark.parametrize("source_key", ["scribe_deletedon", "SCRIBE_DELETEDON"])
def test_soft_deleted_rows_are_preserved_only_in_raw_before_duplicate_validation(entity, source_key):
    sources, mapping, _ids = _v3_sources()
    baseline = analyze_migration_files(sources, mapping)
    def append_deleted(frame):
        deleted = {**frame.iloc[0].to_dict(), source_key: "2026-01-10T12:00:00Z"}
        return pd.concat([frame, pd.DataFrame([deleted])], ignore_index=True)
    analysis = analyze_migration_files(_edit_v3_entity(sources, mapping, entity, append_deleted), mapping)
    assert analysis.records == baseline.records  # Excluded duplicate IDs do not poison a live row.
    assert analysis.ready_count == baseline.ready_count
    assert analysis.excluded_count == 1
    assert analysis.rejected_count == 0 and analysis.errors.empty
    raw = next(row for row in analysis.raw_rows if row["VALIDATION_STATUS"] == "EXCLUDED")
    assert raw["RAW_DATA"][source_key.upper()] == "2026-01-10T12:00:00Z"
    assert raw["SOURCE_ID"] and raw["SOURCE_ROW_NUMBER"] == 3
    assert raw["NORMALIZED_DATA"] is None and raw["TARGET_ID"] is None
    assert raw["MATCH_STATUS"] is None
    assert "scribe_deletedon" in raw["VALIDATION_MESSAGES"][0]
    counts = analysis.reconciliation.set_index("SOURCE_ENTITY").loc[entity]
    assert counts["EXCLUDED_ROWS"] == 1 and counts["UNMATCHED_ROWS"] == 0
    assert counts["SOURCE_ROWS"] == counts["READY_ROWS"] + counts["REJECTED_ROWS"] + counts["EXCLUDED_ROWS"]


@pytest.mark.parametrize("entity", ["FLOCK_TRANSACTION", "QUOTA_TRANSACTION", "SALMONELLA_TEST", "PRODUCTION_RECORD"])
@pytest.mark.parametrize("field,value", [("statecode_displayname", "  iNaCtIvE  "), ("STATECODE", 1), ("statecode", 1.0)])
def test_only_statusless_activity_entities_exclude_inactive_rows(entity, field, value):
    sources, mapping, _ids = _v3_sources()
    sources = _edit_v3_entity(sources, mapping, entity, lambda frame: frame.assign(**{field: value}))
    analysis = analyze_migration_files(sources, mapping)
    assert analysis.excluded_count == 1
    assert analysis.records[entity] == []
    if entity != "SALMONELLA_TEST":
        assert analysis.errors.empty
    else:
        # The still-live sample cannot resolve an excluded test; it is a real rejection.
        assert analysis.rejected_count == 1
        assert analysis.errors["SOURCE_ENTITY"].tolist() == ["SALMONELLA_TEST_SAMPLE"]


def test_inactive_account_is_imported_with_status_and_keeps_live_child_links():
    sources, mapping, ids = _v3_sources()
    sources = _edit_v3_entity(sources, mapping, "ACCOUNT", lambda frame: frame.assign(statecode_displayname="Inactive"))
    analysis = analyze_migration_files(sources, mapping)
    assert analysis.excluded_count == 0 and analysis.rejected_count == 0
    assert analysis.records["ACCOUNT"][0]["STATUS"] == "Inactive"
    repo = MockRepository()
    repo.prepare_migration_batch({"MIGRATION_BATCH_ID": analysis.batch_id, "SCHEMA_VERSION": analysis.schema_version}, analysis.files, analysis.raw_rows)
    result = repo.commit_migration_batch(analysis.batch_id)
    assert result["counts"]["ACCOUNT"] == 1
    assert repo.get_account(ids["ACCOUNT"])["STATUS"] == "Inactive"
    assert result["counts"]["FLOCK"] == 1


def test_optional_exclusion_rules_leave_entity_import_unchanged():
    sources, mapping, _ids = _v3_sources()
    baseline = analyze_migration_files(sources, mapping)
    mapping["entities"]["PRODUCTION_RECORD"].pop("exclude_when")
    sources = _edit_v3_entity(sources, mapping, "PRODUCTION_RECORD", lambda frame: frame.assign(scribe_deletedon="2026-01-10", statecode_displayname="Inactive", statecode=1))
    analysis = analyze_migration_files(sources, mapping)
    assert analysis.records == baseline.records
    assert analysis.ready_count == baseline.ready_count
    assert analysis.excluded_count == 0 and analysis.errors.empty


def test_exclusions_are_not_rejections_and_failed_retry_and_repair_keep_them_separate():
    sources, mapping, ids = _v3_sources()
    def add_rows(frame):
        original = frame.iloc[0].to_dict()
        excluded = {**original, "scribe_deletedon": "2026-01-10", "new_account": ""}
        rejected = {**original, "new_marketingsid": "00000000-0000-0000-0000-000000000099", "new_account": ""}
        return pd.concat([frame, pd.DataFrame([excluded, rejected])], ignore_index=True)
    spec = mapping["entities"]["PRODUCTION_RECORD"]
    assert spec["field_map"]["PRODUCTION_ID"] == "new_marketingsid"
    sources = _edit_v3_entity(sources, mapping, "PRODUCTION_RECORD", add_rows)
    analysis = analyze_migration_files(sources, mapping)
    assert analysis.excluded_count == 1 and analysis.rejected_count == 1
    assert analysis.errors["SOURCE_ROW_NUMBER"].tolist() == [4]
    repo = MockRepository()
    batch = {"MIGRATION_BATCH_ID": analysis.batch_id, "SCHEMA_VERSION": analysis.schema_version, "PACKAGE_HASH": analysis.package_hash, "STATUS": "FAILED"}
    repo.prepare_migration_batch(batch, analysis.files, analysis.raw_rows)
    status = repo.get_migration_retry_status(analysis.batch_id)
    assert status["complete"] and status["retryable"]
    assert status["excluded_rows"] == 1 and status["rejected_rows"] == 1
    persisted = repo.get_migration_raw_rows(analysis.batch_id)
    assert len(persisted) == len(analysis.raw_rows)
    assert len(repo._migration_id_map) == analysis.ready_count
    categories = {row["ERROR_CATEGORY"] for row in repo._migration_errors}
    assert categories == {"EXCLUDED_BY_CONTRACT", "VALIDATION"}
    assert repo.get_migration_commit_errors(analysis.batch_id).empty
    counts = repo.get_migration_reconciliation(analysis.batch_id).set_index("SOURCE_ENTITY").loc["PRODUCTION_RECORD"]
    assert (counts["SOURCE_ROWS"], counts["READY_ROWS"], counts["REJECTED_ROWS"], counts["EXCLUDED_ROWS"]) == (3, 1, 1, 1)
    assert all("EXCLUDED_ROWS" not in row for row in repo._migration_reconciliation)
    excluded_raw = next(row for row in repo._migration_raw_rows if row["VALIDATION_STATUS"] == "EXCLUDED")
    repo._migration_raw_rows.remove(excluded_raw)
    repo._migration_errors = [row for row in repo._migration_errors if row["ERROR_CATEGORY"] != "EXCLUDED_BY_CONTRACT"]
    assert not repo.get_migration_retry_status(analysis.batch_id)["complete"]
    repo.repair_migration_batch(batch, analysis.files, analysis.raw_rows)
    assert repo.get_migration_retry_status(analysis.batch_id)["complete"]
    assert repo.get_migration_retry_status(analysis.batch_id)["excluded_rows"] == 1
    result = repo.commit_migration_batch(analysis.batch_id)
    assert result["counts"]["PRODUCTION_RECORD"] == 1
    assert repo.commit_migration_batch(analysis.batch_id)["idempotent"]
    assert len([r for r in repo._migration_errors if r["ERROR_CATEGORY"] == "EXCLUDED_BY_CONTRACT"]) == 1


def test_snowflake_exclusion_persistence_uses_existing_columns_and_retry_counts():
    from tests.test_snowflake_write_contracts import RecordingExecutor, _repo
    sources, mapping, _ids = _v3_sources()
    sources = _edit_v3_entity(sources, mapping, "PRODUCTION_RECORD", lambda frame: frame.assign(SCRIBE_DELETEDON="2026-01-10"))
    analysis = analyze_migration_files(sources, mapping)
    files = [{**row, "STAGE_PATH": "@synthetic/" + row["SOURCE_FILENAME"]} for row in analysis.files]
    batch = {"MIGRATION_BATCH_ID": analysis.batch_id, "SCHEMA_VERSION": analysis.schema_version, "STATUS": "FAILED"}
    stored = MockRepository()
    stored.prepare_migration_batch(batch, files, analysis.raw_rows)
    executor = RecordingExecutor()
    repo = _repo(executor)
    repo.prepare_migration_batch(batch, files, analysis.raw_rows)
    raw_params = next(rows for op,sql,rows in executor.calls if op == "executemany" and "INSERT INTO" in sql and ".MIGRATION_RAW_ROW " in sql)
    excluded = [row for row in raw_params if row[9] == "EXCLUDED"]
    assert len(raw_params) == len(analysis.raw_rows) and len(excluded) == 1
    assert excluded[0][6] is None and json.loads(excluded[0][8]) is None
    error_sql, error_params = next((sql,rows) for op,sql,rows in executor.calls if op == "executemany" and ".MIGRATION_ERROR " in sql)
    assert "ERROR_CATEGORY" in error_sql and error_params[0][-1] == "EXCLUDED_BY_CONTRACT"
    recon_sql, recon_rows = next((sql,rows) for op,sql,rows in executor.calls if op == "executemany" and ".MIGRATION_RECONCILIATION " in sql)
    assert "EXCLUDED_ROWS" not in recon_sql
    assert next(row for row in recon_rows if row[2] == "PRODUCTION_RECORD")[3:] == (1, 0, 0)
    def query(sql, params=None):
        if "COUNT(*) AS SOURCE_ROWS" in sql:
            for status in ("READY", "REJECTED", "EXCLUDED"):
                assert f"COALESCE(COUNT_IF(VALIDATION_STATUS = '{status}'), 0)" in sql
            rows = []
            for entity in mapping["entity_order"]:
                values = [r for r in stored._migration_raw_rows if r["SOURCE_ENTITY"] == entity]
                rows.append({"SOURCE_ENTITY": entity, "SOURCE_FILENAME": mapping["entities"][entity]["filename"], "SOURCE_ROWS": len(values), "READY_ROWS": sum(r["VALIDATION_STATUS"] == "READY" for r in values), "REJECTED_ROWS": 0, "EXCLUDED_ROWS": sum(r["VALIDATION_STATUS"] == "EXCLUDED" for r in values)})
            return pd.DataFrame(rows)
        if "AS MISSING_COUNT" in sql: return pd.DataFrame([{"MISSING_COUNT": 0}])
        if "AS ORPHAN_COUNT" in sql: return pd.DataFrame([{"ORPHAN_COUNT": 0}])
        if ".MIGRATION_BATCH " in sql: return stored.get_migration_batches()
        if ".MIGRATION_FILE " in sql: return pd.DataFrame(stored._migration_files)
        if ".MIGRATION_RECONCILIATION " in sql: return pd.DataFrame(stored._migration_reconciliation)
        raise AssertionError(sql)
    executor.query = query
    status = repo.get_migration_retry_status(analysis.batch_id)
    assert status["complete"] and status["retryable"]
    assert status["rejected_rows"] == 0 and status["excluded_rows"] == 1
    assert repo.get_migration_reconciliation(analysis.batch_id).set_index("SOURCE_ENTITY").loc["PRODUCTION_RECORD", "EXCLUDED_ROWS"] == 1
