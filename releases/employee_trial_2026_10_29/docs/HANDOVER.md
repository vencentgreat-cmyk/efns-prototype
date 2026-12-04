# EFNS system handover

Reviewed against repository main `3f719b3` on 29 November 2026. This document describes the code, not a live database inspection. No Snowflake access or deployment was performed for this handover.

## System and module map

The internal Streamlit-in-Snowflake application manages production imports, Accounts, Facilities, Flocks, quota registrations and transactions, leases, Salmonella tests, reports and record history. The maintained deployment is **releases/employee_trial_2026_10_29**. Run its commands from that directory; the separate root application is an older copy.

| Area | Maintained files and responsibility |
| --- | --- |
| Entry and navigation | `streamlit_app.py` runs `app/Home.py`; Home builds the permission-filtered navigation. |
| Pages | `app/pages/1_Production_Import.py`, `2_Production_Data.py`; `3_Accounts_Facilities_Flocks.py`; `5_Flocks.py`, `6_Flock_Transactions.py`; `7_Quota_Registrations.py`, `8_Quota_Transactions.py`; `9_Salmonella_Tests.py`, `10_Salmonella_Report.py`; `11_Facilities.py`, `13_Facility_Details.py`, `18_Farm_Locations.py`; `4_Reports.py`; diagnostic, user-management, migration, daily-import, reference-data, audit and history pages. |
| Application services | `app/services/`: pure report builders, display/export adapters, form state, record safety, history and permission-enforcing repository wrapper. Shared appearance is in `app/ui.py` and `.streamlit/config.toml`. |
| Business and import logic | `data/`: validation, EIMS mapping/importing, producer identity, quota positions, lease resolution, EFC calendar, archive visibility, flock quantities and production replacement. |
| Persistence | `data/repositories/base.py` defines the interface; `mock.py` provides in-memory fixtures; `snowflake.py` and repository mixins implement persistence, continuity/history and replacement transactions. Repository selection defaults to mock locally and Snowflake in the Snowflake runtime. |
| Deployment and evidence | `snowflake.yml` declares the uploaded artifacts; `environment.yml` pins Streamlit 1.52.2 and runtime dependencies, including ReportLab. `sql/` contains reviewed schema/grant scripts; `config/` contains mappings and confirmed/pending rules. |

## Identity, roles and permissions

`app/runtime.py::snowflake_viewer_email` reads `st.user.email`. In Snowflake mode, `app/auth.py::current_user` resolves that identity through `app/snowflake_security.py::SnowflakeAuthStore` and the active `SECURITY.APP_USER` entry. Snowflake authentication and the app's role are separate. User Management maintains the app role; it does not create a Snowflake login. Local development uses the SQLite auth store, hashed passwords, sessions and first-login password changes instead.

`app/security.py` defines `Role`, `Permission` and `ROLE_PERMISSIONS`. Pages require permissions before rendering; `app/services/authorized_repository.py` also guards repository operations.

| App role | Main permissions |
| --- | --- |
| Admin | All defined permissions, including user management and deletion. |
| Data Editor | View data/reports, build and export reports, import, create and update operational data. No general deletion or user management. |
| Reporting Viewer | View data/reports, build and export reports; no operational editing. |
| Developer | View/report/export plus profiler, diagnostics, audit and developer tools. Narrow developer lease operations have explicit service checks; this is not general write permission. |

Do not replace service checks with hidden buttons. Keep actor identity, correction reasons, optimistic version checks, request IDs and transaction locks intact when maintaining write paths.

## Data model

| Schema | Purpose and principal objects |
| --- | --- |
| CORE | ACCOUNT, CONTACT, FARM_LOCATION, FACILITY, FACILITY_DETAIL; QUOTA_REGISTRATION, QUOTA_TRANSACTION, QUOTA_ALLOCATION; FLOCK, FLOCK_TRANSACTION, FLOCK_EVENT; SALMONELLA_TEST and samples; PRODUCTION_RECORD and PRODUCTION_SIZE_BREAKDOWN; DIM_EFC_DATE. Relationships use stored IDs, not display names. |
| RAW | Import batches/raw rows, original source-file evidence, migration batches/files/rows/ID maps/errors/reconciliation, correction evidence and production replacement backups. |
| APP | Streamlit deployment object, AUDIT_EVENT and RECORD_REVISION. |
| SECURITY | APP_USER and its app-level role/active state. |
| REPORTING | Read views joining or summarizing operational production, Account, Facility and Flock data. |

Use the maintained additive scripts and repository models together when reviewing a schema change. An old combined deployment SQL file alone is not the complete current model. Do not rerun migration or seed scripts as routine deployment steps.

## Reports and business rules

`app/services/report_center.py::REPORT_CATALOG` defines report IDs, category, availability, parameters, handler and exports. `app/pages/4_Reports.py` dispatches the forms and builders. Production, Flock, quota and Salmonella builders are separate pure services; `report_producers.py` provides stable producer selections. CSV starts with its data header; parameter metadata belongs in XLSX Parameters and PDF subtitles. PDF rendering uses `report_pdf.py`, its UI adapter and ReportLab; printable forms use `printable_forms.py`. Preserve spreadsheet-formula escaping.

* **Flock Status Inventory:** `flock_current_report.py` prepares observations and supplies shared eligibility/inventory helpers. Use the latest usable Count or Delivery dated on/before the snapshot; Count wins over Delivery on the same date. Equal quantities are accepted despite source-label differences. Conflicting quantities use the existing sourced/latest-update tie-break; unresolved or invalid evidence stays unknown with notes. For a placed flock, Inventory is `floor(Counted × (1 − mortality_percent × 12 × elapsed_days / 36500))`, where elapsed days run from the observation date. The default mortality is 0.4 percent per month. Future placements have Inventory zero; upcoming quantity uses the as-of observation, or stored Bird Count when no such observation exists. Actual Disposal Date takes precedence over Estimated Disposal Date for current-flock eligibility. Preserve each report's existing quota-type and Special Permit scope.
* **Flock Summary:** `flock_summary_report.py` uses the EFC calendar in `data/efc_calendar.py`. Weeks remain Sunday through Saturday; the snapshot is Friday (start + five days), capped at Halifax today for a week in progress. Validate requested weeks, not the whole calendar. Do not add inventories across weeks. The report reuses prepared per-flock observations and confirmed quota positions per snapshot.
* **Production units:** the source calculation is in Dozens. `production_presentation.py` defines the single `DOZENS_PER_BOX = 15` constant. Boxes = each figure's own Dozens value / 15, rounded HALF_UP to a whole number, including weekly and final totals. Consequently displayed components need not sum exactly to a separately converted total. The internal J2 alias is not an extra contribution to Levy and is omitted from staff report output.
* **Quota position:** `data/confirmed_quota_position.py`, `quota_position.py` and the shared lease resolver determine eligible owner transactions. Use active registrations and active transaction evidence; missing state evidence means unknown. Select the latest eligible Active Base per registration, then eligible transactions from that Base date through the as-of date; without a Base, use all eligible transactions. Adjustment, Global Adjustment and Purchase increase owned quota; Sale decreases it; Terminate Quota contributes zero. National/Provincial Allocation are excluded. Leases use their effective date range, adjustments and void state. Producer Total = Owned Quota + Lease In − Lease Out; do not add leases a second time to a net confirmed position. `Non One Time Credit` is not a separately implemented quota-credit feature.
* **Quota report scope:** Flock Status retains its established Egg Production quota basis. Current Producer Quota Summary instead uses the selected type's own quota and inventory; non-Egg utilization can therefore differ. Provincial allocation/issuance and selected-producer totals are distinct scopes. Keep existing rounding and unknown-value notes.
* **Count/Removal dates:** `data/flock_quantity.py::record_current_quantity` permits past or future entries. With the existing explicit current-quantity confirmation, a Count sets Bird Count and a Removal subtracts from it only when its date is at least the latest stored Count date (or no Count exists). An earlier entry is saved as history without changing current Bird Count. Removal from an unknown count or exceeding the current count is rejected. Delivery/Sale do not use this current-quantity update path.
* **Archive:** `data/archive_scope.py` derives inherited invisibility from an Archived Account or Facility without rewriting children. Default lists, selectors and reports exclude that scope; imports reject archived targets. Restore reveals children except those individually archived. The Archived view allows recovery. Include archived controls on the supported Flock/Quota reports allow deliberate historical review; current status alone is not a historical archive timeline.
* **Disposal:** `app/services/flock_disposal_entry.py` saves ordinary Flock edits first, then an explicit END event with a stable request ID and partial-failure handling. Disposal may be past, today or future, subject to the existing date checks. A future effective disposal does not exclude the flock before that date. Disposal Plant is stored on FLOCK; the hidden Disposal Method column is preserved. Bird Count on an existing Flock is changed through the explicit transaction flow, not ordinary form editing.

## Deployment procedure

Only an authorized maintainer should perform these steps. This document contains no connection credentials. Configure the approved Snowflake CLI connection outside the repository; do not commit connection files or secret values.

1. In a clean dedicated deployment checkout, fetch `origin`, select the approved main commit, run `git status --short`, `git log --oneline -1` and `git rev-parse HEAD`. Retain the full SHA with the deployment record. Do not deploy unrelated worktree changes.
2. Change to `releases/employee_trial_2026_10_29`. Confirm any separately approved schema prerequisites are already applied; deployment does not apply them automatically. Review `snowflake.yml` and run `python scripts/check_snowflake_readiness.py` for offline artifact checks. Check the saved baseline and live runtime-diff manifests; do not overwrite the baseline to hide differences.
3. With the approved CLI connection selected, run `snow streamlit deploy efns_dev --replace --prune`. The project declares warehouse runtime and the maintained artifact set, including theme, config and logo assets. Retain CLI output and the source SHA.
4. **After every replacement deployment, run `sql/08_post_deploy_grants.sql` using its authorized roles.** This reapplies the runtime/grants required to open and operate the app. Do not omit it because the prior deployment worked.
5. Open the app as the intended roles. Verify access, navigation, a synthetic read-only report/exports and the deployed version's visible changes. Production writes require a separately approved test plan.
6. The app currently has no deployed Git-SHA display. A local SHA or successful CLI message alone does not prove the running code version. Retain the deployment record and compare deployed source/artifact hashes with the approved checkout/manifests when verifying the deployed commit. System Status shows runtime/repository diagnostics, not a Git commit guarantee.

For a code rollback, redeploy a previously approved clean commit and rerun post-deploy grants. A code rollback does not reverse database changes or imports; review those separately.

## Tests and integrity evidence

Use a separate local environment and synthetic/mock data. From the release directory, install `requirements-review.txt` and run `python -m pytest -q`; run the root suite separately from the repository root. Match the documented dependency pins and Streamlit 1.52.2. If the known local openpyxl/lxml interaction occurs, set `OPENPYXL_LXML=False` for that run and record the environment. Mock tests do not require Snowflake access.

For this handover change only, the two affected test files were run (38 passed); this is not a claim that the full suite was rerun. `tests/test_delivery_package_guards.py` checks artifact completeness against `RELEASE_SOURCE_MANIFEST.json` and `DELIVERY_RUNTIME_DIFF_20261030.json`. Regenerate candidate hashes from final LF-normalized bytes using main's manifest as the starting point; preserve binary hashes and all existing entries. Never hand-merge hash values or edit application calculations to satisfy stale display assertions.

## Backups, history and recovery

Original source files/raw rows and migration evidence are retained through the RAW evidence paths. Production overwrite backs up replaced production rows and size-breakdown data in `RAW.PRODUCTION_REPLACEMENT_BACKUP` within the replacement transaction. Review batch IDs, producer-week scope and backup evidence before attempting recovery; do not rerun an import blindly after an uncertain commit.

`APP.RECORD_REVISION` records before/after evidence, correction reason, recorder and time. `APP.AUDIT_EVENT` records actor identity (including actor email where supported), action, entity and structured details. Record History exposes the existing review/correction paths. Some secondary audit failures are surfaced as warnings after a successful operation; a warning does not establish that the write failed. Stable request IDs/receipts, locks and optimistic versions protect retries and concurrent saves. Preserve these mechanisms.

The code does not establish a scheduled full-database backup policy or verified recovery point. IT must separately confirm retention, access, restore procedures and any Snowflake recovery facilities; do not assume RAW backups cover every table or action.

## Known limitations

The legacy migration omissions below are reported delivery gaps, not independently verified live counts in this document. Generic mapping support for a field or inactive status does not prove source/target coverage; reconcile the retained evidence before planning any re-import.

* Removal transactions reduce Bird Count but are not applied to report Inventory. Reports use Count and Delivery only, so a new Count should be entered after a removal.
* Disposal Date can be changed but not cleared.
* Quota credits can be entered manually as "Quota Credit" registrations using ordinary quota transaction types. Current Producer Quota Summary shows Quota Credits separately, excluded from Total and Util. No legacy quota-credit data was migrated because EIMS holds none. Legacy "Credit Program" and "Quota Credit Usage" types remain unsupported; affected positions are reported as unknown.
* Operational import accepts only the three production quota types for quota registrations; create "Quota Credit" registrations in the application.
* Legacy Quota Lease Type values and 21 legacy transactions without a quota registration were not migrated. The currently mapped Credit Type field is not evidence that the original lease-type metadata was migrated.
* Legacy inactive data was not migrated.
* Per-user pinned reports are not implemented.


* Migration imports add new records only; they never update a record already in CORE. If a record changes in EIMS after import, importing it again will not bring that change across. Edit the record in the app or ask IT to update it with SQL. A flock disposal date was missed this way on 3 December 2026.
* Flock Transactions, Quota Transactions, Salmonella Tests and Production Records cannot store an inactive status. Records deactivated in EIMS are therefore excluded from import for these four record types.
* There are 36 records from the October migration that changed in EIMS afterwards but still contain their October values: 19 Accounts, 5 Salmonella Tests, 5 Production Records, 4 Quota Transactions and 3 Facilities. None affects current report figures.
* Production Import accepts only the production file types listed on its page. Use Migration Import for other EIMS exports.
* Migration imports repeatedly reject the same structural set of 129 rows: 85 Flock Transactions and 6 Flocks whose referenced record belongs to another Account, and 38 Quota Transactions that are National or Provincial Allocation records without an owning producer Account. These are expected and need no action. A rejection count in that range is normal; investigate if the count or the breakdown by record type changes.
* Migration Import shows an "Excluded by contract" count. These are records deleted in EIMS, or deactivated records in the four record types that cannot store an inactive status. They are not errors and need no review. The full source row remains in RAW with its exclusion reason, so IT can look it up later.

## Maintenance notes

These remaining audit findings are not changed by the dashboard/Count-selection fixes:

* **Usable quota quantity:** `data/confirmed_quota_position.py` accepts fractional quota; `quantity` in `app/services/flock_current_report.py`, used by `flock_age_report.py` and `flock_summary_report.py`, accepts whole nonnegative bird counts only. If quota acceptance changes, align the Flock quota gates with `current_producer_quota_summary.py` without relaxing Count validation.
* **Account ID matching:** `data/position_evidence.py::guid`, `data/confirmed_quota_position.py` and `app/services/report_producers.py` normalize identity case; some joins in `flock_current_report.py`, `flock_age_report.py`, `flock_summary_report.py` and `flock_reports.py` use raw strings. Change selection, joins, grouping and quota-key lookups together if identity matching changes.
* **Quota-type aliases:** `data/quota_types.py::quota_type_key`, `app/services/flock_reports.py::_matches_type` and Flock Summary normalize recognized aliases; `flock_current_report.py::flock_is_in_current_report` compares stored labels directly. Align both selection and inventory eligibility if aliases change; retain deliberate Special Permit scopes.
* **Lease capacity boundary dates:** `data/quota_leases.py::validate_lease_period` and `data/quota_allocation_capacity.py::allocation_capacity_error` independently enumerate dates for capacity checks. Update both for any new effective-date, expiry or adjustment boundary, preserving locks and their different check windows.
* **Inventory snapshots and known-value totals:** `app/services/flock_current_report.py`, `flock_summary_report.py`, `current_producer_quota_summary.py` and `report_producers.py::provincial_snapshot` share inventory rules but separately select/evaluate snapshots. Update each orchestration path for scope changes; keep `flock_age_report.py::known_total` and `data/position_evidence.py::known_sum` aligned on unknown versus zero and partial totals.
* **Production-week parsing and validity:** `app/services/production_reports.py`, `data/production_replacement.py` and `data/importing.py` parse or validate week codes separately; `data/efc_calendar.py` also validates actual requested calendar weeks. Update parsing and replacement identities together, without silently imposing calendar completeness on historical code-only paths.
* **Provisional versus confirmed quota:** `data/quota_position.py`, `data/confirmed_quota_position.py` and `config/quota_rules.json` retain separate direction/evidence policies. The provisional caller is `app/services/quota_usage.py`, whose panel is hidden. Review signs, Base ordering, registration eligibility and lease dates in every engine before changing rules or re-enabling that panel; do not replace conservative evidence handling silently.
