"""Curated EFNS report catalog and safe report execution services."""

from __future__ import annotations

from dataclasses import dataclass, replace
import datetime as dt
import io
import unicodedata
import pandas as pd

from app.security import Permission, User, has_permission, require_permission
from app.services.export import spreadsheet_safe
from app.services.quota_display import quota_export_frame
from data.constants import QUOTA_TYPES
from data.quota_types import quota_type_key, supported_quota_type
from app.services.report_relationships import report_relationships
from data.producer_identity import production_identities, text as stored_text
from data.source_scope import scope_production
from data.confirmed_quota_position import confirmed_quota_position, INCREASING_TYPES, quota_position_components
from data.position_evidence import guid, known_sum
from data.quota_position import load_rules
from app.services.quota_state import get_inactive_quota_transaction_ids


@dataclass(frozen=True)
class ReportDefinition:
    report_id: str
    name: str
    category: str
    report_type: str
    description: str
    parameters: tuple[str, ...]
    permission: Permission
    status: str
    handler: str | None
    export_formats: tuple[str, ...]
    input_entity: str | None = None


REPORT_CATALOG = (
    ReportDefinition('current-producer-quota-summary', 'Current Producer Quota Summary', 'Quota', 'Summary Report', 'Owned quota, effective leases and inventory by producer for the selected Quota Type.', ('As of Date','Quota Type','Mortality (% per month)'), Permission.VIEW_REPORTS, 'Available', 'current_producer_quota_summary', ('CSV','XLSX')),
    ReportDefinition('flock-summary', 'Flock Summary', 'Flock', 'Operational Report', 'Weekly Friday inventory, confirmed quota and utilization; capped at today for a week in progress and never summed across weeks.', ('Start Week','End Week','Mortality','Quota Type','Group by producer'), Permission.VIEW_REPORTS, 'Available', 'flock_summary', ('CSV','XLSX')),
    ReportDefinition('production-management-summary','Production Management Summary','Production','Operational Report','Weekly production in Dozens or Boxes with size components, week totals and range total.',('Start Week','End Week','Type','Unit of Measure','Weekly totals only'),Permission.VIEW_REPORTS,'Available','production_management_summary',('CSV','XLSX')),
    ReportDefinition('production-management-producer','Production Management by Producer','Production','Operational Report','Production by producer and week, with producer-range and grand totals.',('Start Week','End Week','Type','Producers','Unit of Measure','Weekly totals only'),Permission.VIEW_REPORTS,'Available','production_management_producer',('CSV','XLSX')),
    ReportDefinition('production-management-details','Production Management Details','Production','Operational Report','Stored production details in Dozens or Boxes, with a Week Totals block.',('Start Week','End Week','Type','Producers','Unit of Measure','Weekly totals only'),Permission.VIEW_REPORTS,'Available','production_management_details',('CSV','XLSX')),
    ReportDefinition('production-management-grader','Production Management Details by Grader','Production','Operational Report','Production details for one required Grading Station, with producer headers and grader total.',('Unit of Measure','Start Week','End Week','Producers','Account','Grading Station','Marketing Type','Weekly totals only'),Permission.VIEW_REPORTS,'Available','production_management_grader',('CSV','XLSX')),
    ReportDefinition('production-nest-run','Nest Run Details','Production','Operational Report','Nest-run size bands and farm activity by marketing type and week.',('Year','Start Week','End Week'),Permission.VIEW_REPORTS,'Available','production_nest_run',('CSV','XLSX')),
    ReportDefinition('quota-transactions', 'Quota Transactions Report', 'Quota', 'Operational Report', 'Stored Lease, Sale and Purchase rows in or overlapping an inclusive date range; both parties retained.', ('Start Date', 'End Date', 'Quota Type'), Permission.VIEW_REPORTS, 'Available', 'quota_transactions', ('CSV','XLSX')),
    ReportDefinition('quota-leases', 'Quota Leases Report', 'Quota', 'Operational Report', 'Active Lease (Out) rows with unexpired or empty End Date, including future starts.', ('As of Date', 'Quota Type'), Permission.VIEW_REPORTS, 'Available', 'quota_leases', ('CSV','XLSX')),
    ReportDefinition('quota-leases-by-end-date', 'Quota Leases Sorted by End Date', 'Quota', 'Operational Report', 'The same Lease (Out) rows ordered by End Date descending; real calendar dates.', ('As of Date', 'Quota Type'), Permission.VIEW_REPORTS, 'Available', 'quota_leases_by_end_date', ('CSV','XLSX')),
    ReportDefinition('quota-history', 'Quota History Report', 'Quota', 'Operational Report', 'Owner transaction history and running balances reconciled to confirmed quota positions.', ('As of Date', 'Quota Type', 'Account'), Permission.VIEW_REPORTS, 'Available', 'quota_history', ('CSV','XLSX')),
    ReportDefinition("flock-status-producer", "Flock Status Report by Producer", "Flock", "Operational Report", "Selected producers with province-wide allocation, issuance and utilization.", ("Report Date", "Mortality", "Quota Type", "Account"), Permission.VIEW_REPORTS, "Available", "flock_status_producer", ("CSV", "XLSX")),
    ReportDefinition("flock-salmonella-schedule", "Flock Salmonella Testing Schedule", "Flock", "Operational Report", "Current Flock Age inventory within inclusive age bounds; unknown inventory excluded.", ("Report Date", "Mortality", "Quota Type", "Flock Minimum Age", "Flock Maximum Age"), Permission.VIEW_REPORTS, "Available", "flock_salmonella_schedule", ("CSV", "XLSX")),
    ReportDefinition("scheduled-flock-placements", "Scheduled Flock Placements", "Flock", "Operational Report", "Upcoming placements with initial Delivery quantities and confirmed Account quota at the start date. Mortality is unused.", ("Mortality", "Quota Type", "Scheduled Placements Date Start", "Scheduled Placements End Date"), Permission.VIEW_REPORTS, "Available", "scheduled_flock_placements", ("CSV", "XLSX")),
    ReportDefinition("quota-summary", "Quota Summary Report", "Quota", "Summary Report", "One row per Account. Issuance is the confirmed owner quota position at the as-of date.", ("As of Date", "Quota Type", "Account", "Status"), Permission.VIEW_REPORTS, "Available", "quota_summary", ("CSV", "XLSX")),
    ReportDefinition("quota-summary-details", "Quota Summary Details", "Quota", "Summary Report", "Existing quota transaction totals plus both signed sides of new leases, using confirmed eligibility.", ("As of Date", "Quota Type", "Account", "Status"), Permission.VIEW_REPORTS, "Available", "quota_summary_details", ("CSV", "XLSX")),
    ReportDefinition("flock-age", "Flock Age Report", "Flock", "Operational Report", "Age and inventory by Account with confirmed owner quota positions and utilization. Special Permit excluded.", ("As of Date", "Mortality", "Quota Type"), Permission.VIEW_REPORTS, "Available", "flock_age", ("CSV", "XLSX")),
    ReportDefinition("flock-status", "Flock Status Report", "Flock", "Operational Report", "Flock Age calculations ordered by registration number with Account totals first.", ("As of Date", "Mortality", "Quota Type"), Permission.VIEW_REPORTS, "Available", "flock_status", ("CSV", "XLSX")),
    ReportDefinition('producers-over-quota', 'Producers Over Quota Report', 'Flock', 'Operational Report', 'All producers with positive confirmed Egg Production quota; over-quota Account Total percentages highlighted red, with province-wide Flock Status metrics.', ('Report Date', 'Mortality', 'Quota Type'), Permission.VIEW_REPORTS, 'Available', 'producers_over_quota', ('CSV','XLSX')),
    ReportDefinition("flocks-counted", "Flocks Counted Report", "Flock", "Operational Report", "Every Count transaction in an inclusive date range.", ("Flock Count Start Date", "Flocks Counted End Date", "Quota Type"), Permission.VIEW_REPORTS, "Available", "flocks_counted", ("CSV", "XLSX")),
    ReportDefinition("flocks-needing-counts", "Flocks Needing Counts Report", "Flock", "Operational Report", "Placed current Flocks without a Count of the selected type; one row per Flock.", ("Report Date", "Quota Type", "From Age", "To Age", "Count Type"), Permission.VIEW_REPORTS, "Available", "flocks_needing_counts", ("CSV", "XLSX")),
    ReportDefinition("flock-disposals", "Flock Disposals Report", "Flock", "Operational Report", "Actual disposals with Account totals, Disposal Age and earliest Delivery Placed quantities.", ("Flock Disposal Start Date", "Flock Disposal End Date", "Quota Type"), Permission.VIEW_REPORTS, "Available", "flock_disposals", ("CSV", "XLSX")),
    ReportDefinition("flock-current", "Flock Current Report", "Flock", "Operational Report", "Count-based inventory with monthly mortality.", ("Report date", "Mortality (% per month)", "Quota Type"), Permission.VIEW_REPORTS, "Available", "flock_current", ("CSV", "XLSX")),
    ReportDefinition("flock-current-producer", "Flock Current Report by Producer", "Flock", "Operational Report", "Flock Current calculations for selected producers.", ("As of Date", "Mortality", "Quota Type", "Account"), Permission.VIEW_REPORTS, "Available", "flock_current_producer", ("CSV", "XLSX")),
    ReportDefinition("salmonella-report", "Salmonella Test Report", "Salmonella", "Operational Report", "Existing filterable Salmonella testing report.", ("Testing Date", "Result", "Account", "Facility", "Flock"), Permission.VIEW_REPORTS, "Available", "salmonella_report", ("CSV", "XLSX"), "SALMONELLA_TEST"),
    ReportDefinition("salmonella-form", "EIMS Salmonella Testing Form", "Forms and Letters", "Form", "Legacy Salmonella Enteritidis notification with selected testing results.", ("Registration number", "Permit number", "Pass/Fail", "Sample date start", "Sample date end"), Permission.VIEW_REPORTS, "Available", "salmonella_form_pdf", ("PDF",), "SALMONELLA_TEST"),
    ReportDefinition("salmonella-letter", "EIMS Salmonella Testing Letter", "Forms and Letters", "Letter", "Printable source template, recipient rules, and approved wording are required.", ("Salmonella Test",), Permission.VIEW_REPORTS, "Not included in this trial", None, (), "SALMONELLA_TEST"),
    ReportDefinition("license-application", "EIMS License Application Form", "Forms and Letters", "Form", "Legacy licence renewal with confirmed quota at the selected report date.", ("Registration (layer) number", "Producer/Specialty License", "License Type", "Quota Type", "Flock Status Report Date"), Permission.VIEW_REPORTS, "Available", "license_application_pdf", ("PDF",), "ACCOUNT"),
    ReportDefinition("flock-permit", "Flock Permit Form", "Forms and Letters", "Form", "Legacy Pullet Placement Permit for paired Layer and Pullet permits.", ("Layer permit number", "Pullet permit number"), Permission.VIEW_REPORTS, "Available", "flock_permit_pdf", ("PDF",), "FLOCK"),
    ReportDefinition("custom-builder", "Customize Report", "Custom", "Custom Report", "Build a report from curated datasets and allowlisted fields.", ("Dataset", "Fields", "Filters", "Grouping", "Sorting", "Aggregations"), Permission.USE_REPORT_BUILDER, "Available", "custom", ("CSV", "XLSX")),
)


REPORT_CATALOG = tuple(replace(report, parameters=tuple(p for p in report.parameters if p != 'Account')+('Producers',))
    if report.category in {'Flock','Quota'} and report.status == 'Available' else report
    for report in REPORT_CATALOG)


# Every available tabular export shares the same PDF presentation capability.
# Printable forms retain their specialized PDF-only layouts.
REPORT_CATALOG = tuple(replace(report, export_formats=(*report.export_formats, 'PDF'))
    if report.status == 'Available' and 'CSV' in report.export_formats else report
    for report in REPORT_CATALOG)


@dataclass(frozen=True)
class FieldDefinition:
    label: str
    source: str
    data_type: str = "text"
    aggregations: tuple[str, ...] = ()
    supported_filters: tuple[str, ...] = ()
    permission: Permission = Permission.VIEW_DATA
    export: bool = True


CUSTOM_DATASETS = {
    "Accounts": ("get_accounts", "ACCOUNT_ID", (
        FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Account Name", "ORGANIZATION_NAME"), FieldDefinition("Registration Number", "REGISTRATION_NUMBER"), FieldDefinition("City", "CITY"), FieldDefinition("Province", "PROVINCE"), FieldDefinition("Phone", "CONTACT_PHONE"), FieldDefinition("Status", "STATUS"))),
    "Farm Locations": ("get_farm_locations", "FARM_LOCATION_ID", (
        FieldDefinition("Farm Location ID", "FARM_LOCATION_ID"), FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Location Name", "LOCATION_NAME"), FieldDefinition("Address", "ADDRESS_1"), FieldDefinition("City", "CITY"), FieldDefinition("Province", "PROVINCE"), FieldDefinition("Postal Code", "POSTAL_CODE"), FieldDefinition("Phone", "PHONE"), FieldDefinition("Status", "STATUS"))),
    "Facilities": ("get_facilities", "FACILITY_ID", (
        FieldDefinition("Facility ID", "FACILITY_ID"), FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Facility Name", "FACILITY_NAME"), FieldDefinition("Facility Type", "FACILITY_TYPE"), FieldDefinition("Status", "STATUS"))),
    "Facility Details": ("get_facility_details", "FACILITY_DETAIL_ID", (
        FieldDefinition("Facility Detail ID", "FACILITY_DETAIL_ID"), FieldDefinition("Facility ID", "FACILITY_ID"), FieldDefinition("Detail Name", "DETAIL_NAME"), FieldDefinition("Detail Type", "DETAIL_TYPE"), FieldDefinition("Status", "STATUS"))),
    "Flocks": ("get_flocks", "FLOCK_ID", (
        FieldDefinition("Flock ID", "FLOCK_ID"), FieldDefinition("Flock Number", "FLOCK_NUMBER"), FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Facility ID", "FACILITY_ID"), FieldDefinition("Quota ID", "QUOTA_ID"), FieldDefinition("Quota Type", "FLOCK_QUOTA_TYPE"), FieldDefinition("Status", "STATUS"), FieldDefinition("Hatch Date", "HATCH_DATE", "date"), FieldDefinition("Placement Date", "PLACEMENT_DATE", "date"), FieldDefinition("Estimated Disposal Date", "EST_DISPOSAL", "date"), FieldDefinition("Actual Disposal Date", "DISPOSAL_DATE", "date"), FieldDefinition("Bird Count", "BIRD_COUNT", "number", ("sum", "min", "max", "mean")))),
    "Flock Transactions": ("get_flock_transactions", "FLOCK_TRANSACTION_ID", (
        FieldDefinition("Transaction ID", "FLOCK_TRANSACTION_ID"), FieldDefinition("Flock ID", "FLOCK_ID"), FieldDefinition("Transaction Type", "TRANSACTION_TYPE"), FieldDefinition("Transaction Date", "TRANSACTION_DATE", "date"), FieldDefinition("Quantity", "QUANTITY", "number", ("sum", "min", "max", "mean")), FieldDefinition("Count Source", "COUNT_SOURCE_LABEL"))),
    "Quota Registrations": ("get_quota_registrations", "QUOTA_ID", (
        FieldDefinition("Quota ID", "QUOTA_ID"), FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Registration Number", "REGISTRATION_NUMBER"), FieldDefinition("Quota Name", "QUOTA_NAME"), FieldDefinition("Quota Type", "QUOTA_TYPE"), FieldDefinition("Status", "STATUS"), FieldDefinition("Effective Date", "EFFECTIVE_DATE", "date"), FieldDefinition("End Date", "END_DATE", "date"))),
    "Quota Transactions": ("get_quota_transactions", "QUOTA_TRANSACTION_ID", (
        FieldDefinition("Transaction ID", "QUOTA_TRANSACTION_ID"), FieldDefinition("Quota ID", "QUOTA_ID"), FieldDefinition("Owner Account ID", "OWNER_ACCOUNT_ID"), FieldDefinition("Transaction Type", "TRANSACTION_TYPE"), FieldDefinition("Effective Date", "EFFECTIVE_DATE", "date"), FieldDefinition("Quota Count", "QUOTA_COUNT", "number", ("sum", "min", "max", "mean")), FieldDefinition("Price", "PRICE", "number", ("sum", "min", "max", "mean")), FieldDefinition("Credit Type", "QUOTA_LEASE_TYPE"))),
    "Salmonella Tests": ("get_salmonella_tests", "SALMONELLA_TEST_ID", (
        FieldDefinition("Test ID", "SALMONELLA_TEST_ID"), FieldDefinition("Account ID", "ACCOUNT_ID"), FieldDefinition("Flock ID", "FLOCK_ID"), FieldDefinition("Permit Number", "PERMIT_NUMBER"), FieldDefinition("Testing Date", "TESTING_DATE", "date"), FieldDefinition("Result", "TEST_RESULT"), FieldDefinition("Number of Samples", "NUMBER_OF_SAMPLES", "number", ("sum", "min", "max", "mean")))),
    "Production Records": ("get_production_records", "PRODUCTION_ID", (
        FieldDefinition("Producer identity", "PRODUCER_IDENTITY_LABEL"), FieldDefinition("Producer identity key", "PRODUCER_IDENTITY_KEY"), FieldDefinition("Producer identity status", "PRODUCER_IDENTITY_STATUS"), FieldDefinition("Source Producer #", "PRODUCER_NUMBER"),
        FieldDefinition("Production ID", "PRODUCTION_ID"), FieldDefinition("Producer Account ID", "PRODUCER_ACCOUNT_ID"), FieldDefinition("Facility ID", "FACILITY_ID"), FieldDefinition("Flock ID", "FLOCK_ID"), FieldDefinition("Reporting Year", "REPORTING_YEAR", "number"), FieldDefinition("Reporting Week", "REPORTING_WEEK", "number"), FieldDefinition("Total Received", "TOTAL_RECEIVED", "number", ("sum", "min", "max", "mean")), FieldDefinition("Total Accepted", "TOTAL_ACCEPTED", "number", ("sum", "min", "max", "mean")), FieldDefinition("Match Status", "MATCH_STATUS"), FieldDefinition("Source scope", "SOURCE_SCOPE"), FieldDefinition("Import ID", "IMPORT_ID"))),
}

_RELATIONSHIP_DATASETS = {
    "Flocks": "FLOCK", "Flock Transactions": "FLOCK_TRANSACTION",
    "Production Records": "PRODUCTION_RECORD",
}
for _dataset in _RELATIONSHIP_DATASETS:
    _method, _key, _fields = CUSTOM_DATASETS[_dataset]
    if _dataset == "Production Records":
        _fields = tuple(FieldDefinition("Production Facility ID", field.source) if field.source == "FACILITY_ID" else field
                        for field in _fields)
    CUSTOM_DATASETS[_dataset] = (_method, _key, (*_fields,
        FieldDefinition("Flock Account ID", "FLOCK_ACCOUNT_ID"),
        FieldDefinition("Flock Account", "FLOCK_ACCOUNT_NAME"),
        FieldDefinition("Facility Account ID", "FACILITY_ACCOUNT_ID"),
        FieldDefinition("Facility Account", "FACILITY_ACCOUNT_NAME"),
        FieldDefinition("Facility Name", "FACILITY_NAME"),
        FieldDefinition("Report Facility ID", "REPORT_FACILITY_ID"),
        *([FieldDefinition("Producer Account", "PRODUCER_ACCOUNT_NAME"),
           FieldDefinition("Source Total", "TOTAL", "number", ("sum", "min", "max", "mean")),
           FieldDefinition("Flock Facility ID", "FLOCK_FACILITY_ID"),
           FieldDefinition("Facility Source", "REPORT_FACILITY_SOURCE"),
           FieldDefinition("Facility Reference Comparison", "FACILITY_REFERENCE_DIFFERENCE")]
          if _dataset == "Production Records" else []),
    ))


def visible_catalog(user: User) -> tuple[ReportDefinition, ...]:
    return tuple(report for report in REPORT_CATALOG if has_permission(user, report.permission))


def report_definition(report_id: str) -> ReportDefinition:
    try:
        return next(report for report in REPORT_CATALOG if report.report_id == report_id)
    except StopIteration as exc:
        raise ValueError("Unknown report definition.") from exc


QUOTA_ACCOUNT_COLUMNS = ['Reg No', 'Account Name', 'Address', 'City', 'Province', 'Postal Code', 'Phone', 'Fax']
QUOTA_DETAIL_COLUMNS = [*QUOTA_ACCOUNT_COLUMNS, 'Account Total', 'Quota Transaction Type', 'Quota Bird Count']


def _quota_text(value):
    """Normalize nullable stored text for report display and string operations."""
    return stored_text(value) or ''


def quota_account_label(account):
    return _quota_text(account.get('ORGANIZATION_NAME')) or 'Unnamed Account'


def _quota_report_accounts(repo, user, as_of_date, quota_type, account_id, status, account_ids=None, component_review=False):
    """Read existing repository methods only; registration dates do not limit listing."""
    require_permission(user, Permission.VIEW_REPORTS)
    if not isinstance(as_of_date, (dt.date, dt.datetime, pd.Timestamp)) or pd.isna(as_of_date):
        raise ValueError("As of Date is required.")
    if not supported_quota_type(quota_type):
        raise ValueError("Quota Type must be selected from the supported values.")
    if status not in (None, 'All', 'Active', 'Inactive', 'Expired'):
        raise ValueError('Unknown registration Status.')
    accounts, registrations = repo.get_accounts(), repo.get_quota_registrations()
    if not accounts.empty and (accounts.ACCOUNT_ID.map(guid).isna().any() or accounts.ACCOUNT_ID.map(guid).duplicated().any()):
        raise ValueError('Missing or duplicate Account identity')
    selected = [row for row in registrations.to_dict('records')
        if quota_type_key(row.get('QUOTA_TYPE')) == quota_type_key(quota_type)
        and (status in (None, 'All') or _quota_text(row.get('STATUS')).casefold() == status.casefold())]
    owners = {guid(row.get('ACCOUNT_ID')) for row in selected}
    from app.services.report_producers import selected_ids
    identities = selected_ids(account_ids,account_id)
    listed = [row for row in accounts.to_dict('records') if guid(row.get('ACCOUNT_ID')) in owners
              and (identities is None or guid(row.get('ACCOUNT_ID')) in identities)]
    def order(row):
        value = _quota_text(row.get('REGISTRATION_NUMBER'))
        identity = guid(row['ACCOUNT_ID'])
        if not value:
            return (2, '', identity)
        if value.isdecimal():
            # Compare digit strings instead of converting unbounded input to int.
            # This also handles leading zeroes without Python's integer-size limit.
            digits = ''.join(str(unicodedata.decimal(char)) for char in value).lstrip('0') or '0'
            return (0, (len(digits), digits), identity)
        return (1, value.casefold(), identity)
    listed.sort(key=order)
    if not listed:
        return [], []
    transactions = repo.get_quota_transactions()
    if identities is not None:
        # Keep the original single-row lease when either party is selected.
        transactions = transactions.loc[transactions.get('OWNER_ACCOUNT_ID',pd.Series(index=transactions.index,dtype=object)).map(guid).isin(identities)
            | transactions.get('RELATED_ACCOUNT_ID',pd.Series(index=transactions.index,dtype=object)).map(guid).isin(identities)]
    inactive_ids = get_inactive_quota_transaction_ids(repo,
        transactions.get('QUOTA_TRANSACTION_ID', pd.Series(dtype=object)).tolist(), user=user)
    rules = load_rules()
    positions = [confirmed_quota_position(registrations, transactions, row['ACCOUNT_ID'],
        quota_type, as_of_date, inactive_ids, rules) for row in listed]
    if component_review:
        for position in positions:
            if position['net_position'] == 0:
                position['_components'] = quota_position_components(position, transactions)
    return listed, positions


def _quota_account_row(account):
    fields = ('REGISTRATION_NUMBER', 'ORGANIZATION_NAME', 'ADDRESS_LINE1', 'CITY',
              'PROVINCE', 'POSTAL_CODE', 'CONTACT_PHONE', 'FAX')
    return dict(zip(QUOTA_ACCOUNT_COLUMNS, [_quota_text(account.get(field)) for field in fields]))


def _quota_frame(rows, columns):
    result = pd.DataFrame(rows, columns=columns, dtype=object)
    return result.where(result.notna(), '')


def _quota_notes(accounts, positions):
    return [f"{_quota_text(account.get('REGISTRATION_NUMBER'))} {_quota_text(account.get('ORGANIZATION_NAME'))}: "
            + '; '.join(position['reasons']) for account, position in zip(accounts, positions) if position['reasons']]


def build_quota_summary(repo, *, user: User, as_of_date, quota_type: str,
                        account_id=None, status='Active', account_ids=None):
    accounts, positions = _quota_report_accounts(repo, user, as_of_date, quota_type, account_id, status, account_ids, component_review=True)
    values = [position['net_position'] for position in positions]
    count = sum(value is not None and value > 0 for value in values)
    total = known_sum(values)
    from app.services.producer_report_visibility import producer_inventory, zero_producer, hidden_components
    candidates = [guid(account['ACCOUNT_ID']) for account, value in zip(accounts, values) if value == 0]
    inventory = producer_inventory(repo.get_flocks(), repo.get_flock_transactions(), as_of_date,
        quota_type, account_ids=candidates)[0] if candidates else {}
    rows, hidden = [], []
    for account, value, position in zip(accounts, values, positions):
        if zero_producer([value], inventory.get(guid(account['ACCOUNT_ID']), [])):
            review = hidden_components(_quota_text(account.get('REGISTRATION_NUMBER')), quota_type, position.get('_components', {}))
            if review: hidden.append(review)
            continue
        rows.append(dict(_quota_account_row(account), Issuance=value))
    if accounts:
        rows.insert(0, {'Account Name': f'Producers: {count}', 'Issuance': total})
    frame = _quota_frame(rows, [*QUOTA_ACCOUNT_COLUMNS, 'Issuance'])
    frame.attrs['hidden_zero_producers'] = hidden
    return frame, {
        'producer_count': count, 'total_issuance': total, 'notes': _quota_notes(accounts, positions)}


def build_quota_summary_details(repo, *, user: User, as_of_date, quota_type: str,
                                account_id=None, status='Active', account_ids=None):
    """Historical increasing types plus signed new leases; one eligibility source."""
    accounts, positions = _quota_report_accounts(repo, user, as_of_date, quota_type, account_id, status, account_ids)
    rows, totals = [], []
    for account, position in zip(accounts, positions):
        sums = position['per_type_sums']
        total = known_sum(list(sums.values())) if sums is not None else None
        totals.append(total)
        types = [kind for kind in (*INCREASING_TYPES, 'Lease (Out)') if sums is not None and kind in sums]
        if sums is None:
            types = ['']  # Preserve the Account with blank amounts; never guess its types.
        for kind in types:
            rows.append(dict(_quota_account_row(account), **{'Account Total': total,
                'Quota Transaction Type': kind, 'Quota Bird Count': sums[kind] if sums is not None else None}))
    grand = known_sum(totals)
    if rows:
        rows.insert(0, {'Account Name': 'Total', 'Account Total': grand})
    return _quota_frame(rows, QUOTA_DETAIL_COLUMNS), {
        'total_issuance': grand, 'notes': _quota_notes(accounts, positions)}


def transaction_type_options(repo, dataset: str) -> tuple[str, ...]:
    """Report filters describe stored activity, not the new-entry allowlist."""
    methods = {'Flock Transactions': 'get_flock_transactions',
               'Quota Transactions': 'get_quota_transactions'}
    if dataset not in methods:
        return ()
    frame = getattr(repo, methods[dataset])()
    values = frame.get('TRANSACTION_TYPE', pd.Series(dtype=object))
    return tuple(sorted({stored_text(value) for value in values if stored_text(value)}))


def _query_dataset(repo, name: str, filters: dict) -> pd.DataFrame:
    method_name, _id, _fields = CUSTOM_DATASETS[name]
    method = getattr(repo, method_name)
    supported = {
        "Accounts": ("statuses", "role_field", "keyword"),
        "Farm Locations": ("farm_location_id", "account_id", "statuses", "keyword"),
        "Facilities": ("account_id", "statuses"),
        "Facility Details": ("facility_id", "account_id", "statuses"),
        "Flocks": ("account_id", "facility_id", "facility_detail_id", "statuses"),
        "Flock Transactions": ("flock_id", "account_id", "transaction_type", "date_from", "date_to"),
        "Quota Registrations": ("account_id", "quota_type", "statuses"),
        "Quota Transactions": ("account_id", "quota_id", "quota_type", "transaction_type", "date_from", "date_to"),
        "Salmonella Tests": ("account_id", "facility_id", "flock_id", "test_result", "date_from", "date_to"),
        "Production Records": ("reporting_year", "reporting_week", "grader_number", "barn_identity", "egg_colour", "account_id"),
    }[name]
    derived=set()
    if name in {'Flocks','Flock Transactions','Production Records'}:
        derived.update(('facility_id','flock_id','facility_account_id','flock_account_id'))
    if name=='Flocks':derived.update(('date_from','date_to','date_field','quota_type'))
    if name=='Production Records':derived.add('source_scope')
    unsupported=[key for key,value in filters.items() if value not in (None,'',(),[],False) and key not in set(supported)|derived]
    if unsupported:raise ValueError('Unsupported filter(s) for this dataset: '+', '.join(unsupported))
    return method(**{key: value for key, value in filters.items() if key in supported and value not in (None, "", ())})


def _sum_known_values(values: pd.Series):
    return values.sum(min_count=1)


FLOCK_RECORD_COUNT = "_FLOCK_RECORD_COUNT"
FLOCK_RECORD_COUNT_LABEL = "Flock record count"


def build_custom_report(
    repo,
    *,
    user: User,
    dataset: str,
    selected_fields: list[str],
    filters=None,
    sort_by=None,
    ascending=True,
    group_by=None,
    aggregations=None,
    count_records=False,
) -> pd.DataFrame:
    require_permission(user, Permission.USE_REPORT_BUILDER)
    if dataset not in CUSTOM_DATASETS:
        raise ValueError("Dataset is not available for custom reporting.")
    if dataset == "Production Records" and any((filters or {}).get(key) not in (None, "") for key in ("date_from", "date_to")):
        raise ValueError("Production reports use Reporting Year and Reporting Week, not an inferred calendar date range.")
    _method, id_field, definitions = CUSTOM_DATASETS[dataset]
    fields = {field.source: field for field in definitions}
    if not selected_fields or any(field not in fields for field in selected_fields):
        raise ValueError("Select one or more allowlisted report fields.")
    for field in selected_fields:
        require_permission(user, fields[field].permission)
    frame = _query_dataset(repo, dataset, filters or {})
    if dataset == 'Flocks' and any((filters or {}).get(k) not in (None,'') for k in ('date_from','date_to')):
        date_field=(filters or {}).get('date_field')
        if date_field not in {'HATCH_DATE','PLACEMENT_DATE','EST_DISPOSAL','DISPOSAL_DATE'}:
            raise ValueError('Choose the Flock date field for the date range.')
        dates=pd.to_datetime(frame[date_field],errors='coerce').dt.date
        for bound,op in (('date_from','ge'),('date_to','le')):
            if (filters or {}).get(bound) not in (None,''):
                value=pd.Timestamp(filters[bound]).date()
                frame=frame.loc[dates.ge(value) if op=='ge' else dates.le(value)]
                dates=dates.loc[frame.index]
    if dataset == 'Flocks' and (filters or {}).get('quota_type'):
        frame = frame[frame['FLOCK_QUOTA_TYPE'].map(quota_type_key) == quota_type_key(filters['quota_type'])]
    if id_field in frame.columns:
        if dataset in _RELATIONSHIP_DATASETS and frame[id_field].duplicated().any():
            raise ValueError("Duplicate report record identifiers; resolve the data issue before aggregating.")
        frame = frame.drop_duplicates(id_field)
    relationship_fields = {"FLOCK_ACCOUNT_ID", "FLOCK_ACCOUNT_NAME", "FACILITY_ACCOUNT_ID",
                           "FACILITY_ACCOUNT_NAME", "FACILITY_NAME", "REPORT_FACILITY_ID",
                           "PRODUCER_ACCOUNT_NAME", "FLOCK_FACILITY_ID", "REPORT_FACILITY_SOURCE",
                           "FACILITY_REFERENCE_DIFFERENCE"}
    relationship_filters = {"flock_account_id", "facility_account_id", "facility_id", "flock_id"}
    needs_relationships = bool(relationship_fields.intersection([*selected_fields, *(group_by or [])])) or any(
        (filters or {}).get(key) not in (None, "") for key in relationship_filters
    )
    if dataset in _RELATIONSHIP_DATASETS and needs_relationships:
        frame = report_relationships(repo, frame, _RELATIONSHIP_DATASETS[dataset])
        role_filters = {"flock_account_id": "FLOCK_ACCOUNT_ID", "facility_account_id": "FACILITY_ACCOUNT_ID",
                        "facility_id": "REPORT_FACILITY_ID", "flock_id": "FLOCK_ID"}
        for parameter, column in role_filters.items():
            value = (filters or {}).get(parameter)
            if value not in (None, ""):
                frame = frame.loc[frame[column] == value]
    group_by = list(group_by or [])
    if dataset == "Production Records":
        frame = production_identities(frame)
        frame = scope_production(frame, (filters or {}).get('source_scope', 'All DEV records (mixed sources)'))
    aggregations = dict(aggregations or {})
    if count_records and dataset != "Flocks":
        raise ValueError("Flock record count is only available for Flocks.")
    if any(field not in fields for field in group_by):
        raise ValueError("Grouping field is not allowlisted.")
    for field, operation in aggregations.items():
        if field not in fields or operation not in fields[field].aggregations:
            raise ValueError("Aggregation is not supported for the selected field.")
    # Legacy grouped Flock configurations with no numeric aggregation also
    # mean record counts, never a silent return to detail rows.
    count_records = count_records or (dataset == "Flocks" and bool(group_by) and not aggregations)
    if count_records:
        if not group_by:
            raise ValueError("Choose at least one grouping field for Flock record count.")
        if aggregations:
            raise ValueError("Choose either Flock record count or a numeric aggregation.")
        frame = frame.groupby(group_by, dropna=False, observed=True).size().reset_index(name=FLOCK_RECORD_COUNT)
        fields[FLOCK_RECORD_COUNT] = FieldDefinition(FLOCK_RECORD_COUNT_LABEL, FLOCK_RECORD_COUNT, "number")
        selected_fields = [*group_by, FLOCK_RECORD_COUNT]
    elif aggregations:
        if not group_by:
            raise ValueError("Choose at least one grouping field for aggregations.")
        operations = {
            field: _sum_known_values if operation == "sum" else operation
            for field, operation in aggregations.items()
        }
        if dataset == 'Production Records' and aggregations.get('TOTAL') == 'sum':
            frame = frame.assign(_RECORD_COUNT=1,_TOTAL_KNOWN=frame.TOTAL.notna().astype(int),_TOTAL_MISSING=frame.TOTAL.isna().astype(int))
            operations.update(_RECORD_COUNT='sum',_TOTAL_KNOWN='sum',_TOTAL_MISSING='sum')
            fields.update({key:FieldDefinition(label,key) for key,label in [('_RECORD_COUNT','Record count'),('_TOTAL_KNOWN','Source Total known count'),('_TOTAL_MISSING','Source Total missing count')]})
        for quota_column in ('QUOTA_TYPE', 'FLOCK_QUOTA_TYPE'):
            if quota_column in group_by and quota_column in frame:
                frame[quota_column] = frame[quota_column].map(quota_type_key)
        internal_group = group_by.copy()
        if dataset == "Production Records" and {"PRODUCER_ACCOUNT_ID", "PRODUCER_ACCOUNT_NAME"}.intersection(group_by) and frame.PRODUCER_ACCOUNT_ID.isna().any():
            if "PRODUCER_IDENTITY_KEY" not in internal_group: internal_group.append("PRODUCER_IDENTITY_KEY")
            if "PRODUCER_IDENTITY_LABEL" not in internal_group: internal_group.append("PRODUCER_IDENTITY_LABEL")
        frame = frame.groupby(internal_group, dropna=False, as_index=False).agg(operations)
        group_by = internal_group
        selected_fields = [*group_by, *[field for field in aggregations if field not in group_by]]
        if '_RECORD_COUNT' in operations: selected_fields += ['_RECORD_COUNT','_TOTAL_KNOWN','_TOTAL_MISSING']
    available = [field for field in selected_fields if field in frame.columns]
    result = frame[available].copy() if available else pd.DataFrame(columns=selected_fields)
    if sort_by:
        if sort_by not in result.columns:
            raise ValueError("Sort field must be included in the report output.")
        result = result.sort_values(sort_by, ascending=bool(ascending), kind="stable")
    return result.rename(columns={source: fields[source].label for source in available}).reset_index(drop=True)


def report_csv(user: User, frame: pd.DataFrame) -> bytes:
    require_permission(user, Permission.EXPORT_REPORT)
    return spreadsheet_safe(quota_export_frame(frame)).to_csv(index=False).encode("utf-8-sig")


def report_xlsx(user: User, frame: pd.DataFrame, sheet_name="EFNS Report", *, notes=None) -> bytes:
    require_permission(user, Permission.EXPORT_REPORT)
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        spreadsheet_safe(quota_export_frame(frame)).to_excel(writer, index=False, sheet_name=sheet_name[:31])
        if frame.attrs.get('unit') == 'Boxes':
            from app.services.production_reports import AMOUNTS
            sheet = writer.sheets[sheet_name[:31]]
            for index, column in enumerate(frame.columns, 1):
                if column in AMOUNTS:
                    for cell in list(sheet.columns)[index-1][1:]:
                        if cell.data_type == 'n': cell.number_format = '#,##0'

        if frame.attrs.get('producer_parameters'):
            spreadsheet_safe(pd.DataFrame({'Parameter':frame.attrs['producer_parameters']})).to_excel(writer,index=False,sheet_name='Parameters')
        if notes is not None:
            spreadsheet_safe(notes).to_excel(writer, index=False, sheet_name='Notes')
    return buffer.getvalue()
