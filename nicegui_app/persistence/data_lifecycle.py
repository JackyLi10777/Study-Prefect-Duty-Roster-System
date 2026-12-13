"""Data-only lifecycle proofs and the existing staged-restore overlay.

Erasure never claims the original input can still be reconstructed. Its distinct
path requires the command/audit-attested disposal manifest and original digests;
ordinary retained questionnaire validation remains unchanged.
"""
from datetime import datetime
import sqlite3

from roster_core.command_identity import operation_fingerprint
from nicegui_app.data_lifecycle_contract import (SCHEMA,OPERATIONS,POLICY_OPERATION,HOLD_OPERATION,
    DISPOSE_OPERATION,REDACTED_FIELDS,canonical,decode,digest,raw_digest,integer,sha,
    policy_document,normalized_row,marker,is_due,due_endpoint)

TABLES = ('data_lifecycle_policy_revisions','data_lifecycle_policy_current',
    'data_lifecycle_hold_revisions','data_lifecycle_hold_current','data_lifecycle_disposals',
    'questionnaire_content_tombstones')


class _RestorePrefixAuthority:
    """Exact current anchors, bound to one staged candidate connection only.

    Security restoration may already have copied current lifecycle commands,
    while their governance rows/audits are still the candidate's older prefix.
    This is not a validator waiver: only that exact authority delta is admitted;
    the ordinary candidate prefix and final merged database remain fully checked.
    """
    def __init__(self, connection, frontier):
        self.connection = connection
        self.commands = {row['command_id']:normalized_row(row) for row in frontier['commands']}
        self.audits = {row['id']:normalized_row(row) for row in frontier['audits']}
        if len(self.commands)!=len(frontier['commands']) or len(self.audits)!=len(frontier['audits']):
            raise ValueError('Duplicate current restore authority anchor.')
        grouped = {}
        for row in self.audits.values():
            command = self.commands.get(row['command_id'])
            if command is None or row['event_type']!=command['operation_type']:
                raise ValueError('Current restore audit is outside lifecycle authority.')
            grouped.setdefault(row['command_id'],[]).append(row)
        if (set(grouped)!=set(self.commands) or any(len(value)!=1 for value in grouped.values())
                or any(row['operation_type'] not in OPERATIONS or row['status']!='committed' for row in self.commands.values())):
            raise ValueError('Current lifecycle restore authority is incomplete.')

    def additional_anchors(self, connection, covered):
        if connection is not self.connection:
            raise ValueError('Restore prefix proof belongs to another candidate.')
        existing = set().union(*covered.values())
        extra = {operation:set() for operation in OPERATIONS}
        for row in rows(connection,'SELECT * FROM operation_commands WHERE operation_type IN (?,?,?)',tuple(sorted(OPERATIONS))):
            if row['command_id'] in existing:
                continue
            if normalized_row(row)!=self.commands.get(row['command_id']):
                raise ValueError('Staged lifecycle command is outside exact current authority.')
            extra[row['operation_type']].add(row['command_id'])
        allowed = set().union(*extra.values())
        audits = set()
        for row in rows(connection,'SELECT * FROM audit_events WHERE event_type IN (?,?,?)',tuple(sorted(OPERATIONS))):
            if row['command_id'] in existing:
                continue
            if row['command_id'] not in allowed or normalized_row(row)!=self.audits.get(row['id']):
                raise ValueError('Staged lifecycle audit is outside exact current authority.')
            audits.add(row['command_id'])
        return extra,audits


def rows(connection,query,parameters=()):
    cursor = connection.execute(query,parameters)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names,item)) for item in cursor]


def key(row):
    return digest([row['collection_id'],row['person_id'],row.get('response_revision',row.get('revision'))])


def erased_values(disposal_command,intent_digest):
    # Old columns retain codec-compatible placeholders only. content_state and
    # the mandatory tombstone prevent them being interpreted as an actual answer.
    return {'content_state':'erased','name_snapshot':'','class_snapshot':'',
        'answer_kind':'none_available','weekday_mask':0,'explanation':'','first_ever':0,
        'intent_evidence':marker(disposal_command,intent_digest)}


def command_proof(connection,command,operation):
    found = rows(connection,'SELECT * FROM operation_commands WHERE command_id=?',(command,))
    audits = rows(connection,'SELECT * FROM audit_events WHERE command_id=? AND event_type=?',(command,operation))
    if len(found)!=1 or len(audits)!=1:
        raise ValueError('Lifecycle command/audit anchor is missing.')
    row,audit = found[0],audits[0]
    result = decode(row['result_json'])
    metadata = decode(audit['metadata_json'])
    actor = result.get('actorEvidence')
    if (row['status']!='committed' or row['operation_type']!=operation
            or type(result) is not dict or canonical(result)!=row['result_json']
            or metadata!={'commandId':command,'receiptDigest':raw_digest(row['result_json'])}
            or audit['actor_mode']!='member' or not audit['actor_subject']
            or type(actor) is not dict or not actor.get('accountId') or not actor.get('identityId')
            or type(actor.get('globalGrantVersion')) is not int or actor['globalGrantVersion']<1):
        raise ValueError('Lifecycle authority receipt is not attested.')
    return row,result,audit['actor_subject']


def _request_matches(command,operation,request,subject):
    if operation_fingerprint(operation,{**request,'actor':subject})!=command['request_fingerprint']:
        raise ValueError('Lifecycle request differs from its immutable command.')


def response_proof(connection,response,*,frontier_validated=False):
    """Strict distinct proof for one erased row; never a generic skip switch."""
    if not frontier_validated:
        validate_lifecycle_storage(connection,verify_erased=False)
    tombstones = rows(connection,'SELECT * FROM questionnaire_content_tombstones '
        'WHERE collection_id=? AND person_id=? AND response_revision=?',
        (response['collection_id'],response['person_id'],response['revision']))
    if len(tombstones)!=1 or response.get('content_state','retained')!='erased':
        raise ValueError('Erased questionnaire has no unique disposal tombstone.')
    tombstone = tombstones[0]
    document = decode(tombstone['document'])
    disposals = rows(connection,'SELECT * FROM data_lifecycle_disposals WHERE command_id=?',
        (tombstone['disposal_command_id'],))
    if len(disposals)!=1:
        raise ValueError('Disposal manifest is missing.')
    manifest = decode(disposals[0]['document'])
    _,receipt,_ = command_proof(connection,tombstone['disposal_command_id'],DISPOSE_OPERATION)
    if (canonical(document)!=tombstone['document'] or canonical(manifest)!=disposals[0]['document']
            or document.get('schema')!='service-weave.questionnaire-tombstone/1'
            or document.get('key')!=key(response) or document.get('responseCommand')!=response['command_id']
            or manifest.get('tombstones',{}).get(key(response))!=digest(document)
            or manifest.get('request',{}).get('collectionId')!=response['collection_id']
            or manifest['request'].get('personId')!=response['person_id']
            or receipt.get('disposalDigest')!=digest(manifest)
            or manifest.get('primaryContentDisposition')!='LOGICALLY_ERASED'
            or manifest.get('allCopiesPurged') is not False
            or manifest.get('inventory',{}).get('status')!='OWNED_KNOWN_ZERO_EXTERNAL_COPIES'
            or manifest['inventory'].get('copyCount')!=0):
        raise ValueError('Disposal/tombstone receipt association differs.')
    for field in ('originalRowDigest','originalIntentDigest','originalCommandFingerprint',
                  'originalReceiptDigest','erasedRowDigest','minimumFieldsDigest'):
        sha(document[field])
    if (digest(normalized_row(response))!=document['erasedRowDigest']
            or digest({name:value for name,value in normalized_row(response).items()
                if name not in REDACTED_FIELDS|{'content_state'}})!=document['minimumFieldsDigest']
            or any(response[name]!=value for name,value in erased_values(tombstone['disposal_command_id'],document['originalIntentDigest']).items())):
        raise ValueError('Erased primary content or retained identity metadata differs.')
    command = rows(connection,'SELECT * FROM operation_commands WHERE command_id=?',(response['command_id'],))
    if (len(command)!=1 or command[0]['status']!='committed'
            or command[0]['operation_type']!='availability_response_submitted'
            or command[0]['request_fingerprint']!=document['originalCommandFingerprint']
            or raw_digest(command[0]['result_json'])!=document['originalReceiptDigest']):
        raise ValueError('Original response command evidence was rewritten.')
    applications = rows(connection,'SELECT * FROM availability_applications WHERE collection_id=? AND person_id=? AND response_revision=?',
        (response['collection_id'],response['person_id'],response['revision']))
    expected = {item['commandId']:item for item in document['applications']}
    if len(expected)!=len(document['applications']) or set(expected)!={item['command_id'] for item in applications}:
        raise ValueError('Disposed captured-application set differs.')
    for application in applications:
        item = expected[application['command_id']]
        original = rows(connection,'SELECT * FROM operation_commands WHERE command_id=?',(application['command_id'],))
        if (len(original)!=1 or original[0]['status']!='committed'
                or original[0]['request_fingerprint']!=item['commandFingerprint']
                or raw_digest(original[0]['result_json'])!=item['receiptDigest']
                or digest(normalized_row(application))!=item['erasedRowDigest']
                or digest({name:value for name,value in normalized_row(application).items()
                    if name!='intent_evidence'})!=item['retainedFieldsDigest']):
            raise ValueError('Retained application/proof or original command differs.')
        if application['resolution_of'] is None and application['intent_evidence']!=response['intent_evidence']:
            raise ValueError('Captured response intent was not erased in every database owner.')
    return document


def validate_lifecycle_storage(connection,*,verify_erased=True,_restore_prefix=None):
    for table in TABLES:
        if connection.execute('PRAGMA foreign_key_check('+table+')').fetchone():
            raise ValueError('Lifecycle foreign-key evidence differs.')
    covered = {operation:set() for operation in OPERATIONS}
    policies = {}
    for row in rows(connection,'SELECT * FROM data_lifecycle_policy_revisions ORDER BY revision'):
        revision = integer(row['revision'],1)
        value = policy_document(decode(row['document']))
        command,receipt,subject = command_proof(connection,row['command_id'],POLICY_OPERATION)
        if revision!=len(policies)+1 or canonical(value)!=row['document'] or receipt.get('policyRevision')!=revision or receipt.get('policyDigest')!=digest(value):
            raise ValueError('Lifecycle policy history differs.')
        _request_matches(command,POLICY_OPERATION,{'document':value,'expectedRevision':revision-1,'confirmed':True},subject)
        policies[revision] = value
        covered[POLICY_OPERATION].add(row['command_id'])
    if [tuple(item) for item in connection.execute('SELECT id,revision FROM data_lifecycle_policy_current')]!=([(1,len(policies))] if policies else []):
        raise ValueError('Lifecycle policy pointer differs.')
    holds = {}
    for row in rows(connection,'SELECT * FROM data_lifecycle_hold_revisions ORDER BY hold_id,version'):
        value = decode(row['document'])
        prior = holds.get(row['hold_id'])
        command,receipt,subject = command_proof(connection,row['command_id'],HOLD_OPERATION)
        if (canonical(value)!=row['document'] or row['version']!=(prior['version']+1 if prior else 1)
                or value.get('holdId')!=row['hold_id'] or value.get('version')!=row['version']
                or value.get('active') is not bool(row['active']) or value.get('previousDigest')!=(digest(prior) if prior else None)
                or receipt.get('holdDigest')!=digest(value) or value.get('policyRevision') not in policies):
            raise ValueError('Lifecycle hold chain differs.')
        _request_matches(command,HOLD_OPERATION,value['request'],subject)
        holds[row['hold_id']] = value
        covered[HOLD_OPERATION].add(row['command_id'])
    if dict(connection.execute('SELECT hold_id,version FROM data_lifecycle_hold_current'))!={identity:value['version'] for identity,value in holds.items()}:
        raise ValueError('Lifecycle hold pointer differs.')
    expected_tombstones = {}
    for row in rows(connection,'SELECT * FROM data_lifecycle_disposals'):
        manifest = decode(row['document'])
        command,receipt,subject = command_proof(connection,row['command_id'],DISPOSE_OPERATION)
        policy = policies.get(manifest.get('policyRevision'))
        if (policy is None or policy['context']!='local_synthetic' or canonical(manifest)!=row['document'] or manifest.get('schema')!=SCHEMA
                or manifest.get('policyDigest')!=digest(policy) or receipt.get('disposalDigest')!=digest(manifest)
                or manifest.get('allCopiesPurged') is not False or manifest.get('primaryContentDisposition')!='LOGICALLY_ERASED'
                or manifest.get('retainedCategories')!=sorted(policy['categories'].keys()-{
                    'questionnaire_answers','questionnaire_explanations','questionnaire_revisions','captured_intents'})
                or not manifest.get('tombstones') or manifest.get('inventory',{}).get('copyCount')!=0
                or manifest['inventory'].get('status')!='OWNED_KNOWN_ZERO_EXTERNAL_COPIES'
                or manifest.get('holds')!=[] or not is_due(policy,manifest.get('collectionYear'),datetime.fromisoformat(row['created_at']))
                or manifest.get('dueAt')!=due_endpoint(policy,manifest['collectionYear']).isoformat()):
            raise ValueError('Lifecycle disposal policy/inventory attestation differs.')
        _request_matches(command,DISPOSE_OPERATION,manifest['request'],subject)
        cohort = rows(connection,'SELECT * FROM availability_response_revisions WHERE collection_id=? AND person_id=?',
            (manifest['request']['collectionId'],manifest['request']['personId']))
        if {key(item) for item in cohort}!=set(manifest['tombstones']) or any(item.get('content_state')!='erased' for item in cohort):
            raise ValueError('Disposal omitted a revision/captured-response cohort.')
        for identity,value in manifest['tombstones'].items():
            if identity in expected_tombstones:
                raise ValueError('Questionnaire content cannot be disposed twice.')
            sha(identity);sha(value)
            expected_tombstones[identity] = row['command_id'],value
        covered[DISPOSE_OPERATION].add(row['command_id'])
    observed = {}
    for row in rows(connection,'SELECT * FROM questionnaire_content_tombstones'):
        identity = key(row)
        observed[identity] = row['disposal_command_id'],raw_digest(row['document'])
        # digest(document) equals raw_digest for canonical JSON, by contract.
        if verify_erased:
            response = rows(connection,'SELECT * FROM availability_response_revisions WHERE collection_id=? AND person_id=? AND revision=?',
                (row['collection_id'],row['person_id'],row['response_revision']))
            if len(response)!=1:
                raise ValueError('Disposed response identity is missing.')
            response_proof(connection,response[0],frontier_validated=True)
    if observed!=expected_tombstones:
        raise ValueError('Disposal manifests and content tombstones are incomplete.')
    actual = {operation:set() for operation in OPERATIONS}
    for command,operation in connection.execute('SELECT command_id,operation_type FROM operation_commands WHERE status=\'committed\' AND operation_type IN (?,?,?)',tuple(sorted(OPERATIONS))):
        actual[operation].add(command)
    expected = covered
    expected_audits = set().union(*covered.values())
    if _restore_prefix is not None:
        if type(_restore_prefix) is not _RestorePrefixAuthority:
            raise ValueError('Only an exact staged restore-prefix authority is supported.')
        additional,additional_audits = _restore_prefix.additional_anchors(connection,covered)
        expected = {operation:covered[operation]|additional[operation] for operation in OPERATIONS}
        expected_audits |= additional_audits
    if actual!=expected:
        raise ValueError('Committed lifecycle command anchors are missing or orphaned.')
    audits = {command for command, in connection.execute('SELECT command_id FROM audit_events WHERE event_type IN (?,?,?)',tuple(sorted(OPERATIONS)))}
    if audits!=expected_audits:
        raise ValueError('Lifecycle command/audit coverage differs.')


def lifecycle_storage_is_valid(connection):
    try:
        validate_lifecycle_storage(connection)
        return True
    except (sqlite3.Error,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return False


def validate_session(session):
    session.flush()
    validate_lifecycle_storage(session.connection().connection.driver_connection)


def capture_frontier(session):
    validate_session(session)
    connection = session.connection().connection.driver_connection
    statements = {
        'data_lifecycle_policy_revisions': 'SELECT * FROM data_lifecycle_policy_revisions',
        'data_lifecycle_policy_current': 'SELECT * FROM data_lifecycle_policy_current',
        'data_lifecycle_hold_revisions': 'SELECT * FROM data_lifecycle_hold_revisions',
        'data_lifecycle_hold_current': 'SELECT * FROM data_lifecycle_hold_current',
        'data_lifecycle_disposals': 'SELECT * FROM data_lifecycle_disposals',
        'questionnaire_content_tombstones': 'SELECT * FROM questionnaire_content_tombstones',
    }
    tables = {table:rows(connection,statements[table]) for table in TABLES}
    operations = tuple(sorted(OPERATIONS))
    commands = rows(connection,'SELECT * FROM operation_commands WHERE status=\'committed\' AND operation_type IN (?,?,?)',operations)
    identities = {row['command_id'] for row in commands}
    audits = rows(connection,'SELECT * FROM audit_events WHERE event_type IN (?,?,?)',operations)
    backups = [row for row in rows(connection,'SELECT * FROM backup_obligations') if row['command_id'] in identities]
    from nicegui_app.persistence.backup_policy import validate_backup_frontier
    validate_backup_frontier(commands,backups)
    return {'schema':SCHEMA,'tables':tables,'commands':commands,'audits':audits,'commandBackups':backups}


def preserve_frontier(session,frontier):
    """Only the staged restore owner calls this under its existing maintenance."""
    from sqlalchemy import select
    from nicegui_app.persistence.models import OperationCommandRecord,AuditEventRecord,BackupObligationRecord,AvailabilityResponseRevisionRecord,AvailabilityApplicationRecord
    from nicegui_app.persistence.data_lifecycle_models import (DataLifecyclePolicyRecord,DataLifecyclePolicyCurrentRecord,
        DataLifecycleHoldRecord,DataLifecycleHoldCurrentRecord,DataLifecycleDisposalRecord,QuestionnaireContentTombstoneRecord)
    if type(frontier) is not dict or set(frontier)!={'schema','tables','commands','audits','commandBackups'} or frontier['schema']!=SCHEMA or set(frontier['tables'])!=set(TABLES):
        raise ValueError('Current disposal authority is missing; restore remains closed.')
    connection = session.connection().connection.driver_connection
    models = (DataLifecyclePolicyRecord,DataLifecyclePolicyCurrentRecord,DataLifecycleHoldRecord,
        DataLifecycleHoldCurrentRecord,DataLifecycleDisposalRecord,QuestionnaireContentTombstoneRecord)
    from nicegui_app.persistence.backup_policy import validate_backup_frontier
    validate_backup_frontier(frontier['commands'],frontier['commandBackups'])
    validate_lifecycle_storage(connection,_restore_prefix=_RestorePrefixAuthority(connection,frontier))
    # Candidate governance must be an exact prefix; stronger/divergent authority
    # is never downgraded to the captured source frontier.
    for model in models:
        source = {tuple(row[column.name] for column in model.__table__.primary_key):row
            for row in frontier['tables'][model.__tablename__]}
        if len(source)!=len(frontier['tables'][model.__tablename__]):
            raise ValueError('Duplicate current lifecycle governance authority.')
        for previous in session.scalars(select(model)):
            value = {column.name:getattr(previous,column.name) for column in model.__table__.columns}
            identity = tuple(value[column.name] for column in model.__table__.primary_key)
            current = source.get(identity)
            if model in (DataLifecyclePolicyCurrentRecord,DataLifecycleHoldCurrentRecord):
                if current is None or value.get('revision',value.get('version'))>current.get('revision',current.get('version')):
                    raise ValueError('Restored lifecycle pointer exceeds current authority.')
            elif current is None or normalized_row(value)!=normalized_row(current):
                raise ValueError('Restored lifecycle history diverges from current authority.')
    for row in frontier['commands']:
        existing = session.get(OperationCommandRecord,row['command_id'])
        if existing is not None and any(getattr(existing,name)!=row[name] for name in ('operation_type','request_fingerprint','result_json','status','backup_policy_version')):
            raise ValueError('Lifecycle command conflicts with restored history.')
        values = {**row,'created_at':datetime.fromisoformat(row['created_at']),
            'completed_at':datetime.fromisoformat(row['completed_at']) if row['completed_at'] else None}
        session.merge(OperationCommandRecord(**values))
    session.flush()
    for row in frontier['audits']:
        previous = session.get(AuditEventRecord,row['id'])
        if previous is not None and normalized_row({column.name:getattr(previous,column.name) for column in AuditEventRecord.__table__.columns})!=normalized_row(row):
            raise ValueError('Lifecycle audit identity conflicts with candidate history.')
        session.merge(AuditEventRecord(**{**row,'occurred_at':datetime.fromisoformat(row['occurred_at'])}))
    # Policies/holds/disposal manifest precede their content-only tombstones.
    for model in models[:-1]:
        for row in frontier['tables'][model.__tablename__]:
            values = {**row}
            if 'created_at' in values:
                values['created_at'] = datetime.fromisoformat(values['created_at'])
            session.merge(model(**values))
        session.flush()
    cohorts = {}
    for row in frontier['tables']['questionnaire_content_tombstones']:
        cohorts.setdefault((row['collection_id'],row['person_id']),set()).add(row['response_revision'])
        document = decode(row['document'])
        response = session.get(AvailabilityResponseRevisionRecord,(row['collection_id'],row['person_id'],row['response_revision']))
        if response is None:
            raise ValueError('Backup predates disposed response; business facts cannot be reconstructed.')
        current = normalized_row({column.name:getattr(response,column.name) for column in response.__table__.columns})
        expected = document['erasedRowDigest'] if current['content_state']=='erased' else document['originalRowDigest']
        if digest(current)!=expected:
            raise ValueError('Restored response differs from its attested original/erased content.')
        applications = list(session.scalars(select(AvailabilityApplicationRecord).where(
            AvailabilityApplicationRecord.collection_id==row['collection_id'],AvailabilityApplicationRecord.person_id==row['person_id'],
            AvailabilityApplicationRecord.response_revision==row['response_revision'])))
        expected_apps = {item['commandId']:item for item in document['applications']}
        if {item.command_id for item in applications}!=set(expected_apps):
            raise ValueError('Restored captured-response copy set differs.')
        for application in applications:
            value = normalized_row({column.name:getattr(application,column.name) for column in application.__table__.columns})
            proof = expected_apps[application.command_id]
            if digest(value) not in (proof['originalRowDigest'],proof['erasedRowDigest']):
                raise ValueError('Restored application copy diverges from disposal proof.')
            if application.resolution_of is None:
                application.intent_evidence = marker(row['disposal_command_id'],document['originalIntentDigest'])
        for name,value in erased_values(row['disposal_command_id'],document['originalIntentDigest']).items():
            setattr(response,name,value)
        session.merge(QuestionnaireContentTombstoneRecord(**row))
    for (collection,person),expected in cohorts.items():
        observed = {revision for revision, in connection.execute('SELECT revision FROM availability_response_revisions WHERE collection_id=? AND person_id=?',(collection,person))}
        if observed!=expected:
            raise ValueError('Candidate contains an unattested response revision in a disposed cohort.')
        state = connection.execute('SELECT r.is_open FROM availability_collection_current c JOIN availability_collection_revisions r ON r.collection_id=c.collection_id AND r.version=c.current_version WHERE c.collection_id=?',(collection,)).fetchone()
        if state is None or state[0]:
            raise ValueError('A disposed questionnaire cannot be restored open.')
    for row in frontier['commandBackups']:
        previous = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id==row['command_id']))
        values = {name:value for name,value in row.items() if name!='id'}
        for name in ('created_at','completed_at'):
            if values[name] is not None:
                values[name] = datetime.fromisoformat(values[name])
        if previous is None:
            session.add(BackupObligationRecord(**values))
        else:
            for name,value in values.items():
                setattr(previous,name,value)
    session.flush()
    validate_lifecycle_storage(connection)
