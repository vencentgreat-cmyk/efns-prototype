"""Upload, validate, preview, and import an EIMS production workbook."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import pandas as pd

import streamlit as st

from app.auth import require_page_permission
from app.security import Permission
from app.navigation import format_timestamp
from app.ui import apply_theme, page_header, section_intro, secondary_text, show_data_error
from data.repositories.base import RepositoryError
from data.constants import EIMS_WORKSHEET_NAME
from data.importing import (
    build_raw_rows,
    normalize_eims_records,
    read_eims_workbook,
    validate_eims_records,
)
from data.repositories import get_repository
from data.production_intake import prepare_workbook
from data.production_replacement import upload_errors
from app.services.production_import_review import render_past_replacements, render_import_summary


def import_completion_text(result):
    row_label = 'row' if result['imported_count'] == 1 else 'rows'
    message = f"Imported {result['imported_count']:,} {row_label} for {result['producer_count']:,} "
    message += 'producer' if result['producer_count'] == 1 else 'producers'
    if result['week_start'] == result['week_end']:
        message += f" across production week {result['week_start']}."
    else:
        message += f" across production weeks {result['week_start']} to {result['week_end']}."
    replaced = (result.get('summary') or {}).get('producer_weeks_replaced')
    if replaced is not None:
        message += f" Replaced {replaced:,} existing producer-week" + ('.' if replaced == 1 else 's.')
    return message


def render_completed_production_import(result):
    section_intro('Import complete', 'This file was successfully imported; repeat submission remains blocked.')
    st.success(import_completion_text(result))
    summary = result.get('summary') or {}
    rows = [('Rows imported', result['imported_count']), ('Producers', result['producer_count']),
        ('Production weeks', f"{result['week_start']} to {result['week_end']}")]
    for label, key in [('Rows inserted for new producer-weeks', 'rows_inserted'),
            ('Old rows replaced', 'rows_replaced'), ('Existing producer-weeks replaced', 'producer_weeks_replaced'),
            ('Other rows unchanged', 'rows_unchanged')]:
        if summary.get(key) is not None: rows.append((label, summary[key]))
    st.table(pd.DataFrame(rows, columns=['Summary', 'Result']).astype({'Result': str}).set_index('Summary'))
    render_import_summary(result.get('summary'))
    st.caption('Completion confirmed: '+format_timestamp(result['confirmed_at']))
    with st.expander('Import reference', expanded=False):
        st.code(str(result['import_id']), language=None)
    if result.get('audit_warning'): st.warning(result['audit_warning'])


require_page_permission(Permission.IMPORT_DATA)
apply_theme()
if "repo" not in st.session_state:
    st.session_state.repo = get_repository()
from app.services.archive_visibility import ArchiveReadView
repo = ArchiveReadView(st.session_state.repo)
st.caption('Imports cannot target archived Accounts, Facilities or Flocks. Restore the parent before importing.')

page_header(
    "Production Import",
    "Choose a saved EIMS workbook, review validation, and import the records.",
    "PRODUCTION",
)

section_intro("Choose workbook", "Use the standard saved EIMS production workbook.")
col_a, col_b, col_c = st.columns(3)
col_a.markdown("**File type**  \nExcel `.xlsx` or `.xlsm`")
col_b.markdown(f"**Worksheet**  \n`{EIMS_WORKSHEET_NAME}`")
col_c.markdown("**Source area**  \nStandard columns A through AI; additional saved columns remain in RAW")
st.info(
    "The importer reads values already saved in Excel. It does not execute macros or recalculate formulas."
)

st.caption("The original file is archived unchanged before parsing.")
uploaded = st.file_uploader(
    "EIMS production workbook",
    type=["xlsm", "xlsx"],
    help="Choose a workbook containing the EIMS 3 worksheet.",
    label_visibility="collapsed",
)

render_past_replacements(repo)

if uploaded is None:
    st.info("Choose an EIMS production workbook to begin validation.")
    st.stop()

file_bytes = uploaded.getvalue()
file_hash = hashlib.sha256(file_bytes).hexdigest()
existing_import = repo.find_import_by_hash(file_hash)
try:
    archive = repo.archive_source_file(uploaded.name, file_bytes, "PRODUCTION_WORKBOOK")
    raw_df = read_eims_workbook(io.BytesIO(file_bytes))
    repo.record_source_parse(archive["SOURCE_FILE_ID"], True)
except ValueError:
    if "archive" in locals(): repo.record_source_parse(archive["SOURCE_FILE_ID"], False)
    st.error(f"The workbook does not contain a readable '{EIMS_WORKSHEET_NAME}' worksheet.")
    st.stop()
except Exception as exc:
    if "archive" in locals(): repo.record_source_parse(archive["SOURCE_FILE_ID"], False)
    st.error(f"Unable to read the workbook: {exc}")
    st.stop()

normalized_df, source_rows, errors, warnings = prepare_workbook(raw_df, archive["SOURCE_FILE_ID"], repo.get_accounts())
errors = upload_errors(raw_df, normalized_df, errors)
prepared_id = repo.stage_production_upload({
    "FILENAME": uploaded.name, "SOURCE": "EIMS Production Workbook - EIMS 3",
    "FILE_HASH": file_hash, "FILE_SIZE_BYTES": len(file_bytes),
    "WORKSHEET_NAME": EIMS_WORKSHEET_NAME, "SOURCE_RECORD_COUNT": len(raw_df),
    "SOURCE_FILE_ID": archive["SOURCE_FILE_ID"], "ERROR_COUNT": len(errors),
}, source_rows)
already_committed = bool(existing_import and str(existing_import.get("STATUS", "")).lower() == "committed")
completion_slot = st.container()
with st.container(border=True):
    section_intro("Review validation", "Check records, blocking errors and warnings before importing.")

    metric_columns = st.columns(3)
    metric_columns[0].metric("Production Records", len(raw_df))
    metric_columns[1].metric("Blocking Errors", len(errors))
    metric_columns[2].metric("Warnings", len(warnings))
    with st.expander("Technical details", expanded=False):
        st.caption(f"Columns detected: {len(raw_df.columns) - 1}")

    if st.button('Refresh reviewed producer matching',disabled=already_committed,key='production_refresh_review'):
        try:
            repo.stage_production_upload({
                'FILENAME':uploaded.name,'SOURCE':'EIMS Production Workbook - EIMS 3',
                'FILE_HASH':file_hash,'SOURCE_FILE_ID':archive['SOURCE_FILE_ID'],
                'SOURCE_RECORD_COUNT':len(raw_df),
            },source_rows,review_again=True)
            st.success('Reviewed producer matching refreshed. Retained RAW was not changed.')
        except Exception as exc:show_data_error(exc)


    section_intro(
        "Producer matching",
        "Exact producer IDs or unique Account registration numbers can be matched automatically. Other relationships are not guessed.",
        level=3,
    )
    source_col, match_col = st.columns(2)
    source_col.markdown(f"**Worksheet source**  \n`{EIMS_WORKSHEET_NAME}` · all saved source columns")
    match_counts = normalized_df.get("MATCH_STATUS")
    if match_counts is None:
        match_col.markdown("**Relationship status**  \nNot available")
    else:
        statuses = match_counts.fillna("Unmatched").astype(str).value_counts().to_dict()
        status_text = ", ".join(f"{name}: {count}" for name, count in statuses.items())
        match_col.markdown(f"**Relationship status**  \n{status_text}")

    section_intro("Validation results", "Required columns, production week, and numeric checks.", level=3)
    allow_duplicate = False
    if errors or warnings:
        st.download_button("Download validation issues",pd.DataFrame({'Validation issue':errors+warnings}).to_csv(index=False).encode('utf-8-sig'),'production-validation.csv','text/csv')
    if already_committed:
        st.warning("This exact file was already imported.")
        st.caption(f"Import reference: {existing_import['IMPORT_ID']}")
        completed_time = next((format_timestamp(existing_import.get(key)) for key in
            ('COMMITTED_AT', 'COMPLETED_AT', 'IMPORTED_AT')
            if format_timestamp(existing_import.get(key)) != 'Not available'), None)
        if completed_time:
            st.caption('Completed: '+completed_time)
        else:
            previous_result = st.session_state.get('production_import_results', {}).get(file_hash)
            if previous_result and previous_result['import_id'] == existing_import['IMPORT_ID']:
                st.caption('Completion confirmed: '+format_timestamp(previous_result['confirmed_at']))
        with st.expander("Imported batch reference", expanded=False):
            st.code(str(existing_import["IMPORT_ID"]), language=None)
        st.caption("Repeat uploads reuse the archived original and cannot duplicate this committed batch.")
    if errors:
        st.error(f"{len(errors)} blocking validation error(s) found.")
        if len(errors) > 30:
            secondary_text(f"Showing 30 of {len(errors)} blocking errors. Download validation issues for the full list.")
        for error in errors[:30]:
            st.write(f"• {error}")
    else:
        st.success("No blocking validation errors were found.")
    if warnings:
        st.warning(f"{len(warnings)} non-blocking warning(s) found.")
        if len(warnings) > 30:
            secondary_text(f"Showing 30 of {len(warnings)} warnings. Download validation issues for the full list.")
        for warning in warnings[:30]:
            st.write(f"• {warning}")

with st.expander("Source-preserving preview · first 50 rows", expanded=False):
    st.dataframe(raw_df.head(50), width="stretch", height=380, hide_index=True)

with st.expander("Normalized preview · first 50 rows", expanded=False):
    section_intro(
        "Import preview",
        "Automatic matching is not staff confirmation. Invalid rows remain in RAW with their reasons.",
        level=3,
    )
    priority_columns = [
        "SOURCE_ROW_NUMBER",
        "SOURCE_WEEK_CODE",
        "REPORTING_YEAR",
        "REPORTING_WEEK",
        "PRODUCER_NUMBER",
        "GRADER_NUMBER",
        "MARKETING_TYPE",
        "HOUSING_SYSTEM",
        "EGG_TYPE",
        "EGG_COLOUR",
        "TOTAL",
        "SOURCE_TYPE",
        "MATCH_STATUS",
    ]
    columns = [column for column in priority_columns if column in normalized_df.columns]
    st.dataframe(
        normalized_df[columns].head(50),
        width="stretch",
        height=380,
        hide_index=True,
    )

section_intro("Import records", "The original rows and import records are saved together for traceability.")
filename = st.text_input("Source filename", value=uploaded.name)
years = normalized_df["REPORTING_YEAR"].dropna().astype(int).unique()
weeks = normalized_df["REPORTING_WEEK"].dropna().astype(int).unique()
batch_year = int(years[0]) if len(years) == 1 else None
batch_week = int(weeks[0]) if len(weeks) == 1 else None

if errors:
    st.warning("Import is blocked until all validation errors and unresolved producers are corrected. Original source rows remain in RAW.")
st.write('The uploaded rows replace the complete existing set for each matched producer and production week. Other producer-weeks are unchanged.')
if st.button(
    "Import validated records",
    type="primary",
    disabled=normalized_df.empty or bool(errors) or already_committed,
):
    try:
        import_id, imported_count = repo.commit_staged_production(prepared_id)
        confirmed_at = dt.datetime.now(dt.timezone.utc).isoformat()
        summary = repo.get_production_import_summary(import_id)
        uploaded_weeks = normalized_df['REPORTING_YEAR'].astype(int) * 100 + normalized_df['REPORTING_WEEK'].astype(int)
        result = dict(file_hash=file_hash, import_id=import_id, imported_count=imported_count,
            producer_count=int(normalized_df['PRODUCER_ACCOUNT_ID'].dropna().astype(str).str.strip().str.casefold().nunique()),
            week_start=int(uploaded_weeks.min()), week_end=int(uploaded_weeks.max()),
            summary=summary, confirmed_at=confirmed_at, audit_warning=getattr(repo, 'last_audit_warning', None))
        results = dict(st.session_state.get('production_import_results', {}))
        results[file_hash] = result
        st.session_state.production_import_results = results
    except RepositoryError as exc:
        show_data_error(exc)
    except Exception:
        st.error("Import failed while processing the validated data; RAW and the original file remain saved.")

result = st.session_state.get('production_import_results', {}).get(file_hash)
if result and (not existing_import or result['import_id'] == existing_import.get('IMPORT_ID')):
    with completion_slot:
        render_completed_production_import(result)
