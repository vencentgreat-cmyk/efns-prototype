"""Provisional account Bird Count: no invented quota baseline or deltas."""
from decimal import Decimal, InvalidOperation
import logging
import pandas as pd
from data.producer_identity import text
from data.quota_position import quota_position, load_rules
from data.business_time import halifax_today
from data.quota_types import quota_type_key
from app.services.quota_display import quota_count_text

# Staff trial: hide this provisional panel; retain contexts and rendering for re-enabling.
SHOW_QUOTA_USAGE_PANEL = False


def usage_numbers(known_total, missing, baseline=None, *, compatible_units=False):
    result=dict(applicable_quota=baseline,current_occupancy=known_total if not missing else None,
        remaining_capacity=None,usage_percent=None)
    if missing or known_total is None or baseline is None or not compatible_units:
        return result
    base=Decimal(str(baseline))
    if not base.is_finite() or base < 0: return result
    result['remaining_capacity']=base-Decimal(str(known_total))
    if base != 0: result['usage_percent']=Decimal(str(known_total))/base*100
    return result


def account_usage_context(repo, account_id, *, rules=None, source_evidence=None, stock_by_type=None):
    rules = load_rules() if rules is None else rules
    if not text(account_id):
        return dict(account_id=None,summaries=[],facility_details=pd.DataFrame(),reasons=['Missing Account identity; no global records were loaded.'],quotas=pd.DataFrame(),transaction_count=0,scope='Account-wide')
    flocks=repo.get_flocks(account_id=account_id).copy()
    quotas=repo.get_quota_registrations(account_id=account_id).copy()
    facilities=repo.get_facilities(account_id=account_id)
    activity=repo.get_quota_transactions(account_id=account_id)
    from data.quota_leases import is_lease
    if not activity.empty:
        activity=activity[(activity.OWNER_ACCOUNT_ID==account_id) | activity.apply(is_lease,axis=1)]
    # Incoming leases reference the lessor registration; reuse existing reads.
    calculation_quotas = repo.get_quota_registrations() if any(is_lease(row) for row in activity.to_dict('records')) else quotas
    reasons=[]
    draft_unavailable = False
    conflicting=set()
    if not flocks.empty:
        # Dedupe FLOCK_ID before grouping; never multiply by a Facility join.
        fields=['FLOCK_ID','ACCOUNT_ID','FACILITY_ID','FLOCK_QUOTA_TYPE','BIRD_COUNT']
        duplicate=flocks[flocks.FLOCK_ID.duplicated(keep=False)]
        if not duplicate.empty:
            counts=duplicate[fields].drop_duplicates().groupby('FLOCK_ID').size()
            conflicting=set(counts[counts>1].index)
            if conflicting: reasons.append('Conflicting duplicate Flock IDs are excluded from known quantities and shown as ambiguous; totals are incomplete.')
        flocks=flocks.drop_duplicates('FLOCK_ID')
    labels={}
    if not facilities.empty:
        for fid,group in facilities.groupby('FACILITY_ID'):
            labels[fid]=group.FACILITY_NAME.iloc[0] if group.FACILITY_NAME.nunique()==1 else 'Ambiguous Facility label'
    rows=[]
    for f in flocks.to_dict('records'):
        if f['FLOCK_ID'] in conflicting:
            f=dict(f,BIRD_COUNT=None,FACILITY_ID=None,FLOCK_QUOTA_TYPE='Ambiguous type')
        try:
            number=Decimal(str(f.get('BIRD_COUNT')))
            if not number.is_finite() or number < 0: raise InvalidOperation
        except (InvalidOperation,ValueError,TypeError): number=None
        fid=text(f.get('FACILITY_ID'))
        rows.append(dict(flock_id=f['FLOCK_ID'],quota_type=quota_type_key(text(f.get('FLOCK_QUOTA_TYPE'))) or 'Unknown type',
            facility_id=fid or 'No Facility',facility=labels.get(fid,fid) if fid else 'No Facility',
            value=number,status=text(f.get('STATUS')) or 'Unknown'))
    types=set(quota_type_key(text(q.get('QUOTA_TYPE'))) or 'Unknown type' for q in quotas.to_dict('records')) | {r['quota_type'] for r in rows}
    summaries=[];details=[]
    for kind in sorted(types):
        selected=[r for r in rows if r['quota_type']==kind]
        known=[r['value'] for r in selected if r['value'] is not None]
        missing=len(selected)-len(known)
        total=sum(known,Decimal(0)) if known else (Decimal(0) if not selected else None)
        evidence = (source_evidence or {}).get(kind, {})
        try:
            position = quota_position(calculation_quotas, activity, account_id, kind, halifax_today(), rules, **evidence)
            for required in ('net_position', 'components', 'reasons'):
                position[required]
        except Exception as exc:
            logging.getLogger(__name__).warning('Quota draft unavailable (%s).', type(exc).__name__)
            draft_unavailable = True
            position = {'net_position': None, 'components': {}, 'reasons': []}
        stock = (stock_by_type or {}).get(kind, {})
        # Registered Bird Count totals are NOT a confirmed current stock input.
        can_use = (rules.get('status') == 'CONFIRMED'
                   and rules.get('flock_stock', {}).get('status') == 'CONFIRMED'
                   and rules.get('units_compatible') is True and stock.get('verified') is True
                   and not stock.get('reasons') and position['net_position'] is not None)
        numbers = usage_numbers(stock.get('current_quantity') if can_use else None,
                                0 if can_use else 1,
                                position['net_position'] if can_use else None,
                                compatible_units=can_use)
        summaries.append(dict(quota_type=kind,flock_count=len(selected),known_count=len(known),missing_count=missing,
            known_bird_count=total,registration_count=sum(quota_type_key(text(q.get('QUOTA_TYPE')))==kind for q in quotas.to_dict('records')),
            status_counts=pd.Series([r['status'] for r in selected],dtype=object).value_counts().to_dict(),
            position=position, **numbers))
        for fid in sorted({r['facility_id'] for r in selected}):
            group=[r for r in selected if r['facility_id']==fid]; values=[r['value'] for r in group if r['value'] is not None]
            details.append({'Quota type':kind,'Facility ID':fid,'Facility':group[0]['facility'],'Flock records':len(group),
                'Known Bird Count':sum(values,Decimal(0)) if values else None,'Missing Bird Count':len(group)-len(values)})
    return dict(account_id=account_id,summaries=summaries,facility_details=pd.DataFrame(details),reasons=reasons,
        quotas=quotas,transaction_count=len(activity),draft_unavailable=draft_unavailable,scope='Account-wide, including other Flocks; not a per-Flock or per-Facility allocation')


def quota_usage_context(repo, flock):
    context=account_usage_context(repo,flock.get('ACCOUNT_ID'))
    kind=quota_type_key(text(flock.get('FLOCK_QUOTA_TYPE'))) or 'Unknown type'
    current=next((r for r in context['summaries'] if r['quota_type']==kind),usage_numbers(None,1))
    return dict(context,**{k:current.get(k) for k in ('applicable_quota','current_occupancy','remaining_capacity','usage_percent')},
        selected_type=kind,linked_flocks=current.get('flock_count',0),recorded_bird_count=flock.get('BIRD_COUNT'))


def render_account_usage(repo, account_id, *, quota_type=None):
    if not SHOW_QUOTA_USAGE_PANEL:
        return None
    import streamlit as st
    context=account_usage_context(repo,account_id)
    if context.get('draft_unavailable'):
        st.caption('Calculation draft unavailable for this record')
    st.subheader('Historical / registered Bird Count — not current inventory')
    st.caption('Account-wide recorded Bird Count includes other Flocks; it is not current inventory.')
    selected=[r for r in context['summaries'] if quota_type is None or r['quota_type']==quota_type_key(quota_type)]
    if not selected: st.info('No Flock or Quota Registration found for this Account/type.')
    for row in selected:
        with st.container(border=True):
            st.write('Quota type:',row['quota_type'])
            columns=st.columns(4)
            columns[0].metric('Current usable quota',quota_count_text(row['applicable_quota']) if row['applicable_quota'] is not None else 'Not established')
            columns[1].metric('Recorded Bird Count total',quota_count_text(row['known_bird_count']) if row['known_bird_count'] is not None else 'Unknown')
            columns[2].metric('Current occupancy',quota_count_text(row['current_occupancy']) if row['current_occupancy'] is not None else 'Not established')
            columns[3].metric('Usage percentage',str(row['usage_percent'])+'%' if row['usage_percent'] is not None else 'Not established')
            components = row['position']['components']
            if components:
                st.dataframe(pd.DataFrame([{'Transaction Type': k, 'Recorded component quantity (not a balance)': quota_count_text(v)}
                                           for k, v in components.items()]), hide_index=True, width='stretch')
            st.caption(f"{row['flock_count']} unique Flocks: {row['known_count']} known / {row['missing_count']} missing Bird Count.")
    st.caption('Calculation basis pending confirmation.')
    with st.expander('Calculation basis and limitations'):
        st.write('Stored registration Bird Count includes all recorded statuses, including ended/Depopulated Flocks. Status and dates do not clear quantities. Complete stored values do not prove current inventory; missing values make totals incomplete. RAW completeness/state, unit equivalence, count-source priority and lifecycle inclusion require verified evidence. Count is an observation, not an accumulated stock total. Related Account is a counterparty, not an entitlement owner; Allocation totals are excluded.')
        for row in selected:
            st.write(f"{row['quota_type']}: {row['registration_count']} registration record(s); status breakdown: {row['status_counts']}")
            for reason in row['position']['reasons']:
                st.caption(reason)
        st.caption('Reload/Refresh reads current records again; no cached balance, historical transaction replay or estimate-based flock ending.')
        st.info('These are two independent missing business definitions: current usable quota and current occupancy. Supplying a single capacity number is not sufficient to validate utilization. No quantity/unit field exists on the current Quota Registration. Registration dates/status are not capacity. Quota transaction direction, lease rules and units are not confirmed, so transactions are not added into a balance. Zero baselines would not divide; genuine over-capacity percentages would remain above 100%.')
    for reason in context['reasons']: st.warning(reason)
    details=context['facility_details']
    if quota_type is not None and not details.empty: details=details[details['Quota type']==quota_type_key(quota_type)]
    st.dataframe(details,hide_index=True,width='stretch')
    st.caption(f"{context['transaction_count']} owner transaction records shown as activity only.")
    return context


def render_quota_usage(repo, flock):
    return render_account_usage(repo,flock.get('ACCOUNT_ID'),quota_type=quota_type_key(text(flock.get('FLOCK_QUOTA_TYPE'))) or 'Unknown type')
