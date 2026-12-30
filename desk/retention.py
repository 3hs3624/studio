"""보관과 파기 (C-35, ADR-078): records of the processes are kept for a number of years after they ended, then erased.

On the first day of a month the scheduled job lists the records whose time is over. Two people confirm the list; when the
waiting time after that is over the job erases the records one by one, each in a transaction of its own, so a run that
stops goes on where it was. Erasing removes what people wrote and the attached files. Number, status, classification,
dates and people of the record stay for the statistics. A record under 보존 지정 or one that was opened again is kept.

SCRUB names every text that is erased, KEEP every text of the same tables that stays; a test compares both with the
models, so a new column has to be put into one of them.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from . import services as s, tenancy
from .models import (ChangeHistory, ChangeRequest, DestructionBatch, DestructionItem, DownloadLog, IdempotencyRecord, Organization, PrivacyAccessEvent, Problem, Release, ReportRun, RetentionHold, StatusHistory, Tenant, Ticket)

GONE = '[파기됨]'
LABELS = {'SERVICE_REQUEST': '서비스 요청', 'INCIDENT': '장애', 'PROBLEM': '문제', 'CHANGE': '변경', 'RELEASE': '릴리스'}
BATCH_LABELS = {'LISTED': '확인 대기', 'CONFIRMED': '유예 중', 'DONE': '파기 완료', 'CANCELLED': '취소'}
ITEM_LABELS = {'PENDING': '대기', 'RUNNING': '처리 중', 'DONE': '파기함', 'KEPT': '제외'}
MAX_ITEMS = 5000

# model -> (how its rows are found from the record, the texts that are erased)
TICKET = {
    'Incident': ('ticket', ['pending_reason', 'resolution']), 'Comment': ('ticket', ['body']), 'StatusHistory': ('ticket', ['reason']), 'ServiceRequest': ('ticket', ['values']),
    'ApprovalDecision': ('approval__ticket', ['reason']),
    'RequestSurvey': ('ticket', ['comment']), 'TimelinessEvent': ('target__ticket', ['reason']), 'ChangeWorkOrder': ('ticket', ['title', 'instructions', 'result', 'follow_reason']),
    'IncidentBroadcast': ('ticket', ['message']), 'MajorIncident': ('ticket', ['reason', 'review']), 'IntakeMessage': ('ticket', ['sender', 'subject', 'note']),
    'RecommendationFeedback': ('ticket', ['target_label', 'reasons', 'note']), 'Notification': ('ticket', ['subject', 'body']),
}
# the workflow runs of a record of any kind, with the runs they started
RUN = {'ProcessRun': ('id', ['title', 'data', 'inputs']), 'ProcessTask': ('run', ['frames']), 'ProcessVote': ('task__run', ['reason']), 'ProcessEvent': ('run', ['details'])}
SEALED = ['input_cipher', 'response_cipher', 'mapped_cipher']  # of the calls these runs made to other systems (IntegrationJob)
CHANGE = {'ChangeApproval': ('change', ['reason']), 'ChangeWorkOrder': ('change', ['title', 'instructions', 'result', 'follow_reason']), 'ChangeCIUpdate': ('change', ['note'])}
RELEASE = {'ChangeWorkOrder': ('release', ['title', 'instructions', 'result', 'follow_reason'])}
ANY = {'ChangeHistory': ('object_id', ['reason']), 'RecordComment': ('object_id', ['body']), 'WorkAssignment': ('object_id', ['reason']), 'RecordReturn': ('object_id', ['reason', 'replaced']), 'RecordHold': ('object_id', ['note']),
       'RecordCorrection': ('object_id', ['before', 'after', 'reason', 'decision_reason']), 'Notification': ('object_id', ['subject', 'body']), 'PublishMessage': ('object_id', ['reason'])}
OWN = {'Ticket': ['title', 'description'], 'Problem': ['title', 'description', 'root_cause', 'workaround', 'resolution'],
       'ChangeRequest': ['title', 'description', 'implementation_plan', 'backout_plan', 'test_plan', 'outcome_notes', 'review_notes', 'conflict_override', 'emergency_reason', 'emergency_ref', 'start_report', 'freeze_override',
                         'cab_skip_reason', 'backout_reason'],
       'Release': ['name', 'description', 'test_notes', 'outcome_notes', 'review_notes']}
CHILDREN = {'SERVICE_REQUEST': TICKET, 'INCIDENT': TICKET, 'PROBLEM': {}, 'CHANGE': CHANGE, 'RELEASE': RELEASE}
# what stays, and why: settings that applied, counters and keys, records of another business (assets, purchasing, service levels)
KEEP = {'ServiceRequest': {'snapshot'}, 'SLAInstance': {'snapshot'}, 'TimelinessTarget': {'snapshot'}, 'TimelinessEvent': {'details'}, 'ProcessRun': {'graph', 'block_reason'}, 'IncidentBroadcast': {'group_ids', 'person_ids'},
        'Notification': {'link'}, 'IntakeMessage': {'external_id', 'alert_key'}, 'GroupwareApproval': {'external_id', 'last_error'}, 'ReworkCause': {'cause'}, 'RecommendationFeedback': {'target_id'},
        'ChangeCIUpdate': {'attribute', 'baseline', 'proposed'}, 'PublishMessage': {'action', 'object_key'}, 'SlaImprovement': {'plan', 'result'}, 'AssetCustody': {'issue_location', 'issue_reason', 'return_location', 'return_reason'},
        'AssetHistory': {'reason', 'before_data', 'after_data'}, 'PurchaseRequisition': {'reason'}, 'StockMovement': {'asset_ids', 'destination', 'reason'}, 'ProcessEvent': {'node_key'},
        'ProcessTask': {'child_ids', 'label', 'node_key', 'person_ids', 'represents', 'required_ids', 'selector'}, 'IntegrationJob': {'error_code', 'external_key'}, 'PipelineRun': {'external_url', 'last_error'}, 'SLAClockEvent': {'detail'},
        'ApprovalSeat': {'label'}, 'RetentionHold': {'reason', 'release_reason'}, 'DestructionItem': {'note'},
        # an approved deviation from the standard is a record of the settings, not of the change it belongs to (ADR-101)
        'StandardException': {'alternatives', 'applied_text', 'before_values', 'covers', 'environments', 'extension', 'origin', 'policy_key', 'policy_values', 'reason', 'references', 'result_note', 'risk', 'scope', 'standard_text', 'standards', 'test_result'}}
FACTS = {'number', 'integer', 'decimal', 'boolean', 'date', 'datetime', 'time', 'choice', 'code', 'month', 'year'}  # extension values of these types are statistics, not text


def _model(name):
    from django.apps import apps
    return apps.get_model('desk', name)


# ---------------------------------------------------------------- what is due

def _years_before(at, years):
    at = timezone.localtime(at)
    try: return at.replace(year=at.year - years)
    except ValueError: return at.replace(year=at.year - years, day=28)  # 29 February


def _records(organization, key):
    if key in ('SERVICE_REQUEST', 'INCIDENT'): return Ticket.objects.filter(organization=organization, type=key)
    return {'PROBLEM': Problem, 'CHANGE': ChangeRequest, 'RELEASE': Release}[key].objects.filter(organization=organization)


def _expired(organization, key, before):
    """(id, number, end) of the records that ended before a moment. The last end counts for one that was opened again."""
    from .my_work import FINAL
    rows = _records(organization, key).filter(status__in=FINAL[key], created_at__lt=before)
    if key in ('SERVICE_REQUEST', 'INCIDENT'): ends = StatusHistory.objects.filter(ticket_id__in=rows.values('id'), to_status__in=FINAL[key]).order_by().values_list('ticket_id')
    else: ends = ChangeHistory.objects.filter(organization=organization, object_key=key, object_id__in=rows.values('id'), to_status__in=FINAL[key]).order_by().values_list('object_id')
    last = dict(ends.annotate(last=Max('created_at')))
    return [(ident, number, last[ident]) for ident, number in rows.values_list('id', 'number') if ident in last and last[ident] < before]


def _left_out(organization):
    """Records under 보존 지정 and those erased or listed already."""
    held = RetentionHold.objects.filter(organization=organization, released_at__isnull=True).values_list('object_id', flat=True)
    listed = DestructionItem.objects.filter(organization=organization).filter(Q(status='DONE') | Q(batch__status__in=['LISTED', 'CONFIRMED'])).values_list('object_id', flat=True)
    return {*held, *listed}


def expired(organization, years, now=None):
    before, out = _years_before(now or timezone.now(), years), _left_out(organization)
    return [(key, *row) for key in LABELS for row in _expired(organization, key, before) if row[0] not in out]


def expired_count(organization, years): return len(expired(organization, years))


def _logs(organization, before):
    """The access logs are about people and belong to no customer: they go with the list of the default one."""
    if not _with_logs(organization): return []
    return [model.objects.filter(organization=organization, created_at__lt=before) for model in (PrivacyAccessEvent, DownloadLog)]


def _with_logs(organization): return tenancy.current() in (None, tenancy.default_id(organization.id))


def _logs_before(organization, given, now):
    """The security policy can ask for a longer time than this policy; the longer one counts."""
    from .security_policy import policy
    return min(_years_before(now, given['log_years']), now - timedelta(days=policy(organization, 'audit')['access_log_retention_days']))


def managers(organization):
    from .permissions import people_with
    return list(people_with(organization, 'retention.manage'))


# ---------------------------------------------------------------- the scheduled job (J-19)

def due(now=None):
    now = now or timezone.now()
    done = 0
    for tenant in Tenant.objects.filter(organization__active=True).select_related('organization'):  # each customer has a list of its own, by its own period
        with tenancy.only(tenant): done += _listed(tenant.organization, now) + _carried_out(tenant.organization, now)
    return done


def _on(organization):
    from .policies import values
    given = values(organization, 'record.retention')
    return given if given['use'] == 'ON' else None


def _listed(organization, now):
    """The list of this month, once; a month in which nothing is due has none."""
    month = timezone.localtime(now).date().replace(day=1)
    if not _on(organization) or DestructionBatch.objects.filter(organization=organization, month=month).exists(): return 0
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=organization.pk)
        given = _on(organization)
        if not given or DestructionBatch.objects.filter(organization=organization, month=month).exists(): return 0
        rows = sorted(expired(organization, given['years'], now), key=lambda r: r[3])[:MAX_ITEMS]
        logs_before = _logs_before(organization, given, now)
        logs = sum(q.count() for q in _logs(organization, logs_before))
        if not rows and not logs: return 0
        batch = DestructionBatch.objects.create(organization=organization, month=month, before=_years_before(now, given['years']), logs_before=logs_before, logs_listed=logs, grace_days=given['grace_days'])
        DestructionItem.objects.bulk_create([DestructionItem(organization=organization, batch=batch, object_key=key, object_id=ident, number=number, ended_at=end) for key, ident, number, end in rows], batch_size=500)
        _tell(batch, managers(organization), '파기 목록 확인', f'보관 기간이 끝난 건 {len(rows)}건과 접근 기록 {logs}건의 목록을 만들었습니다. 두 사람이 확인해야 파기합니다.')
        return 1


def _tell(batch, people, what, body):
    from .process_marks import inform
    inform(batch, people, what, body, f'/console/retention/{batch.id}')


def _carried_out(organization, now):
    done = 0
    for batch in DestructionBatch.objects.filter(organization=organization, status='CONFIRMED', run_after__lte=now):
        if not _on(organization): continue  # switched off in the meantime: the confirmed list waits
        failed = ''
        for ident in list(batch.items.filter(status='PENDING').values_list('id', flat=True)):
            try: done += _one(organization, ident, now)
            except Exception as exc:  # one record must not stop the others; the next run tries it again
                failed = f'{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ""}'[:300]
                DestructionItem.objects.filter(id=ident).update(note=failed[:200])
        if failed:
            DestructionBatch.objects.filter(id=batch.id).update(error=failed)
            continue
        done += _finished(batch, now)
    return done


def _one(organization, ident, now):
    from .my_work import FINAL
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=organization.pk)
        item = DestructionItem.objects.select_for_update().select_related('batch').get(id=ident)
        if item.status != 'PENDING': return 0
        obj = _records(organization, item.object_key).select_for_update().filter(id=item.object_id).first()
        why = ('기록이 없음' if obj is None else '보존 지정' if RetentionHold.objects.filter(object_id=item.object_id, released_at__isnull=True).exists()
               else '다시 진행 중' if obj.status not in FINAL[item.object_key] or not any(row[0] == obj.id for row in _ended_before(organization, item)) else '')
        if why:
            item.status, item.note = 'KEPT', why
            item.save()
            return 0
        item.status = 'RUNNING'; item.save()
        item.files = erase(item.object_key, obj)
        item.status, item.note, item.done_at = 'DONE', '', now
        item.save()
        return 1


def _ended_before(organization, item):
    """The record alone, when its last end is still before the limit of the list."""
    last = (StatusHistory.objects.filter(ticket_id=item.object_id) if item.object_key in ('SERVICE_REQUEST', 'INCIDENT') else ChangeHistory.objects.filter(object_key=item.object_key, object_id=item.object_id)).aggregate(last=Max('created_at'))['last']
    return [(item.object_id,)] if last and last < item.batch.before else []


def _finished(batch, now):
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=batch.organization_id)
        batch = DestructionBatch.objects.select_for_update().select_related('organization').get(id=batch.id)
        if batch.status != 'CONFIRMED': return 0
        batch.logs_running = True; batch.save()
        gone = sum(q.delete()[0] for q in _logs(batch.organization, batch.logs_before))
        # copies: answers kept for repeated commands and the rows of stored reports
        if _with_logs(batch.organization): IdempotencyRecord.objects.filter(organization=batch.organization, created_at__lt=batch.before).delete()
        ReportRun.objects.filter(organization=batch.organization, created_at__lt=batch.before).exclude(rows=[]).update(rows=[])
        batch.logs_running, batch.logs_done, batch.status, batch.done_at, batch.error = False, gone, 'DONE', now, ''
        batch.row_version += 1
        batch.save()
        count = batch.items.filter(status='DONE').count()
        s.record(batch.second_by, batch, 'DATA_DESTROYED', s.uuid.uuid4(), after={'records': count, 'files': sum(batch.items.values_list('files', flat=True)), 'logs': gone, 'first': str(batch.first_by_id), 'second': str(batch.second_by_id)})
        _tell(batch, managers(batch.organization), '파기 완료', f'건 {count}건과 접근 기록 {gone}건을 파기했습니다. 파기 기록은 목록 화면에 남습니다.')
        return gone


# ---------------------------------------------------------------- erasing one record

def _blank(rows, model, names):
    """Erases these columns of the rows; a text that was empty stays empty. Returns the ids of the rows."""
    ids = list(rows.values_list('pk', flat=True))
    for name in names if ids else []:
        field, found = model._meta.get_field(name), model.objects.filter(pk__in=ids)
        if field.get_internal_type() == 'JSONField': found.exclude(**{name: field.get_default() if field.has_default() else {}}).update(**{name: field.get_default() if field.has_default() else {}})
        else: found.exclude(**{name: ''}).update(**{name: GONE})
    return ids


def erase(key, obj):
    """Removes what was written about a record and its files. Only inside _one: the append-only tables refuse it otherwise."""
    from .models import AuditEvent
    ids = [obj.id]
    _blank(type(obj).objects.filter(id=obj.id), type(obj), OWN[type(obj).__name__])
    for name, (path, names) in CHILDREN[key].items():
        model = _model(name)
        ids += _blank(model.objects.filter(**{path: obj}), model, names)
    comments = _model('RecordComment')
    ids += _blank(comments.objects.filter(object_key='WORK_ORDER', object_id__in=ids), comments, ['body'])  # of the work orders that belong to it
    for name, (path, names) in ANY.items():
        model = _model(name)
        ids += _blank(model.objects.filter(**{path: obj.id}), model, names)
    seats = _model('ApprovalSeat')
    ids += _blank(seats.objects.filter(round__object_key=key, round__object_id=obj.id), seats, ['reason'])
    ids += _runs(key, obj)
    _values(key, obj)
    files = _files(key, obj)
    for n in range(0, len(ids), 500): AuditEvent.objects.filter(organization=obj.organization, entity_id__in=ids[n:n + 500]).update(before_data={}, after_data={})
    return files


def _runs(key, obj):
    from .models import IntegrationJob, ProcessRun
    from .integrations.transport import seal
    runs = list(ProcessRun.objects.filter(organization=obj.organization).filter(Q(object_key=key, object_id=obj.id) | (Q(ticket=obj) if isinstance(obj, Ticket) else Q(pk__in=[]))).values_list('id', flat=True))
    if not runs: return []
    runs += list(ProcessRun.objects.filter(root_run__in=runs).exclude(id__in=runs).values_list('id', flat=True))
    ids = [x for name, (path, names) in RUN.items() for x in _blank(_model(name).objects.filter(**{f'{path}__in': runs}), _model(name), names)]
    for name in SEALED: IntegrationJob.objects.filter(process_task__run__in=runs).exclude(**{name: ''}).update(**{name: seal({})})
    return ids


def _values(key, obj):
    from .models import ObjectExtension
    from .object_lists import reindex
    from .objects import attribute_field, attributes
    from .physical import write_object
    row = ObjectExtension.objects.filter(organization=obj.organization, object_key=key, object_id=obj.id).first()
    if not row: return
    types = {a.key: attribute_field(a)['type'] for a in attributes(obj.organization, key)}
    row.values = {k: v for k, v in row.values.items() if types.get(k) in FACTS}
    row.row_version += 1; row.save()
    write_object(obj.organization, key, obj.id, row.values)
    reindex(obj.organization, key, obj.id, row.values)


def _files(key, obj):
    """The attached documents of this record alone; one that another record uses too only loses the link."""
    from .models import Document, DocumentLink, DocumentVersion
    links = DocumentLink.objects.filter(organization=obj.organization, kind=key, object_id=obj.id)
    documents = list(links.values_list('document_id', flat=True))
    links.delete()
    gone = 0
    for d in Document.objects.filter(id__in=documents).exclude(id__in=DocumentLink.objects.filter(document_id__in=documents).values('document_id')):
        gone += DocumentVersion.objects.filter(document=d).update(content=b'', filename=GONE, note='', size=0)
        Document.objects.filter(id=d.id).update(title=GONE, description='', status='ARCHIVED', row_version=d.row_version + 1)
    return gone


# ---------------------------------------------------------------- commands

def authorize(p, op, target):
    from .permissions import require
    require(p, 'retention.manage')


def mutate(p, op, payload, request_id, target):
    return {'ret_hold': hold, 'ret_release': release, 'ret_confirm': confirm, 'ret_cancel': cancel}.get(op, _unknown)(p, payload, request_id, target)


def _unknown(p, payload, request_id, target): s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def hold(p, payload, request_id, target):
    s.check_fields(payload, ['number', 'reason'], ['number', 'reason'])
    number, reason = s.text(payload, 'number', 40), s.text(payload, 'reason', 1000)
    key, obj = next(((key, found) for key in LABELS if (found := _records(p.organization, key).filter(number__iexact=number).first())), (None, None))
    if not obj: s.fail('NOT_FOUND', '이 번호의 건을 찾을 수 없습니다. 번호를 확인하십시오.', 404)
    if DestructionItem.objects.filter(object_id=obj.id, status='DONE').exists(): s.fail('ALREADY_DESTROYED', '이미 파기한 건입니다.', 409)
    if RetentionHold.objects.filter(object_id=obj.id, released_at__isnull=True).exists(): s.fail('ALREADY_HELD', '이미 보존을 지정한 건입니다.', 409)
    row = RetentionHold.objects.create(organization=p.organization, object_key=key, object_id=obj.id, number=obj.number, reason=reason, created_by=p)
    s.record(p, row, 'RETENTION_HELD', request_id, after={'number': obj.number, 'reason': reason})
    return hold_data(row), 201


def release(p, payload, request_id, target):
    s.check_fields(payload, ['reason', 'expected_version'], ['reason', 'expected_version'])
    row = RetentionHold.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not row: s.fail('NOT_FOUND', '보존 지정을 찾을 수 없습니다.', 404)
    s.version(row, payload)
    if row.released_at: s.fail('INVALID_STATE', '이미 해제한 지정입니다.', 409)
    row.released_at, row.released_by, row.release_reason = timezone.now(), p, s.text(payload, 'reason', 1000)
    s.bump(row)
    s.record(p, row, 'RETENTION_RELEASED', request_id, after={'number': row.number, 'reason': row.release_reason})
    return hold_data(row), 200


def _batch(p, payload, target):
    batch = DestructionBatch.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not batch: s.fail('NOT_FOUND', '파기 목록을 찾을 수 없습니다.', 404)
    s.version(batch, payload)
    return batch


def confirm(p, payload, request_id, target):
    s.check_fields(payload, ['expected_version'], ['expected_version'])
    batch = _batch(p, payload, target)
    if batch.status != 'LISTED': s.fail('INVALID_STATE', '확인을 기다리는 목록이 아닙니다.', 409)
    now = timezone.now()
    if not batch.first_by_id: batch.first_by, batch.first_at = p, now
    elif batch.first_by_id == p.id: s.fail('SAME_PERSON', '두 번째 확인은 다른 사람이 해야 합니다.', 409)
    else: batch.second_by, batch.second_at, batch.status, batch.run_after = p, now, 'CONFIRMED', now + timedelta(days=batch.grace_days)
    s.bump(batch)
    s.record(p, batch, 'DESTRUCTION_CONFIRMED', request_id, after={'month': batch.month.isoformat(), 'step': 2 if batch.second_by_id else 1})
    if batch.second_by_id: _tell(batch, managers(p.organization), '파기 예정', f'두 사람이 확인했습니다. {timezone.localtime(batch.run_after):%Y-%m-%d}부터 파기합니다. 그 전에는 취소하거나 건마다 보존을 지정할 수 있습니다.')
    else: _tell(batch, [x for x in managers(p.organization) if x.id != p.id], '파기 두 번째 확인', '한 사람이 확인했습니다. 다른 사람이 한 번 더 확인해야 파기합니다.')
    return data(p, batch), 200


def cancel(p, payload, request_id, target):
    s.check_fields(payload, ['reason', 'expected_version'], ['reason', 'expected_version'])
    batch = _batch(p, payload, target)
    if batch.status not in ('LISTED', 'CONFIRMED') or batch.items.filter(status='DONE').exists(): s.fail('INVALID_STATE', '파기를 시작한 목록은 취소할 수 없습니다.', 409)
    batch.status, batch.cancel_reason = 'CANCELLED', s.text(payload, 'reason', 1000)
    s.bump(batch)
    s.record(p, batch, 'DESTRUCTION_CANCELLED', request_id, after={'reason': batch.cancel_reason})
    return data(p, batch), 200


# ---------------------------------------------------------------- screens

def hold_data(row):
    return dict(id=str(row.id), number=row.number, kind=LABELS[row.object_key], reason=row.reason, by=row.created_by.display_name, at=row.created_at.isoformat(), released_at=row.released_at.isoformat() if row.released_at else None,
                release_reason=row.release_reason, version=row.row_version)


def data(p, batch):
    from collections import Counter
    states, name, iso = Counter(batch.items.values_list('status', flat=True)), lambda x: x.display_name if x else None, lambda at: at.isoformat() if at else None
    kinds = Counter(batch.items.values_list('object_key', flat=True))
    return dict(id=str(batch.id), month=f'{batch.month:%Y-%m}', status=batch.status, status_label=BATCH_LABELS[batch.status], total=sum(states.values()), kinds=[dict(label=LABELS[k], count=kinds[k]) for k in LABELS if kinds[k]],
                done=states['DONE'], kept=states['KEPT'], pending=states['PENDING'], files=sum(batch.items.values_list('files', flat=True)), logs_listed=batch.logs_listed, logs_done=batch.logs_done, before=iso(batch.before), logs_before=iso(batch.logs_before),
                first_by=name(batch.first_by), first_at=iso(batch.first_at), second_by=name(batch.second_by), second_at=iso(batch.second_at), run_after=iso(batch.run_after), done_at=iso(batch.done_at), grace_days=batch.grace_days, run_day=f'{timezone.localtime(batch.run_after):%Y-%m-%d}' if batch.run_after else None,
                cancel_reason=batch.cancel_reason, error=batch.error, can_confirm=batch.status == 'LISTED' and batch.first_by_id != p.id, can_cancel=batch.status in ('LISTED', 'CONFIRMED') and not states['DONE'], version=batch.row_version)


def item_data(item):
    return dict(number=item.number, kind=LABELS[item.object_key], ended_at=item.ended_at.isoformat(), status=item.status, status_label=ITEM_LABELS[item.status], files=item.files, note=item.note)
