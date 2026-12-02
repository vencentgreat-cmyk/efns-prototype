"""Enterprise Quota Transaction list and record workspace."""

from __future__ import annotations

from app.services.selector_options import unique_identity_options

from app.services.quota_display import quota_display_frame, quota_count_text, quota_column_config
from app.services.form_safety import record_lookup, missing_lookups, open_saved_record, stored_index, capture_form, preserve_form, save_form, stored_options, start_new_form, begin_form, field_changed, delete_confirmation
from data.producer_identity import text as stored_text
from data.business_time import halifax_today

import datetime as dt
from decimal import Decimal, InvalidOperation

import pandas as pd
import streamlit as st

from app.auth import require_operational_page, require_page_permission
from app.security import Permission, Role
from app.navigation import ensure_record_form_state, format_timestamp, list_command_bar, open_module, open_view, read_record_view, record_command_bar, selected_row_index, timestamp_column, view_parameter
from app.ui import apply_theme, clear_widget_prefix, page_header, section_intro, show_data_error
from data.constants import QUOTA_LEASE_TYPES, QUOTA_TRANSACTION_TYPES, QUOTA_TYPES, UNASSIGNED_LABEL
from data.repositories import get_repository
from data.repositories.base import RepositoryError
from data.validation import validate_quota_transaction, quota_related_account_required, parse_optional_quota_price
from data.quota_position import component_table
from app.services.entry_fields import quota_owner_errors
from data.quota_leases import is_lease, is_voided
from data.quota_lease_persistence import IMMUTABLE_LEASE
from data.manual_quota import allocation_types


lease_actor = require_page_permission(Permission.VIEW_DATA)
if lease_actor.role != Role.DEVELOPER:
    require_operational_page()
apply_theme()
if "repo" not in st.session_state:
    st.session_state.repo = get_repository()
repo = st.session_state.repo

view = read_record_view()
accounts = repo.get_accounts()
quotas = repo.get_quota_registrations()
all_transactions = repo.get_quota_transactions()
account_names = {row.ACCOUNT_ID: row.ORGANIZATION_NAME for row in accounts.itertuples()}
account_options = unique_identity_options(((stored_text(row.ORGANIZATION_NAME) or 'Unnamed Account', row.ACCOUNT_ID) for row in accounts.itertuples()), reserved_labels=('All', 'Unassigned', 'Not selected'))
quota_names = {row.QUOTA_ID: (row.QUOTA_NAME or row.REGISTRATION_NUMBER) for row in quotas.itertuples()}
quota_accounts = {row.QUOTA_ID: row.ACCOUNT_ID for row in quotas.itertuples()}
quota_types = {row.QUOTA_ID: row.QUOTA_TYPE for row in quotas.itertuples()}
quota_options = {f"{row.QUOTA_NAME or row.REGISTRATION_NUMBER} · {account_names.get(row.ACCOUNT_ID, 'Unknown')}": row.QUOTA_ID for row in quotas.itertuples()}


def as_date(value, default=None):
    converted = pd.to_datetime(value, errors="coerce")
    return default if pd.isna(converted) else converted.date()


def option_index(options, value):
    return options.index(value) if value in options else 0


def label_for_id(mapping, value, default=None):
    return next((label for label, record_id in mapping.items() if record_id == value), default if default is not None else next(iter(mapping), None))


def transaction_title(record):
    if is_voided(record):
        return "Voided lease · "+str(record.get("QUOTA_TRANSACTION_ID") or "")[:8]
    return f"{record.get('TRANSACTION_TYPE') or 'Transaction'} · {str(record.get('QUOTA_TRANSACTION_ID') or '')[:8]}"


def display_quantity(value):
    return quota_count_text(value, grouped=True)


def display_price(value):
    if stored_text(value) is None:
        return '—'
    try:
        amount = Decimal(str(value))
        return f'${amount:,.2f}' if amount.is_finite() else '—'
    except (InvalidOperation, ValueError, TypeError):
        return str(value)


def related_transaction_options(current_id=None):
    options = {UNASSIGNED_LABEL: None}
    for row in all_transactions.itertuples():
        if row.QUOTA_TRANSACTION_ID != current_id:
            options[f"{row.TRANSACTION_TYPE} · {str(row.QUOTA_TRANSACTION_ID)[:8]}"] = row.QUOTA_TRANSACTION_ID
    return options


if view.name == "list":
    page_header("Quota Transactions", "Search and maintain provisional quota activity records.", "QUOTA MANAGEMENT")
    st.info("Allocations retain the existing transaction rules. Leases move quota between Accounts for the selected dates and check available quota when saved.")
    selected_index = selected_row_index("quota_tx_list_grid")
    row_ids = st.session_state.get("quota_tx_list_row_ids", [])
    selected_id = row_ids[selected_index] if selected_index is not None and selected_index < len(row_ids) else None
    action = list_command_bar("quota_tx_list", selected=bool(selected_id))
    if action == "new": start_new_form('quota_tx_form_'); start_new_form('quota_lease_form_'); open_view("new")
    if lease_actor.role in {Role.ADMIN,Role.DATA_EDITOR,Role.DEVELOPER} and st.button('New lease',key='quota_tx_new_lease'):
        start_new_form('quota_tx_form_'); start_new_form('quota_lease_form_')
        st.session_state['quota_tx_form_method']='Lease'
        open_view('new')
    if action == "view" and selected_id: open_view("detail", selected_id)
    if action == "refresh": st.rerun()
    if action == "delete" and selected_id: st.session_state['quota_tx_form___delete_pending']=selected_id

    search_row = st.columns([5, 1])
    keyword = search_row[0].text_input("Search", placeholder="Transaction, quota or account", key="quota_tx_filter_keyword")
    with search_row[1]:
        st.write("")
        if st.button("Reset Filters", icon=":material/filter_alt_off:", key="quota_tx_reset", width="stretch"):
            clear_widget_prefix("quota_tx_filter_"); st.rerun()
    filters = st.columns(5)
    account_filter = filters[0].selectbox("Account", ["All", *account_options], key="quota_tx_filter_account")
    quota_type_filter = filters[1].selectbox("Quota Type", ["All", *QUOTA_TYPES], key="quota_tx_filter_quota_type")
    type_choices = ['All', *sorted({stored_text(v) for v in all_transactions.get('TRANSACTION_TYPE', pd.Series(dtype=object)) if stored_text(v)})]
    if st.session_state.get('quota_tx_filter_transaction_type') not in type_choices:
        st.session_state.pop('quota_tx_filter_transaction_type', None)
    transaction_type_filter = filters[2].selectbox("Transaction Type", type_choices, key="quota_tx_filter_transaction_type")
    date_from = filters[3].date_input("From", value=None, key="quota_tx_filter_from")
    date_to = filters[4].date_input("To", value=None, key="quota_tx_filter_to")
    display = repo.get_quota_transactions(
        account_id=account_options.get(account_filter),
        quota_type=None if quota_type_filter == "All" else quota_type_filter,
        transaction_type=None if transaction_type_filter == "All" else transaction_type_filter,
        date_from=date_from,
        date_to=date_to,
    ).copy()
    if not display.empty:
        display["QUOTA_NAME"] = display["QUOTA_ID"].map(quota_names)
        display["OWNER_NAME"] = display["OWNER_ACCOUNT_ID"].map(account_names)
        display["RELATED_NAME"] = display["RELATED_ACCOUNT_ID"].map(account_names)
        display["TRANSACTION_TYPE"] = display.apply(lambda row: 'Voided' if is_voided(row) else 'Leased out' if is_lease(row) else row["TRANSACTION_TYPE"],axis=1)
        if keyword:
            columns = ["QUOTA_TRANSACTION_ID", "TRANSACTION_TYPE", "QUOTA_NAME", "OWNER_NAME", "RELATED_NAME"]
            display = display[display[columns].fillna("").astype(str).apply(lambda column: column.str.contains(keyword, case=False, regex=False)).any(axis=1)]
    st.metric("Filtered transactions", f"{len(display):,}")
    st.caption('Totals by type for the filtered owner records. This is not an available quota balance.')
    try:
        components = component_table(display, account_options.get(account_filter)).copy()
        owner_labels = {stored_text(k).casefold(): stored_text(v) for k, v in account_names.items()}
        owner_ids = {stored_text(value).casefold(): stored_text(value) for value in display.get('OWNER_ACCOUNT_ID', []) if stored_text(value)}
        if 'Owner Account ID' in components:
            components['Owner Account'] = components.pop('Owner Account ID').map(
                lambda value: owner_labels.get(stored_text(value).casefold()) or owner_ids.get(stored_text(value).casefold(), value))
        st.dataframe(quota_display_frame(components), hide_index=True, width='stretch', column_config=quota_column_config(components), placeholder='—')
    except Exception:
        st.caption('Calculation draft unavailable for this record')
    if display.empty:
        st.info("No Quota Transactions match the current filters.")
    else:
        display = display.reset_index(drop=True)
        display["TRANSACTION"] = display.apply(lambda row: transaction_title(row), axis=1)
        # Formatting is view-only; repository quantities and report exports stay numeric.
        st.session_state.quota_tx_list_row_ids = display["QUOTA_TRANSACTION_ID"].tolist()
        st.dataframe(quota_display_frame(display[["TRANSACTION", "QUOTA_NAME", "OWNER_NAME", "RELATED_NAME", "TRANSACTION_TYPE", "EFFECTIVE_DATE", "QUOTA_COUNT", "PRICE", "CREATED_AT"]], grouped=True), width="stretch", height=520, hide_index=True, on_select="rerun", selection_mode="single-row", key="quota_tx_list_grid", column_config=quota_column_config(display, {"TRANSACTION": "Quota Transaction", "QUOTA_NAME": "Quota Registration", "OWNER_NAME": "Owner Account", "RELATED_NAME": "Related Account", "EFFECTIVE_DATE": st.column_config.DateColumn("Effective Date", format="YYYY-MM-DD"), "QUOTA_COUNT": st.column_config.TextColumn("Quota Count"), "PRICE": st.column_config.NumberColumn("Price", format="$%.2f"), "CREATED_AT": timestamp_column("Created On")}, grouped=True), placeholder='—')
else:
    current = repo.get_quota_transaction(view.record_id) if view.record_id else None
    if view.name in {"detail", "edit"} and current is None:
        page_header("Quota Transaction Not Found", "The requested record does not exist or is no longer available.", "QUOTA MANAGEMENT")
        if st.button("Back to Quota Transactions", icon=":material/arrow_back:"): open_view("list")
        st.stop()
    is_form = view.name in {"new", "edit"}
    page_header("New Quota Transaction" if view.name == "new" else transaction_title(current), "Quota activity record. Available balance is not calculated.", "QUOTA TRANSACTION")
    action = record_command_bar("quota_tx_record", view.name)
    if action in {"back", "cancel"}: start_new_form("quota_tx_form_"); open_view("detail", view.record_id) if action == "cancel" and view.record_id else open_view("list")
    if action == "refresh": st.rerun()
    if action == "edit": start_new_form("quota_tx_form_"); open_view("edit", view.record_id)
    if action == "delete" and view.record_id: st.session_state['quota_tx_form___delete_pending']=view.record_id

    method_area = st.empty()
    if not is_form:
        st.caption(f"Created On: {format_timestamp(current.get('CREATED_AT'))} · Updated On: {format_timestamp(current.get('UPDATED_AT'))}")
        summary, relationships = st.tabs(["Summary", "Related Records"])
        quota = repo.get_quota_registration(current.get("QUOTA_ID")) or {}
        owner_id = current.get("OWNER_ACCOUNT_ID") or quota.get("ACCOUNT_ID")
        related_account_id = current.get("RELATED_ACCOUNT_ID")
        related_quota = repo.get_quota_registration(current.get("RELATED_QUOTA_ID")) if current.get("RELATED_QUOTA_ID") else None
        related_transaction = repo.get_quota_transaction(current.get("RELATED_TRANSACTION_ID")) if current.get("RELATED_TRANSACTION_ID") else None
        with summary:
            with st.container(border=True):
                left, middle, right = st.columns(3)
                if is_lease(current):
                    st.markdown('**Method: Lease**')
                    st.markdown('**Leased out (lessor)**  \n'+str(account_names.get(owner_id) or 'Unknown'))
                    st.markdown('**Leased in (lessee)**  \n'+str(account_names.get(related_account_id) or 'Unknown'))
                left.markdown(f"**Transaction Type**  \n{current.get('TRANSACTION_TYPE') or '—'}")
                left.markdown(f"**Effective Date**  \n{as_date(current.get('EFFECTIVE_DATE'), '—')}")
                left.markdown(f"**End Date**  \n{as_date(current.get('END_DATE'), '—')}")
                middle.markdown(f"**Quota Count**  \n{display_quantity(current.get('QUOTA_COUNT'))}")
                middle.markdown(f"**Price**  \n{display_price(current.get('PRICE'))}")
                middle.markdown(f"**Credit Type**  \n{current.get('QUOTA_LEASE_TYPE') or '—'}")
                right.markdown(f"**Comments**  \n{current.get('COMMENTS') or 'No comments.'}")
                st.info("This page shows transaction activity only. No available quota balance has been inferred.")
            if is_lease(current):
                from app.services.quota_lease_display import lease_activity, render_lease_activity
                selected_lease = all_transactions.loc[all_transactions['QUOTA_TRANSACTION_ID'].eq(view.record_id)]
                render_lease_activity('Current lease status', lease_activity(selected_lease, accounts, halifax_today(), incoming=False),
                    key='quota_transaction_lease_status', as_of=halifax_today())
                from app.services.quota_lease_void_ui import render_void_action
                from app.services.quota_lease_adjustment_ui import render_lease_adjustments
                render_lease_adjustments(repo,current)
                render_void_action(repo,current)
        with relationships:
            with st.container(border=True):
                if quota:
                    st.markdown(f"**Quota Registration**  \n{quota_names.get(quota['QUOTA_ID'], quota['QUOTA_ID'])}")
                    if st.button("Open Quota Registration", icon=":material/visibility:"):
                        open_module("Quota_Registrations", "detail", quota["QUOTA_ID"])
                if owner_id:
                    st.markdown(f"**Owner Account**  \n{account_names.get(owner_id, 'Unknown')}")
                if related_account_id:
                    st.markdown(f"**Related Account**  \n{account_names.get(related_account_id, 'Unknown')}")
                else: st.markdown("**Related Account**  \n—")
                if related_quota:
                    label = quota_names.get(related_quota["QUOTA_ID"], related_quota["QUOTA_ID"])
                    st.markdown(f"**Related Quota**  \n{label}")
                else: st.markdown("**Related Quota**  \n—")
                if related_transaction:
                    label = transaction_title(related_transaction)
                    st.markdown(f"**Related Transaction**  \n{label}")
                else: st.markdown("**Related Transaction**  \n—")
    else:
        current = current or {}
        begin_form('quota_tx_form_',view.record_id)
        if lease_actor.role == Role.DEVELOPER and view.record_id:
            st.info('Your role can create and adjust leases; other saved transactions are read-only.')
            st.stop()
        begin_form('quota_lease_form_',view.record_id)
        ensure_record_form_state("quota_tx_form_", view.record_id)
        method = method_area.selectbox('Method',['Allocation','Lease'],index=1 if is_lease(current) or lease_actor.role == Role.DEVELOPER else 0,disabled=bool(view.record_id) or lease_actor.role == Role.DEVELOPER,key='quota_tx_form_method')
        if method == 'Lease':
            from app.services.quota_lease_entry import render_lease_form
            if lease_actor.role == Role.DEVELOPER and not current and st.button('Save lease',key='quota_tx_save_lease'): action='save'
            render_lease_form(repo,current,action)
            st.stop()
        if quotas.empty:
            st.error("Create a Quota Registration before creating a Quota Transaction."); st.stop()
        expected_key = f"quota_tx_form_expected_{view.record_id}"
        if view.name == "edit": st.session_state.setdefault(expected_key, current.get("UPDATED_AT"))
        requested_quota = view_parameter("quota_id")
        selected_quota_id = current.get("QUOTA_ID") or (str(requested_quota) if requested_quota in set(quota_options.values()) else None)
        optional_accounts = {UNASSIGNED_LABEL: None, **account_options}
        optional_quotas = {UNASSIGNED_LABEL: None, **quota_options}
        transaction_options = related_transaction_options(view.record_id)
        with st.container(border=True):
            left, right = st.columns(2)
            quota_label = record_lookup(left, "Quota Registration *", list(quota_options), index=option_index(list(quota_options), label_for_id(quota_options, selected_quota_id)), key="quota_tx_form_quota", editing=bool(view.record_id), initial=label_for_id(quota_options, selected_quota_id) if selected_quota_id else None, placeholder='Select a Quota Registration…')
            quota_id = quota_options.get(quota_label)
            owner_id = quota_accounts.get(quota_id)
            left.markdown(f"**Owner Account (from Quota Registration)**  \n{account_names.get(owner_id) or ('Unknown' if view.record_id else '—')}")
            type_options = allocation_types(QUOTA_TRANSACTION_TYPES, bool(view.record_id))
            transaction_type = left.selectbox("Transaction Type *", stored_options(type_options,current.get("TRANSACTION_TYPE"),bool(view.record_id)), index=(stored_index(type_options,current.get("TRANSACTION_TYPE")) if view.record_id else option_index(type_options, current.get("TRANSACTION_TYPE"))), key="quota_tx_form_type")
            left.caption('Type list confirmed from usage data 2026-10-30; provisional until staff confirm. Base is a snapshot, intended for new registrations. Historical types remain visible on existing records.')
            effective_date = left.date_input("Effective Date *", value=as_date(current.get("EFFECTIVE_DATE"), None if view.record_id else halifax_today()), key="quota_tx_form_effective")
            end_date = left.date_input("End Date", value=as_date(current.get("END_DATE")), key="quota_tx_form_end")
            count_help = 'Use a negative number for a decrease' if transaction_type == 'Adjustment' else 'Enter a positive quantity. Zero is not allowed.'
            quota_count = left.text_input("Quota Count *",value=quota_count_text(current.get("QUOTA_COUNT"), missing=""),key='quota_tx_form_count',help=count_help) if view.record_id else left.number_input("Quota Count *", min_value=None if transaction_type == 'Adjustment' else 0, value=None, step=1, format='%d', placeholder='Enter a whole number', key="quota_tx_form_count",help=count_help)
            related_label = 'Related Account *' if quota_related_account_required(transaction_type) else 'Related Account'
            related_account_label = record_lookup(right, related_label, list(optional_accounts) if view.record_id or not quota_related_account_required(transaction_type) else list(account_options), index=option_index(list(optional_accounts) if view.record_id or not quota_related_account_required(transaction_type) else list(account_options), label_for_id(optional_accounts, current.get("RELATED_ACCOUNT_ID"), UNASSIGNED_LABEL)), key="quota_tx_form_related_account", help='Required for Purchase, Sale and Lease In/Out (including historical labels); provisional - confirm with business.', editing=bool(view.record_id), required=quota_related_account_required(transaction_type), placeholder='Select a Related Account…')
            related_quota_label = right.selectbox("Related Quota", list(optional_quotas), index=option_index(list(optional_quotas), label_for_id(optional_quotas, current.get("RELATED_QUOTA_ID"), UNASSIGNED_LABEL)), key="quota_tx_form_related_quota")
            related_transaction_label = right.selectbox("Related Transaction", list(transaction_options), index=option_index(list(transaction_options), label_for_id(transaction_options, current.get("RELATED_TRANSACTION_ID"), UNASSIGNED_LABEL)), key="quota_tx_form_related_transaction")
            price = right.text_input('Price', value=stored_text(current.get('PRICE')) or '', key='quota_tx_form_price', help='Leave blank for unknown. Enter 0 only when the price is known to be zero.')
            stored_credit = stored_text(current.get('QUOTA_LEASE_TYPE')) or 'Not applicable'
            lease_options = stored_options(['Not applicable', *QUOTA_LEASE_TYPES], stored_credit, bool(view.record_id))
            lease_type = right.selectbox("Credit Type", lease_options, index=option_index(lease_options, stored_credit), key="quota_tx_form_lease")
            comments = right.text_area("Comments", value=str(current.get("COMMENTS") or ""), key="quota_tx_form_comments")
        capture_form('quota_tx_form_',current,{'QUOTA_ID': ['quota_tx_form_quota'], 'OWNER_ACCOUNT_ID': ['quota_tx_form_quota'], 'TRANSACTION_TYPE': ['quota_tx_form_type'], 'EFFECTIVE_DATE': ['quota_tx_form_effective'], 'END_DATE': ['quota_tx_form_end'], 'QUOTA_COUNT': ['quota_tx_form_count'], 'RELATED_ACCOUNT_ID': ['quota_tx_form_related_account'], 'RELATED_QUOTA_ID': ['quota_tx_form_related_quota'], 'RELATED_TRANSACTION_ID': ['quota_tx_form_related_transaction'], 'PRICE': ['quota_tx_form_price'], 'QUOTA_LEASE_TYPE': ['quota_tx_form_lease'], 'COMMENTS': ['quota_tx_form_comments']})
        if view.record_id: st.text_input("Reason for correction (optional)",key='quota_tx_form_revision_reason')
        if action == "save":
            if not view.record_id:
                required = {'Quota Registration': quota_id, 'Quota Count': quota_count}
                if quota_related_account_required(transaction_type):
                    required['Related Account'] = optional_accounts.get(related_account_label)
                if missing_lookups(required):
                    st.stop()
            record = {"QUOTA_TRANSACTION_ID": view.record_id, "QUOTA_ID": quota_id, "OWNER_ACCOUNT_ID": owner_id, "TRANSACTION_TYPE": transaction_type, "EFFECTIVE_DATE": effective_date, "END_DATE": end_date, "QUOTA_COUNT": quota_count, "RELATED_ACCOUNT_ID": optional_accounts.get(related_account_label), "RELATED_QUOTA_ID": optional_quotas[related_quota_label], "RELATED_TRANSACTION_ID": transaction_options[related_transaction_label], "PRICE": price, "QUOTA_LEASE_TYPE": None if lease_type == "Not applicable" else lease_type, "COMMENTS": comments.strip() or None}
            if not view.record_id: record.pop("QUOTA_TRANSACTION_ID")
            else: record["EXPECTED_UPDATED_AT"] = st.session_state.get(expected_key)
            errors = validate_quota_transaction(repo, record) if not view.record_id else []
            errors.extend(quota_owner_errors(repo.get_quota_registration(quota_id),
                preserve_form(record, current, 'quota_tx_form_')))
            if view.record_id and (field_changed('quota_tx_form_', 'RELATED_ACCOUNT_ID') or field_changed('quota_tx_form_', 'TRANSACTION_TYPE')):
                if quota_related_account_required(transaction_type) and record['RELATED_ACCOUNT_ID'] is None:
                    errors.append('Related Account is required for this transaction type.')
            if not view.record_id or field_changed('quota_tx_form_', 'PRICE'):
                try:
                    record['PRICE'] = parse_optional_quota_price(price)
                except ValueError as exc:
                    if str(exc) not in errors:
                        errors.append(str(exc))
            if errors:
                for error in errors: st.error(error)
            else:
                try:
                    saved_id = save_form(repo,'QUOTA_TRANSACTION',record,current,'quota_tx_form_')
                    open_saved_record(saved_id)
                except Exception as exc: show_data_error(exc)

_pending=st.session_state.get('quota_tx_form___delete_pending')
if _pending and delete_confirmation(repo,'delete_quota_transaction',_pending,'quota_tx_form___delete'):
    st.session_state.pop('quota_tx_form___delete_pending',None)
    open_view("list")
