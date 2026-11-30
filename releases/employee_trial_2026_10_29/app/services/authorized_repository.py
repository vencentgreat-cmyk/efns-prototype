"""Application authorization and audit boundary around an existing repository."""

from __future__ import annotations
from data.correction_reason import normalize_reason

from functools import wraps
import datetime as dt
import uuid

import pandas as pd

from app.security import AuthStore, Permission, User, Role, require_permission
from data.repositories.base import RepositoryError


UPSERT_METHODS = {
    "upsert_account": ("ACCOUNT", "ACCOUNT_ID"),
    "upsert_farm_location": ("FARM_LOCATION", "FARM_LOCATION_ID"),
    "upsert_facility": ("FACILITY", "FACILITY_ID"),
    "upsert_facility_detail": ("FACILITY_DETAIL", "FACILITY_DETAIL_ID"),
    "upsert_flock": ("FLOCK", "FLOCK_ID"),
    "upsert_flock_transaction": ("FLOCK_TRANSACTION", "FLOCK_TRANSACTION_ID"),
    "upsert_quota_registration": ("QUOTA_REGISTRATION", "QUOTA_ID"),
    "upsert_quota_transaction": ("QUOTA_TRANSACTION", "QUOTA_TRANSACTION_ID"),
    "upsert_salmonella_test": ("SALMONELLA_TEST", "SALMONELLA_TEST_ID"),
}

DELETE_METHODS = {
    "delete_account": "ACCOUNT",
    "delete_farm_location": "FARM_LOCATION",
    "delete_facility": "FACILITY",
    "delete_facility_detail": "FACILITY_DETAIL",
    "delete_flock": "FLOCK",
    "delete_flock_transaction": "FLOCK_TRANSACTION",
    "delete_quota_registration": "QUOTA_REGISTRATION",
    "delete_quota_transaction": "QUOTA_TRANSACTION",
    "delete_salmonella_test": "SALMONELLA_TEST",
    "cleanup_synthetic_migration": "MIGRATION_BATCH",
}

IMPORT_METHODS = {
    "archive_source_file": "SOURCE_FILE",
    "record_source_parse": "SOURCE_FILE",
    "stage_production_upload": "IMPORT_BATCH",
    "commit_staged_production": "IMPORT_BATCH",
    "stage_operational_review": "IMPORT_BATCH",
    "commit_staged_operational": "FLOCK_QUOTA_IMPORT",
    "create_import_batch": "IMPORT_BATCH",
    "import_production_bundle": "IMPORT_BATCH",
    "import_flock_quota_batch": "FLOCK_QUOTA_IMPORT",
    "import_operational_flock_quota_batch": "FLOCK_QUOTA_IMPORT",
    "insert_raw_rows": "RAW_PRODUCTION",
    "insert_production_records": "PRODUCTION_RECORD",
    "stage_migration_file": "MIGRATION_FILE",
    "prepare_migration_batch": "MIGRATION_BATCH",
    "repair_migration_batch": "MIGRATION_BATCH",
    "commit_migration_batch": "MIGRATION_BATCH",
    "commit_historical_corrections": "MIGRATION_CORRECTION_BATCH",
}


class AuthorizedRepository:
    """Transparent proxy that enforces permissions independently of page UI."""

    def __init__(self, repository, auth_store: AuthStore, actor: User):
        self.repository = repository
        self.auth_store = auth_store
        if getattr(repository, "_is_memory", False):
            repository._history_auth_store = auth_store
        self.actor = actor
        self.repository_name = type(repository).__name__.replace("Repository", "")
        self._archive_read_cache = None
        self.last_audit_warning = None
        self.audit_alerts = getattr(repository,'_secondary_audit_alerts',[])
        repository._secondary_audit_alerts=self.audit_alerts

    def __getattr__(self, name):
        attribute = getattr(self.repository, name)
        if not callable(attribute):
            return attribute
        if name in {'preview_count_source_supplement','commit_count_source_supplement','get_count_source_supplement_status','archive_controlled_case','stage_controlled_case','preview_controlled_incremental','commit_controlled_incremental','get_controlled_incremental_status','verify_controlled_phase_a'}:
            @wraps(attribute)
            def controlled_call(*args,**kwargs):
                self._require(Permission.IMPORT_DATA)
                if self.actor.role!=Role.ADMIN:raise RepositoryError('Controlled historical supplements require an active application Admin.')
                if name=='commit_count_source_supplement':self._require(Permission.UPDATE_DATA)
                if name=='commit_controlled_incremental':self._require(Permission.CREATE_DATA)
                if name in {'commit_count_source_supplement','archive_controlled_case','stage_controlled_case','commit_controlled_incremental'}:
                    kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                return attribute(*args,**kwargs)
            return controlled_call
        if name=='adjust_quota_lease':
            @wraps(attribute)
            def adjust_lease_call(*args,**kwargs):
                self._require(Permission.VIEW_DATA)
                if self.actor.role not in {Role.ADMIN,Role.DATA_EDITOR,Role.DEVELOPER}:
                    raise RepositoryError('Only Admin, Data Editor or Developer may adjust a lease.')
                kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email,'role':self.actor.role.value}
                return attribute(*args,**kwargs)
            return adjust_lease_call
        if name=='void_quota_lease':
            @wraps(attribute)
            def void_lease_call(*args,**kwargs):
                self._require(Permission.UPDATE_DATA)
                if self.actor.role!=Role.ADMIN:
                    raise RepositoryError('Only an application Admin can void a lease.')
                kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email,'role':self.actor.role.value}
                return attribute(*args,**kwargs)
            return void_lease_call
        if name=='create_record_once':
            @wraps(attribute)
            def create_call(*args,**kwargs):
                from data.quota_leases import is_lease
                entity=args[0] if args else kwargs.get('entity')
                record=args[1] if len(args)>1 else kwargs.get('record',{})
                if entity=='QUOTA_TRANSACTION' and is_lease(record):
                    self._require(Permission.VIEW_DATA)
                    if self.actor.role not in {Role.ADMIN,Role.DATA_EDITOR,Role.DEVELOPER}:
                        raise RepositoryError('You do not have permission to create a lease. Only Admin, Data Editor or Developer may create a lease.')
                else:self._require(Permission.CREATE_DATA)
                kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                return attribute(*args,**kwargs)
            return create_call
        if name == 'record_current_flock_quantity':
            @wraps(attribute)
            def quantity_call(*args,**kwargs):
                self._require(Permission.CREATE_DATA)
                self._require(Permission.UPDATE_DATA)
                kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                return attribute(*args,**kwargs)
            return quantity_call
        if name in {'diagnose_flock_date_repair_context','preview_flock_date_repair','commit_flock_date_repair','preview_flock_date_reversal','commit_flock_date_reversal'}:
            @wraps(attribute)
            def date_repair_call(*args,**kwargs):
                self._require(Permission.IMPORT_DATA)
                if self.actor.role != Role.ADMIN:
                    raise RepositoryError('Date mapping repairs require an EFNS Admin.')
                if name.startswith('commit_'):
                    kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                return attribute(*args,**kwargs)
            return date_repair_call
        if name in {'preview_flock_transaction_supplement','commit_flock_transaction_supplement'}:
            @wraps(attribute)
            def supplement_call(*args,**kwargs):
                self._require(Permission.IMPORT_DATA)
                if self.actor.role != Role.ADMIN:
                    raise RepositoryError('Historical supplements require an EFNS Admin.')
                if name=='commit_flock_transaction_supplement':
                    kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                return attribute(*args,**kwargs)
            return supplement_call
        if name in {'save_historical_correction_decision','commit_historical_correction_review'}:
            @wraps(attribute)
            def correction_call(*args,**kwargs):
                self._require(Permission.IMPORT_DATA)
                kwargs['actor']={'user_id':self.actor.user_id,'email':self.actor.email}
                # Mandatory audit is inside the same repository transaction;
                # never issue a second audit transaction after the CORE commit.
                return attribute(*args,**kwargs)
            return correction_call
        if name == 'preview_historical_correction_review':
            return self._authorized_call(attribute,Permission.IMPORT_DATA)
        if name in {"record_flock_event", "revise_record", "match_production_producer", "create_manual_production", "create_flock_with_initial_position"}:
            @wraps(attribute)
            def continuity_call(*args, **kwargs):
                self._require(Permission.CREATE_DATA if name in {"create_manual_production", "create_flock_with_initial_position"} else Permission.UPDATE_DATA)
                kwargs["actor"] = {'user_id':self.actor.user_id,'email':self.actor.email} if name in {'revise_record','create_manual_production'} else self.actor.user_id
                self._archive_read_cache = None
                result = attribute(*args, **kwargs)
                if name in {'revise_record','create_manual_production'}:return result
                entity_id = args[0] if name == "match_production_producer" else result
                try:
                    self.auth_store.record_action(self.actor, "CREATE" if name in {"create_manual_production", "create_flock_with_initial_position"} else "UPDATE", name, str(entity_id))
                except Exception as exc:
                    self._audit_warning(name,str(entity_id),exc)
                return result
            return continuity_call
        if name in {"get_production_replacement_backups", "get_production_import_summary", "get_source_file_bytes", "get_source_review_rows", "get_source_raw_rows", "get_facility_source_descriptions"}:
            return self._authorized_call(attribute, Permission.IMPORT_DATA)
        if name in UPSERT_METHODS:
            return self._authorized_upsert(name, attribute)
        if name in DELETE_METHODS:
            return self._authorized_delete(name, attribute)
        if name in IMPORT_METHODS:
            return self._authorized_import(name, attribute)
        if name == "check_connection":
            return self._authorized_call(attribute, Permission.VIEW_DIAGNOSTICS)
        if name.startswith(("get_", "find_")):
            return self._authorized_call(attribute, Permission.VIEW_DATA, method_name=name)
        return attribute

    def _authorized_call(self, method, permission: Permission, method_name=None):
        @wraps(method)
        def call(*args, **kwargs):
            self._require(permission)
            include_archived = kwargs.pop('include_archived', False)
            statuses = kwargs.get('statuses')
            if statuses and 'Archived' in statuses:
                include_archived = True  # Inactive saved views explicitly include archived records.
            value = method(*args, **kwargs)
            if include_archived or not method_name or any(part in method_name for part in
                    ('revision','history','audit','migration','source','raw','import','backup','event')):
                return value
            scope = self._current_archive_scope()
            if method_name == 'get_dashboard_metrics' and scope.any:
                value = dict(value)
                for key, frame in (('active_account_count',scope.account_rows),
                        ('active_facility_count',scope.facility_rows),('active_flock_count',scope.flock_rows)):
                    visible = scope.visible(frame)
                    value[key] = int(visible.get('STATUS',pd.Series(dtype=object)).eq('Active').sum())
                value['active_quota_count'] = len(scope.visible(self.repository.get_quota_registrations(active_only=True)))
                quotas = scope.visible(self.repository.get_quota_transactions())
                from data.business_time import halifax_today
                cutoff = halifax_today() - dt.timedelta(days=30)
                value['recent_quota_transaction_count'] = int(pd.to_datetime(quotas.get('EFFECTIVE_DATE',pd.Series(dtype=object)),errors='coerce').dt.date.ge(cutoff).sum())
                tests = scope.visible(self.repository.get_salmonella_tests())
                value['pending_salmonella_count'] = int(tests.get('TEST_RESULT',pd.Series(dtype=object)).eq('Pending').sum())
                value['attention_salmonella_count'] = int(tests.get('TEST_RESULT',pd.Series(dtype=object)).isin(['Positive','Inconclusive']).sum())
                if scope.accounts: value['production_record_count'] = len(scope.visible(self.repository.get_production_records()))
            if method_name == 'get_production_summary_metrics' and scope.any:
                value = dict(value)
                value['account_count'],value['flock_count'] = len(scope.visible(scope.account_rows)),len(scope.visible(scope.flock_rows))
                if scope.accounts:
                    production = scope.visible(self.repository.get_production_records())
                    value['production_record_count'] = len(production)
                    for key, column in (('total_received','TOTAL_RECEIVED'),('total_accepted','TOTAL_ACCEPTED'),('total_rejected','REJECTED'),('total_loss','LOSS')):
                        total = pd.to_numeric(production.get(column,pd.Series(dtype=object)),errors='coerce').sum(min_count=1)
                        value[key] = None if pd.isna(total) else float(total)
            scope.prepare_related(self.repository,value)
            return scope.visible(value)

        return call

    def _current_archive_scope(self):
        from data.archive_scope import archive_scope
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        context = get_script_run_ctx(suppress_warning=True)
        cached = self._archive_read_cache
        if context is not None and cached is not None and cached[0] is context:
            return cached[1]
        scope = archive_scope(self.repository)
        self._archive_read_cache = (context,scope) if context is not None else None
        return scope

    def _authorized_upsert(self, name, method):
        entity_type, id_field = UPSERT_METHODS[name]

        @wraps(method)
        def call(record, *args, **kwargs):
            self._archive_read_cache = None
            action = "UPDATE" if record.get(id_field) else "CREATE"
            permission = Permission.UPDATE_DATA if action == "UPDATE" else Permission.CREATE_DATA
            from data.quota_leases import is_lease
            if name=='upsert_quota_transaction' and is_lease(record):
                self._require(Permission.VIEW_DATA)
                if self.actor.role not in {Role.ADMIN,Role.DATA_EDITOR,Role.DEVELOPER}:
                    raise RepositoryError('You do not have permission to create a lease. Only Admin, Data Editor or Developer may create a lease.')
            else:self._require(permission)
            if name=='upsert_quota_transaction' and not is_lease(record):
                from data.manual_quota import manual_upsert
                result = manual_upsert(self.repository,record,method,*args,**kwargs)
            else:
                result = method(record, *args, **kwargs)
            try:self.auth_store.record_action(self.actor, action, entity_type, str(result))
            except Exception as exc:self._audit_warning(action,str(result),exc,entity_type)
            return result

        return call

    def _authorized_delete(self, name, method):
        entity_type = DELETE_METHODS[name]

        @wraps(method)
        def call(record_id, *args, **kwargs):
            self._require(Permission.DELETE_DATA)
            if name!='cleanup_synthetic_migration':
                from data.record_safety import delete_with_history
                result=delete_with_history(self.repository,entity_type,record_id,method,
                    {'user_id':self.actor.user_id,'email':self.actor.email},kwargs.pop('request_id',None) or uuid.uuid4().hex,
                    normalize_reason(kwargs.pop('reason',None)))
            else:result = method(record_id, *args, **kwargs)
            if result and name=='cleanup_synthetic_migration':
                try:self.auth_store.record_action(self.actor, "DELETE", entity_type, str(record_id))
                except Exception as exc:self._audit_warning('DELETE',str(record_id),exc,entity_type)
            return result

        return call

    def _audit_warning(self,operation,entity_id,error,entity_type='RECORD'):
        self.last_audit_warning='Business save committed; do not resubmit. Secondary audit logging failed; an audit warning requires administrator review.'
        alert=dict(operation=operation,entity_type=entity_type,entity_id=entity_id,
                   error_type=type(error).__name__,status='REVIEW_REQUIRED',saved=True,
                   recorded_at=dt.datetime.now(dt.timezone.utc).isoformat(),persisted=False)
        self.audit_alerts.append(alert)
        try:
            from data.repositories.continuity import stable_id
            from data.record_safety import actor_id
            with self.repository._continuity_transaction() as tx:
                self.repository._append_history(tx,'RECORD_REVISION',dict(REVISION_ID=uuid.uuid4().hex,ENTITY_TYPE=entity_type,ENTITY_ID=entity_id,CHANGE_KIND='AUDIT_WARNING',BUSINESS_AT=None,RECORDED_AT=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None),RECORDED_BY=self.actor.user_id,REASON='Secondary audit failed after committed business save; administrator review required',BEFORE_DATA=None,AFTER_DATA={**alert,'persisted':True}))
            alert['persisted']=True
        except Exception:
            self.last_audit_warning+=' Durable warning storage is also unavailable; preserve this notice and the saved record ID.'

    def _authorized_import(self, name, method):
        entity_type = IMPORT_METHODS[name]

        @wraps(method)
        def call(*args, **kwargs):
            self._require(Permission.IMPORT_DATA)
            if name in {"archive_source_file", "record_source_parse", "stage_production_upload", "commit_staged_production", "commit_staged_operational"}:
                kwargs["actor"] = self.actor.user_id
            self._archive_read_cache = None
            result = method(*args, **kwargs)
            if name in {"import_flock_quota_batch", "import_operational_flock_quota_batch", "commit_staged_operational"} and isinstance(result, dict):
                entity_id = result.get("import_id")
            elif name == "commit_migration_batch" and isinstance(result, dict):
                entity_id = result.get("batch_id")
            elif name == "commit_historical_corrections" and isinstance(result, dict):
                entity_id = result.get("correction_batch_id")
            elif name in {"import_production_bundle", "commit_staged_production"} and isinstance(result, tuple):
                entity_id = result[0]
            elif name == "archive_source_file" and isinstance(result, dict):
                entity_id = result.get("SOURCE_FILE_ID")
            elif name=='record_source_parse':
                entity_id=args[0]
            else:
                entity_id = result
            details = {"operation": name}
            if name == "import_production_bundle" and isinstance(result, tuple) and len(result) > 1:
                details["record_count"] = int(result[1])
            elif name in {"import_flock_quota_batch", "import_operational_flock_quota_batch"} and isinstance(result, dict):
                details.update(
                    {
                        key: result[key]
                        for key in ("batch_id", "filename", "file_hash", "total_count", "quota_count", "flock_count", "created_count", "updated_count", "rejected_count", "status")
                        if key in result
                    }
                )
            if name in {"import_flock_quota_batch", "import_operational_flock_quota_batch", "commit_staged_operational"} and isinstance(result, dict):
                try:
                    self.auth_store.record_action(self.actor, "IMPORT", entity_type, str(entity_id), details)
                    result["audit_recorded"] = True
                except Exception as exc:
                    # Core rows are already committed by the repository transaction.
                    # Audit uses a separate store/transaction and is reported independently.
                    result["audit_recorded"] = False
                    self._audit_warning('IMPORT',str(entity_id),exc,entity_type)
            elif name=='commit_staged_production':
                try: self.auth_store.record_action(self.actor,"IMPORT",entity_type,str(entity_id),details)
                except Exception as exc:self._audit_warning('IMPORT',str(entity_id),exc,entity_type)
            else:
                try:self.auth_store.record_action(self.actor, "IMPORT", entity_type, str(entity_id), details)
                except Exception as exc:self._audit_warning('IMPORT',str(entity_id),exc,entity_type)
            return result

        return call

    def _require(self, permission: Permission) -> None:
        try:
            require_permission(self.actor, permission)
        except Exception as exc:
            raise RepositoryError("You do not have permission to perform this data operation.") from exc
