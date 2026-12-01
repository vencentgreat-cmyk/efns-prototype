"""Current archive scope, inherited visibility and import target protection.

Archive is not a business-effective lifecycle date. Historical callers must
explicitly request unfiltered sources; stored children are never rewritten.
"""
from dataclasses import dataclass, field
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
import inspect
import json

import pandas as pd
from data.position_evidence import guid

ARCHIVED = 'Archived'
_ARCHIVE_CONFIRMATION = ContextVar('efns_archive_confirmation', default=None)


def is_archived(value):
    return str(value or '').strip().casefold() == 'archived' if not pd.isna(value) else False


def _frame(repo, method):
    reader = getattr(repo, method, None)
    result = reader() if callable(reader) else pd.DataFrame()
    return result if isinstance(result, pd.DataFrame) else pd.DataFrame()


def _ids(frame, key, mask):
    return {identity for identity in frame.loc[mask,key].dropna().map(guid) if identity is not None} if key in frame else set()


def _column(frame, name):
    return frame.get(name, pd.Series(index=frame.index, dtype=object))


@dataclass
class ArchiveScope:
    accounts: set = field(default_factory=set)
    facilities: set = field(default_factory=set)
    flocks: set = field(default_factory=set)
    quotas: set = field(default_factory=set)
    producer_tokens: set = field(default_factory=set)
    related_ids: dict = field(default_factory=dict)
    account_rows: pd.DataFrame = field(default_factory=pd.DataFrame)
    facility_rows: pd.DataFrame = field(default_factory=pd.DataFrame)
    flock_rows: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def any(self):
        return bool(self.accounts or self.facilities or self.flocks or self.quotas)

    def hidden(self, frame):
        hidden = pd.Series(False, index=frame.index)
        for names, identities in ((('ACCOUNT_ID','OWNER_ACCOUNT_ID','PRODUCER_ACCOUNT_ID'), self.accounts),
                (('FACILITY_ID',), self.facilities), (('FLOCK_ID',), self.flocks),
                (('QUOTA_ID','QUOTA_REGISTRATION_ID'), self.quotas)):
            for name in names:
                if name in frame: hidden |= frame[name].map(guid).isin(identities)
        for name, identities in self.related_ids.items():
            if name in frame: hidden |= frame[name].map(guid).isin(identities)
        if 'PRODUCER_NUMBER' in frame:
            hidden |= frame.PRODUCER_NUMBER.map(guid).isin(self.producer_tokens)
        if 'STATUS' in frame: hidden |= frame.STATUS.map(is_archived)
        return hidden

    def prepare_related(self, repo, value):
        if not self.any or not isinstance(value,pd.DataFrame) or value.empty: return
        direct = {'ACCOUNT_ID','OWNER_ACCOUNT_ID','PRODUCER_ACCOUNT_ID','FACILITY_ID','FLOCK_ID','QUOTA_ID'}
        if direct.intersection(value.columns): return
        for key, getter in (('CONTACT_ID','get_contacts'), ('PRODUCTION_ID','get_production_records'),
                ('FLOCK_TRANSACTION_ID','get_flock_transactions'),('QUOTA_TRANSACTION_ID','get_quota_transactions'),
                ('SALMONELLA_TEST_ID','get_salmonella_tests'), ('FACILITY_DETAIL_ID','get_facility_details')):
            if key in value and key not in self.related_ids:
                parents = _frame(repo,getter)
                self.related_ids[key] = _ids(parents,key,self.hidden(parents))

    def visible(self, value):
        if isinstance(value, pd.DataFrame):
            return value.loc[~self.hidden(value)].copy() if self.any else value
        if isinstance(value, dict) and self.any:
            return None if self.hidden(pd.DataFrame([value])).iloc[0] else value
        return value


def archive_scope(repo):
    """Compute explicit and inherited IDs once from existing unfiltered reads."""
    frames = [_frame(repo, name) for name in ('get_accounts','get_facilities','get_flocks')]
    scope = archive_scope_from_frames(*frames)
    if scope.accounts:
        quotas = _frame(repo,'get_quota_registrations')
        scope.quotas = _ids(quotas,'QUOTA_ID',_column(quotas,'ACCOUNT_ID').map(guid).isin(scope.accounts))
    return scope


def account_descendants(accounts, identities):
    identities = set(identities)
    while True:
        expanded = identities | _ids(accounts,'ACCOUNT_ID',_column(accounts,'PARENT_ACCOUNT_ID').map(guid).isin(identities))
        if expanded == identities: return identities
        identities = expanded


def archive_scope_from_frames(accounts, facilities, flocks):
    """Pure counterpart used by row validation; no repository or SQL calls."""
    account_ids = _ids(accounts, 'ACCOUNT_ID', _column(accounts,'STATUS').map(is_archived))
    account_ids = account_descendants(accounts,account_ids)
    facility_ids = _ids(facilities,'FACILITY_ID',_column(facilities,'STATUS').map(is_archived)
        | _column(facilities,'ACCOUNT_ID').map(guid).isin(account_ids))
    flock_ids = _ids(flocks,'FLOCK_ID',_column(flocks,'STATUS').map(is_archived)
        | _column(flocks,'ACCOUNT_ID').map(guid).isin(account_ids)
        | _column(flocks,'FACILITY_ID').map(guid).isin(facility_ids))
    archived_tokens = set(_column(accounts.loc[_column(accounts,'ACCOUNT_ID').map(guid).isin(account_ids)],'REGISTRATION_NUMBER').dropna().map(guid))
    other_tokens = set(_column(accounts.loc[~_column(accounts,'ACCOUNT_ID').map(guid).isin(account_ids)],'REGISTRATION_NUMBER').dropna().map(guid))
    archived_tokens.discard(None); other_tokens.discard(None)
    return ArchiveScope(accounts=account_ids,facilities=facility_ids,flocks=flock_ids,
        producer_tokens=(archived_tokens-other_tokens) | account_ids,
        account_rows=accounts,facility_rows=facilities,flock_rows=flocks)


def active_flock_warning(scope, entity, record_id):
    rows = scope.flock_rows
    if rows.empty: return 0
    account_ids = account_descendants(scope.account_rows,{guid(record_id)}) if entity=='ACCOUNT' else set()
    if entity == 'FLOCK':
        own = _column(rows,'FLOCK_ID').map(guid).eq(guid(record_id))
    else:
        own = _column(rows,'ACCOUNT_ID').map(guid).isin(account_ids) if entity=='ACCOUNT' else _column(rows,'FACILITY_ID').map(guid).eq(guid(record_id))
    if entity=='ACCOUNT':
        # Include Flocks whose Facility is owned by the Account even if a stale
        # direct Flock Account link disagrees; never rewrite the links.
        facilities = _ids(scope.facility_rows,'FACILITY_ID',_column(scope.facility_rows,'ACCOUNT_ID').map(guid).isin(account_ids))
        own |= _column(rows,'FACILITY_ID').map(guid).isin(facilities)
    from data.position_evidence import number
    nonzero = _column(rows,'BIRD_COUNT').map(lambda value: number(value) is not None and number(value)!=0)
    return int((own & _column(rows,'STATUS').map(lambda value:str(value).strip().casefold()=='active') & nonzero).sum())


@contextmanager
def archive_confirmation(affected_count):
    token = _ARCHIVE_CONFIRMATION.set(affected_count)
    try: yield
    finally: _ARCHIVE_CONFIRMATION.reset(token)


def check_archive_transition(repo, entity, record_id, before, changes):
    from data.repositories.base import RepositoryError
    if entity not in {'ACCOUNT','FACILITY','FLOCK'} or 'STATUS' not in changes: return
    old, new = before.get('STATUS'), changes['STATUS']
    if old == new or not (is_archived(old) or is_archived(new)): return
    confirmed = _ARCHIVE_CONFIRMATION.get()
    if confirmed is None:
        raise RepositoryError('Use Archive or Restore on the record detail view and confirm the change.')
    if is_archived(new):
        actual = active_flock_warning(archive_scope(repo), entity, record_id)
        if actual != confirmed:
            raise RepositoryError(f'The affected Flock count changed to {actual}. Reload and confirm Archive again.')


def _walk(value):
    if isinstance(value,pd.DataFrame): yield from _walk(value.to_dict('records'))
    elif isinstance(value,str):
        if value.lstrip().startswith(('{','[')):
            try: yield from _walk(json.loads(value))
            except (ValueError,TypeError): pass
    elif isinstance(value,dict):
        yield value
        for key, child in value.items():
            if isinstance(child,(dict,list,tuple,pd.DataFrame)) or (isinstance(child,str) and str(key).upper() in {'NORMALIZED_DATA','CORRECTED_DATA','NORMALIZED_WRITE_RECORD','RECORD'}):
                yield from _walk(child)
    elif isinstance(value,(list,tuple)):
        for child in value: yield from _walk(child)


def reject_archived_import(repo, values, *, scope=None):
    from data.repositories.base import RepositoryError
    rows = list(_walk(values))
    if not rows: return
    scope = archive_scope(repo) if scope is None else scope
    if not scope.any and not any(is_archived(row.get('STATUS')) for row in rows): return
    keys = {'ACCOUNT':'ACCOUNT_ID','FACILITY':'FACILITY_ID','FLOCK':'FLOCK_ID',
            'QUOTA_REGISTRATION':'QUOTA_ID','QUOTA_TRANSACTION':'QUOTA_TRANSACTION_ID'}
    for original in rows:
        row = {str(key).upper():value for key,value in original.items()}
        entity = str(row.get('SOURCE_ENTITY') or row.get('TARGET_ENTITY') or '').upper()
        if entity in keys and guid(row.get('TARGET_ID')): row.setdefault(keys[entity],row['TARGET_ID'])
        if not any(key in row for key in ('ACCOUNT_ID','OWNER_ACCOUNT_ID','PRODUCER_ACCOUNT_ID','FACILITY_ID','FLOCK_ID','QUOTA_ID','PRODUCER_NUMBER','FLOCK_TRANSACTION_ID','QUOTA_TRANSACTION_ID')):
            continue
        frame = pd.DataFrame([row])
        scope.prepare_related(repo,frame)
        related = any(guid(row.get(key)) in scope.accounts for key in
            ('RELATED_ACCOUNT_ID','GRADER_ACCOUNT_ID','PARENT_ACCOUNT_ID','GRADING_STATION_ACCOUNT_ID','PULLET_GROWER_ACCOUNT_ID','SPENT_FOWL_PLANS_ACCOUNT_ID'))
        related = related or guid(row.get('RELATED_QUOTA_ID')) in scope.quotas
        if related or scope.hidden(frame).iloc[0]:
            raise RepositoryError('Import row targets an archived Account, Facility or Flock (including an archived parent). Restore the parent before importing; no business rows were written.')


def archive_checked_import(method):
    """Validate original import targets under the existing continuity lock."""
    signature = inspect.signature(method)
    @wraps(method)
    def call(repo,*args,**kwargs):
        with repo._continuity_transaction():
            values = signature.bind(repo,*args,**kwargs).arguments
            reject_archived_import(repo,[value for key,value in values.items() if key in {'records','records_by_entity','quota_records','flock_records'}])
            return method(repo,*args,**kwargs)
    return call
