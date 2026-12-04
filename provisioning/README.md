# Fresh-install tooling

This directory preserves the tooling for installing the system in a fresh Snowflake account and seeding the first application administrator. It is separate from the maintained application in `releases/employee_trial_2026_10_29/`. Routine updates use `snow streamlit deploy efns_dev` from that release directory.

**Read these files before using them. They were written against the pre-release repository layout and have not been re-tested as a provisioning workflow since.** This cleanup updates Python imports and the locations of retained release source files; it does not certify the installer, generated SQL, old metadata, account guards or historical test expectations for a new account.

The scripts contain account-specific guards and dated bundle/snapshot assumptions. IT must review those for the intended account and compare the generated structure with the current release SQL. Keep the guard checks; do not bypass them to get an installation to run. Several historical tests still refer to old package counts or probe filenames; they are preserved for reference, not collected by application CI.

## Files

| File | Purpose |
| --- | --- |
| `prepare_company_deployment.py` | Offline builder for fresh-install SQL, a packaged application and verification files. Reads the retained October metadata snapshot and current release source. |
| `company_connection_check.py` | Connection entry point; can check identity, request explicit initialization, verify schema, inspect an uploaded app or perform an explicitly requested app operation. |
| `company_database_deployment.py` | Helper used by the connection entry point for guarded database initialization and structural verification. |
| `company_application_deployment.py` | Helper for inspecting staged files, creating/publishing a fresh app and completing its grants. |
| `prepare_company_snowsight.py` | Offline preparation of upload groups and application-creation SQL for the Snowsight upload route. |
| `company_recovery_preview.py` | Offline preview of an earlier migration recovery, requiring operator-supplied source files and any relevant local evidence. Uses the retained release data modules. |
| `07_initial_admin.sql` | Seeds an application Admin after the security tables exist. **Replace `REQUIRED_OPERATOR_EMAIL` with the approved real administrator email before running it.** Review the display-name variable and email-domain condition too. |
| `10_dev_synthetic_cleanup.sql` | Removes the development-only synthetic fixture set. Review the target and filters first; this is not a production cleanup procedure. |
| `test_company_deployment.py` | Historical checks for provisioning, packaging, identity and schema verification. |
| `test_company_application_deployment.py` | Historical checks for application creation, staged-file verification and grant recovery. |
| `test_dev_synthetic_sql.py` | Historical structural checks for the synthetic seed and cleanup SQL. |

## Intended order for a fresh install

This is the historical sequence for IT to review, not a newly tested installer recipe. No provisioning step is run by CI.

1. Review the target account, current release SQL, retained metadata under `docs/identity_history_2026-10-14/`, required packages and script defaults. Plan any current schema additions missing from the old snapshot before generating or running SQL. Configure the approved Snowflake connection locally; set `EFNS_ADMIN_EMAIL` for the connection entry point. Do not put credentials in this repository.
2. Prepare a new bundle with `python -m provisioning.prepare_company_deployment --destination <new-local-folder>`. Use a new destination so earlier output is preserved. Review `01_fresh_company.sql`, the application manifest and verification output before continuing.
3. Check the account identity through `company_connection_check.py` using the reviewed connection configuration. Its `--initialize` option is a separate, explicit write operation for a fresh database; it refuses an existing database. Review its expected bundle location against the folder prepared in step 2, then initialize and verify the schema. Do not combine initialization with application deployment.
4. Once security tables and grants exist, substitute the real administrator email in `07_initial_admin.sql` and run the reviewed file in Snowsight. It creates an app-role entry, not a Snowflake login. Confirm the current User Management/Snowflake username mapping and test administrator access.
5. Prepare/upload the reviewed application bundle. `prepare_company_snowsight.py` provides the historical web-upload route; `company_application_deployment.py`, called through the connection entry point, provides the guarded application route. Read the upload checks and the explicit `--verify-app-upload`, `--deploy-app` and `--complete-app-grants` options before choosing a route.
6. After every application deploy, run the current release's `sql/08_post_deploy_grants.sql` in Snowsight. Verify application access, role permissions and the deployed files using the release deployment checklist.
7. Use synthetic seeding/cleanup only in a reviewed development environment. Keep real source imports and migration recovery separate from fresh installation; `company_recovery_preview.py` is a preview, not authorization to import or repair records.

For current application maintenance and testing, use the release's HANDOVER and tests. This folder is deliberately outside the application test workflow. Static import/path checks during repository cleanup are not a fresh-install rehearsal.
