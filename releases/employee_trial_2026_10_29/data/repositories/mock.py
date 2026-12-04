# ============================================================
# EFNS Prototype v0.1 — Mock Repository
# ============================================================
"""In-memory repository using pandas DataFrames for local development."""

from __future__ import annotations

from data.quota_types import quota_type_key
from data.producer_identity import text as optional_reference

from data.archive_scope import archive_checked_import
from data.dashboard_metrics import recent_quota_transaction_count

import datetime as dt
import copy
import uuid
from typing import Optional

import pandas as pd

from data.repositories.base import BaseRepository, ConcurrencyError, RepositoryError, migration_commit_failure_details
from data.synthetic import generate_all
from data.record_safety import guarded_delete,locked_frame,serialized_write
from data.repositories.continuity import ContinuityRepository
from data.repositories.correction_review import CorrectionReviewRepository
from data.repositories.flock_supplement import FlockSupplementRepository
from data.repositories.flock_date_repair import FlockDateRepairRepository
from data.repositories.controlled_supplements import ControlledSupplementRepository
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


def _stamp(value) -> Optional[str]:
    """Normalise an UPDATED_AT value to a comparable string.

    Records read back through pandas surface as ``pd.Timestamp`` while
    freshly written values are ``datetime.datetime``; comparing their ISO
    strings keeps optimistic-locking checks reliable across both types.
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        return pd.Timestamp(value).isoformat()
    except (ValueError, TypeError):
        return str(value)


class MockRepository(ControlledSupplementRepository, FlockDateRepairRepository, FlockSupplementRepository, CorrectionReviewRepository, ContinuityRepository, BaseRepository):
    """
    In-memory data store for prototyping without Snowflake.

    Uses synthetic data generated on init. Data is ephemeral (resets on restart).
    """

    def __init__(self, seed: int = 42):
        self._init_continuity()
        self._continuity_rows["PRODUCTION_REPLACEMENT_BACKUP"] = []
        data = generate_all(seed=seed)
        self._accounts = data["accounts"].copy()
        self._contacts = pd.DataFrame(columns=["CONTACT_ID", "ACCOUNT_ID", "FULL_NAME", "STATUS"])
        self._farm_locations = data["farm_locations"].copy()
        self._facilities = data["facilities"].copy()
        self._facility_details = data["facility_details"].copy()
        self._flocks = data["flocks"].copy()
        self._flock_transactions = data["flock_transactions"].copy()
        self._flock_transactions["COUNT_SOURCE_LABEL"] = None
        self._quota_registrations = data["quota_registrations"].copy()
        self._quota_transactions = data["quota_transactions"].copy()
        self._quota_transactions["LEASE_STATUS"] = None
        self._quota_allocations = pd.DataFrame(columns=["QUOTA_ALLOCATION_ID", "QUOTA_TYPE", "PROVINCE", "STATUS"])
        self._salmonella_tests = data["salmonella_tests"].copy()
        self._salmonella_test_samples = data["salmonella_test_samples"].copy()
        self._production = data["production"].copy()
        self._size_breakdown = data["size_breakdown"].copy()
        from data.efc_calendar import synthetic_efc_calendar
        self._efc_dates = pd.concat([synthetic_efc_calendar(year) for year in range(dt.date.today().year-1,dt.date.today().year+2)],ignore_index=True)
        self._import_batches: list[dict] = []
        self._raw_rows: list[dict] = []
        self._migration_batches: list[dict] = []
        self._migration_files: list[dict] = []
        self._migration_raw_rows: list[dict] = []
        self._migration_id_map: list[dict] = []
        self._migration_errors: list[dict] = []
        self._migration_reconciliation: list[dict] = []
        self._migration_correction_batches: list[dict] = []
        self._migration_correction_rows: list[dict] = []
        self._migration_correction_decisions: list[dict] = []
        self._migration_review_audit: list[dict] = []
        # Link production to a synthetic import batch
        self._ensure_default_batch()

    def _ensure_default_batch(self):
        import_id = str(uuid.uuid4())
        batch = {
            "IMPORT_ID": import_id,
            "FILENAME": "synthetic_baseline.csv",
            "SOURCE": "Synthetic Generator",
            "REPORTING_YEAR": dt.date.today().year,
            "REPORTING_WEEK": 1,
            "UPLOAD_TIMESTAMP": dt.datetime.now(dt.timezone.utc),
            "CREATED_AT": dt.datetime.now(dt.timezone.utc),
            "UPDATED_AT": dt.datetime.now(dt.timezone.utc),
            "STATUS": "Committed",
            "ROW_COUNT": len(self._production),
            "ERROR_COUNT": 0,
            "NOTES": "Synthetic baseline data generated for prototyping.",
        }
        self._import_batches.append(batch)
        self._production["IMPORT_ID"] = import_id

    @locked_frame
    def _upsert_frame(self, attribute: str, key: str, record: dict) -> str:
        """Apply one timestamped, optimistic-locking upsert to a data frame."""
        values = dict(record)
        expected = values.pop("EXPECTED_UPDATED_AT", None)
        entity_id = values.get(key) or str(uuid.uuid4())
        values[key] = entity_id
        frame = getattr(self, attribute)
        for column in values:
            if column not in frame.columns:
                frame[column] = None
        matches = frame[frame[key] == entity_id].index
        if len(matches):
            if len(matches)!=1:raise RepositoryError('Record identity is duplicated; no update accepted.')
            for column in ('UPDATED_AT',):
                if column in frame:frame[column]=frame[column].astype(object)
            index = matches[0]
            if expected is not None and _stamp(frame.loc[index].get("UPDATED_AT")) != _stamp(expected):
                raise ConcurrencyError(
                    "This record changed after it was opened. Reload it before saving again."
                )
            now=pd.Timestamp(dt.datetime.now(dt.timezone.utc))
            previous=pd.Timestamp(frame.loc[index].get("UPDATED_AT"))
            if previous.tzinfo is None: previous=previous.tz_localize('UTC')
            values["UPDATED_AT"] = max(now,previous+pd.Timedelta(1,unit='ns'))
            for column, value in values.items():
                frame.loc[index, column] = value
        else:
            if expected is not None:
                raise ConcurrencyError("This record no longer exists. Return to the list and reload.")
            now = dt.datetime.now(dt.timezone.utc)
            values.setdefault("CREATED_AT", now)
            values["UPDATED_AT"] = now
            frame = pd.concat([frame, pd.DataFrame([values])], ignore_index=True)
            setattr(self, attribute, frame)
        return entity_id

    # ------------------------------------------------------------------
    # Accounts
    # ------------------------------------------------------------------

    def get_accounts(self, statuses=None, role_field=None, keyword=None) -> pd.DataFrame:
        frame = self._accounts.copy()
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        if role_field:
            from data.constants import ACCOUNT_ROLE_FIELDS
            if role_field not in {field for field, _ in ACCOUNT_ROLE_FIELDS}:
                raise ValueError("Unknown Account role view.")
            frame = frame[frame[role_field].fillna(False).astype(bool)]
        if keyword:
            mask = frame[["ORGANIZATION_NAME", "REGISTRATION_NUMBER", "CITY", "CONTACT_PHONE", "CONTACT_EMAIL"]].fillna("").astype(str).apply(
                lambda column: column.str.contains(keyword, case=False, regex=False)
            ).any(axis=1)
            frame = frame[mask]
        return frame.drop_duplicates("ACCOUNT_ID").copy()

    def get_account(self, account_id: str) -> Optional[dict]:
        match = self._accounts[self._accounts["ACCOUNT_ID"] == account_id]
        return match.iloc[0].to_dict() if len(match) else None

    def find_accounts_by_registration_number(
        self, registration_number: str
    ) -> pd.DataFrame:
        value = str(registration_number).strip().casefold()
        if not value:
            return self._accounts.iloc[0:0].copy()
        matches = (
            self._accounts["REGISTRATION_NUMBER"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.casefold()
            == value
        )
        return self._accounts[matches].copy()

    @serialized_write
    def upsert_account(self, record: dict) -> str:
        record = normalize_optional_account_links(record)
        for field in ("LATITUDE", "LONGITUDE"):
            if field in record:
                record[field] = parse_optional_coordinate(record[field], field)
        aid = record.get("ACCOUNT_ID") or str(uuid.uuid4())
        registration = str(record.get("REGISTRATION_NUMBER") or "").strip()
        if registration:
            duplicates = self.find_accounts_by_registration_number(registration)
            duplicates = duplicates[duplicates["ACCOUNT_ID"] != aid]
            if not duplicates.empty:
                raise ValueError("Registration Number is already used by another Account.")
        for field, label in (
            ("PARENT_ACCOUNT_ID", "Parent Account"),
            ("GRADING_STATION_ACCOUNT_ID", "Grading Station"),
            ("PULLET_GROWER_ACCOUNT_ID", "Pullet Grower Account"),
        ):
            related_id = record.get(field)
            if related_id == aid:
                raise ValueError(f"Account cannot reference itself as {label}.")
            if related_id and self.get_account(related_id) is None:
                raise ValueError(f"{label} must reference an existing Account.")
        from data.account_relationships import validate_spent_fowl_link
        record = validate_spent_fowl_link(self, record)
        record["ACCOUNT_ID"] = aid
        return self._upsert_frame("_accounts", "ACCOUNT_ID", record)

    @guarded_delete
    def delete_account(self, account_id: str) -> bool:
        lookup_columns = (
            "SPENT_FOWL_PLANS_ACCOUNT_ID",
            "PARENT_ACCOUNT_ID",
            "GRADING_STATION_ACCOUNT_ID",
            "PULLET_GROWER_ACCOUNT_ID",
        )
        lookup_reference = any(
            column in self._accounts.columns
            and bool((self._accounts[column] == account_id).any())
            for column in lookup_columns
        )
        references = (
            lookup_reference
            or not self.get_farm_locations(account_id=account_id).empty
            or not self.get_facilities(account_id=account_id).empty
            or not self.get_flocks(account_id=account_id).empty
            or not self.get_quota_registrations(account_id=account_id).empty
            or not self.get_salmonella_tests(account_id=account_id).empty
        )
        if references:
            raise ValueError("Account cannot be deleted while related records exist.")
        before = len(self._accounts)
        self._accounts = self._accounts[self._accounts["ACCOUNT_ID"] != account_id]
        return len(self._accounts) < before

    def get_contacts(self, account_id=None, statuses=None, keyword=None) -> pd.DataFrame:
        frame = self._contacts.copy()
        if account_id:
            frame = frame[frame["ACCOUNT_ID"] == account_id]
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        if keyword and not frame.empty:
            fields = [field for field in ("FULL_NAME", "EMAIL", "PHONE", "JOB_TITLE") if field in frame]
            mask = frame[fields].fillna("").astype(str).apply(
                lambda column: column.str.contains(keyword, case=False, regex=False)
            ).any(axis=1)
            frame = frame[mask]
        return frame.copy()

    # Farm Locations / Dynamics "Other Addresses" (provisional)

    def get_farm_locations(self, farm_location_id=None, account_id=None, statuses=None, keyword=None) -> pd.DataFrame:
        frame = self._farm_locations.copy()
        if farm_location_id:
            frame = frame[frame["FARM_LOCATION_ID"] == farm_location_id]
        if account_id:
            frame = frame[frame["ACCOUNT_ID"] == account_id]
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        if keyword:
            account_names = self._accounts.set_index("ACCOUNT_ID")["ORGANIZATION_NAME"]
            searchable = frame.assign(ACCOUNT_NAME=frame["ACCOUNT_ID"].map(account_names))
            fields = ["LOCATION_NAME", "ACCOUNT_NAME", "CITY", "POSTAL_CODE", "PHONE"]
            mask = searchable[fields].fillna("").astype(str).apply(
                lambda column: column.str.contains(keyword, case=False, regex=False)
            ).any(axis=1)
            frame = frame[mask]
        return frame.drop_duplicates("FARM_LOCATION_ID").copy()

    def get_farm_location(self, farm_location_id: str) -> Optional[dict]:
        matches = self._farm_locations[self._farm_locations["FARM_LOCATION_ID"] == farm_location_id]
        return matches.iloc[0].to_dict() if not matches.empty else None

    @serialized_write
    def upsert_farm_location(self, record: dict) -> str:
        errors = validate_farm_location(self, record)
        if errors:
            raise ValueError(" ".join(errors))
        return self._upsert_frame("_farm_locations", "FARM_LOCATION_ID", record)

    @guarded_delete
    def delete_farm_location(self, farm_location_id: str) -> bool:
        before = len(self._farm_locations)
        self._farm_locations = self._farm_locations[
            self._farm_locations["FARM_LOCATION_ID"] != farm_location_id
        ]
        return len(self._farm_locations) < before

    # ------------------------------------------------------------------
    # Facilities
    # ------------------------------------------------------------------

    def get_facilities(self, account_id: Optional[str] = None, statuses=None) -> pd.DataFrame:
        df = self._facilities.copy()
        if account_id:
            df = df[df["ACCOUNT_ID"] == account_id]
        if statuses is not None:
            df = df[df["STATUS"].isin(statuses)]
        return df

    @serialized_write
    def upsert_facility(self, record: dict) -> str:
        with self._continuity_transaction():
            self.check_facility_ownership(record)
            return self._upsert_frame("_facilities", "FACILITY_ID", record)

    @guarded_delete
    def delete_facility(self, facility_id: str) -> bool:
        self.check_facility_history(facility_id)
        if not self.get_flocks(facility_id=facility_id).empty or not self.get_facility_details(facility_id).empty:
            raise ValueError("Facility cannot be deleted while related records exist.")
        before = len(self._facilities)
        self._facilities = self._facilities[self._facilities["FACILITY_ID"] != facility_id]
        return len(self._facilities) < before

    def get_facility_details(self, facility_id: Optional[str] = None, account_id=None, statuses=None) -> pd.DataFrame:
        frame = self._facility_details.copy()
        if facility_id:
            frame = frame[frame["FACILITY_ID"] == facility_id]
        if account_id:
            facility_ids = set(self._facilities.loc[self._facilities["ACCOUNT_ID"] == account_id, "FACILITY_ID"])
            frame = frame[frame["FACILITY_ID"].isin(facility_ids)]
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        return frame

    def get_facility_detail(self, detail_id: str) -> Optional[dict]:
        matches = self._facility_details[
            self._facility_details["FACILITY_DETAIL_ID"] == detail_id
        ]
        return matches.iloc[0].to_dict() if not matches.empty else None

    @serialized_write
    def upsert_facility_detail(self, record: dict) -> str:
        facility_id = record.get("FACILITY_ID")
        if not facility_id or facility_id not in set(self._facilities["FACILITY_ID"]):
            raise ValueError("Facility Detail requires an existing Facility.")
        return self._upsert_frame("_facility_details", "FACILITY_DETAIL_ID", record)

    @guarded_delete
    def delete_facility_detail(self, detail_id: str) -> bool:
        if "FACILITY_DETAIL_ID" in self._flocks and bool(
            (self._flocks["FACILITY_DETAIL_ID"] == detail_id).any()
        ):
            raise ValueError("Facility Detail cannot be deleted while a Flock references it.")
        before = len(self._facility_details)
        self._facility_details = self._facility_details[
            self._facility_details["FACILITY_DETAIL_ID"] != detail_id
        ]
        return len(self._facility_details) < before

    # ------------------------------------------------------------------
    # Flocks
    # ------------------------------------------------------------------

    def get_flocks(
        self, account_id: Optional[str] = None, facility_id: Optional[str] = None,
        facility_detail_id=None, statuses=None,
    ) -> pd.DataFrame:
        df = self._flocks.copy()
        if account_id:
            df = df[df["ACCOUNT_ID"] == account_id]
        if facility_id:
            df = df[df["FACILITY_ID"] == facility_id]
        if facility_detail_id:
            df = df[df["FACILITY_DETAIL_ID"] == facility_detail_id]
        if statuses is not None:
            df = df[df["STATUS"].isin(statuses)]
        return df

    def get_flock(self, flock_id: str) -> Optional[dict]:
        match = self._flocks[self._flocks["FLOCK_ID"] == flock_id]
        return match.iloc[0].to_dict() if len(match) else None

    @serialized_write
    def upsert_flock(self, record: dict) -> str:
        with self._continuity_transaction():
            record = normalize_flock_dates(record)
            self.check_flock_reference_change(record)
            errors = validate_flock(self, record)
            if errors:
                raise ValueError(" ".join(errors))
            return self._upsert_frame("_flocks", "FLOCK_ID", record)

    @guarded_delete
    def delete_flock(self, flock_id: str) -> bool:
        if not self.get_flock_events(flock_id).empty:
            raise RepositoryError("Flock cannot be deleted while business history exists.")
        production = self._production
        has_production = "FLOCK_ID" in production and bool((production["FLOCK_ID"] == flock_id).any())
        if (
            not self.get_flock_transactions(flock_id).empty
            or not self.get_salmonella_tests(flock_id=flock_id).empty
            or has_production
        ):
            raise ValueError("Flock cannot be deleted while related records exist.")
        before = len(self._flocks)
        self._flocks = self._flocks[self._flocks["FLOCK_ID"] != flock_id]
        return len(self._flocks) < before

    # ------------------------------------------------------------------
    # Flock Transactions
    # ------------------------------------------------------------------

    def get_flock_transactions(self, flock_id: Optional[str] = None, account_id=None, transaction_type=None, date_from=None, date_to=None) -> pd.DataFrame:
        df = self._flock_transactions.copy()
        if flock_id:
            df = df[df["FLOCK_ID"] == flock_id]
        if account_id:
            flock_ids = set(self._flocks.loc[self._flocks["ACCOUNT_ID"] == account_id, "FLOCK_ID"])
            df = df[df["FLOCK_ID"].isin(flock_ids)]
        if transaction_type:
            df = df[df["TRANSACTION_TYPE"] == transaction_type]
        dates = pd.to_datetime(df["TRANSACTION_DATE"], errors="coerce")
        if date_from is not None: df = df[dates >= pd.Timestamp(date_from)]
        if date_to is not None: df = df[dates <= pd.Timestamp(date_to)]
        return df

    @serialized_write
    def upsert_flock_transaction(self, record: dict) -> str:
        self._guard_applied_quantity_transaction(record.get('FLOCK_TRANSACTION_ID'))
        from data.validation import validate_flock_transaction, prepare_count_type
        from data.record_safety import read_record
        before = read_record(self, 'FLOCK_TRANSACTION', record['FLOCK_TRANSACTION_ID']) if record.get('FLOCK_TRANSACTION_ID') else None
        record = prepare_count_type(record, before)
        errors = validate_flock_transaction(self, record)
        if errors:
            raise ValueError(' '.join(errors))
        return self._upsert_frame("_flock_transactions", "FLOCK_TRANSACTION_ID", record)

    @guarded_delete
    def delete_flock_transaction(self, transaction_id: str) -> bool:
        self._guard_applied_quantity_transaction(transaction_id)
        before = len(self._flock_transactions)
        self._flock_transactions = self._flock_transactions[
            self._flock_transactions["FLOCK_TRANSACTION_ID"] != transaction_id
        ]
        return len(self._flock_transactions) < before

    # ------------------------------------------------------------------
    # Quota management
    # ------------------------------------------------------------------

    def get_quota_registrations(
        self,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        quota_type: Optional[str] = None,
        active_only: bool = False,
        statuses=None,
    ) -> pd.DataFrame:
        frame = self._quota_registrations.copy()
        if account_id:
            frame = frame[frame["ACCOUNT_ID"] == account_id]
        if status:
            frame = frame[frame["STATUS"] == status]
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        if quota_type:
            frame = frame[frame["QUOTA_TYPE"].map(quota_type_key) == quota_type_key(quota_type)]
        if active_only:
            today = pd.Timestamp(dt.date.today())
            frame = frame[frame["STATUS"] == "Active"]
            if "EFFECTIVE_DATE" in frame:
                frame = frame[
                    frame["EFFECTIVE_DATE"].isna()
                    | (pd.to_datetime(frame["EFFECTIVE_DATE"]) <= today)
                ]
            if "END_DATE" in frame:
                frame = frame[
                    frame["END_DATE"].isna()
                    | (pd.to_datetime(frame["END_DATE"]) >= today)
                ]
        return frame

    def get_quota_registration(self, quota_id: str) -> Optional[dict]:
        match = self._quota_registrations[self._quota_registrations["QUOTA_ID"] == quota_id]
        return match.iloc[0].to_dict() if len(match) else None

    @serialized_write
    def upsert_quota_registration(self, record: dict) -> str:
        errors = validate_quota_registration(self, record)
        if errors:
            raise ValueError(" ".join(errors))
        return self._upsert_frame("_quota_registrations", "QUOTA_ID", record)

    @guarded_delete
    def delete_quota_registration(self, quota_id: str) -> bool:
        if (
            not self.get_quota_transactions(quota_id=quota_id).empty
            or bool((self._flocks["QUOTA_ID"] == quota_id).any())
        ):
            raise ValueError("Quota Registration cannot be deleted while related records exist.")
        before = len(self._quota_registrations)
        self._quota_registrations = self._quota_registrations[
            self._quota_registrations["QUOTA_ID"] != quota_id
        ]
        return len(self._quota_registrations) < before

    def get_quota_transactions(
        self,
        account_id: Optional[str] = None,
        quota_id: Optional[str] = None,
        quota_type: Optional[str] = None,
        transaction_type: Optional[str] = None,
        date_from=None,
        date_to=None,
    ) -> pd.DataFrame:
        frame = self._quota_transactions.copy()
        if account_id:
            frame = frame[
                (frame["OWNER_ACCOUNT_ID"] == account_id)
                | (frame["RELATED_ACCOUNT_ID"] == account_id)
            ]
        if optional_reference(quota_id):
            frame = frame[frame["QUOTA_ID"] == quota_id]
        if transaction_type:
            frame = frame[frame["TRANSACTION_TYPE"] == transaction_type]
        if quota_type:
            quota_ids = set(
                self.get_quota_registrations(quota_type=quota_type)["QUOTA_ID"]
            )
            frame = frame[frame["QUOTA_ID"].isin(quota_ids)]
        dates = pd.to_datetime(frame["EFFECTIVE_DATE"], errors="coerce")
        if date_from is not None:
            frame = frame[dates >= pd.Timestamp(date_from)]
            dates = pd.to_datetime(frame["EFFECTIVE_DATE"], errors="coerce")
        if date_to is not None:
            frame = frame[dates <= pd.Timestamp(date_to)]
        from data.quota_lease_adjustments import attach_adjustments
        return attach_adjustments(self, frame)

    @serialized_write
    def upsert_quota_transaction(self, record: dict) -> str:
        from data.quota_leases import is_lease
        from data.quota_lease_persistence import save_new_lease, reject_saved_lease
        if is_lease(record):return save_new_lease(self,record)
        reject_saved_lease(self,record.get('QUOTA_TRANSACTION_ID'))
        errors = validate_quota_transaction(self, record)
        if errors:
            raise ValueError(" ".join(errors))
        quota = self.get_quota_registration(record["QUOTA_ID"])
        stored = dict(record, OWNER_ACCOUNT_ID=quota["ACCOUNT_ID"])
        return self._upsert_frame("_quota_transactions", "QUOTA_TRANSACTION_ID", stored)

    def get_quota_summary(self, as_of_date, quota_type, account_id=None, status="Active") -> pd.DataFrame:
        as_of = pd.Timestamp(as_of_date)
        quotas = self.get_quota_registrations(account_id=account_id, status=status, quota_type=quota_type).copy()
        if quotas.empty:
            return pd.DataFrame(columns=["QUOTA_ID", "ACCOUNT_ID", "REGISTRATION_NUMBER", "ACCOUNT_NAME", "ADDRESS", "CITY", "PROVINCE", "POSTAL_CODE", "PHONE", "FAX", "PRODUCER_ROLE", "ISSUANCE"])
        effective = pd.to_datetime(quotas["EFFECTIVE_DATE"], errors="coerce")
        end = pd.to_datetime(quotas["END_DATE"], errors="coerce")
        quotas = quotas[(effective.isna() | (effective <= as_of)) & (end.isna() | (end >= as_of))]
        accounts = self._accounts.set_index("ACCOUNT_ID")
        locations = self._farm_locations.copy()
        locations["_ACTIVE_RANK"] = locations["STATUS"].ne("Active").astype(int)
        locations = locations.sort_values(["ACCOUNT_ID", "_ACTIVE_RANK", "FARM_LOCATION_ID"]).drop_duplicates("ACCOUNT_ID")
        locations = locations.set_index("ACCOUNT_ID")
        rows = []
        for quota in quotas.drop_duplicates("QUOTA_ID").itertuples():
            account = accounts.loc[quota.ACCOUNT_ID] if quota.ACCOUNT_ID in accounts.index else {}
            location = locations.loc[quota.ACCOUNT_ID] if quota.ACCOUNT_ID in locations.index else {}
            rows.append({
                "QUOTA_ID": quota.QUOTA_ID, "ACCOUNT_ID": quota.ACCOUNT_ID,
                "REGISTRATION_NUMBER": account.get("REGISTRATION_NUMBER"),
                "ACCOUNT_NAME": account.get("ORGANIZATION_NAME"),
                "ADDRESS": location.get("ADDRESS_1"), "CITY": location.get("CITY"),
                "PROVINCE": location.get("PROVINCE"), "POSTAL_CODE": location.get("POSTAL_CODE"),
                "PHONE": location.get("PHONE") or account.get("CONTACT_PHONE"),
                "FAX": account.get("FAX"), "PRODUCER_ROLE": bool(account.get("PRODUCER_ROLE", False)),
                "ISSUANCE": None,
            })
        return pd.DataFrame(rows)

    def get_quota_transaction(self, transaction_id: str) -> Optional[dict]:
        matches = self._quota_transactions[
            self._quota_transactions["QUOTA_TRANSACTION_ID"] == transaction_id
        ]
        return matches.iloc[0].to_dict() if not matches.empty else None

    @guarded_delete
    def delete_quota_transaction(self, transaction_id: str) -> bool:
        from data.quota_lease_persistence import reject_saved_lease
        reject_saved_lease(self,transaction_id)
        if "RELATED_TRANSACTION_ID" in self._quota_transactions and bool(
            (self._quota_transactions["RELATED_TRANSACTION_ID"] == transaction_id).any()
        ):
            raise ValueError("Quota Transaction cannot be deleted while another transaction references it.")
        before = len(self._quota_transactions)
        self._quota_transactions = self._quota_transactions[
            self._quota_transactions["QUOTA_TRANSACTION_ID"] != transaction_id
        ]
        return len(self._quota_transactions) < before

    def get_quota_allocations(self, quota_type=None, province=None, statuses=None) -> pd.DataFrame:
        frame = self._quota_allocations.copy()
        if quota_type:
            frame = frame[frame["QUOTA_TYPE"].map(quota_type_key) == quota_type_key(quota_type)]
        if province:
            frame = frame[frame["PROVINCE"] == province]
        if statuses is not None:
            frame = frame[frame["STATUS"].isin(statuses)]
        return frame.copy()

    # ------------------------------------------------------------------
    # Salmonella tests
    # ------------------------------------------------------------------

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
        frame = self._salmonella_tests.copy()
        if account_id:
            frame = frame[frame["ACCOUNT_ID"] == account_id]
        if flock_id:
            frame = frame[frame["FLOCK_ID"] == flock_id]
        if facility_id:
            flock_ids = set(self.get_flocks(facility_id=facility_id)["FLOCK_ID"])
            frame = frame[frame["FLOCK_ID"].isin(flock_ids)]
        text_filters = (
            ("PERMIT_NUMBER", permit_number),
            ("TEST_RESULT", test_result),
            ("INSPECTOR", inspector),
            ("CASE_FILE_NUMBER", case_number),
            ("INVOICE_NUMBER", invoice_number),
        )
        for column, value in text_filters:
            if value:
                frame = frame[frame[column] == value]
        dates = pd.to_datetime(frame["TESTING_DATE"], errors="coerce")
        if date_from is not None:
            frame = frame[dates >= pd.Timestamp(date_from)]
            dates = pd.to_datetime(frame["TESTING_DATE"], errors="coerce")
        if date_to is not None:
            frame = frame[dates <= pd.Timestamp(date_to)]
        return frame

    def get_salmonella_test(self, test_id: str) -> Optional[dict]:
        match = self._salmonella_tests[
            self._salmonella_tests["SALMONELLA_TEST_ID"] == test_id
        ]
        return match.iloc[0].to_dict() if len(match) else None

    @serialized_write
    def upsert_salmonella_test(self, record: dict) -> str:
        errors = validate_salmonella_test(self, record)
        if errors:
            raise ValueError(" ".join(errors))
        return self._upsert_frame("_salmonella_tests", "SALMONELLA_TEST_ID", record)

    @guarded_delete
    def delete_salmonella_test(self, test_id: str) -> bool:
        before = len(self._salmonella_tests)
        self._salmonella_tests = self._salmonella_tests[
            self._salmonella_tests["SALMONELLA_TEST_ID"] != test_id
        ]
        return len(self._salmonella_tests) < before

    def get_salmonella_test_samples(self, test_id: Optional[str] = None) -> pd.DataFrame:
        frame = self._salmonella_test_samples.copy()
        if test_id and not frame.empty:
            frame = frame[frame["SALMONELLA_TEST_ID"] == test_id]
        return frame

    # ------------------------------------------------------------------
    # Imports & Production
    # ------------------------------------------------------------------

    def create_import_batch(self, record: dict) -> str:
        """Create an import batch record. Returns import_id."""
        import_id = record.get("IMPORT_ID", str(uuid.uuid4()))
        record["IMPORT_ID"] = import_id
        record.setdefault("UPLOAD_TIMESTAMP", dt.datetime.now(dt.timezone.utc))
        record.setdefault("CREATED_AT", dt.datetime.now(dt.timezone.utc))
        record.setdefault("UPDATED_AT", dt.datetime.now(dt.timezone.utc))
        record.setdefault("STATUS", "Uploaded")
        record.setdefault("ROW_COUNT", 0)
        record.setdefault("ERROR_COUNT", 0)
        self._import_batches.append(record)
        return import_id

    def get_import_batches(self) -> pd.DataFrame:
        return pd.DataFrame(self._import_batches)

    def find_import_by_hash(self, file_hash: str) -> Optional[dict]:
        for batch in self._import_batches:
            if batch.get("FILE_HASH") == file_hash:
                return dict(batch)
        return None

    @serialized_write
    @archive_checked_import
    def import_production_bundle(
        self,
        batch: dict,
        raw_rows: list[dict],
        records: pd.DataFrame,
        allow_duplicate: bool = False,
    ) -> tuple[str, int]:
        file_hash = batch.get("FILE_HASH")
        if file_hash and self.find_import_by_hash(file_hash) and not allow_duplicate:
            raise ValueError("This exact file has already been imported.")
        snapshots = (
            [dict(item) for item in self._import_batches],
            [dict(item) for item in self._raw_rows],
            self._production.copy(deep=True),
        )
        try:
            import_id = self.create_import_batch(dict(batch))
            self.insert_raw_rows(import_id, raw_rows)
            count = self.insert_production_records(records, import_id)
            return import_id, count
        except Exception:
            self._import_batches, self._raw_rows, self._production = snapshots
            raise

    @serialized_write
    @archive_checked_import
    def import_flock_quota_batch(
        self,
        batch: dict,
        quota_records: list[dict],
        flock_records: list[dict],
    ) -> dict:
        """Apply a validated mixed batch with in-memory rollback semantics."""
        file_hash = batch.get("FILE_HASH")
        if file_hash and self.find_import_by_hash(file_hash):
            raise ValueError("This exact file has already been imported.")
        snapshots = (
            self._quota_registrations.copy(deep=True),
            self._flocks.copy(deep=True),
            [dict(item) for item in self._import_batches],
        )
        created_count = 0
        updated_count = 0
        try:
            for source in quota_records:
                record = dict(source)
                action = record.pop("ACTION")
                registration = str(record.get("REGISTRATION_NUMBER") or "").strip()
                if action not in {"CREATE", "UPDATE"}:
                    raise ValueError("Unsupported quota import action.")
                if not registration.startswith("DEV_DEMO_"):
                    raise ValueError("Quota import is restricted to DEV_DEMO_ identifiers.")
                matches = self._quota_registrations[
                    self._quota_registrations["REGISTRATION_NUMBER"]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                    .str.casefold()
                    == registration.casefold()
                ]
                if action == "CREATE" and not matches.empty:
                    raise ValueError("Registration Number already exists and cannot be created.")
                if action == "UPDATE" and len(matches) != 1:
                    raise ValueError("Registration Number does not resolve to one existing record.")
                if action == "UPDATE" and str(matches.iloc[0]["QUOTA_ID"]) != str(record.get("QUOTA_ID")):
                    raise ValueError("Quota target changed after validation.")
                self.upsert_quota_registration(record)
                created_count += int(action == "CREATE")
                updated_count += int(action == "UPDATE")

            for source in flock_records:
                record = dict(source)
                action = record.pop("ACTION")
                record.pop("QUOTA_REGISTRATION_NUMBER", None)
                flock_number = str(record.get("FLOCK_NUMBER") or "").strip()
                if action not in {"CREATE", "UPDATE"}:
                    raise ValueError("Unsupported flock import action.")
                if not flock_number.startswith("DEV_DEMO_"):
                    raise ValueError("Flock import is restricted to DEV_DEMO_ identifiers.")
                matches = self._flocks[
                    self._flocks["FLOCK_NUMBER"]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                    .str.casefold()
                    == flock_number.casefold()
                ]
                if action == "CREATE" and not matches.empty:
                    raise ValueError("Flock Number already exists and cannot be created.")
                if action == "UPDATE" and len(matches) != 1:
                    raise ValueError("Flock Number does not resolve to one existing record.")
                if action == "UPDATE" and str(matches.iloc[0]["FLOCK_ID"]) != str(record.get("FLOCK_ID")):
                    raise ValueError("Flock target changed after validation.")
                permit = str(record.get("PERMIT_NUMBER") or "").strip().casefold()
                permit_matches = self._flocks[
                    self._flocks["PERMIT_NUMBER"].fillna("").astype(str).str.strip().str.casefold() == permit
                ]
                if action == "UPDATE" and record.get("FLOCK_ID"):
                    permit_matches = permit_matches[permit_matches["FLOCK_ID"] != record["FLOCK_ID"]]
                if permit and not permit_matches.empty:
                    raise ValueError("Permit Number is already used by another Flock.")
                self.upsert_flock(record)
                created_count += int(action == "CREATE")
                updated_count += int(action == "UPDATE")

            total_count = len(quota_records) + len(flock_records)
            import_id = self.create_import_batch(
                {
                    **batch,
                    "SOURCE": "Flock & Quota Import",
                    "WORKSHEET_NAME": "Batch Import",
                    "SOURCE_RECORD_COUNT": total_count,
                    "ROW_COUNT": total_count,
                    "ERROR_COUNT": int(batch.get("ERROR_COUNT", 0)),
                    "STATUS": "Committed",
                }
            )
            return {
                "import_id": import_id,
                "batch_id": batch.get("BATCH_ID"),
                "filename": batch.get("FILENAME"),
                "file_hash": file_hash,
                "total_count": total_count,
                "quota_count": len(quota_records),
                "flock_count": len(flock_records),
                "created_count": created_count,
                "updated_count": updated_count,
                "rejected_count": int(batch.get("ERROR_COUNT", 0)),
                "status": "Committed",
            }
        except Exception:
            self._quota_registrations, self._flocks, self._import_batches = snapshots
            raise

    @serialized_write
    @archive_checked_import
    def import_operational_flock_quota_batch(
        self,
        batch: dict,
        records_by_entity: dict[str, list[dict]],
        raw_rows: list[dict],
    ) -> dict:
        """Commit accepted operational rows with full in-memory rollback."""
        file_hash = batch.get("FILE_HASH")
        prepared = batch.get("_PREPARED_IMPORT_ID")
        duplicate = self.find_import_by_hash(file_hash) if file_hash else None
        if duplicate and not (prepared == duplicate["IMPORT_ID"] and duplicate["STATUS"] == "Staged"):
            raise ValueError("This exact upload has already been imported.")
        snapshots = (
            self._quota_registrations.copy(deep=True), self._flocks.copy(deep=True),
            self._flock_transactions.copy(deep=True), self._quota_transactions.copy(deep=True),
            [dict(item) for item in self._import_batches], [dict(item) for item in self._raw_rows],
            copy.deepcopy(self._continuity_rows),
        )
        frames = {
            "QUOTA_REGISTRATION": ("_quota_registrations", "QUOTA_ID"),
            "FLOCK": ("_flocks", "FLOCK_ID"),
            "FLOCK_TRANSACTION": ("_flock_transactions", "FLOCK_TRANSACTION_ID"),
            "QUOTA_TRANSACTION": ("_quota_transactions", "QUOTA_TRANSACTION_ID"),
        }
        counts = {entity: 0 for entity in frames}
        created_count = updated_count = 0
        try:
            for entity in frames:
                attribute, key = frames[entity]
                for source in records_by_entity.get(entity, []):
                    record = dict(source)
                    for reference in ('FACILITY_ID','FACILITY_DETAIL_ID','QUOTA_ID','RELATED_ACCOUNT_ID','RELATED_QUOTA_ID','RELATED_TRANSACTION_ID'):
                        if reference in record:record[reference]=optional_reference(record[reference])
                    action = record.pop("ACTION", "")
                    entity_id = record.get(key)
                    current_frame = getattr(self, attribute)
                    exists = entity_id in set(current_frame.get(key, pd.Series(dtype=str)).astype(str))
                    if action not in {"CREATE", "UPDATE"}:
                        raise ValueError("Unsupported operational import action.")
                    if action == "CREATE" and exists:
                        raise ValueError("A record selected for creation already exists.")
                    if action == "UPDATE" and not exists:
                        raise ValueError("A record selected for update no longer exists.")

                    if entity == "QUOTA_REGISTRATION":
                        if self.get_account(record.get("ACCOUNT_ID")) is None:
                            raise ValueError("Account no longer exists.")
                        self.upsert_quota_registration(record)
                    elif entity == "FLOCK":
                        if self.get_account(record.get("ACCOUNT_ID")) is None:
                            raise ValueError("Account no longer exists.")
                        facility_id = record.get("FACILITY_ID")
                        if facility_id:
                            matches = self._facilities[self._facilities["FACILITY_ID"] == facility_id]
                            facility = matches.iloc[0].to_dict() if len(matches) == 1 else None
                            if facility is None or str(facility.get("ACCOUNT_ID")) != str(record.get("ACCOUNT_ID")):
                                raise ValueError("Facility no longer belongs to the selected Account.")
                        detail_id = record.get("FACILITY_DETAIL_ID")
                        if optional_reference(detail_id):
                            details = self._facility_details[self._facility_details["FACILITY_DETAIL_ID"] == detail_id]
                            if len(details) != 1 or str(details.iloc[0].get("FACILITY_ID")) != str(facility_id):
                                raise ValueError("Facility Detail no longer belongs to the selected Facility.")
                        quota_id = record.get("QUOTA_ID")
                        if optional_reference(quota_id):
                            quota = self.get_quota_registration(quota_id)
                            if quota is None or str(quota.get("ACCOUNT_ID")) != str(record.get("ACCOUNT_ID")):
                                raise ValueError("Quota Registration no longer belongs to the selected Account.")
                        before_flock = self.get_flock(entity_id) if action == 'UPDATE' else None
                        if before_flock is not None:
                            from data.record_safety import validate_edit
                            from data.repositories.continuity import changed_attributes
                            self.check_flock_reference_change(record)
                            changes=validate_edit(self,'FLOCK',before_flock,changed_attributes(before_flock,record))
                            self._upsert_frame('_flocks','FLOCK_ID',dict(FLOCK_ID=entity_id,**changes,EXPECTED_UPDATED_AT=record.get('EXPECTED_UPDATED_AT')))
                        else:self.upsert_flock(record)
                        if before_flock is not None:
                            self.append_operational_flock_revision(None,batch,before_flock,self.get_flock(entity_id))
                    elif entity == "FLOCK_TRANSACTION":
                        from data.validation import validate_flock_transaction
                        from data.business_time import same_value
                        frame=getattr(self,attribute)
                        old=frame[frame[key]==entity_id].iloc[0].to_dict() if action=='UPDATE' else {}
                        if action=='CREATE' or any(not same_value(record.get(k),old.get(k)) for k in ('FLOCK_ID','TRANSACTION_TYPE','QUANTITY','TRANSACTION_DATE')):
                            errors=validate_flock_transaction(self,record)
                            if errors:raise RepositoryError(' '.join(errors))
                        self._guard_applied_quantity_transaction(entity_id)
                        if self.get_flock(record.get("FLOCK_ID")) is None:
                            raise ValueError("Flock no longer exists.")
                        self._upsert_frame(attribute, key, record)
                    else:
                        from data.validation import review_daily_quota_transaction
                        prior = current_frame[current_frame[key].astype(str) == str(entity_id)]
                        if len(prior)>1:raise RepositoryError('Target identity is duplicated; nothing committed.')
                        old = prior.iloc[0].to_dict() if action == 'UPDATE' else None
                        record, errors = review_daily_quota_transaction(self,record,old)
                        if errors:raise RepositoryError(' '.join(errors))
                        quota = self.get_quota_registration(record.get("QUOTA_ID"))
                        if quota is None:
                            raise ValueError("Quota Registration no longer exists.")
                        record["OWNER_ACCOUNT_ID"] = quota.get("ACCOUNT_ID")
                        if record.get("RELATED_ACCOUNT_ID") and self.get_account(record["RELATED_ACCOUNT_ID"]) is None:
                            raise ValueError("Related Account no longer exists.")
                        if record.get("RELATED_QUOTA_ID") and self.get_quota_registration(record["RELATED_QUOTA_ID"]) is None:
                            raise ValueError("Related Quota no longer exists.")
                        if record.get("RELATED_TRANSACTION_ID") and self.get_quota_transaction(record["RELATED_TRANSACTION_ID"]) is None:
                            raise ValueError("Related Transaction no longer exists.")
                        self._upsert_frame(attribute, key, record)
                    counts[entity] += 1
                    created_count += int(action == "CREATE")
                    updated_count += int(action == "UPDATE")

            total_count = sum(counts.values())
            values = {**batch,"SOURCE":"Daily Flock & Quota Import","SOURCE_RECORD_COUNT":len(raw_rows),"ROW_COUNT":total_count,"ERROR_COUNT":len(raw_rows)-total_count,"STATUS":"Committed"}
            if prepared:
                import_id=prepared
                for stored in self._import_batches:
                    if stored["IMPORT_ID"]==import_id: stored.update({key:value for key,value in values.items() if not key.startswith('_')})
            else:
                import_id=self.create_import_batch(values)
                self.insert_raw_rows(import_id,raw_rows)
            return {
                "import_id": import_id, "file_hash": file_hash, "filename": batch.get("FILENAME"),
                "total_count": total_count, "created_count": created_count,
                "updated_count": updated_count, "rejected_count": len(raw_rows) - total_count,
                "entity_counts": counts, "status": "Committed",
            }
        except Exception:
            (
                self._quota_registrations, self._flocks, self._flock_transactions,
                self._quota_transactions, self._import_batches, self._raw_rows,
                self._continuity_rows,
            ) = snapshots
            raise

    def insert_raw_rows(self, import_id: str, rows: list[dict]) -> int:
        for row in rows:
            stored = dict(row)
            stored.setdefault("RAW_ROW_ID", str(uuid.uuid4()))
            stored["IMPORT_ID"] = import_id
            stored.setdefault("VALIDATION_STATUS", "PENDING")
            stored.setdefault("MATCH_STATUS", "UNMATCHED")
            stored.setdefault("VALIDATION_MESSAGES", [])
            self._raw_rows.append(stored)
        return len(rows)

    def get_raw_rows(self, import_id: str) -> pd.DataFrame:
        rows = [row for row in self._raw_rows if row["IMPORT_ID"] == import_id]
        return pd.DataFrame(rows)

    def find_migration_by_hash(self, package_hash: str) -> Optional[dict]:
        return next((dict(row) for row in self._migration_batches if row.get("PACKAGE_HASH") == package_hash), None)

    def get_migration_batches(self) -> pd.DataFrame:
        return pd.DataFrame(self._migration_batches)

    def get_migration_raw_rows(self, batch_id: str) -> pd.DataFrame:
        return pd.DataFrame([dict(row) for row in self._migration_raw_rows if row["MIGRATION_BATCH_ID"] == batch_id])

    def get_migration_reconciliation(self, batch_id: str) -> pd.DataFrame:
        from data.migration import migration_reconciliation_counts
        return migration_reconciliation_counts(pd.DataFrame([
            dict(row) for row in self._migration_reconciliation
            if row["MIGRATION_BATCH_ID"] == batch_id
        ]))

    def get_migration_commit_errors(self, batch_id: str) -> pd.DataFrame:
        columns = ["CREATED_AT", "SOURCE_ENTITY", "FIELD_NAME", "ERROR_MESSAGE"]
        rows = [
            {column: row.get(column) for column in columns}
            for row in self._migration_errors
            if row["MIGRATION_BATCH_ID"] == batch_id
            and row.get("ERROR_CATEGORY") == "COMMIT"
        ]
        return pd.DataFrame(rows, columns=columns).sort_values(
            "CREATED_AT", ascending=False, ignore_index=True
        ) if rows else pd.DataFrame(columns=columns)

    def stage_migration_file(self, batch_id: str, filename: str, content: bytes) -> str:
        from data.migration import migration_stage_path
        del content
        return migration_stage_path(batch_id, filename)

    def prepare_migration_batch(self, batch: dict, files: list[dict], raw_rows: list[dict]) -> str:
        from data.migration_identity import scoped_raw_rows
        raw_rows = scoped_raw_rows(batch["MIGRATION_BATCH_ID"], raw_rows, allow_unassigned=True)
        package_hash = batch.get("PACKAGE_HASH")
        if package_hash and self.find_migration_by_hash(package_hash):
            raise ValueError("This exact migration package has already been prepared.")
        batch_id = batch["MIGRATION_BATCH_ID"]
        now = dt.datetime.now(dt.timezone.utc)
        stored = {
            **batch,
            "STATUS": batch.get("STATUS", "READY"),
            "SOURCE_FILE_COUNT": len(files),
            "SOURCE_ROW_COUNT": len(raw_rows),
            "READY_ROW_COUNT": sum(row.get("VALIDATION_STATUS") == "READY" for row in raw_rows),
            "REJECTED_ROW_COUNT": sum(row.get("VALIDATION_STATUS") == "REJECTED" for row in raw_rows),
            "CREATED_AT": now,
            "UPDATED_AT": now,
        }
        self._migration_batches.append(stored)
        for file in files:
            self._migration_files.append({**{k: v for k, v in file.items() if k != "CONTENT"}, "MIGRATION_BATCH_ID": batch_id})
        for row in raw_rows:
            item = {**row, "MIGRATION_BATCH_ID": batch_id, "CREATED_AT": now, "UPDATED_AT": now}
            self._migration_raw_rows.append(item)
            if item.get("VALIDATION_STATUS") == "READY" and item.get("TARGET_ID"):
                self._migration_id_map.append({
                    "MIGRATION_BATCH_ID": batch_id, "SOURCE_ENTITY": item["SOURCE_ENTITY"],
                    "SOURCE_ID": item.get("SOURCE_ID"), "TARGET_ID": item["TARGET_ID"], "STATUS": "READY",
                    "MIGRATION_RAW_ROW_ID": item["MIGRATION_RAW_ROW_ID"],
                })
            for message in item.get("VALIDATION_MESSAGES", []):
                self._migration_errors.append({
                    "MIGRATION_BATCH_ID": batch_id,
                    "SOURCE_FILENAME": item["SOURCE_FILENAME"],
                    "SOURCE_ENTITY": item["SOURCE_ENTITY"],
                    "SOURCE_ROW_NUMBER": item["SOURCE_ROW_NUMBER"],
                    "FIELD_NAME": str(message).split(" ", 1)[0].rstrip("."),
                    "ERROR_MESSAGE": str(message),
                    "ERROR_CATEGORY": "EXCLUDED_BY_CONTRACT" if item.get("VALIDATION_STATUS") == "EXCLUDED" else "VALIDATION",
                })
        for entity in sorted({row["SOURCE_ENTITY"] for row in raw_rows}):
            entity_rows = [row for row in raw_rows if row["SOURCE_ENTITY"] == entity]
            self._migration_reconciliation.append({
                "MIGRATION_BATCH_ID": batch_id,
                "SOURCE_ENTITY": entity,
                "SOURCE_ROWS": len(entity_rows),
                "READY_ROWS": sum(row["VALIDATION_STATUS"] == "READY" for row in entity_rows),
                "REJECTED_ROWS": sum(row["VALIDATION_STATUS"] == "REJECTED" for row in entity_rows),
                "INSERTED_ROWS": 0,
            })
        return batch_id

    def get_migration_retry_status(self, batch_id: str) -> dict:
        from data.migration import load_mapping_for_version

        batch = next((row for row in self._migration_batches if row["MIGRATION_BATCH_ID"] == batch_id), None)
        if not batch:
            return {
                "batch_id": batch_id, "status": "MISSING", "complete": False,
                "retryable": False, "issues": ["Migration batch was not found."],
                "missing_files": [],
            }
        contract = load_mapping_for_version(batch.get("SCHEMA_VERSION"))
        expected_files = {
            spec["filename"]: entity for entity, spec in contract["entities"].items()
        }
        files = [row for row in self._migration_files if row["MIGRATION_BATCH_ID"] == batch_id]
        raw_rows = [row for row in self._migration_raw_rows if row["MIGRATION_BATCH_ID"] == batch_id]
        reconciliation = [
            row for row in self._migration_reconciliation if row["MIGRATION_BATCH_ID"] == batch_id
        ]
        maps = [row for row in self._migration_id_map if row["MIGRATION_BATCH_ID"] == batch_id]
        errors = [row for row in self._migration_errors if row["MIGRATION_BATCH_ID"] == batch_id]
        issues: list[str] = []
        file_names = [row.get("SOURCE_FILENAME") for row in files]
        missing_files = sorted(set(expected_files) - set(file_names))
        unexpected_files = sorted(set(file_names) - set(expected_files))
        if missing_files:
            issues.append("Missing migration files: " + ", ".join(missing_files) + ".")
        if unexpected_files:
            issues.append("Unexpected migration files: " + ", ".join(unexpected_files) + ".")
        if len(file_names) != len(set(file_names)):
            issues.append("Duplicate migration file metadata is present.")

        ready_rows = sum(row.get("VALIDATION_STATUS") == "READY" for row in raw_rows)
        rejected_rows = sum(row.get("VALIDATION_STATUS") == "REJECTED" for row in raw_rows)
        expected_totals = {
            "SOURCE_ROW_COUNT": len(raw_rows),
            "READY_ROW_COUNT": ready_rows,
            "REJECTED_ROW_COUNT": rejected_rows,
        }
        for field, actual in expected_totals.items():
            if int(batch.get(field) or 0) != actual:
                issues.append(f"{field} does not match the saved RAW rows.")
        if int(batch.get("SOURCE_FILE_COUNT") or 0) != len(expected_files):
            issues.append("SOURCE_FILE_COUNT does not match the migration contract.")

        reconciliation_by_entity = {row.get("SOURCE_ENTITY"): row for row in reconciliation}
        for entity, spec in contract["entities"].items():
            entity_rows = [row for row in raw_rows if row.get("SOURCE_ENTITY") == entity]
            expected = (
                len(entity_rows),
                sum(row.get("VALIDATION_STATUS") == "READY" for row in entity_rows),
                sum(row.get("VALIDATION_STATUS") == "REJECTED" for row in entity_rows),
            )
            file_matches = [row for row in files if row.get("SOURCE_FILENAME") == spec["filename"]]
            if file_matches and (
                file_matches[0].get("SOURCE_ENTITY") != entity
                or int(file_matches[0].get("SOURCE_ROW_COUNT") or 0) != expected[0]
            ):
                issues.append(f"{spec['filename']} metadata does not match its RAW rows.")
            saved = reconciliation_by_entity.get(entity)
            if not saved:
                issues.append(f"Missing reconciliation for {entity}.")
            elif tuple(int(saved.get(field) or 0) for field in ("SOURCE_ROWS", "READY_ROWS", "REJECTED_ROWS")) != expected:
                issues.append(f"Reconciliation does not match RAW rows for {entity}.")

        expected_map_pairs = {
            (str(row.get("MIGRATION_RAW_ROW_ID")), str(row.get("SOURCE_ENTITY")), str(row.get("SOURCE_ID")), str(row.get("TARGET_ID")))
            for row in raw_rows
            if row.get("VALIDATION_STATUS") == "READY" and row.get("TARGET_ID") is not None
        }
        actual_map_pairs = {
            (str(row.get("MIGRATION_RAW_ROW_ID")), str(row.get("SOURCE_ENTITY")), str(row.get("SOURCE_ID")), str(row.get("TARGET_ID")))
            for row in maps
        }
        if expected_map_pairs - actual_map_pairs:
            issues.append("One or more Ready RAW rows are missing ID mappings.")
        if actual_map_pairs - expected_map_pairs:
            issues.append("One or more ID mappings do not match the saved RAW rows.")
        rejected_keys = {
            (row.get("SOURCE_FILENAME"), row.get("SOURCE_ENTITY"), row.get("SOURCE_ROW_NUMBER"))
            for row in raw_rows if row.get("VALIDATION_STATUS") == "REJECTED"
        }
        error_keys = {
            (row.get("SOURCE_FILENAME"), row.get("SOURCE_ENTITY"), row.get("SOURCE_ROW_NUMBER"))
            for row in errors
        }
        if rejected_keys - error_keys:
            issues.append("One or more rejected RAW rows are missing error details.")

        status = str(batch.get("STATUS") or "").upper()
        complete = not issues
        return {
            "batch_id": batch_id,
            "status": status,
            "complete": complete,
            "retryable": status == "FAILED" and complete,
            "issues": issues,
            "missing_files": missing_files,
            "source_rows": len(raw_rows),
            "ready_rows": ready_rows,
            "rejected_rows": rejected_rows,
            "excluded_rows": sum(row.get("VALIDATION_STATUS") == "EXCLUDED" for row in raw_rows),
        }

    def repair_migration_batch(self, batch: dict, files: list[dict], raw_rows: list[dict]) -> str:
        from data.migration_identity import scoped_raw_rows
        raw_rows = scoped_raw_rows(batch["MIGRATION_BATCH_ID"], raw_rows, allow_unassigned=True)
        batch_id = batch["MIGRATION_BATCH_ID"]
        stored = next((row for row in self._migration_batches if row["MIGRATION_BATCH_ID"] == batch_id), None)
        if not stored:
            raise ValueError("Migration batch was not found.")
        if str(stored.get("STATUS", "")).upper() != "FAILED":
            raise ValueError("Only a failed migration batch can be repaired for retry.")
        if stored.get("PACKAGE_HASH") != batch.get("PACKAGE_HASH") or stored.get("SCHEMA_VERSION") != batch.get("SCHEMA_VERSION"):
            raise ValueError("The uploaded package does not match the failed migration batch.")

        from data.migration import load_mapping_for_version
        contract = load_mapping_for_version(stored.get("SCHEMA_VERSION"))
        expected_names = {spec["filename"] for spec in contract["entities"].values()}
        supplied_names = {row["SOURCE_FILENAME"] for row in files}
        if supplied_names != expected_names:
            raise ValueError("Repair requires the same complete historical migration package.")

        snapshots = {
            name: [dict(row) for row in getattr(self, name)]
            for name in (
                "_migration_files", "_migration_raw_rows", "_migration_id_map",
                "_migration_errors", "_migration_reconciliation",
            )
        }
        batch_snapshot = dict(stored)
        try:
            existing_files = {
                row["SOURCE_FILENAME"]: row for row in self._migration_files
                if row["MIGRATION_BATCH_ID"] == batch_id
            }
            for row in files:
                current = existing_files.get(row["SOURCE_FILENAME"])
                if current and any(current.get(field) != row.get(field) for field in ("SOURCE_ENTITY", "FILE_HASH", "SOURCE_ROW_COUNT")):
                    raise ValueError(f"Saved metadata conflicts with {row['SOURCE_FILENAME']}.")
                if not current:
                    self._migration_files.append({
                        **{key: value for key, value in row.items() if key != "CONTENT"},
                        "MIGRATION_BATCH_ID": batch_id,
                    })

            existing_raw = {
                row["MIGRATION_RAW_ROW_ID"]: row for row in self._migration_raw_rows
                if row["MIGRATION_BATCH_ID"] == batch_id
            }
            now = dt.datetime.now(dt.timezone.utc)
            for row in raw_rows:
                current = existing_raw.get(row["MIGRATION_RAW_ROW_ID"])
                compare_fields = (
                    "SOURCE_FILENAME", "SOURCE_ENTITY", "SOURCE_ROW_NUMBER", "SOURCE_ID",
                    "TARGET_ID", "VALIDATION_STATUS", "MATCH_STATUS", "RAW_DATA",
                    "NORMALIZED_DATA", "VALIDATION_MESSAGES",
                )
                if current and any(current.get(field) != row.get(field) for field in compare_fields):
                    raise ValueError("Saved RAW data conflicts with the uploaded migration package.")
                if not current:
                    self._migration_raw_rows.append({
                        **row, "MIGRATION_BATCH_ID": batch_id,
                        "CREATED_AT": now, "UPDATED_AT": now,
                    })

            existing_pairs = {
                str(row["MIGRATION_RAW_ROW_ID"])
                for row in self._migration_id_map if row["MIGRATION_BATCH_ID"] == batch_id
            }
            for row in raw_rows:
                if row.get("VALIDATION_STATUS") != "READY" or row.get("TARGET_ID") is None:
                    continue
                pair = str(row["MIGRATION_RAW_ROW_ID"])
                if pair not in existing_pairs:
                    self._migration_id_map.append({
                        "MIGRATION_BATCH_ID": batch_id, "SOURCE_ENTITY": row["SOURCE_ENTITY"],
                        "SOURCE_ID": row.get("SOURCE_ID"), "TARGET_ID": row["TARGET_ID"],
                        "STATUS": "READY",
                        "MIGRATION_RAW_ROW_ID": row["MIGRATION_RAW_ROW_ID"],
                    })
                    existing_pairs.add(pair)

            existing_errors = {
                (row.get("SOURCE_FILENAME"), row.get("SOURCE_ENTITY"), row.get("SOURCE_ROW_NUMBER"), row.get("ERROR_MESSAGE"))
                for row in self._migration_errors if row["MIGRATION_BATCH_ID"] == batch_id
            }
            for row in raw_rows:
                for message in row.get("VALIDATION_MESSAGES", []):
                    key = (row["SOURCE_FILENAME"], row["SOURCE_ENTITY"], row["SOURCE_ROW_NUMBER"], str(message))
                    if key not in existing_errors:
                        self._migration_errors.append({
                            "MIGRATION_BATCH_ID": batch_id, "SOURCE_FILENAME": row["SOURCE_FILENAME"],
                            "SOURCE_ENTITY": row["SOURCE_ENTITY"], "SOURCE_ROW_NUMBER": row["SOURCE_ROW_NUMBER"],
                            "FIELD_NAME": str(message).split(" ", 1)[0].rstrip("."),
                            "ERROR_MESSAGE": str(message),
                            "ERROR_CATEGORY": "EXCLUDED_BY_CONTRACT" if row.get("VALIDATION_STATUS") == "EXCLUDED" else "VALIDATION",
                        })
                        existing_errors.add(key)

            reconciliation_by_entity = {
                row["SOURCE_ENTITY"]: row for row in self._migration_reconciliation
                if row["MIGRATION_BATCH_ID"] == batch_id
            }
            for entity in contract["entity_order"]:
                entity_rows = [row for row in raw_rows if row["SOURCE_ENTITY"] == entity]
                values = {
                    "SOURCE_ROWS": len(entity_rows),
                    "READY_ROWS": sum(row["VALIDATION_STATUS"] == "READY" for row in entity_rows),
                    "REJECTED_ROWS": sum(row["VALIDATION_STATUS"] == "REJECTED" for row in entity_rows),
                }
                current = reconciliation_by_entity.get(entity)
                if current:
                    current.update(values)
                else:
                    self._migration_reconciliation.append({
                        "MIGRATION_BATCH_ID": batch_id, "SOURCE_ENTITY": entity,
                        **values, "INSERTED_ROWS": 0,
                    })
            stored["UPDATED_AT"] = now
            status = self.get_migration_retry_status(batch_id)
            if not status["complete"]:
                raise ValueError("The failed migration batch is still incomplete: " + " ".join(status["issues"]))
        except Exception:
            for name, values in snapshots.items():
                setattr(self, name, values)
            stored.clear()
            stored.update(batch_snapshot)
            raise
        return batch_id

    @serialized_write
    def commit_migration_batch(self, batch_id: str) -> dict:
        batch = next((row for row in self._migration_batches if row["MIGRATION_BATCH_ID"] == batch_id), None)
        if not batch:
            raise ValueError("Migration batch was not found.")
        if batch.get("STATUS") == "COMMITTED":
            return {"batch_id": batch_id, "counts": dict(batch.get("COMMITTED_COUNTS", {})), "idempotent": True}
        retry_status = self.get_migration_retry_status(batch_id)
        if not retry_status["complete"]:
            raise ValueError("Migration batch is incomplete: " + " ".join(retry_status["issues"]))
        if str(batch.get("STATUS", "")).upper() not in {"READY", "PARTIAL", "FAILED"}:
            raise ValueError("Migration batch status is not eligible for commit.")
        entity_frames = {
            "ACCOUNT": ("_accounts", "ACCOUNT_ID"),
            "CONTACT": ("_contacts", "CONTACT_ID"),
            "FARM_LOCATION": ("_farm_locations", "FARM_LOCATION_ID"),
            "FACILITY": ("_facilities", "FACILITY_ID"),
            "FACILITY_DETAIL": ("_facility_details", "FACILITY_DETAIL_ID"),
            "QUOTA_REGISTRATION": ("_quota_registrations", "QUOTA_ID"),
            "FLOCK": ("_flocks", "FLOCK_ID"),
            "FLOCK_TRANSACTION": ("_flock_transactions", "FLOCK_TRANSACTION_ID"),
            "QUOTA_TRANSACTION": ("_quota_transactions", "QUOTA_TRANSACTION_ID"),
            "SALMONELLA_TEST": ("_salmonella_tests", "SALMONELLA_TEST_ID"),
            "SALMONELLA_TEST_SAMPLE": ("_salmonella_test_samples", "SALMONELLA_TEST_SAMPLE_ID"),
            "QUOTA_ALLOCATION": ("_quota_allocations", "QUOTA_ALLOCATION_ID"),
            "DIM_EFC_DATE": ("_efc_dates", "DAY"),
        }
        attributes = [attribute for attribute, _key in entity_frames.values()] + ["_production"]
        snapshots = {name: getattr(self, name).copy(deep=True) for name in attributes}
        import_snapshot = [dict(row) for row in self._import_batches]
        counts = {}
        try:
            from data.migration import load_mapping_for_version, normalize_production_period_fields
            rows = [row for row in self._migration_raw_rows if row["MIGRATION_BATCH_ID"] == batch_id and row["VALIDATION_STATUS"] == "READY"]
            for entity in load_mapping_for_version(batch.get("SCHEMA_VERSION"))["entity_order"]:
                records = [
                    dict(row["NORMALIZED_DATA"]) for row in rows
                    if row["SOURCE_ENTITY"] == entity and row.get("NORMALIZED_DATA") is not None
                ]
                from data.archive_scope import reject_archived_import
                if entity != 'PRODUCTION_RECORD': reject_archived_import(self,records)
                if entity == "PRODUCTION_RECORD":
                    records = [normalize_production_period_fields(record) for record in records]
                    if not any(item.get("IMPORT_ID") == batch_id for item in self._import_batches):
                        self.create_import_batch({"IMPORT_ID": batch_id, "FILENAME": "EIMS migration", "SOURCE": "EIMS_MIGRATION", "STATUS": "Validated"})
                    existing = set(self._production.get("PRODUCTION_ID", pd.Series(dtype=str)).astype(str))
                    pending = [record for record in records if str(record["PRODUCTION_ID"]) not in existing]
                    counts[entity] = self.insert_production_records(pd.DataFrame(pending), batch_id) if pending else 0
                else:
                    attribute, key = entity_frames[entity]
                    frame = getattr(self, attribute)
                    existing = set(frame[key].astype(str)) if key in frame else set()
                    counts[entity] = 0
                    for record in records:
                        if str(record[key]) not in existing:
                            self._upsert_frame(attribute, key, record)
                            existing.add(str(record[key]))
                            counts[entity] += 1
            committed_at = dt.datetime.now(dt.timezone.utc)
            batch["STATUS"] = "COMMITTED"; batch["COMMITTED_COUNTS"] = counts
            batch["COMMITTED_AT"] = committed_at; batch["UPDATED_AT"] = committed_at
            for row in self._migration_reconciliation:
                if row["MIGRATION_BATCH_ID"] == batch_id:
                    row["INSERTED_ROWS"] = counts.get(row["SOURCE_ENTITY"], 0)
            for row in self._migration_id_map:
                if row["MIGRATION_BATCH_ID"] == batch_id: row["STATUS"] = "COMMITTED"
            return {"batch_id": batch_id, "counts": counts, "idempotent": False}
        except Exception as primary:
            for name, frame in snapshots.items(): setattr(self, name, frame)
            self._import_batches = import_snapshot
            batch["STATUS"] = "FAILED"; batch["COMMITTED_AT"] = None
            failed_at = dt.datetime.now(dt.timezone.utc)
            batch["UPDATED_AT"] = failed_at
            entity, operation, message = migration_commit_failure_details(primary)
            self._migration_errors.append({
                "MIGRATION_BATCH_ID": batch_id,
                "SOURCE_FILENAME": "__MIGRATION_COMMIT__",
                "SOURCE_ENTITY": entity,
                "SOURCE_ROW_NUMBER": 0,
                "FIELD_NAME": operation,
                "ERROR_CATEGORY": "COMMIT",
                "ERROR_MESSAGE": message,
                "CREATED_AT": failed_at,
            })
            raise

    def preview_historical_corrections(self, batch_id: str):
        from data.historical_corrections import build_historical_correction_preview

        batch = next((row for row in self._migration_batches if row["MIGRATION_BATCH_ID"] == batch_id), None)
        if not batch or str(batch.get("STATUS", "")).upper() != "COMMITTED":
            raise ValueError("Historical corrections require a committed migration batch.")
        frames = {
            "ACCOUNT": (self._accounts, "ACCOUNT_ID"),
            "FACILITY": (self._facilities, "FACILITY_ID"),
            "FLOCK": (self._flocks, "FLOCK_ID"),
            "FLOCK_TRANSACTION": (self._flock_transactions, "FLOCK_TRANSACTION_ID"),
            "QUOTA_REGISTRATION": (self._quota_registrations, "QUOTA_ID"),
            "QUOTA_TRANSACTION": (self._quota_transactions, "QUOTA_TRANSACTION_ID"),
            "SALMONELLA_TEST": (self._salmonella_tests, "SALMONELLA_TEST_ID"),
        }
        existing_ids = {
            entity: set(frame[key].dropna().astype(str)) if key in frame else set()
            for entity, (frame, key) in frames.items()
        }
        quota_accounts = {
            str(row.QUOTA_ID): row.ACCOUNT_ID
            for row in self._quota_registrations.itertuples()
        }
        return build_historical_correction_preview(
            batch_id,
            self.get_migration_raw_rows(batch_id),
            existing_ids,
            quota_accounts=quota_accounts,
            correction_batches=[
                row for row in self._migration_correction_batches
                if row["ORIGINAL_MIGRATION_BATCH_ID"] == batch_id
            ],
            correction_history=[
                row for row in self._migration_correction_rows
                if row["ORIGINAL_MIGRATION_BATCH_ID"] == batch_id
            ],
        )

    def get_historical_correction_status(self, batch_id: str) -> Optional[dict]:
        matches = [
            row for row in self._migration_correction_batches
            if row["ORIGINAL_MIGRATION_BATCH_ID"] == batch_id
        ]
        if not matches:
            return None
        return dict(sorted(matches, key=lambda row: str(row.get("UPDATED_AT") or ""), reverse=True)[0])

    @serialized_write
    def commit_historical_corrections(self, batch_id: str) -> dict:
        if self._review_read('MIGRATION_CORRECTION_DECISION',batch_id):
            raise RepositoryError('Manual decisions require the revalidated review-token commit workflow.')
        from data.migration_identity import validate_correction_sources
        preview = self.preview_historical_corrections(batch_id)
        validate_correction_sources(batch_id, preview.rows, self.get_migration_raw_rows(batch_id))
        existing_batch = next((
            row for row in self._migration_correction_batches
            if row["MIGRATION_CORRECTION_BATCH_ID"] == preview.correction_batch_id
        ), None)
        if existing_batch and str(existing_batch.get("STATUS", "")).upper() in {"COMMITTED", "COMMITTED_WITH_PENDING"}:
            return {
                "correction_batch_id": preview.correction_batch_id,
                "counts": {},
                "pending_count": len(preview.pending_rows),
                "idempotent": True,
            }
        entity_frames = {
            "QUOTA_REGISTRATION": ("_quota_registrations", "QUOTA_ID"),
            "FLOCK_TRANSACTION": ("_flock_transactions", "FLOCK_TRANSACTION_ID"),
            "QUOTA_TRANSACTION": ("_quota_transactions", "QUOTA_TRANSACTION_ID"),
            "SALMONELLA_TEST": ("_salmonella_tests", "SALMONELLA_TEST_ID"),
        }
        snapshots = {
            name: getattr(self, name).copy(deep=True)
            for name, _key_name in entity_frames.values()
        }
        batch_snapshot = [dict(row) for row in self._migration_correction_batches]
        row_snapshot = [dict(row) for row in self._migration_correction_rows]
        try:
            counts: dict[str, int] = {}
            from data.archive_scope import reject_archived_import
            reject_archived_import(self,preview.core_rows)
            for entity in ("QUOTA_REGISTRATION", "FLOCK_TRANSACTION", "QUOTA_TRANSACTION", "SALMONELLA_TEST"):
                attribute, key = entity_frames[entity]
                frame = getattr(self, attribute)
                existing = set(frame[key].dropna().astype(str)) if key in frame else set()
                counts[entity] = 0
                for item in preview.core_rows:
                    if item["SOURCE_ENTITY"] != entity:
                        continue
                    record = dict(item["CORRECTED_DATA"])
                    if str(record[key]) not in existing:
                        self._upsert_frame(attribute, key, record)
                        existing.add(str(record[key]))
                        counts[entity] += 1
            now = dt.datetime.now(dt.timezone.utc)
            self._migration_correction_rows = [
                row for row in self._migration_correction_rows
                if row["MIGRATION_CORRECTION_BATCH_ID"] != preview.correction_batch_id
            ]
            self._migration_correction_rows.extend(
                {**row, "CREATED_AT": now, "UPDATED_AT": now}
                for row in preview.rows if row["DISPOSITION"] != "ALREADY_COMMITTED"
            )
            stored = {
                "MIGRATION_CORRECTION_BATCH_ID": preview.correction_batch_id,
                "ORIGINAL_MIGRATION_BATCH_ID": batch_id,
                "STATUS": "COMMITTED_WITH_PENDING" if preview.pending_rows else "COMMITTED",
                "READY_ROW_COUNT": len(preview.core_rows),
                "PENDING_ROW_COUNT": len(preview.pending_rows),
                "COMMITTED_COUNTS": counts,
                "COMMITTED_AT": now,
                "CREATED_AT": now,
                "UPDATED_AT": now,
            }
            if existing_batch:
                existing_batch.update(stored)
            else:
                self._migration_correction_batches.append(stored)
            return {
                "correction_batch_id": preview.correction_batch_id,
                "counts": counts,
                "pending_count": len(preview.pending_rows),
                "idempotent": False,
            }
        except Exception:
            for name, frame in snapshots.items():
                setattr(self, name, frame)
            self._migration_correction_batches = batch_snapshot
            self._migration_correction_rows = row_snapshot
            raise

    def cleanup_synthetic_migration(self, batch_id: str) -> bool:
        raise ValueError(
            "Automatic migration cleanup is disabled: a DEV batch prefix does not prove synthetic provenance."
        )

    @archive_checked_import
    def insert_production_records(self, records: pd.DataFrame, import_id: str) -> int:
        """Insert production records. Returns count inserted."""
        records = records.copy()
        records["IMPORT_ID"] = import_id
        now = dt.datetime.now(dt.timezone.utc)
        if "CREATED_AT" not in records.columns:
            records["CREATED_AT"] = now
        else:
            records["CREATED_AT"] = records["CREATED_AT"].fillna(now)
        if "UPDATED_AT" not in records.columns:
            records["UPDATED_AT"] = now
        else:
            records["UPDATED_AT"] = records["UPDATED_AT"].fillna(now)
        if "PRODUCTION_ID" not in records.columns:
            records["PRODUCTION_ID"] = [str(uuid.uuid4()) for _ in range(len(records))]
        # Transitional union model: preserve every incoming field until the
        # Dataverse-to-target model is finalized.
        all_columns = list(dict.fromkeys([*self._production.columns, *records.columns]))
        self._production = self._production.reindex(columns=all_columns)
        records = records.reindex(columns=all_columns)
        self._production = pd.concat([self._production, records], ignore_index=True)
        # Update batch
        for i, batch in enumerate(self._import_batches):
            if batch["IMPORT_ID"] == import_id:
                self._import_batches[i]["ROW_COUNT"] = len(records)
                self._import_batches[i]["STATUS"] = "Committed"
                break
        return len(records)

    def get_production_records(
        self,
        reporting_year: Optional[int] = None,
        reporting_week: Optional[int] = None,
        grader_number: Optional[str] = None,
        barn_identity: Optional[str] = None,
        egg_colour: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> pd.DataFrame:
        # Batch metadata is optional; periods belong to the production row.
        ib = pd.DataFrame(self._import_batches)
        production = self._production.copy()
        for period_col in ("REPORTING_YEAR", "REPORTING_WEEK"):
            if period_col not in production:
                production[period_col] = None
        df = production if ib.empty else production.merge(
            ib[["IMPORT_ID", "REPORTING_YEAR", "REPORTING_WEEK", "FILENAME", "SOURCE"]],
            on="IMPORT_ID", how="left", suffixes=("", "_IB"), validate="many_to_one",
        )
        # Match the reporting views: an unknown row period stays unknown, even
        # when the import batch happens to contain a year/week.
        if reporting_year is not None:
            if "REPORTING_YEAR" in df.columns:
                df = df[df["REPORTING_YEAR"] == reporting_year]
        if reporting_week is not None:
            if "REPORTING_WEEK" in df.columns:
                df = df[df["REPORTING_WEEK"] == reporting_week]
        if grader_number:
            df = df[df["GRADER_NUMBER"] == grader_number]
        if barn_identity:
            df = df[df["BARN_IDENTITY"] == barn_identity]
        if egg_colour:
            df = df[df["EGG_COLOUR"] == egg_colour]
        if account_id:
            if "PRODUCER_ACCOUNT_ID" in df.columns:
                df = df[df["PRODUCER_ACCOUNT_ID"] == account_id]
            else:
                df = df.iloc[0:0]
        return df

    def get_production_report_records(self, start_week: int, end_week: int) -> pd.DataFrame:
        from app.services.production_reports import production_week
        frame = self.get_production_records()
        weeks = frame.apply(production_week, axis=1) if not frame.empty else pd.Series(dtype=object)
        return frame.loc[weeks.map(lambda week: week is not None and int(start_week) <= week <= int(end_week))].copy()

    def get_production_summary_metrics(self) -> dict:
        pr = self._production
        ib = pd.DataFrame(self._import_batches)
        n_imports = len(ib)
        n_records = len(pr)
        n_accounts = len(self._accounts)
        n_flocks = len(self._flocks)
        def measured_sum(field):
            values = pd.to_numeric(pr.get(field, pd.Series(dtype=float)), errors="coerce")
            total = values.sum(min_count=1)
            return None if pd.isna(total) else float(total)
        return {
            "import_count": n_imports,
            "production_record_count": n_records,
            "account_count": n_accounts,
            "flock_count": n_flocks,
            "total_received": measured_sum("TOTAL_RECEIVED"),
            "total_accepted": measured_sum("TOTAL_ACCEPTED"),
            "total_rejected": measured_sum("REJECTED"),
            "total_loss": measured_sum("LOSS"),
        }

    def get_efc_dates(self, date_from=None, date_to=None) -> pd.DataFrame:
        frame = self._efc_dates.copy()
        if date_from is not None and "DAY" in frame:
            frame = frame[pd.to_datetime(frame["DAY"]).dt.date >= date_from]
        if date_to is not None and "DAY" in frame:
            frame = frame[pd.to_datetime(frame["DAY"]).dt.date <= date_to]
        return frame.sort_values("DAY").copy() if "DAY" in frame else frame

    def get_dashboard_metrics(self) -> dict:
        return {
            "active_account_count": int((self._accounts["STATUS"] == "Active").sum()),
            "active_facility_count": int((self._facilities["STATUS"] == "Active").sum()),
            "active_flock_count": int((self._flocks["STATUS"] == "Active").sum()),
            "active_quota_count": len(self.get_quota_registrations(active_only=True)),
            "recent_quota_transaction_count": recent_quota_transaction_count(self._quota_transactions),
            "pending_salmonella_count": int(
                (self._salmonella_tests["TEST_RESULT"] == "Pending").sum()
            ),
            "attention_salmonella_count": int(
                self._salmonella_tests["TEST_RESULT"].isin(["Positive", "Inconclusive"]).sum()
            ),
            "production_record_count": len(self._production),
        }
