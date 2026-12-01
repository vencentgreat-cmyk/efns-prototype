"""Enterprise Quota Registration list and record workspace."""

from __future__ import annotations

from app.services.selector_options import unique_identity_options

from app.services.quota_display import quota_display_frame
from app.services.form_safety import record_lookup, missing_lookups, open_saved_record, stored_index, capture_form, preserve_form, save_form, stored_options, start_new_form, begin_form, field_changed, delete_confirmation
from data.producer_identity import text as stored_text
from data.business_time import halifax_today

import datetime as dt

import pandas as pd
import streamlit as st

from app.auth import require_operational_page
from app.navigation import (
    ensure_record_form_state,
    format_timestamp,
    list_command_bar,
    open_module,
    open_view,
    read_record_view,
    related_records_table,
    record_command_bar,
    saved_view_selector,
    selected_row_index,
    timestamp_column,
    view_parameter,
)
from app.ui import apply_theme, clear_widget_prefix, page_header, section_intro, show_data_error
from data.constants import QUOTA_STATUSES, QUOTA_TYPES
from data.repositories import get_repository
from data.repositories.base import RepositoryError
from data.validation import validate_quota_registration


require_operational_page()
apply_theme()
if "repo" not in st.session_state:
    st.session_state.repo = get_repository()
repo = st.session_state.repo

view = read_record_view()
accounts = repo.get_accounts()
all_quotas = repo.get_quota_registrations()
account_names = {row.ACCOUNT_ID: row.ORGANIZATION_NAME for row in accounts.itertuples()}
account_options = unique_identity_options(((stored_text(row.ORGANIZATION_NAME) or 'Unnamed Account', row.ACCOUNT_ID) for row in accounts.itertuples()), reserved_labels=('All', 'Unassigned', 'Not selected'))


def as_date(value, default=None):
    converted = pd.to_datetime(value, errors="coerce")
    return default if pd.isna(converted) else converted.date()


def option_index(options, value):
    return options.index(value) if value in options else 0


def label_for_id(mapping, value):
    return next((label for label, record_id in mapping.items() if record_id == value), next(iter(mapping), None))


def quota_title(record):
    return record.get("QUOTA_NAME") or record.get("REGISTRATION_NUMBER") or "Quota Registration"


def get_quota(record_id):
    return repo.get_quota_registration(record_id) if record_id else None


if view.name == "list":
    page_header("Quota Registrations", "Find and maintain each Account's Quota Registrations.", "QUOTA MANAGEMENT")
    st.info("This page manages registrations, not available quota. Use Quota Summary in Report Center for the confirmed quota position.")
    with st.expander("Calculation details", expanded=False):
        st.write("Registration details do not calculate available quota balance. Quota Summary shows unknown amounts when transaction state evidence is unavailable.")
    statuses, _ = saved_view_selector("QUOTA_REGISTRATION", "Quota Registrations", key="quota_reg_saved_view", selection_keys=("quota_reg_list_grid", "quota_reg_list_row_ids", "quota_reg_delete_pending"))
    selected_index = selected_row_index("quota_reg_list_grid")
    row_ids = st.session_state.get("quota_reg_list_row_ids", [])
    selected_id = row_ids[selected_index] if selected_index is not None and selected_index < len(row_ids) else None
    action = list_command_bar("quota_reg_list", selected=bool(selected_id))
    if action == "new": start_new_form('quota_reg_form_'); open_view("new")
    if action == "view" and selected_id: open_view("detail", selected_id)
    if action == "refresh": st.rerun()
    if action == "delete" and selected_id: st.session_state['quota_reg_form___delete_pending']=selected_id

    filter_header, reset_column = st.columns([5, 1])
    with filter_header:
        keyword = st.text_input("Search", placeholder="Registration number, quota name or account", key="quota_reg_filter_keyword")
    with reset_column:
        st.write("")
        if st.button("Reset Filters", icon=":material/filter_alt_off:", key="quota_reg_reset", width="stretch"):
            clear_widget_prefix("quota_reg_filter_"); st.rerun()
    filters = st.columns(2)
    account_filter = filters[0].selectbox("Account", ["All", *account_options], key="quota_reg_filter_account")
    type_filter = filters[1].selectbox("Quota Type", ["All", *QUOTA_TYPES], key="quota_reg_filter_type")
    quotas = repo.get_quota_registrations(
        account_id=account_options.get(account_filter),
        quota_type=None if type_filter == "All" else type_filter,
        statuses=statuses,
    )
    display = quotas.copy()
    if not display.empty:
        display["ACCOUNT_NAME"] = display["ACCOUNT_ID"].map(account_names)
        if keyword:
            columns = ["REGISTRATION_NUMBER", "QUOTA_NAME", "ACCOUNT_NAME"]
            display = display[display[columns].fillna("").astype(str).apply(lambda column: column.str.contains(keyword, case=False, regex=False)).any(axis=1)]
    st.caption(f"{len(display):,} quota registration(s) in this view")
    if display.empty:
        st.info("No Quota Registrations match the current filters.")
    else:
        display = display.reset_index(drop=True)
        st.session_state.quota_reg_list_row_ids = display["QUOTA_ID"].tolist()
        st.dataframe(
            display[["REGISTRATION_NUMBER", "QUOTA_NAME", "ACCOUNT_NAME", "QUOTA_TYPE", "STATUS", "EFFECTIVE_DATE", "END_DATE", "CREATED_AT"]],
            width="stretch", height=520, hide_index=True, on_select="rerun", selection_mode="single-row", key="quota_reg_list_grid",
            column_config={
                "REGISTRATION_NUMBER": "Registration Number",
                "QUOTA_NAME": "Quota Name",
                "ACCOUNT_NAME": "Account",
                "EFFECTIVE_DATE": st.column_config.DateColumn("Effective Date", format="YYYY-MM-DD"),
                "END_DATE": st.column_config.DateColumn("End Date", format="YYYY-MM-DD"),
                "CREATED_AT": timestamp_column("Created On"),
            },
        )
else:
    current = get_quota(view.record_id)
    if view.name in {"detail", "edit"} and current is None:
        page_header("Quota Registration Not Found", "The requested record does not exist or is no longer available.", "QUOTA MANAGEMENT")
        if st.button("Back to Quota Registrations", icon=":material/arrow_back:"): open_view("list")
        st.stop()
    is_form = view.name in {"new", "edit"}
    page_header("New Quota Registration" if view.name == "new" else quota_title(current), "Review the Account, quota type and registration dates. Available balance is not calculated here.", "QUOTA REGISTRATION")
    action = record_command_bar("quota_reg_record", view.name)
    if action in {"back", "cancel"}: start_new_form("quota_reg_form_"); open_view("detail", view.record_id) if action == "cancel" and view.record_id else open_view("list")
    if action == "refresh": st.rerun()
    if action == "edit": start_new_form("quota_reg_form_"); open_view("edit", view.record_id)
    if action == "delete" and view.record_id: st.session_state['quota_reg_form___delete_pending']=view.record_id

    if not is_form:
        st.caption(f"Created On: {format_timestamp(current.get('CREATED_AT'))} · Updated On: {format_timestamp(current.get('UPDATED_AT'))}")
        summary, related = st.tabs(["Summary", "Related Records"])
        with summary:
            from app.services.quota_usage import render_account_usage
            render_account_usage(repo,current.get('ACCOUNT_ID'),quota_type=current.get('QUOTA_TYPE'))
            with st.container():
                left, middle, right = st.columns(3)
                left.markdown(f"**Registration Number**  \n{current.get('REGISTRATION_NUMBER') or '—'}")
                left.markdown(f"**Quota Name**  \n{current.get('QUOTA_NAME') or '—'}")
                account_id = current.get("ACCOUNT_ID")
                if account_id:
                    left.markdown(f"**Account**  \n{account_names.get(account_id, 'Unknown')}")
                    if left.button("Open Account", icon=":material/visibility:"):
                        open_module("Accounts_&_Facilities", "detail", account_id)
                middle.markdown(f"**Quota Type**  \n{current.get('QUOTA_TYPE') or '—'}")
                middle.markdown(f"**Status**  \n{current.get('STATUS') or '—'}")
                right.markdown(f"**Effective Date**  \n{as_date(current.get('EFFECTIVE_DATE'), '—')}")
                right.markdown(f"**End Date**  \n{as_date(current.get('END_DATE'), '—')}")
                st.markdown(f"**Comments**  \n{current.get('COMMENTS') or 'No comments.'}")
        with related:
            with st.container(horizontal=True, vertical_alignment="center"):
                section_intro("Quota Transactions")
                if st.button("New Quota Transaction", icon=":material/add:", type="primary"):
                    open_module("Quota_Transactions", "new", quota_id=view.record_id)
            transactions = repo.get_quota_transactions(quota_id=view.record_id)
            if transactions.empty:
                st.info("No Quota Transactions are connected to this registration.")
            else:
                related_records_table("Quota Transactions", quota_display_frame(transactions), id_column="QUOTA_TRANSACTION_ID", label_column="TRANSACTION_TYPE", page_slug="Quota_Transactions", key="quota_related_transactions")
            from app.services.quota_lease_display import incoming_lease_activity, lease_activity, render_lease_activity
            from data.quota_leases import is_lease
            today = halifax_today()
            outgoing = [row for row in transactions.to_dict('records') if is_lease(row)]
            if outgoing:
                render_lease_activity('Lease record status', lease_activity(outgoing, accounts, today, incoming=False),
                    key='quota_outgoing_lease_status', as_of=today)
            try:
                lease_records = repo.get_quota_transactions(account_id=current.get('ACCOUNT_ID')) if stored_text(current.get('ACCOUNT_ID')) else pd.DataFrame()
                incoming = incoming_lease_activity(current, all_quotas, lease_records, accounts, today)
                render_lease_activity('Leased in (from lease records)', incoming,
                    key='quota_incoming_leases', as_of=today)
            except RepositoryError:
                st.warning('Leased-in records could not be verified. Try refreshing or contact the administrator.')
            flocks = repo.get_flocks(account_id=current.get("ACCOUNT_ID"))
            if not flocks.empty and "QUOTA_ID" in flocks:
                flocks = flocks[flocks["QUOTA_ID"] == view.record_id]
            related_records_table("Flocks", flocks, id_column="FLOCK_ID", label_column="FLOCK_NUMBER", page_slug="Flocks", key="quota_related_flocks")
    else:
        current = current or {}
        begin_form('quota_reg_form_',view.record_id)
        if accounts.empty:
            st.error("Create an Account before creating a Quota Registration."); st.stop()
        ensure_record_form_state("quota_reg_form_", view.record_id)
        expected_key = f"quota_reg_form_expected_{view.record_id}"
        if view.name == "edit": st.session_state.setdefault(expected_key, current.get("UPDATED_AT"))
        requested_account = view_parameter("account_id")
        selected_account_id = current.get("ACCOUNT_ID") or (str(requested_account) if requested_account in set(account_options.values()) else None)
        with st.container():
            left, right = st.columns(2)
            account_label = record_lookup(left, "Account *", list(account_options), index=option_index(list(account_options), label_for_id(account_options, selected_account_id)), key="quota_reg_form_account", editing=bool(view.record_id), initial=label_for_id(account_options, selected_account_id) if selected_account_id else None, placeholder='Select an Account…')
            registration = left.text_input("Registration Number *", value=str(current.get("REGISTRATION_NUMBER") or ""), key="quota_reg_form_number")
            quota_name = left.text_input("Quota Name", value=str(current.get("QUOTA_NAME") or ""), key="quota_reg_form_name")
            quota_type = right.selectbox("Quota Type *", stored_options(QUOTA_TYPES,current.get("QUOTA_TYPE"),bool(view.record_id)), index=(stored_index(QUOTA_TYPES,current.get("QUOTA_TYPE")) if view.record_id else option_index(list(QUOTA_TYPES), current.get("QUOTA_TYPE"))), key="quota_reg_form_type")
            status = right.selectbox("Status", stored_options(QUOTA_STATUSES,current.get("STATUS"),bool(view.record_id)), index=(stored_index(QUOTA_STATUSES,current.get("STATUS")) if view.record_id else option_index(list(QUOTA_STATUSES), current.get("STATUS"))), key="quota_reg_form_status")
            effective = right.date_input("Effective Date", value=as_date(current.get("EFFECTIVE_DATE"), None if view.record_id else halifax_today()), key="quota_reg_form_effective")
            end_date = right.date_input("End Date", value=as_date(current.get("END_DATE")), key="quota_reg_form_end")
            comments = st.text_area("Comments", value=str(current.get("COMMENTS") or ""), key="quota_reg_form_comments")
        capture_form('quota_reg_form_',current,{'ACCOUNT_ID': ['quota_reg_form_account'], 'REGISTRATION_NUMBER': ['quota_reg_form_number'], 'QUOTA_NAME': ['quota_reg_form_name', 'quota_reg_form_number'], 'QUOTA_TYPE': ['quota_reg_form_type'], 'STATUS': ['quota_reg_form_status'], 'EFFECTIVE_DATE': ['quota_reg_form_effective'], 'END_DATE': ['quota_reg_form_end'], 'COMMENTS': ['quota_reg_form_comments']})
        if view.record_id: st.text_input("Reason for correction (optional)",key='quota_reg_form_revision_reason')
        if action == "save":
            if not view.record_id and missing_lookups({'Account': account_options.get(account_label)}):
                st.stop()
            record = {"QUOTA_ID": view.record_id, "ACCOUNT_ID": account_options.get(account_label), "REGISTRATION_NUMBER": registration.strip(), "QUOTA_NAME": quota_name.strip() or registration.strip(), "QUOTA_TYPE": quota_type, "STATUS": status, "EFFECTIVE_DATE": effective, "END_DATE": end_date, "COMMENTS": comments.strip() or None}
            if not view.record_id: record.pop("QUOTA_ID")
            else: record["EXPECTED_UPDATED_AT"] = st.session_state.get(expected_key)
            errors = validate_quota_registration(repo, record) if not view.record_id else []
            if errors:
                for error in errors: st.error(error)
            else:
                try:
                    saved_id = save_form(repo,'QUOTA_REGISTRATION',record,current,'quota_reg_form_')
                    open_saved_record(saved_id)
                except Exception as exc: show_data_error(exc)

_pending=st.session_state.get('quota_reg_form___delete_pending')
if _pending and delete_confirmation(repo,'delete_quota_registration',_pending,'quota_reg_form___delete'):
    st.session_state.pop('quota_reg_form___delete_pending',None)
    open_view("list")
