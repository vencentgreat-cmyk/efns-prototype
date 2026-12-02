"""Enterprise Flock list, detail, new and edit workspace."""

from __future__ import annotations

from app.services.quota_display import quota_count_text, quota_display_frame, quota_column_config

from app.services.selector_options import unique_identity_options

from app.services.form_safety import record_lookup, missing_lookups, reset_lookup_fields, open_saved_record, stored_index, capture_form, preserve_form, save_form, stored_options, start_new_form, begin_form, field_changed, delete_confirmation
from data.producer_identity import text as stored_text
from data.business_time import halifax_today

import datetime as dt
import uuid
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from app.auth import require_operational_page, can_current, current_user
from app.services.flock_disposal_entry import save_flock_edit
from app.services.disposal_choices import legacy_disposal_choices, OTHER_DISPOSAL
from app.security import Permission
from app.services.flock_related import flock_quota_link
from app.navigation import format_timestamp, list_command_bar, open_module, open_view, read_record_view, record_command_bar, related_records_table, saved_view_selector, selected_row_index, timestamp_column
from app.ui import apply_theme, clear_widget_prefix, optional_form_date, page_header, section_intro, show_data_error
from data.constants import EGG_COLOURS, FLOCK_QUOTA_TYPES, FLOCK_STATUSES, UNASSIGNED_LABEL
from data.repositories import get_repository
from data.repositories.base import RepositoryError
from data.validation import validate_flock
from data.repositories.continuity import changed_attributes
from data.producer_identity import text
from app.services.quota_usage import render_quota_usage
from app.services.entry_fields import bird_strain_input
from app.services.flock_form_fields import role_account_names, duplicate_permit_errors, creation_retry_id, permit_text
from app.services.legacy_view_labels import FLOCK_COLUMNS, field_label, column_labels
from app.services.flock_date_defaults import apply_flock_date_defaults, placement_from_hatch, estimated_disposal_from_placement
from data.flock_stock import flock_stock
from data.quota_position import load_rules
from data.repositories.snowflake import normalize_numeric_bind


require_operational_page()
apply_theme()
if "repo" not in st.session_state:
    st.session_state.repo = get_repository()
repo = st.session_state.repo
view = read_record_view()
accounts = repo.get_accounts()
facilities = repo.get_facilities()
flocks = repo.get_flocks()
account_names = {row.ACCOUNT_ID: row.ORGANIZATION_NAME for row in accounts.itertuples()}
facility_names = {row.FACILITY_ID: row.FACILITY_NAME for row in facilities.itertuples()}
account_options = unique_identity_options(((stored_text(row.ORGANIZATION_NAME) or 'Unnamed Account', row.ACCOUNT_ID) for row in accounts.itertuples()), reserved_labels=('All', 'Unassigned', 'Not selected'))


def option_index(options, value):
    return options.index(value) if value in options else 0


def label_for_id(mapping, value, default=None):
    return next((label for label, record_id in mapping.items() if record_id == value), default)


def mark_date_manual(key):
    # Only user edits trigger this callback; automatic defaults do not.
    st.session_state[key + "_manual"] = st.session_state.get(key) is not None


def render_linked_quota(target, quota, *, key):
    target.markdown(f"**Quota**  \n{quota.label}")
    target.markdown(f"**Flock Quota Type**  \n{quota.flock_quota_type}")
    if quota.note:
        target.caption(quota.note)
    if quota.can_open and target.button("View Quota Registration", key=key, icon=":material/assignment:"):
        open_module("Quota_Registrations", "detail", quota.quota_id)


if view.name == "list":
    page_header("Flocks", "Search, filter and maintain validated Flock records.", "FLOCK MANAGEMENT")
    statuses, _ = saved_view_selector("FLOCK", "Flocks", key="flock_saved_view", selection_keys=("flock_list_grid", "flock_list_row_ids", "flock_delete_pending"))
    selected_index = selected_row_index("flock_list_grid")
    row_ids = st.session_state.get("flock_list_row_ids", [])
    selected_id = row_ids[selected_index] if selected_index is not None and selected_index < len(row_ids) else None
    action = list_command_bar("flock_list", selected=bool(selected_id))
    if action == "view" and selected_id: open_view("detail", selected_id)
    if action == "new": start_new_form('flock_form_'); open_view("new")
    if action == "refresh": clear_widget_prefix("flock_filter_"); st.rerun()
    if action == "delete" and selected_id: st.session_state['flock_form___delete_pending']=selected_id
    filters = st.columns([2, 1, 1])
    keyword = filters[0].text_input("Filter by keyword", placeholder="Permit Number", key="flock_filter_keyword")
    account_filter = filters[1].selectbox("Account", ["All", *account_options], key="flock_filter_account")
    colour_filter = filters[2].selectbox("Flock Colour", ["All", *EGG_COLOURS], key="flock_filter_colour")
    display = repo.get_flocks(statuses=statuses).copy()
    if keyword:
        display = display[display[["FLOCK_NUMBER", "PERMIT_NUMBER"]].fillna("").astype(str).apply(lambda col: col.str.contains(keyword, case=False, regex=False)).any(axis=1)]
    if account_filter != "All": display = display[display["ACCOUNT_ID"] == account_options[account_filter]]
    if colour_filter != "All": display = display[display["EGG_COLOUR"] == colour_filter]
    st.caption(f"{len(display):,} flock record(s) in this view")
    if display.empty:
        st.info("No Flocks match the current filters.")
    else:
        display = display.reset_index(drop=True)
        display["ACCOUNT_NAME"] = display["ACCOUNT_ID"].map(account_names).fillna("Unknown")
        display["FACILITY_NAME"] = display["FACILITY_ID"].map(facility_names).fillna(UNASSIGNED_LABEL)
        registrations = {row.ACCOUNT_ID: row.REGISTRATION_NUMBER for row in accounts.itertuples()}
        display["REGISTRATION_NUMBER"] = display["ACCOUNT_ID"].map(registrations)
        locations = {row.FARM_LOCATION_ID: row.LOCATION_NAME for row in repo.get_farm_locations().itertuples()}
        facility_locations = {row.FACILITY_ID: getattr(row, 'FARM_LOCATION_ID', None) for row in facilities.itertuples()}
        display["LOCATION"] = display["FACILITY_ID"].map(facility_locations).map(locations).fillna("—")
        st.session_state.flock_list_row_ids = display["FLOCK_ID"].tolist()
        list_columns = column_labels(FLOCK_COLUMNS, flock=True)
        list_columns["CREATED_AT"] = timestamp_column("Created On")
        list_columns["FLOCK_NUMBER"] = None
        st.dataframe(quota_display_frame(display.reindex(columns=FLOCK_COLUMNS)), width="stretch", height=540, hide_index=True, on_select="rerun", selection_mode="single-row", key="flock_list_grid", column_config=quota_column_config(display.reindex(columns=FLOCK_COLUMNS), list_columns), placeholder="—")
else:
    current = repo.get_flock(view.record_id, include_archived=True) if view.record_id else None
    if view.name in {"detail", "edit"} and current is None:
        st.error("The requested Flock could not be found.")
        if st.button("Back to Flocks"): open_view("list")
        st.stop()
    is_form = view.name in {"new", "edit"}
    page_header("New Flock" if view.name == "new" else permit_text(current.get("PERMIT_NUMBER")) or "Flock", "Validated relationships, permit, dates and bird counts.", "FLOCK RECORD")
    action = record_command_bar("flock_record", view.name)
    if action in {"back", "cancel"}: start_new_form("flock_form_"); open_view("detail", view.record_id) if action == "cancel" and view.record_id else open_view("list")
    if action == "edit": start_new_form("flock_form_"); open_view("edit", view.record_id)
    if action == "delete" and view.record_id: st.session_state['flock_form___delete_pending']=view.record_id
    if not is_form:
        from app.services.archive_visibility import render_archive_control
        render_archive_control(repo,'FLOCK',current,key='flock_archive')
        st.caption(f"Created On: {format_timestamp(current.get('CREATED_AT'))} · Modified On: {format_timestamp(current.get('UPDATED_AT'))}")
        linked_quota = flock_quota_link(repo, current, can_view=can_current(Permission.VIEW_DATA))
        summary, details, related = st.tabs(["Summary", "Details", "Related Records"])
        with summary:
            with st.container(border=True):
                left, middle, right = st.columns(3)
                left.markdown(f"**Account**  \n{account_names.get(current.get('ACCOUNT_ID'), 'Unknown')}")
                left.markdown(f"**Facility Name**  \n{facility_names.get(current.get('FACILITY_ID'), UNASSIGNED_LABEL)}")
                if current.get("ACCOUNT_ID") and left.button("View Account", key="flock_parent_account", icon=":material/account_circle:"):
                    open_module("Accounts_&_Facilities", "detail", current["ACCOUNT_ID"])
                if current.get("FACILITY_ID") and left.button("View Facility", key="flock_parent_facility", icon=":material/domain:"):
                    open_module("Facilities", "detail", current["FACILITY_ID"])
                render_linked_quota(left, linked_quota, key="flock_parent_quota")
                middle.markdown(f"**Permit Number**  \n{current.get('PERMIT_NUMBER')}")
                middle.markdown(f"**Hatch Date**  \n{current.get('HATCH_DATE')}")
                middle.markdown(f"**Placement Date**  \n{current.get('PLACEMENT_DATE') or '—'}")
                known_count=current.get('BIRD_COUNT')
                right.markdown(f"**Bird Count**  \n{quota_count_text(known_count, missing='Unknown')}")
                try:
                    observed = flock_stock(current, repo.get_flock_transactions(view.record_id), halifax_today(), load_rules())
                    if observed['latest_count_date'] and observed['latest_count_quantity'] is None:
                        right.warning('Latest Count: ' + observed['latest_count_note'])
                    elif observed['latest_count_date']:
                        right.markdown(f"**Latest Count observation**  \n{observed['latest_count_date']} · {int(observed['latest_count_quantity']) if observed['latest_count_quantity'] is not None else 'Unknown'}")
                    else:
                        right.caption('Latest Count: not available.')
                    if observed['latest_count_quantity'] is not None and observed['latest_count_note']:
                        right.caption('Latest Count: ' + observed['latest_count_note'])
                    right.caption('Count is an observation, not a current stock total.')
                    if observed['latest_counts']:
                        count_rows = pd.DataFrame(observed['latest_counts'])
                        st.dataframe(count_rows[[c for c in ('FLOCK_TRANSACTION_ID', 'TRANSACTION_DATE', 'QUANTITY', 'COUNT_SOURCE_LABEL') if c in count_rows.columns]], hide_index=True, width='stretch', column_config=column_labels(count_rows.columns))
                except Exception:
                    right.caption('Calculation draft unavailable for this record')
                right.markdown(f"**Flock Colour**  \n{current.get('EGG_COLOUR') or '—'}")
                right.markdown(f"**Status**  \n{current.get('STATUS')}")
            render_quota_usage(repo, current)
        with details:
            detail_fields = [key for key in current if key not in {"FLOCK_NUMBER", "CREATED_AT", "UPDATED_AT", "DISPOSAL_METHOD"}]
            st.dataframe(pd.DataFrame({"Field": [field_label(key, flock=True) for key in detail_fields], "Value": [quota_count_text(current[key]) if key in {"BIRD_COUNT", "BIRDS_DISPOSED"} else str(current[key]) if current[key] is not None else "—" for key in detail_fields]}), width="stretch", hide_index=True)
        with related:
            with st.container(border=True):
                render_linked_quota(st, linked_quota, key="flock_related_quota")
            for heading, frame, key, label, slug in (
                ("Flock Transactions", repo.get_flock_transactions(view.record_id), "FLOCK_TRANSACTION_ID", "TRANSACTION_TYPE", "Flock_Transactions"),
                ("Salmonella Tests", repo.get_salmonella_tests(flock_id=view.record_id), "SALMONELLA_TEST_ID", "PERMIT_NUMBER", "Salmonella_Tests"),
            ):
                related_records_table(heading, frame, id_column=key, label_column=label, page_slug=slug, key=f"flock_related_{slug}", column_config={"RECORD": "Record", **column_labels(frame.columns)})
            production = repo.get_production_records()
            production = production[production["FLOCK_ID"] == view.record_id] if "FLOCK_ID" in production else production.iloc[0:0]
            section_intro(f"Matched Production Records ({len(production)})")
            if production.empty: st.info("No matched Production Records.")
            else: st.dataframe(production, width="stretch", hide_index=True, column_config=column_labels(production.columns))
    else:
        current = current or {}
        begin_form('flock_form_',view.record_id)
        if not view.record_id:
            for key in ("flock_form_placement", "flock_form_est_disposal"):
                st.session_state.setdefault(key + "_manual", st.session_state.get(key) is not None)
            placement_default, disposal_default = apply_flock_date_defaults(
                st.session_state.get("flock_form_hatch", halifax_today()),
                st.session_state.get("flock_form_placement"),
                st.session_state.get("flock_form_est_disposal"),
                placement_manual=st.session_state.flock_form_placement_manual,
                estimated_manual=st.session_state.flock_form_est_disposal_manual,
            )
            st.session_state.flock_form_placement = placement_default
            st.session_state.flock_form_est_disposal = disposal_default
        expected_key = f"flock_form_expected_{view.record_id}"
        if view.name == "edit" and view.record_id:
            st.session_state.setdefault(expected_key, current.get("UPDATED_AT"))
        current_account = current.get("ACCOUNT_ID")
        with st.container(border=True):
            general, lifecycle = st.tabs(["Summary", "Details"])
            with general:
                left, right = st.columns(2)
                account_labels = list(account_options)
                account_label = record_lookup(left, "Account *", account_labels, index=option_index(account_labels, label_for_id(account_options, current_account)), key="flock_form_account", editing=bool(view.record_id), placeholder='Select an Account…', on_change=reset_lookup_fields, args=(('flock_form_facility','flock_form_detail','flock_form_quota'),))
                account_id = account_options.get(account_label)
                related_facilities = repo.get_facilities(account_id=account_id) if view.record_id or account_id is not None else facilities.iloc[0:0]
                facility_options = {**{row.FACILITY_NAME: row.FACILITY_ID for row in related_facilities.itertuples()}, UNASSIGNED_LABEL: None}
                facility_labels = list(facility_options) if view.record_id else [label for label, identity in facility_options.items() if identity is not None]
                facility_label = record_lookup(left, "Facility Name *", facility_labels, index=0 if not view.record_id else option_index(facility_labels, label_for_id(facility_options, current.get("FACILITY_ID"),UNASSIGNED_LABEL)), key="flock_form_facility", editing=bool(view.record_id), placeholder='Select a Facility…', disabled=not bool(view.record_id) and account_id is None, hint='Select an Account first.', on_change=reset_lookup_fields, args=(('flock_form_detail',),))
                facility_id = facility_options.get(facility_label)
                related_details = repo.get_facility_details(facility_id) if view.record_id or facility_id is not None else pd.DataFrame()
                detail_options = {UNASSIGNED_LABEL: None, **{row.DETAIL_NAME: row.FACILITY_DETAIL_ID for row in related_details.itertuples()}}
                detail_label = record_lookup(left, "Facility Detail", list(detail_options), index=option_index(list(detail_options), label_for_id(detail_options, current.get("FACILITY_DETAIL_ID"), UNASSIGNED_LABEL)), key="flock_form_detail", editing=bool(view.record_id), required=False, disabled=not bool(view.record_id) and facility_id is None, hint='Select a Facility first.')
                quotas = repo.get_quota_registrations(account_id=account_id, active_only=not bool(view.record_id)) if view.record_id or account_id is not None else pd.DataFrame()
                quota_options = {UNASSIGNED_LABEL: None, **{f"{row.QUOTA_NAME} · {row.REGISTRATION_NUMBER}": row.QUOTA_ID for row in quotas.itertuples()}}
                quota_label = record_lookup(left, "Quota Registration", list(quota_options), index=option_index(list(quota_options), label_for_id(quota_options, current.get("QUOTA_ID"), UNASSIGNED_LABEL)), key="flock_form_quota", editing=bool(view.record_id), required=False, disabled=not bool(view.record_id) and account_id is None, hint='Select an Account first.')
                quota_type = left.selectbox("Flock Quota Type", stored_options(FLOCK_QUOTA_TYPES,current.get("FLOCK_QUOTA_TYPE"),bool(view.record_id)), index=(stored_index(FLOCK_QUOTA_TYPES,current.get("FLOCK_QUOTA_TYPE")) if view.record_id else option_index(list(FLOCK_QUOTA_TYPES), current.get("FLOCK_QUOTA_TYPE"))), key="flock_form_quota_type")
                status = right.selectbox("Status", stored_options(FLOCK_STATUSES,current.get("STATUS"),bool(view.record_id)), index=(stored_index(FLOCK_STATUSES,current.get("STATUS")) if view.record_id else option_index(list(FLOCK_STATUSES), current.get("STATUS"))), key="flock_form_status")
                create_delivery = right.checkbox("Create Delivery Transaction", value=bool(current.get("CREATE_DELIVERY_TRANSACTION")) if view.record_id else True, key="flock_form_delivery")
                permit_number = right.text_input("Permit Number" if view.record_id else "Permit Number *", value=str(current.get("PERMIT_NUMBER") or ""), disabled=bool(view.record_id), key="flock_form_permit")
                if view.record_id:
                    right.caption("Permit Number cannot be changed here for an existing flock.")
                hatch_date = right.date_input("Hatch Date *", value=(optional_form_date(current.get("HATCH_DATE")) if view.record_id else halifax_today()), key="flock_form_hatch")
                hatchery_options = role_account_names(accounts, 'HATCHERY_ROLE')
                breeder_options = role_account_names(accounts, 'BREEDER_ROLE')
                hatchery = right.selectbox("Hatchery", stored_options(hatchery_options,current.get('HATCHERY'),bool(view.record_id)), index=stored_index(hatchery_options,current.get('HATCHERY')) if view.record_id else 0, format_func=lambda value: '—' if value is None else value, key='flock_form_hatchery')
                breeder = right.selectbox("Breeder", stored_options(breeder_options,current.get('BREEDER'),bool(view.record_id)), index=stored_index(breeder_options,current.get('BREEDER')) if view.record_id else 0, format_func=lambda value: '—' if value is None else value, key='flock_form_breeder')
            with lifecycle:
                left, right = st.columns(2)
                if view.record_id:
                    bird_count = current.get('BIRD_COUNT')
                    left.markdown(f"**Bird Count**  \n{quota_count_text(bird_count)}")
                    left.caption('Change Bird Count on Flock Transactions (Count, Removal, Delivery or Sale).')
                else:
                    bird_count = left.number_input("Bird Count *", min_value=0, value=None, step=1, format="%d", placeholder="Enter a whole number",key="flock_form_birds")
                egg_colour = left.selectbox("Flock Colour", stored_options(EGG_COLOURS,current.get("EGG_COLOUR"),bool(view.record_id)), index=(stored_index(EGG_COLOURS,current.get("EGG_COLOUR")) if view.record_id else option_index(list(EGG_COLOURS), current.get("EGG_COLOUR"))), key="flock_form_colour")
                permit_date = left.date_input("Permit Date", value=optional_form_date(current.get("PERMIT_DATE")), key="flock_form_permit_date")
                ordered_date = left.date_input("Date Ordered", value=optional_form_date(current.get("DATE_ORDERED")), key="flock_form_ordered")
                st.caption("Placement = Hatch + 19 weeks; Estimated Disposal = Placement + 52 weeks (defaults, can be changed)")
                placement_date = left.date_input("Placement Date", value=optional_form_date(current.get("PLACEMENT_DATE")), key="flock_form_placement", on_change=mark_date_manual if not view.record_id else None, args=("flock_form_placement",))
                estimated_disposal = right.date_input("Estimated Disposal Date", value=optional_form_date(current.get("EST_DISPOSAL")), key="flock_form_est_disposal", on_change=mark_date_manual if not view.record_id else None, args=("flock_form_est_disposal",))
                if view.record_id:
                    calculated_placement = placement_from_hatch(hatch_date)
                    calculated_disposal = estimated_disposal_from_placement(placement_date)
                    if calculated_placement and calculated_placement != optional_form_date(current.get("PLACEMENT_DATE")):
                        left.caption(f"Calculated from Hatch Date: {calculated_placement.isoformat()}")
                    if calculated_disposal and calculated_disposal != optional_form_date(current.get("EST_DISPOSAL")):
                        right.caption(f"Calculated from Placement Date: {calculated_disposal.isoformat()}")
                disposal_date = right.date_input("Disposal Date", value=optional_form_date(current.get("DISPOSAL_DATE")), key="flock_form_disposal")
                if view.record_id:
                    right.caption("A changed Disposal Date is recorded as an actual disposal event. Clearing it requires Record Review & History.")
                birds_disposed_input = right.text_input("Birds Disposed",value=quota_count_text(current.get("BIRDS_DISPOSED"), missing=""),key="flock_form_disposed_text")
                plant_options = stored_options([None, *legacy_disposal_choices(repo), OTHER_DISPOSAL], current.get('DISPOSAL_PLANT'), bool(view.record_id))
                plant_label = right.selectbox('Disposal Plant', plant_options, index=option_index(plant_options, current.get('DISPOSAL_PLANT')),
                                              format_func=lambda value: '—' if value is None or value == '' else value, key='flock_form_disposal_plant')
                disposal_plant = (right.text_input('Other Disposal Plant', max_chars=255, key='flock_form_disposal_plant_other').strip() or None) if plant_label == OTHER_DISPOSAL else plant_label
                bird_strain = bird_strain_input(flocks, current.get('BIRD_STRAIN'), target=right)
                comments = st.text_area("Comments", value=str(current.get("COMMENTS") or ""), key="flock_form_comments")
            if view.record_id:
                revision_reason = st.text_input("Reason for correction (optional)",key="flock_form_revision_reason")
                st.session_state.setdefault("flock_form_revision_request",uuid.uuid4().hex)
            else:
                initial_confirmed = st.checkbox('Record an evidence-confirmed initial Facility and placement time',key='flock_form_initial_confirmed')
                initial_time = st.time_input('Confirmed initial placement time (Atlantic / Halifax)',value=dt.time(12),key='flock_form_initial_time')
                initial_reason = st.text_input('Evidence for initial position (optional)',key='flock_form_initial_reason')
                st.session_state.setdefault('flock_form_initial_request',uuid.uuid4().hex)
        capture_form('flock_form_',current,{'ACCOUNT_ID': ['flock_form_account'], 'FACILITY_ID': ['flock_form_account', 'flock_form_facility'], 'FACILITY_DETAIL_ID': ['flock_form_account', 'flock_form_detail', 'flock_form_facility'], 'QUOTA_ID': ['flock_form_account', 'flock_form_quota'], 'FLOCK_QUOTA_TYPE': ['flock_form_quota_type'], 'STATUS': ['flock_form_status'], 'CREATE_DELIVERY_TRANSACTION': ['flock_form_delivery'], 'PERMIT_NUMBER': ['flock_form_permit'], 'PERMIT_DATE': ['flock_form_permit_date'], 'HATCH_DATE': ['flock_form_hatch'], 'DATE_ORDERED': ['flock_form_ordered'], 'BIRD_COUNT': ['flock_form_birds'], 'EGG_COLOUR': ['flock_form_colour'], 'BIRD_STRAIN': ['flock_form_strain', 'flock_form_strain_other'], 'PLACEMENT_DATE': ['flock_form_placement'], 'EST_DISPOSAL': ['flock_form_est_disposal'], 'DISPOSAL_DATE': ['flock_form_disposal'], 'BIRDS_DISPOSED': ['flock_form_disposed_text'], 'DISPOSAL_PLANT': ['flock_form_disposal_plant', 'flock_form_disposal_plant_other'], 'COMMENTS': ['flock_form_comments'], 'HATCHERY': ['flock_form_hatchery'], 'BREEDER': ['flock_form_breeder']})
        if view.record_id:
            # Old browser snapshots must not re-inject a Bird Count or Method edit.
            for field in ('BIRD_COUNT', 'DISPOSAL_METHOD'):
                st.session_state['flock_form___review']['fields'].pop(field, None)
        if action == "save":
            if not view.record_id and missing_lookups({'Account': account_id, 'Facility Name': facility_id, 'Bird Count': bird_count}):
                st.stop()
            try:
                birds_disposed = normalize_numeric_bind(birds_disposed_input,"BIRDS_DISPOSED",1,integer=True)
            except RepositoryError as exc:
                show_data_error(exc)
                st.stop()
            record = {"FLOCK_ID": view.record_id, "ACCOUNT_ID": account_id, "FACILITY_ID": facility_id, "FACILITY_DETAIL_ID": detail_options[detail_label], "QUOTA_ID": quota_options[quota_label], "FLOCK_QUOTA_TYPE": quota_type, "STATUS": status, "CREATE_DELIVERY_TRANSACTION": create_delivery, "PERMIT_NUMBER": current.get("PERMIT_NUMBER") if view.record_id else permit_number.strip(), "PERMIT_DATE": permit_date, "HATCH_DATE": hatch_date, "DATE_ORDERED": ordered_date, "BIRD_COUNT": bird_count, "EGG_COLOUR": egg_colour, "BIRD_STRAIN": bird_strain or None, "PLACEMENT_DATE": placement_date, "EST_DISPOSAL": estimated_disposal, "DISPOSAL_DATE": disposal_date, "BIRDS_DISPOSED": birds_disposed, "DISPOSAL_PLANT": disposal_plant, "COMMENTS": comments or None, "HATCHERY": hatchery, "BREEDER": breeder}
            if not view.record_id:
                record.pop("FLOCK_ID")
                record["FLOCK_NUMBER"] = permit_number.strip()
            else:
                record.pop('BIRD_COUNT', None)
                record["EXPECTED_UPDATED_AT"] = st.session_state.get(expected_key)
            errors = []
            if (not view.record_id or field_changed('flock_form_', 'DISPOSAL_PLANT')) and disposal_plant is not None and len(disposal_plant) > 255:
                errors.append('Disposal Plant must be 255 characters or fewer.')
            if not view.record_id:
                if not permit_number.strip():
                    errors.append("Permit Number is required.")
                else:
                    errors.extend(validate_flock(repo, record))
                    retry_id = creation_retry_id(record, st.session_state.get('_efns_request_flock_form_'), st.session_state.flock_form_initial_request if initial_confirmed else None)
                    errors.extend(duplicate_permit_errors(permit_number, repo.get_flocks(), accounts, facilities, current_id=retry_id))
            if errors:
                for error in errors: st.error(error)
            else:
                try:
                    if view.record_id:
                        saved_id = save_flock_edit(repo,record,current,revision_reason,actor=current_user().user_id)
                    elif initial_confirmed:
                        if not placement_date: raise RepositoryError('Confirmed initial position requires placement date and time.')
                        saved_id = repo.create_flock_with_initial_position(record,dt.datetime.combine(placement_date,initial_time,ZoneInfo('America/Halifax')),initial_reason,st.session_state.flock_form_initial_request)
                    else: saved_id = save_form(repo,'FLOCK',record,current,'flock_form_')
                    open_saved_record(saved_id)
                except Exception as exc: show_data_error(exc)

_pending=st.session_state.get('flock_form___delete_pending')
if _pending and delete_confirmation(repo,'delete_flock',_pending,'flock_form___delete'):
    st.session_state.pop('flock_form___delete_pending',None)
    open_view("list")
