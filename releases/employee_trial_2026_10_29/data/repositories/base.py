# ============================================================
# EFNS Prototype v0.1 — Repository Abstract Base
# ============================================================
"""Abstract base for data access. Implementations: Mock, Snowflake."""

from abc import ABC, abstractmethod
from typing import Optional

import pandas as pd


class RepositoryError(Exception):
    """Base exception for repository errors."""
    pass


class RepositoryConfigurationError(RepositoryError):
    """Raised when a persistent repository is not configured for use."""


class RepositoryConnectionError(RepositoryError):
    """Raised when a configured data service cannot be reached safely."""


class RepositoryOperationError(RepositoryError):
    """Safe, correlatable Snowflake operation failure.

    Bound values and raw server messages are deliberately excluded. Snowflake's
    query ID, error code, and SQLSTATE are safe operational references that an
    administrator can correlate with query history.
    """

    def __init__(
        self,
        operation: str,
        entity: str,
        *,
        query_id: str | None = None,
        error_code: str | None = None,
        sql_state: str | None = None,
        error_type: str | None = None,
    ) -> None:
        self.operation = str(operation or "SQL").upper()
        self.entity = str(entity or "Snowflake object").upper()
        self.query_id = query_id
        self.error_code = error_code
        self.sql_state = sql_state
        self.error_type = error_type
        references = []
        if query_id:
            references.append(f"query ID {query_id}")
        if error_code:
            references.append(f"code {error_code}")
        if sql_state:
            references.append(f"SQLSTATE {sql_state}")
        suffix = f" Reference: {', '.join(references)}." if references else ""
        super().__init__(
            f"Snowflake {self.operation} failed for {self.entity}.{suffix} "
            "Ask an administrator to correlate this reference with Snowflake query history."
        )


class MigrationDataError(RepositoryError):
    """Safe context for malformed persisted migration lineage."""

    def __init__(self, entity: str, operation: str, source_row: int, reason: str) -> None:
        self.entity = str(entity or "MIGRATION_BATCH").upper()
        self.operation = str(operation or "NORMALIZE").upper()
        self.source_row = int(source_row or 0)
        super().__init__(
            f"Migration {self.operation.lower()} failed for {self.entity} at source row "
            f"{self.source_row}: {reason}"
        )


class ConcurrencyError(RepositoryError):
    """Raised when a record changed since the editor last loaded it.

    Signals an optimistic-locking conflict: the caller supplied an
    ``EXPECTED_UPDATED_AT`` stamp that no longer matches the stored row,
    meaning another editor saved first. The caller should reload and
    reapply, rather than silently overwriting the newer version.
    """
    pass


def migration_commit_failure_details(error: Exception) -> tuple[str, str, str]:
    """Return non-sensitive entity, operation, and message for RAW tracking."""
    if isinstance(error, (RepositoryOperationError, MigrationDataError)):
        return error.entity[:100], error.operation[:255], str(error)[:2000]
    return (
        "MIGRATION_BATCH",
        "COMMIT",
        f"Migration commit failed ({type(error).__name__}). "
        "Source values and database error text were not stored.",
    )


class BaseRepository(ABC):
    def archive_source_file(self, filename, content, route, actor=None):
        raise NotImplementedError

    def get_source_file_bytes(self, file_id):
        raise NotImplementedError

    def get_source_files(self):
        raise NotImplementedError

    def record_source_parse(self, file_id, success, actor=None):
        raise NotImplementedError

    def get_production_match_decisions(self):
        raise NotImplementedError

    def get_flock_events(self, flock_id):
        raise NotImplementedError

    def get_flock_position(self, flock_id, as_of):
        raise NotImplementedError

    def create_flock_with_initial_position(self, record, effective_at, reason, request_id, actor=None):
        raise NotImplementedError

    def get_record_revisions(self):
        raise NotImplementedError

    def get_record_revisions_for(self, entity_type, entity_id, limit=50):
        """Read bounded history for one business record, never the full table."""
        raise NotImplementedError

    def stage_production_upload(self, batch, raw_rows, actor=None, review_again=False):
        raise NotImplementedError

    def stage_operational_review(self, batch, raw_rows):
        raise NotImplementedError

    def preview_flock_transaction_supplement(self, filename, content, binding):
        raise NotImplementedError

    def diagnose_flock_date_repair_context(self):
        raise NotImplementedError

    def preview_flock_date_repair(self, batch_id, basis, holds=None):
        raise NotImplementedError

    def commit_flock_date_repair(self, batch_id, basis, holds, review_token, *, confirmed=False, actor=None, progress=None):
        raise NotImplementedError

    def preview_flock_date_reversal(self, operation_id, basis):
        raise NotImplementedError

    def commit_flock_date_reversal(self, operation_id, basis, review_token, *, confirmed=False, actor=None):
        raise NotImplementedError

    def commit_flock_transaction_supplement(self, filename, content, binding, review_token, *, confirmed=False, actor=None):
        raise NotImplementedError

    def commit_staged_operational(self, import_id, records_by_entity, actor=None):
        raise NotImplementedError

    def get_source_raw_rows(self, file_id):
        raise NotImplementedError

    def get_facility_source_descriptions(self, facility_id):
        raise NotImplementedError

    def preview_count_source_supplement(self,plan):raise NotImplementedError
    def commit_count_source_supplement(self,plan,*,confirmed=False,actor=None,progress_callback=None):raise NotImplementedError
    def get_count_source_supplement_status(self,plan):raise NotImplementedError
    def archive_controlled_case(self,plan,blobs,*,confirmed=False,actor=None):raise NotImplementedError
    def stage_controlled_case(self,plan,*,confirmed=False,actor=None):raise NotImplementedError
    def preview_controlled_incremental(self,plan,phase):raise NotImplementedError
    def commit_controlled_incremental(self,plan,phase,review_token,*,confirmed=False,actor=None,progress_callback=None):raise NotImplementedError
    def get_controlled_incremental_status(self,plan,phase):raise NotImplementedError
    def verify_controlled_phase_a(self,plan):raise NotImplementedError

    def record_current_flock_quantity(self, record, request_id, expected_updated_at, reason, *, confirmed=False, actor=None, expected_bird_count=...):
        raise NotImplementedError

    def record_flock_disposal(self, record, request_id, plant, method, actor=None):
        raise NotImplementedError

    def create_record_once(self, entity, record, request_id, actor=None):
        raise NotImplementedError

    def get_source_review_rows(self, file_id):
        raise NotImplementedError

    def get_facility(self, facility_id):
        raise NotImplementedError

    def commit_staged_production(self, import_id, actor=None, new_observations_confirmed=False):
        raise NotImplementedError

    def match_production_producer(self, production_id, account_id=None, basis=None, actor=None):
        raise NotImplementedError

    def record_flock_event(self, flock_id, event_type, effective_at, reason, request_id, to_facility_id=None, supersedes_event_id=None, actor=None, position_confirmed=False):
        raise NotImplementedError

    def revise_record(self, entity, record_id, changes, reason, request_id, actor=None, business_at=None, expected_updated_at=None):
        raise NotImplementedError

    def create_manual_production(self, record, request_id, actor=None):
        raise NotImplementedError
    """Abstract repository interface for EFNS data access."""

    # ------------------------------------------------------------------
    # Accounts
    # ------------------------------------------------------------------

    @abstractmethod
    def get_accounts(
        self, statuses: tuple[str, ...] | None = None,
        role_field: str | None = None, keyword: str | None = None,
    ) -> pd.DataFrame:
        """Return all accounts."""
        ...

    @abstractmethod
    def get_account(self, account_id: str) -> Optional[dict]:
        """Return a single account by ID."""
        ...

    @abstractmethod
    def find_accounts_by_registration_number(
        self, registration_number: str
    ) -> pd.DataFrame:
        """Return every account matching an external registration number."""
        ...

    @abstractmethod
    def upsert_account(self, record: dict) -> str:
        """Insert or update an account. Returns account_id."""
        ...

    @abstractmethod
    def delete_account(self, account_id: str) -> bool:
        """Soft or hard delete. Returns True if deleted."""
        ...

    @abstractmethod
    def get_contacts(
        self, account_id: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
        keyword: str | None = None,
    ) -> pd.DataFrame:
        """Return migrated Dataverse contacts."""
        ...

    # Farm Locations / Dynamics "Other Addresses" (provisional)

    @abstractmethod
    def get_farm_locations(
        self, farm_location_id: Optional[str] = None,
        account_id: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
        keyword: str | None = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_farm_location(self, farm_location_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def upsert_farm_location(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_farm_location(self, farm_location_id: str) -> bool:
        ...

    # ------------------------------------------------------------------
    # Facilities
    # ------------------------------------------------------------------

    @abstractmethod
    def get_facilities(
        self, account_id: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def upsert_facility(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_facility(self, facility_id: str) -> bool:
        ...

    @abstractmethod
    def get_facility_details(
        self, facility_id: Optional[str] = None,
        account_id: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_facility_detail(self, detail_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def upsert_facility_detail(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_facility_detail(self, detail_id: str) -> bool:
        ...

    # ------------------------------------------------------------------
    # Flocks
    # ------------------------------------------------------------------

    @abstractmethod
    def get_flocks(
        self, account_id: Optional[str] = None, facility_id: Optional[str] = None,
        facility_detail_id: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_flock(self, flock_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def upsert_flock(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_flock(self, flock_id: str) -> bool:
        ...

    # ------------------------------------------------------------------
    # Flock Transactions
    # ------------------------------------------------------------------

    @abstractmethod
    def get_flock_transactions(
        self, flock_id: Optional[str] = None, account_id: Optional[str] = None,
        transaction_type: Optional[str] = None, date_from=None, date_to=None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def upsert_flock_transaction(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_flock_transaction(self, transaction_id: str) -> bool:
        ...

    # Quota management (provisional)
    @abstractmethod
    def get_quota_registrations(
        self,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        quota_type: Optional[str] = None,
        active_only: bool = False,
        statuses: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_quota_registration(self, quota_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def upsert_quota_registration(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_quota_registration(self, quota_id: str) -> bool:
        ...

    @abstractmethod
    def get_quota_transactions(
        self,
        account_id: Optional[str] = None,
        quota_id: Optional[str] = None,
        quota_type: Optional[str] = None,
        transaction_type: Optional[str] = None,
        date_from=None,
        date_to=None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_quota_transaction(self, transaction_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def get_quota_summary(
        self, as_of_date, quota_type: str,
        account_id: Optional[str] = None, status: Optional[str] = "Active",
    ) -> pd.DataFrame:
        """Return one row per qualifying Quota Registration."""
        ...

    @abstractmethod
    def upsert_quota_transaction(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_quota_transaction(self, transaction_id: str) -> bool:
        ...

    @abstractmethod
    def get_quota_allocations(
        self, quota_type: Optional[str] = None,
        province: Optional[str] = None,
        statuses: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        """Return historical EIMS quota allocations."""
        ...

    # Salmonella testing (provisional)
    @abstractmethod
    def get_salmonella_tests(
        self,
        account_id: Optional[str] = None,
        facility_id: Optional[str] = None,
        flock_id: Optional[str] = None,
        permit_number: Optional[str] = None,
        test_result: Optional[str] = None,
        inspector: Optional[str] = None,
        case_number: Optional[str] = None,
        invoice_number: Optional[str] = None,
        date_from=None,
        date_to=None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_salmonella_test(self, test_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def upsert_salmonella_test(self, record: dict) -> str:
        ...

    @abstractmethod
    def delete_salmonella_test(self, test_id: str) -> bool:
        ...

    @abstractmethod
    def get_salmonella_test_samples(self, test_id: Optional[str] = None) -> pd.DataFrame:
        """Extension point; sample fields await Dataverse metadata."""
        ...

    # ------------------------------------------------------------------
    # Imports & Production
    # ------------------------------------------------------------------

    @abstractmethod
    def create_import_batch(self, record: dict) -> str:
        """Create an import batch record. Returns import_id."""
        ...

    @abstractmethod
    def get_import_batches(self) -> pd.DataFrame:
        ...

    @abstractmethod
    def find_import_by_hash(self, file_hash: str) -> Optional[dict]:
        """Return an existing import batch for an exact SHA-256 hash."""
        ...

    @abstractmethod
    def import_production_bundle(
        self,
        batch: dict,
        raw_rows: list[dict],
        records: pd.DataFrame,
        allow_duplicate: bool = False,
    ) -> tuple[str, int]:
        """Persist batch, raw rows, and normalized rows atomically."""
        ...

    @abstractmethod
    def import_flock_quota_batch(
        self,
        batch: dict,
        quota_records: list[dict],
        flock_records: list[dict],
    ) -> dict:
        """Persist one validated Flock and Quota batch atomically."""
        ...

    @abstractmethod
    def import_operational_flock_quota_batch(
        self,
        batch: dict,
        records_by_entity: dict[str, list[dict]],
        raw_rows: list[dict],
    ) -> dict:
        """Persist accepted daily Flock/Quota rows and tracking data atomically."""
        ...

    @abstractmethod
    def insert_raw_rows(self, import_id: str, rows: list[dict]) -> int:
        """Preserve source rows and their technical validation state."""
        ...

    @abstractmethod
    def get_raw_rows(self, import_id: str) -> pd.DataFrame:
        """Return source rows stored for one import batch."""
        ...

    # Historical EIMS migration (provisional metadata contract)

    @abstractmethod
    def find_migration_by_hash(self, package_hash: str) -> Optional[dict]:
        ...

    @abstractmethod
    def get_migration_batches(self) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_migration_raw_rows(self, batch_id: str) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_migration_reconciliation(self, batch_id: str) -> pd.DataFrame:
        """Return safe per-entity source, validation, and inserted counts."""
        ...

    @abstractmethod
    def get_migration_commit_errors(self, batch_id: str) -> pd.DataFrame:
        """Return sanitized commit failures without row-level validation details."""
        ...

    @abstractmethod
    def stage_migration_file(self, batch_id: str, filename: str, content: bytes) -> str:
        ...

    @abstractmethod
    def prepare_migration_batch(self, batch: dict, files: list[dict], raw_rows: list[dict]) -> str:
        ...

    @abstractmethod
    def get_migration_retry_status(self, batch_id: str) -> dict:
        """Return integrity checks and retry eligibility for a saved batch."""
        ...

    @abstractmethod
    def repair_migration_batch(self, batch: dict, files: list[dict], raw_rows: list[dict]) -> str:
        """Safely add missing lineage records to the same failed batch."""
        ...

    @abstractmethod
    def commit_migration_batch(self, batch_id: str) -> dict:
        ...

    @abstractmethod
    def preview_historical_corrections(self, batch_id: str):
        """Classify rejected historical rows without changing migration state."""
        ...

    @abstractmethod
    def get_historical_correction_status(self, batch_id: str) -> Optional[dict]:
        """Return the persisted correction-batch status for an original batch."""
        ...

    @abstractmethod
    def commit_historical_corrections(self, batch_id: str) -> dict:
        """Persist a separate idempotent correction batch and eligible CORE rows."""
        ...

    @abstractmethod
    def cleanup_synthetic_migration(self, batch_id: str) -> bool:
        """Fail closed until synthetic provenance and shared references are reviewed."""
        ...

    def get_historical_correction_decisions(self, batch_id: str) -> pd.DataFrame:
        """Append-only manual decisions, scoped to the original migration batch."""
        raise NotImplementedError

    def get_historical_correction_source(self, batch_id: str, raw_id: str) -> dict:
        raise NotImplementedError

    def preview_historical_correction_review(self, batch_id: str):
        """Revalidate persistent decisions; returns a versioned review token."""
        raise NotImplementedError

    def save_historical_correction_decision(self, batch_id, raw_id, changes, basis,
                                          expected_version, request_id, *, confirmed=False, actor=None):
        raise NotImplementedError

    def commit_historical_correction_review(self, batch_id, review_token, *, actor=None):
        """Re-read decisions and atomically commit CORE, tracking and audit."""
        raise NotImplementedError

    @abstractmethod
    def insert_production_records(self, records: pd.DataFrame, import_id: str) -> int:
        """Insert production records. Returns count inserted."""
        ...

    @abstractmethod
    def get_production_records(
        self,
        reporting_year: Optional[int] = None,
        reporting_week: Optional[int] = None,
        grader_number: Optional[str] = None,
        barn_identity: Optional[str] = None,
        egg_colour: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> pd.DataFrame:
        ...

    @abstractmethod
    def get_production_summary_metrics(self) -> dict:
        """Return aggregate summary metrics for the home page."""
        ...

    def get_production_report_records(self, start_week: int, end_week: int) -> pd.DataFrame:
        """Read complete CORE size/nest-run fields in an inclusive YYYYWW range."""
        raise NotImplementedError

    @abstractmethod
    def get_efc_dates(
        self, date_from: Optional[object] = None,
        date_to: Optional[object] = None,
    ) -> pd.DataFrame:
        """Return the deduplicated EFC reporting date dimension."""
        ...

    @abstractmethod
    def get_dashboard_metrics(self) -> dict:
        """Return operational counts used by the dashboard."""
        ...
