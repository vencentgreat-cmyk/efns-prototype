"""Archive/Restore controls and explicit historical-source opt-in; no child writes."""
from functools import wraps
import json
import uuid

import pandas as pd

from data.archive_scope import ARCHIVED, archive_confirmation, archive_scope, active_flock_warning, is_archived
from data.producer_identity import text

HISTORICAL_ARCHIVE_HANDLERS = frozenset({'flock_status','flock_status_producer','flock_summary',
    'quota_summary','quota_summary_details','current_producer_quota_summary','quota_transactions','quota_leases',
    'quota_leases_by_end_date','quota_history'})


class ArchiveReadView:
    """Explicit unfiltered reads still cross the original authorization boundary."""
    def __init__(self, repo):
        self._repo = repo

    def __getattr__(self, name):
        method = getattr(self._repo,name)
        if name in {'get_accounts','get_account','get_facilities','get_facility','get_flocks','get_flock',
                'get_flock_transactions','get_quota_registrations','get_quota_registration','get_quota_transactions','get_quota_transaction',
                'get_production_records','get_production_report_records','get_farm_locations','get_farm_location',
                'get_facility_details','get_facility_detail','get_salmonella_tests','get_salmonella_test'} and callable(method):
            @wraps(method)
            def read(*args,**kwargs):
                if hasattr(self._repo,'_archive_read_cache'): kwargs['include_archived'] = True
                value = method(*args,**kwargs)
                if name == 'get_flocks' and isinstance(value, pd.DataFrame) and 'STATUS' in value:
                    value = value.copy()
                    # Archive is visibility, not a business-effective lifecycle change.
                    # Explicit historical opt-in uses the status saved before archive.
                    for index, row in value.loc[value.STATUS.map(is_archived)].iterrows():
                        value.at[index, 'STATUS'] = restore_status(self._repo, 'FLOCK', row['FLOCK_ID'])
                return value
            return read
        return method


def clear_report_results(state):
    from app.services.report_center import REPORT_CATALOG
    keys = {definition.handler+'_result' for definition in REPORT_CATALOG if definition.handler}
    keys.update({'custom_report_result','saved_report_result'})
    for key in keys: state.pop(key,None)


def refresh_report_archive_scope(repo, state):
    from app.security import Permission
    repo._require(Permission.VIEW_DATA)
    scope = repo._current_archive_scope()
    marker = (tuple(sorted(scope.accounts)),tuple(sorted(scope.facilities)),
              tuple(sorted(scope.flocks)),tuple(sorted(scope.quotas)))
    previous = state.get('_report_archive_scope')
    if (previous is None and scope.any) or (previous is not None and previous != marker): clear_report_results(state)
    state['_report_archive_scope'] = marker



def annotate_archive_result(frame, enabled):
    note = ('Archived source records included; existing report status/date rules still apply.' if enabled else
            'Archived Accounts, Facilities and Flocks, including descendants, are excluded using current archive status.')
    frame.attrs['notes'] = list(dict.fromkeys([*frame.attrs.get('notes',[]),note]))
    return frame


def restore_status(repo, entity, record_id):
    """Restore the last non-archive status; imported archives default to Active."""
    rows = repo.get_record_revisions_for(entity,record_id,limit=200)
    if not rows.empty:
        for row in rows.assign(_archive_order=pd.to_datetime(rows.RECORDED_AT,utc=True,errors='coerce')).sort_values('_archive_order',ascending=False).to_dict('records'):
            before, after = row.get('BEFORE_DATA'), row.get('AFTER_DATA')
            try:
                before = json.loads(before) if isinstance(before,str) else before
                after = json.loads(after) if isinstance(after,str) else after
            except (ValueError,TypeError):
                continue
            if isinstance(before,dict) and isinstance(after,dict) and is_archived(after.get('STATUS')):
                status = text(before.get('STATUS'))
                if status and not is_archived(status): return status
    return 'Active'


def render_archive_control(repo, entity, current, *, key):
    import streamlit as st
    from app.auth import can_current
    from app.security import Permission
    from app.ui import show_data_error
    from app.navigation import open_view

    identity = current[entity+'_ID']
    archived = is_archived(current.get('STATUS'))
    label = 'Restore' if archived else 'Archive'
    if st.button(label,key=key+'_open',disabled=not can_current(Permission.UPDATE_DATA)):
        st.session_state[key+'_pending'] = identity
        st.session_state[key+'_request'] = uuid.uuid4().hex
        st.session_state.pop(key+'_confirm',None)
        st.session_state.pop(key+'_comment',None)
        st.session_state.pop(key+'_flocks',None)
    if st.session_state.get(key+'_pending') != identity:
        # Reset before constructing widgets, including the rerun after a save.
        st.session_state[key+'_confirm'] = False
        st.session_state[key+'_flocks'] = False
        st.session_state[key+'_comment'] = ''
        return
    raw = repo.repository
    scope = archive_scope(raw)
    affected = 0 if archived else active_flock_warning(scope,entity,identity)
    if st.session_state.get(key+'_affected') != affected:
        st.session_state[key+'_affected'] = affected
        st.session_state[key+'_flocks'] = False
    st.info('Restore makes this record and its unarchived children visible again. An archived parent still keeps descendants hidden.' if archived else
        'Archive hides this record and everything beneath it from everyday lists, entry selectors and default reports. Child rows and history are not changed.')
    if affected:
        st.warning(f'{affected} Active flock(s) have a non-zero current Bird Count. Archiving hides them from everyday use; it does not change stored Bird Count, disposal fields or quota transactions.')
        flocks_confirmed = st.checkbox(f'I understand that {affected} Active flock(s) with non-zero Bird Count will be hidden.',key=key+'_flocks')
    else: flocks_confirmed = True
    if archived: st.caption('Restore status: '+restore_status(repo,entity,identity)+'. Uses the previous status when recorded in recent history; otherwise Active.')
    comment = st.text_input('Comment (optional)',key=key+'_comment',max_chars=2000)
    confirmed = st.checkbox('Confirm '+label.lower(),key=key+'_confirm')
    save, cancel = st.columns(2)
    if cancel.button('Cancel '+label.lower(),key=key+'_cancel'):
        st.session_state.pop(key+'_pending',None)
        st.rerun()
    if save.button('Confirm '+label.lower(),key=key+'_save',disabled=not confirmed or not flocks_confirmed or not can_current(Permission.UPDATE_DATA)):
        try:
            with raw._continuity_transaction():
                target = restore_status(repo,entity,identity) if archived else ARCHIVED
                reason = label+' '+entity.replace('_',' ').title()
                if affected: reason += f'; confirmed hiding {affected} Active flock(s) with non-zero Bird Count'
                if comment.strip(): reason += '; '+comment.strip()
                with archive_confirmation(affected):
                    repo.revise_record(entity,identity,{'STATUS':target},reason,
                        st.session_state[key+'_request'],expected_updated_at=current.get('UPDATED_AT'))
            st.session_state.pop(key+'_pending',None)
            clear_report_results(st.session_state)
            open_view('detail',identity)
        except Exception as exc:
            show_data_error(exc)
