# EFNS internal data system

This is the staff application replacing the legacy EIMS/Dynamics workflows for production imports, quota and flock records, and reporting. It runs as a Streamlit application in Snowflake. The maintained application and its tests are entirely inside `releases/employee_trial_2026_10_29/`; run application commands from that directory.

## Repository layout

```text
releases/employee_trial_2026_10_29/  Maintained application and deployment root
  app/                            Pages, permissions, services and PDF generation
  data/                           Repository adapters, imports and business rules
  config/                         Import contracts and rule configuration
  sql/                            Database definitions, upgrades and grants
  scripts/                        Release checks and synthetic test-data generator
  tests/                          Application tests and existing fixtures
  docs/                           Operational instructions and handover
  .streamlit/                     Theme and Snowflake sleep configuration
provisioning/                     Retained fresh-install tools; read its README first
archive/                          Historical tools and samples; no active use
.github/workflows/                CI for the maintained release
docs/                            Dated design notes and audit records
```

Start maintenance work with [HANDOVER.md](releases/employee_trial_2026_10_29/docs/HANDOVER.md) and the [deployment checklist](releases/employee_trial_2026_10_29/docs/DEPLOYMENT_CHECKLIST_20261030.md). Operational documents live under the release's `docs/` directory. Root `docs/` contains historical references rather than the current operating instructions.

The [provisioning tools](provisioning/README.md) are for reviewing a fresh-account installation, not routine application updates. They retain historical assumptions and have not been re-tested as a fresh installer after this move. The [archive](archive/README.md) is reference material only.

## Local tests

The release's `requirements-lock.txt` defines the development and CI environment: Python 3.12. Production instead resolves `environment.yml` from the `snowflake` conda channel; its Python version comes from `SYSTEM$WAREHOUSE_RUNTIME`, which this repository does not control. Create and activate a virtual environment. From the repository root:

```sh
cd releases/employee_trial_2026_10_29
python -m venv .venv
```

Activate it with `.venv\Scripts\Activate.ps1` on Windows PowerShell or `source .venv/bin/activate` on macOS/Linux, then run:

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

Tests use local synthetic data and block network access; no Snowflake credentials are needed. Run one pytest session at a time because the configured temporary directory is shared. If the local openpyxl/lxml issue occurs, set `OPENPYXL_LXML=False` before the run.

## Deploy an application update

Select the approved Snowflake CLI connection/profile with the existing deployment privileges. Record the source commit, then deploy from the release directory:

```sh
git fetch origin
git switch main
git pull --ff-only origin main
git rev-parse HEAD
cd releases/employee_trial_2026_10_29
snow streamlit deploy efns_dev --replace --prune
```

**After every deploy or replacement, run the entire `sql/08_post_deploy_grants.sql` file in a Snowsight worksheet using the authorized role.** This file is relative to the release directory. Then open the app, confirm the Snowflake repository and viewer access, and check an import preview and a report. Use the deployment checklist for the full verification sequence.

Routine deployment updates application files. Fresh database setup and reviewed schema upgrades are separate operations; do not rerun initialization SQL as part of a routine deploy. Credentials and connection profiles are supplied locally by the operator and are not deployment artifacts.

## Snowflake dependencies

- `EFNS_DEV` database: `CORE` business tables, `RAW` source/import and backup tables, `REPORTING` views, `SECURITY.APP_USER`, and `APP` audit/revision records.
- `EFNS_DEV_WH` warehouse and `EFNS_DEV.APP.EFNS_INTERNAL_APP` Streamlit object using the warehouse runtime.
- `EFNS_DEV.APP.EFNS_STREAMLIT_STAGE` and `EFNS_DEV.RAW.EIMS_MIGRATION_FILES` stages.
- The deployment/app-owner roles and grants described by the release SQL, plus the `RAW.INTAKE_LOCK` control row used by existing write transactions.

The release's `snowflake.yml` defines the uploaded artifacts and `environment.yml` defines the Snowflake package environment. Keep the runtime-diff manifest consistent with reviewed changes.
