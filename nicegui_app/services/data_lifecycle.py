"""Current-SA category policy, holds and content-only questionnaire disposal.

No external unlink exists. Any observed backup/log/support/captured copy, unknown
entry, missing owner scope or incomplete bounded inventory holds disposal.
"""
import os
import logging
import sys
from pathlib import Path
from sqlalchemy import select,func
from roster_core.command_identity import normalize_command_id

from nicegui_app.data_lifecycle_contract import (SCHEMA,POLICY_OPERATION,HOLD_OPERATION,DISPOSE_OPERATION,
    CONTENT_CATEGORIES,RETAINED_CATEGORIES,REDACTED_FIELDS,LifecycleOwnedScope,canonical,decode,
    digest,raw_digest,integer,text,sha,policy_document,runtime_policy,due_endpoint,is_due,normalized_row,marker)
from nicegui_app.persistence.models import (AvailabilityCollectionCurrentRecord,AvailabilityCollectionRevisionRecord,
    AvailabilityResponseRevisionRecord,AvailabilityApplicationRecord,OperationCommandRecord,AuditEventRecord)
from nicegui_app.persistence.models import PersonRecord
from nicegui_app.persistence.data_lifecycle_models import (DataLifecyclePolicyRecord as Policy,
    DataLifecyclePolicyCurrentRecord as PolicyCurrent,DataLifecycleHoldRecord as Hold,
    DataLifecycleHoldCurrentRecord as HoldCurrent,DataLifecycleDisposalRecord as Disposal,
    QuestionnaireContentTombstoneRecord as Tombstone)
from nicegui_app.persistence.data_lifecycle import validate_session,rows,key,erased_values
from nicegui_app.services.member_authorization import resolve_actor
from nicegui_app.services.member_security import record_event
from nicegui_app.services.workflow_types import WorkflowConflictError,WorkflowMaintenanceError
from nicegui_app.services.maintenance import MaintenanceModeError


def _data(model,row):
    return normalized_row({column.name:getattr(row,column.name) for column in model.__table__.columns})


def _local_unredirected(path):
    if not path.is_absolute() or str(path).startswith(('\\','//')):
        return False
    # Check ancestors from drive/root down before following any child path.
    return all(not item.is_symlink() and not item.is_junction()
        for item in reversed((path,*path.parents)))


def _retained_file_handler(handler):
    if not isinstance(handler,logging.FileHandler):
        return False
    destination = str(getattr(handler,'baseFilename',''))
    # Pytest may install a FileHandler pointed at the OS null device even when
    # file logging is disabled. That sink cannot retain a questionnaire copy.
    if os.name=='nt':
        null = Path(destination).name.casefold()=='nul' and not destination.startswith('\\\\?\\')
    else:
        null = os.path.normpath(destination)==os.devnull
    return not null


def _attest(session,receipt,command_id,operation):
    session.flush()
    command = session.get(OperationCommandRecord,command_id)
    audits = list(session.scalars(select(AuditEventRecord).where(
        AuditEventRecord.command_id==command_id,AuditEventRecord.event_type==operation)))
    if command is None or command.result_json!=canonical(receipt) or len(audits)!=1:
        raise WorkflowConflictError('Lifecycle command receipt attestation is incomplete.')
    audits[0].metadata_json = canonical({'commandId':command_id,'receiptDigest':raw_digest(command.result_json)})
    validate_session(session)


def _inventory(workflow,policy):
    if policy['context']!='local_synthetic':
        return {'status':'HOLD','reason':'production_copy_owner_catalog_required','copyCount':None}
    scope = getattr(workflow,'data_lifecycle_scope',None)
    if type(scope) is not LifecycleOwnedScope:
        return {'status':'HOLD','reason':'owner_inventory_not_configured','copyCount':None}
    try:
        path = scope.manifest_path
        if not _local_unredirected(path) or path.stat().st_size>32768:
            raise ValueError('Invalid scope manifest.')
        before = path.stat()
        with path.open('rb') as stream:
            content = stream.read(32769)
        if len(content)>32768:
            raise ValueError('Owner scope manifest exceeded its bound.')
        raw = content.decode('utf8')
        after = path.stat()
        if ((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=
                (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns) or raw_digest(raw)!=scope.expected_sha256):
            raise ValueError('Owner scope manifest changed.')
        value = decode(raw)
        fields = {'schema','context','scopeKind','policyDigest','processId','ownershipEvidenceDigest','ownedRoot','roots','identities'}
        if (type(value) is not dict or set(value)!=fields or value['schema']!='service-weave.lifecycle-owned-scope/1'
                or value['context']!=policy['context'] or value['policyDigest']!=digest(policy)
                or value['scopeKind']!='isolated_synthetic_process'
                or type(value['processId']) is not int or value['processId']!=os.getpid()
                or set(value['roots'])!={'backups','logs','support','captured_intents'}):
            raise ValueError('Owner scope/policy/process binding differs.')
        sha(value['ownershipEvidenceDigest'])
        owned = Path(value['ownedRoot'])
        roots = {name:Path(item) for name,item in value['roots'].items()}
        from nicegui_app.config import support_directory,PROJECT_ROOT
        configured_logs = Path(os.environ.get('SING_YIN_LOG_DIR',PROJECT_ROOT/'logs'))
        if roots['support']!=support_directory() or roots['logs']!=configured_logs:
            raise ValueError('Declared log/support roots do not match their actual configured owners.')
        # An active unquiesced sink can create a derivative after an empty scan.
        # Isolated synthetic disposal therefore admits no live file-log writer.
        log = logging.getLogger('sing_yin_roster')
        while log is not None:
            if any(_retained_file_handler(handler) for handler in log.handlers):
                return {'status':'HOLD','reason':'active_file_log_owner','copyCount':None}
            log = log.parent if log.propagate else None
        module = sys.modules.get('nicegui.client')
        if module is not None:
            registry = getattr(getattr(module,'Client',None),'instances',None)
            if type(registry) is not dict:
                raise ValueError('Browser capture-owner inventory is unavailable.')
            for client in list(registry.values()):
                if getattr(client,'_request',None) is None and not client.has_socket_connection:
                    continue  # framework-only template, never a browser capture
                if getattr(getattr(client,'page',None),'path',None)!='/members/security/data-lifecycle':
                    return {'status':'HOLD','reason':'browser_capture_owner_active','copyCount':None}
        paths = {'ownedRoot':owned,**roots}
        if set(value['identities'])!=set(paths):
            raise ValueError('Owner scope identities are incomplete.')
        for name,target in paths.items():
            if not _local_unredirected(target) or not target.is_dir():
                raise ValueError('An owned directory is missing or redirected.')
            resolved = target.resolve()
            if resolved!=target or (name!='ownedRoot' and (resolved==owned or not resolved.is_relative_to(owned))):
                raise ValueError('Owned scope leaves its declared root.')
            observed = target.stat()
            if observed.st_ino<=0:
                raise ValueError('Owned directory identity could not be established.')
            if value['identities'][name]!={'device':observed.st_dev,'fileId':observed.st_ino}:
                raise ValueError('Owner directory identity changed.')
        if roots['backups']!=workflow.backup_dir.resolve() or not workflow.database_path.resolve().is_relative_to(owned):
            raise ValueError('Inventory does not cover the actual synthetic/commissioned database and backup owner.')
        if len(set(roots.values()))!=len(roots) or any(
                left.is_relative_to(right) for a,left in roots.items() for b,right in roots.items() if a!=b):
            raise ValueError('Copy-owner roots must be distinct and nonoverlapping.')
        # Unknown derivative owners anywhere in this bounded data root hold the
        # operation. Only the actual database/sidecars and existing payload-free
        # maintenance resources are separate, explicitly retained owners.
        database = workflow.database_path.resolve()
        allowed_files = {database,path.resolve(),workflow.maintenance.marker_path.resolve()}
        for owner in (database,workflow.maintenance.serialized_operation_path.resolve(),
                      workflow.maintenance.calculation_path.resolve()):
            allowed_files.add(owner)
            allowed_files.update(Path(str(owner)+suffix) for suffix in ('-wal','-shm','-journal'))
        lease_directory = workflow.maintenance.operation_lease_dir.resolve()
        pending,visited = [(owned,0)],0
        while pending:
            directory,depth = pending.pop()
            if depth>8:
                raise ValueError('Owned derivative discovery exceeded its bound.')
            for entry in directory.iterdir():
                visited += 1
                if visited>4096 or entry.is_symlink() or entry.is_junction():
                    raise ValueError('Unknown or redirected derivative owner.')
                if entry in roots.values() or entry==lease_directory or entry in allowed_files:
                    continue
                if entry.is_dir() and (any(root.is_relative_to(entry) for root in roots.values()) or database.is_relative_to(entry)):
                    pending.append((entry,depth+1))
                else:
                    raise ValueError('An unclassified derivative exists in the owned root.')
        observed,stack = [],[(name,target,0) for name,target in roots.items()]
        while stack:
            category,directory,depth = stack.pop()
            if depth>8 or len(observed)>4096:
                return {'status':'HOLD','reason':'copy_inventory_bound_exceeded','copyCount':None}
            for entry in directory.iterdir():
                if len(observed)>=4096:
                    return {'status':'HOLD','reason':'copy_inventory_bound_exceeded','copyCount':None}
                if entry.is_symlink() or entry.is_junction():
                    return {'status':'HOLD','reason':'redirected_or_unknown_copy_owner','copyCount':None}
                stat = entry.stat()
                observed.append({'category':category,'pathDigest':digest(str(entry.relative_to(owned))),
                    'device':stat.st_dev,'fileId':stat.st_ino,'size':stat.st_size,'modifiedNs':stat.st_mtime_ns})
                if entry.is_dir():
                    stack.append((category,entry,depth+1))
                elif not entry.is_file():
                    return {'status':'HOLD','reason':'unknown_copy_kind','copyCount':None}
        # Every entry in these separately classified owners is conservatively a
        # retained derivative, including opaque ZIP/backup/support formats.
        if observed:
            return {'status':'HOLD','reason':'external_category_retention_hold','copyCount':len(observed),
                'inventoryDigest':digest(observed),'scopeDigest':scope.expected_sha256,
                'retainedCategories':sorted({item['category'] for item in observed})}
        return {'status':'OWNED_KNOWN_ZERO_EXTERNAL_COPIES','copyCount':0,
            'inventoryDigest':digest([]),'scopeDigest':scope.expected_sha256,
            'ownershipEvidenceDigest':value['ownershipEvidenceDigest'],
            'primaryPhysicalRemanence':'NOT_CLAIMED_ERASED','unmanagedDerivativeDisposition':'HOLD'}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,PermissionError):
        return {'status':'HOLD','reason':'owner_inventory_unavailable_or_incomplete','copyCount':None}


class DataLifecycle:
    def __init__(self,portal):
        self.portal,self.workflow = portal,portal._workflow

    def _actor(self,session):
        return resolve_actor(session,self.portal._guard(),system_admin=True,require_team=False)

    def _policy(self,session,expected=None,*,runtime=True):
        validate_session(session)
        pointer = session.get(PolicyCurrent,1)
        row = session.get(Policy,pointer.revision) if pointer else None
        if row is None:
            raise WorkflowConflictError('Lifecycle policy is not configured; all categories remain on hold.')
        if expected is not None and integer(expected,1)!=pointer.revision:
            raise WorkflowConflictError('Lifecycle policy changed; review it again.')
        value = policy_document(decode(row.document))
        return pointer.revision,runtime_policy(value,os.environ,self.portal._guard()) if runtime else value

    def policy(self):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            validate_session(session)
            pointer = session.get(PolicyCurrent,1)
            if pointer is None:
                return {'policyRevision':0,'policy':None,'defaultDisposition':'HOLD'}
            revision,value = self._policy(session,runtime=False)
            return {'policyRevision':revision,'policy':value,'defaultDisposition':'HOLD'}

    def revision(self):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = self._actor(session)
            validate_session(session)
            return digest({'actor':actor.evidence(),
                'policy':[(row.id,row.revision) for row in session.scalars(select(PolicyCurrent))],
                'holds':sorted((row.hold_id,row.version) for row in session.scalars(select(HoldCurrent))),
                'disposals':sorted((row.command_id,raw_digest(row.document)) for row in session.scalars(select(Disposal)))})

    def cohorts(self,*,page=1):
        integer(page,1)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            validate_session(session)
            statement = select(AvailabilityResponseRevisionRecord.collection_id,AvailabilityResponseRevisionRecord.person_id,
                func.max(AvailabilityResponseRevisionRecord.revision).label('revision')).group_by(
                AvailabilityResponseRevisionRecord.collection_id,AvailabilityResponseRevisionRecord.person_id).subquery()
            total = session.scalar(select(func.count()).select_from(statement))
            pages = max(1,(total+19)//20)
            page = min(page,pages)
            selected = session.execute(select(statement,PersonRecord.name_zh).join(PersonRecord,
                PersonRecord.id==statement.c.person_id).order_by(statement.c.collection_id,statement.c.person_id)
                .offset((page-1)*20).limit(20)).mappings()
            items = [{'collectionId':row['collection_id'],'personId':row['person_id'],
                'responseRevision':row['revision'],'currentPersonName':row['name_zh']} for row in selected]
            return {'page':page,'pages':pages,'total':total,'items':items}

    def governance(self):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            validate_session(session)
            holds = []
            for pointer in session.scalars(select(HoldCurrent).order_by(HoldCurrent.hold_id)):
                row = session.get(Hold,(pointer.hold_id,pointer.version))
                value = decode(row.document)
                holds.append({name:value[name] for name in ('holdId','version','active','collectionId','personId','reason','policyRevision')})
            dispositions = list(session.scalars(select(Disposal).order_by(Disposal.created_at.desc(),Disposal.command_id).limit(20)))
            return {'holds':holds,'disposals':[{'commandId':row.command_id,'disposalDigest':raw_digest(row.document),
                'createdAt':row.created_at.isoformat(),'primaryContentDisposition':'LOGICALLY_ERASED','allCopiesPurged':False}
                for row in dispositions]}

    def save_policy(self,document,*,expected_revision,confirmed,command_id):
        command_id = normalize_command_id(command_id)
        integer(expected_revision)
        if confirmed is not True:
            raise ValueError('Explicitly confirm the classified lifecycle policy.')
        document = runtime_policy(document,os.environ,self.portal._guard())
        def authorize(session):
            self._actor(session)
            validate_session(session)
            runtime_policy(document,os.environ,self.portal._guard())
        def perform(session):
            actor = self._actor(session)
            pointer = session.get(PolicyCurrent,1)
            if (pointer.revision if pointer else 0)!=expected_revision:
                raise WorkflowConflictError('Lifecycle policy changed.')
            revision = expected_revision+1
            session.add(Policy(revision=revision,document=canonical(document),command_id=command_id,created_at=self.workflow._now()))
            session.flush()
            if pointer:
                pointer.revision = revision
            else:
                session.add(PolicyCurrent(id=1,revision=revision))
            record_event(session,self.workflow,command_id=command_id,actor=actor,target=actor.account,
                kind=POLICY_OPERATION,evidence={'policyRevision':revision,'policyDigest':digest(document)})
            return {'policyRevision':revision,'policyDigest':digest(document),'allCopiesPurged':False}
        return self.portal._observed_command(POLICY_OPERATION,command_id,
            {'document':document,'expectedRevision':expected_revision,'confirmed':True},perform,system_admin=True,
            authorize_before_claim=authorize,after_recorded=lambda session,receipt:_attest(session,receipt,command_id,POLICY_OPERATION))

    def change_hold(self,hold_id,*,active,expected_version,policy_revision,collection_id=None,person_id=None,
                    reason,confirmed,command_id):
        command_id = normalize_command_id(command_id)
        sha(hold_id);integer(expected_version)
        if type(active) is not bool or confirmed is not True:
            raise ValueError('Explicitly confirm this hold or release.')
        reason = text(reason)
        for value in (collection_id,person_id):
            if value is not None:
                text(value,64)
        request = {'holdId':hold_id,'active':active,'expectedVersion':expected_version,
            'policyRevision':policy_revision,'collectionId':collection_id,'personId':person_id,
            'reason':reason,'confirmed':True}
        def current_policy(session):
            revision,value = self._policy(session,policy_revision,runtime=False)
            environment = os.environ
            if (not active and value['context']=='local_synthetic'
                    and environment.get('SING_YIN_DATA_LIFECYCLE_CONTEXT','disabled')=='disabled'):
                # The explicit disabled-release exception belongs only to the
                # isolated synthetic policy and still requires synthetic identity.
                environment = {**environment,'SING_YIN_DATA_LIFECYCLE_CONTEXT':'local_synthetic'}
            return revision,runtime_policy(value,environment,self.portal._guard())
        def authorize(session):
            self._actor(session)
            validate_session(session)
            current_policy(session)
        def perform(session):
            actor = self._actor(session)
            pointer = session.get(HoldCurrent,hold_id)
            previous = session.get(Hold,(hold_id,pointer.version)) if pointer else None
            if (previous.version if previous else 0)!=expected_version:
                raise WorkflowConflictError('Lifecycle hold changed; review its current version.')
            if previous and any(decode(previous.document)[name]!=value for name,value in
                    (('collectionId',collection_id),('personId',person_id))):
                raise WorkflowConflictError('An existing hold cannot move to a different data owner.')
            if not previous and not active:
                raise ValueError('There is no hold to release.')
            revision,policy = current_policy(session)
            value = {'holdId':hold_id,'version':expected_version+1,'active':active,'collectionId':collection_id,
                'personId':person_id,'policyRevision':revision,'reason':reason,'request':request,
                'previousDigest':digest(decode(previous.document)) if previous else None}
            session.add(Hold(hold_id=hold_id,version=value['version'],active=active,document=canonical(value),
                command_id=command_id,created_at=self.workflow._now()))
            session.flush()
            if pointer:
                pointer.version = value['version']
            else:
                session.add(HoldCurrent(hold_id=hold_id,version=value['version']))
            record_event(session,self.workflow,command_id=command_id,actor=actor,target=actor.account,
                kind=HOLD_OPERATION,evidence={'holdId':hold_id,'holdDigest':digest(value)})
            return {'holdId':hold_id,'holdVersion':value['version'],'active':active,'holdDigest':digest(value)}
        return self.portal._observed_command(HOLD_OPERATION,command_id,request,perform,system_admin=True,
            authorize_before_claim=authorize,after_recorded=lambda session,receipt:_attest(session,receipt,command_id,HOLD_OPERATION))

    def _preview(self,session,collection_id,person_id,policy_revision):
        actor = self._actor(session)
        revision,policy = self._policy(session,policy_revision)
        connection = session.connection().connection.driver_connection
        from nicegui_app.persistence.availability_collections import collection_records_are_valid
        if not collection_records_are_valid(connection):
            raise WorkflowConflictError('Questionnaire/application evidence requires recovery review.')
        pointer = session.get(AvailabilityCollectionCurrentRecord,collection_id)
        collection = session.get(AvailabilityCollectionRevisionRecord,(collection_id,pointer.current_version)) if pointer else None
        responses = list(session.scalars(select(AvailabilityResponseRevisionRecord).where(
            AvailabilityResponseRevisionRecord.collection_id==collection_id,AvailabilityResponseRevisionRecord.person_id==person_id)
            .order_by(AvailabilityResponseRevisionRecord.revision).limit(101)))
        if collection is None or not responses:
            raise ValueError('Choose an exact existing questionnaire response cohort.')
        holds = []
        for current in session.scalars(select(HoldCurrent)):
            row = session.get(Hold,(current.hold_id,current.version))
            value = decode(row.document)
            if row.active and value['collectionId'] in (None,collection_id) and value['personId'] in (None,person_id):
                holds.append({'holdId':row.hold_id,'version':row.version})
        inventory = _inventory(self.workflow,policy)
        blockers = []
        if len(responses)>100:
            blockers.append('cohort_review_bound_exceeded')
        endpoint = due_endpoint(policy,collection.year_start)
        if endpoint is None:
            blockers.append('approved_academic_year_end_missing')
        elif not is_due(policy,collection.year_start,self.workflow._now()):
            blockers.append('three_academic_years_not_due')
        if collection.is_open:
            blockers.append('collection_still_open')
        if holds:
            blockers.append('current_retention_hold')
        if inventory['status']!='OWNED_KNOWN_ZERO_EXTERNAL_COPIES':
            blockers.append(inventory['reason'])
        if any(row.content_state=='erased' for row in responses):
            blockers.append('already_logically_erased')
        response_ids = {(row.collection_id,row.person_id,row.revision) for row in responses}
        applications = list(session.scalars(select(AvailabilityApplicationRecord).where(
            AvailabilityApplicationRecord.collection_id==collection_id,AvailabilityApplicationRecord.person_id==person_id)))
        resolutions = {row.resolution_of for row in applications if row.resolution_of}
        if any(row.status=='pending' and row.command_id not in resolutions for row in applications):
            blockers.append('unresolved_application')
        if any((row.collection_id,row.person_id,row.response_revision) not in response_ids for row in applications):
            blockers.append('unknown_captured_response_copy')
        observed = {'collectionId':collection_id,'personId':person_id,'collectionVersion':collection.version,
            'collectionYear':collection.year_start,
            'responseRevision':responses[-1].revision,'policyRevision':revision,'policyDigest':digest(policy),
            'dueAt':endpoint.isoformat() if endpoint else None,'holds':sorted(holds,key=lambda item:item['holdId']),
            'responseDigests':[digest(_data(AvailabilityResponseRevisionRecord,row)) for row in responses],
            'applicationDigests':sorted(digest(_data(AvailabilityApplicationRecord,row)) for row in applications),
            'inventory':inventory,'actorEvidence':actor.evidence(),'blockers':sorted(set(blockers))}
        return {**observed,'previewFingerprint':digest(observed),'canDispose':not blockers,
            'responseCount':len(responses),'retainedCategories':sorted(RETAINED_CATEGORIES),
            'primaryContentDisposition':'RETAINED','allCopiesPurged':False}

    def preview(self,collection_id,person_id,*,policy_revision):
        text(collection_id,64);text(person_id,64)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session,collection_id,person_id,policy_revision)

    def dispose(self,collection_id,person_id,*,expected_response_revision,policy_revision,preview_fingerprint,
                confirmed,command_id):
        command_id = normalize_command_id(command_id)
        integer(expected_response_revision,1);sha(preview_fingerprint)
        if confirmed is not True:
            raise ValueError('Explicitly confirm primary logical-content disposal and retained-proof limits.')
        request = {'collectionId':collection_id,'personId':person_id,'expectedResponseRevision':expected_response_revision,
            'policyRevision':policy_revision,'previewFingerprint':preview_fingerprint,'confirmed':True}
        def authorize(session):
            review = self._preview(session,collection_id,person_id,policy_revision)
            previous = session.get(OperationCommandRecord,command_id)
            if previous is not None and previous.status=='committed':
                # Existing claim owner still compares the exact original request
                # fingerprint. Never require an erased plaintext preview on replay.
                result = decode(previous.result_json)
                if result.get('actorEvidence')!=self._actor(session).evidence():
                    raise PermissionError('Original disposal belongs to a different or changed authority.')
                return
            if (not review['canDispose'] or review['responseRevision']!=expected_response_revision
                    or review['previewFingerprint']!=preview_fingerprint):
                raise WorkflowConflictError('Disposal preview changed or is held; review the current state.')
        def perform(session):
            authorize(session)
            actor = self._actor(session)
            review = self._preview(session,collection_id,person_id,policy_revision)
            response_rows = list(session.scalars(select(AvailabilityResponseRevisionRecord).where(
                AvailabilityResponseRevisionRecord.collection_id==collection_id,
                AvailabilityResponseRevisionRecord.person_id==person_id).order_by(AvailabilityResponseRevisionRecord.revision)))
            disposal = Disposal(command_id=command_id,document='{}',created_at=self.workflow._now())
            session.add(disposal)
            session.flush()  # FK owner exists before any content tombstone is flushed
            tombstones = {}
            for response in response_rows:
                original = _data(AvailabilityResponseRevisionRecord,response)
                command = session.get(OperationCommandRecord,response.command_id)
                applications = list(session.scalars(select(AvailabilityApplicationRecord).where(
                    AvailabilityApplicationRecord.collection_id==collection_id,AvailabilityApplicationRecord.person_id==person_id,
                    AvailabilityApplicationRecord.response_revision==response.revision)))
                document = {'schema':'service-weave.questionnaire-tombstone/1','key':key(original),
                    'responseCommand':response.command_id,'originalRowDigest':digest(original),
                    'originalIntentDigest':raw_digest(response.intent_evidence),
                    'originalCommandFingerprint':command.request_fingerprint,'originalReceiptDigest':raw_digest(command.result_json),
                    'minimumFieldsDigest':digest({name:value for name,value in original.items()
                        if name not in REDACTED_FIELDS|{'content_state'}}),'applications':[]}
                for application in applications:
                    value = _data(AvailabilityApplicationRecord,application)
                    applied_command = session.get(OperationCommandRecord,application.command_id)
                    evidence = {'commandId':application.command_id,'originalRowDigest':digest(value),
                        'originalIntentDigest':raw_digest(application.intent_evidence),
                        'retainedFieldsDigest':digest({name:item for name,item in value.items() if name!='intent_evidence'}),
                        'commandFingerprint':applied_command.request_fingerprint,
                        'receiptDigest':raw_digest(applied_command.result_json)}
                    if application.resolution_of is None:
                        application.intent_evidence = marker(command_id,document['originalIntentDigest'])
                    evidence['erasedRowDigest'] = digest(_data(AvailabilityApplicationRecord,application))
                    document['applications'].append(evidence)
                for name,value in erased_values(command_id,document['originalIntentDigest']).items():
                    setattr(response,name,value)
                document['erasedRowDigest'] = digest(_data(AvailabilityResponseRevisionRecord,response))
                tombstones[key(original)] = digest(document)
                session.add(Tombstone(collection_id=collection_id,person_id=person_id,response_revision=response.revision,
                    disposal_command_id=command_id,document=canonical(document)))
            manifest = {'schema':SCHEMA,'policyRevision':review['policyRevision'],'policyDigest':review['policyDigest'],
                'request':request,'inventory':review['inventory'],'holds':review['holds'],
                'collectionVersion':review['collectionVersion'],'dueAt':review['dueAt'],
                'collectionYear':review['collectionYear'],
                'tombstones':tombstones,'primaryContentDisposition':'LOGICALLY_ERASED',
                'retainedCategories':sorted(RETAINED_CATEGORIES),'allCopiesPurged':False}
            disposal.document = canonical(manifest)
            record_event(session,self.workflow,command_id=command_id,actor=actor,target=actor.account,
                kind=DISPOSE_OPERATION,evidence={'disposalDigest':digest(manifest),'primaryContentDisposition':'LOGICALLY_ERASED'})
            return {'collectionId':collection_id,'personId':person_id,'responseRevision':expected_response_revision,
                'disposalDigest':digest(manifest),'primaryContentDisposition':'LOGICALLY_ERASED',
                'retainedCategories':sorted(RETAINED_CATEGORIES),'allCopiesPurged':False}
        # Close ordinary application operations before final inventory/read/write.
        # Existing command owner still handles atomicity, outcomes, notifications
        # and each command's genuine v1/v2 backup policy without a new pipeline.
        try:
            with self.workflow.maintenance.maintenance('questionnaire_content_disposal'):
                return self.portal._observed_command(DISPOSE_OPERATION,command_id,request,perform,system_admin=True,
                    authorize_before_claim=authorize,after_recorded=lambda session,receipt:_attest(session,receipt,command_id,DISPOSE_OPERATION))
        except MaintenanceModeError as error:
            from nicegui_app.services.command_outcome import CommandOutcome
            wrapped = WorkflowMaintenanceError(str(error))
            wrapped._command_outcome = getattr(error,'_command_outcome',CommandOutcome('not_started'))
            raise wrapped from error
