"""List columns, list filters and the record head that the process screens share (ADR-070, 목록·상세 화면).

The columns are offered in the application designer beside the attributes of the object: 단계, 진행, 등록자 and the columns
of each process (남은 시간, 처리 기한, 요청 항목, 관련 장애 수, 작업 순서). The product keeps its own default columns; the
standard package places the columns of the standard. A column is calculated only when a list shows it, and it follows the
data restrictions of the attribute it is read from.
"""
from django.db.models import Q
from django.utils import timezone

from .models import AuditEvent
from .people_names import full

KEYS = ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE', 'WORK_ORDER')
WORK_STAGES = {'OPEN': '배정', 'IN_PROGRESS': '수행', 'DONE': '종료', 'CANCELLED': '종료'}
MARKS = {'PENDING': '보류', 'RETURNED': '반려됨'}


# ---------------------------------------------------------------- 단계 · 진행

def stage_name(key, obj):
    if key == 'WORK_ORDER': return WORK_STAGES[obj.status]
    from .service_desk import STAGES, place, stage_names
    return stage_names(obj, key)[STAGES[key][place(key, obj.status)][0]]


def work_steps(p, obj, params):
    """지시 > 배정 > 수행 > 종료 of a work order; 지시 is complete as soon as the order is saved."""
    who = obj.assignee.display_name if obj.assignee_id else f'{obj.group.name} (담당자 미지정)'
    here = {'OPEN': 1, 'IN_PROGRESS': 2, 'DONE': 4, 'CANCELLED': 3}[obj.status]
    steps = [dict(code=code, label=label, state='done' if i < here else 'current' if i == here else 'todo') for i, (code, label) in enumerate((('ORDER', '지시'), ('ASSIGN', '배정'), ('PERFORM', '수행'), ('CLOSE', '종료')))]
    steps[0]['who'] = f'완료 · {obj.created_by.display_name}'
    if obj.status in ('OPEN', 'IN_PROGRESS'): steps[here]['who'] = f'진행 중 · {who}'
    if obj.status == 'CANCELLED':
        for step in steps[1:3]: step['state'] = 'done' if step['code'] == 'PERFORM' and obj.actual_start else 'todo'
        steps[3].update(state='stopped', hold='취소')
    if obj.status == 'DONE':
        steps[2]['who'] = f'완료 · {who}'
        steps[3].update(who='완료', **({'at': obj.actual_end.isoformat()} if obj.actual_end else {}))
    return dict(kind='steps', steps=steps, open_steps=[])


def waiting(key, obj):
    """Approved, and the planned start has not come yet."""
    return bool((key, obj.status) in (('CHANGE', 'SCHEDULED'), ('RELEASE', 'DEPLOYMENT')) and not obj.actual_start and obj.planned_start and obj.planned_start > timezone.now())


def progress(key, obj):
    """진행 중 or 완료, with the mark (보류, 반려됨, 재발 관찰, 예정 시작 전) or how the record ended (종료 구분)."""
    from . import process_marks as marks
    from .my_work import FINAL
    if obj.status in FINAL[key]:
        kind = marks.close_kind(key, obj)
        return '완료' if kind in ('', '완료') else f'완료 · {kind}'
    found = '' if key == 'WORK_ORDER' else marks.mark(key, obj) or ('예정 시작 전' if waiting(key, obj) else '')
    return f'진행 중 · {found}' if found else '진행 중'


# ---------------------------------------------------------------- times

def remaining(obj):
    """Time to the resolution target of an incident, by its own business calendar."""
    from .sla import summary
    found = summary(obj)
    if not found: return '-'
    goal = found['resolution']
    if goal['completed_at']: return '-'
    if goal['paused']: return f"멈춤 · {goal['remaining_text']} 남음"
    return f"{goal['over_text']} 초과" if goal['state'] == 'OVERDUE' else f"임박 · {goal['remaining_text']} 남음" if goal['state'] == 'AT_RISK' else f"{goal['remaining_text']} 남음"


def resolution_due(obj):
    from .sla import summary
    from .templatetags.desk_tags import local_time
    found = summary(obj)
    return local_time(found['resolution']['due_at']) if found and found['resolution']['due_at'] and not found['resolution']['completed_at'] else '-'


def request_due(obj):
    from .models import TimelinessTarget
    from .templatetags.desk_tags import local_time
    row = TimelinessTarget.objects.filter(ticket=obj).first()
    return local_time(row.due_at) if row and row.due_at else '-'


# ---------------------------------------------------------------- columns

def registered_at(value):
    from .templatetags.desk_tags import local_time
    return local_time(value)


def registrar(key, obj):
    if key == 'RELEASE':  # a release keeps its owner only; its first record says who registered it
        first = AuditEvent.objects.filter(entity_id=obj.id, action='RELEASE_CREATED').select_related('actor').first()
        return (first.actor if first else obj.owner).display_name
    found = obj.requested_by if key in ('INCIDENT', 'SERVICE_REQUEST', 'CHANGE') else obj.created_by
    return found.display_name


def columns(key):
    """column -> (label, value of (data, record), attribute whose restrictions apply)"""
    asked = 'requested_by' if key in ('INCIDENT', 'SERVICE_REQUEST', 'CHANGE') else 'owner' if key == 'RELEASE' else 'created_by'
    out = {'stage': ('단계', lambda d, o: stage_name(key, o), 'status'), 'progress': ('진행', lambda d, o: progress(key, o), 'status'),
           'registrar': ('등록자', lambda d, o: registrar(key, o), asked)}
    if key == 'INCIDENT': out['remaining'] = ('남은 시간', lambda d, o: remaining(o), 'status')
    if key == 'SERVICE_REQUEST':
        out['item'] = ('요청 항목', lambda d, o: d['catalog_name'], 'title')
        out['due'] = ('처리 기한', lambda d, o: request_due(o), 'status')
    if key == 'PROBLEM': out['incident_count'] = ('관련 장애 수', lambda d, o: o.incident_links.count(), 'number')
    if key == 'WORK_ORDER': out['position'] = ('순서', lambda d, o: d['position'], 'number')
    return out


# ---------------------------------------------------------------- filters

def filters(person, key):
    """보류·반려됨 and 담당 그룹, on the management and status lists."""
    from .models import Group
    from .process_status import _readable
    out = []
    if key != 'WORK_ORDER' and _readable(person, key, 'status'):
        values = [v for v in MARKS if v == 'RETURNED' or key in ('INCIDENT', 'SERVICE_REQUEST')]
        out.append(dict(param='mark', label='표시', values=values, apply=_marked(key), error='표시를 확인하십시오.', labels=MARKS.get))
    if key != 'RELEASE' and _readable(person, key, 'group'):
        names = {str(g.id): g.name for g in Group.objects.filter(organization=person.organization, active=True).order_by('name')}
        out.append(dict(param='group', label='담당 그룹', values=list(names), field='group_id', error='담당 그룹을 확인하십시오.', labels=names.get))
    return out


def _marked(key):
    def apply(p, qs, chosen):
        if chosen == 'PENDING': return qs.filter(status='PENDING')
        from .models import RecordReturn
        sent_back = RecordReturn.objects.filter(organization=p.organization, object_key=key, ended_at__isnull=True).values('object_id')
        return qs.filter(Q(status='RETURNED') | Q(id__in=sent_back))
    return apply


# ---------------------------------------------------------------- record

def facts(person, key, obj, hidden):
    """The line under the title of a record: 단계, 진행, 담당 and the time that is left."""
    from .service_desk import STAGES
    if key not in STAGES and key != 'WORK_ORDER' or 'status' in hidden: return []
    out = [('단계', stage_name(key, obj))]
    if key in KEYS:
        out.append(('진행', progress(key, obj)))
        owner = getattr(obj, 'owner' if key == 'RELEASE' else 'assignee', None)
        if not hidden & {'assignee', 'owner', 'group'}: out += [*([('담당 그룹', obj.group.name if obj.group_id else '미지정')] if hasattr(obj, 'group_id') else []), ('담당자', full(owner) if owner else '미지정')]
    from .my_work import FINAL
    if key in FINAL and obj.status not in FINAL[key]:
        if key == 'INCIDENT': out += [('해결 목표', remaining(obj)), ('기한', resolution_due(obj))]
        if key == 'SERVICE_REQUEST': out.append(('처리 기한', request_due(obj)))
    return [(k, v) for k, v in out if v not in ('', '-')]


def split_panel(key, obj, panel):
    """The attributes the workflow assigns to stages, apart from the 추가 정보 panel: ([(stage, pairs)] of the stages behind,
    whether the panel holds what the present stage asks for). Attributes already asked for are read-only from then on."""
    from . import stage_fields
    rules = stage_fields.rules(obj, key) if panel else {}
    if not rules: return [], False
    from .service_desk import codes, stage_names
    here = rules.get(stage_fields.stage_code(key, obj.status), {})
    names, behind = stage_names(obj, key), {}
    asked_at = {}
    for code in codes(key):
        for name, rule in rules.get(code, {}).items():
            if rule in ('REQUIRED', 'INPUT'): asked_at[name] = code  # the last stage that asks for it
        if code == stage_fields.stage_code(key, obj.status): break
    for f in panel['fields']:
        if here.get(f['key']) == 'READ' and f['key'] in asked_at and f['read_only']: behind.setdefault(asked_at[f['key']], []).append(f)
    moved = {f['key'] for rows in behind.values() for f in rows}
    panel['fields'] = [f for f in panel['fields'] if f['key'] not in moved]
    panel['groups'] = [g for g in (dict(g, fields=[f for f in g['fields'] if f['key'] not in moved]) for g in panel['groups']) if g['fields']]
    records = [dict(title=names[code], pairs=[(f['label'], _shown(f)) for f in behind[code]]) for code in codes(key) if code in behind]
    asks = any(here.get(f['key']) in ('REQUIRED', 'INPUT') for f in panel['fields'])
    return records, asks


def _shown(field):
    value = field['value']
    if value in ('', None): return '-'
    if field.get('display_value'): return field['display_value']
    if isinstance(value, bool): return '예' if value else '아니오'
    for c in field.get('choices') or []:
        if str(c.get('code')) == str(value): return str(c.get('label') or value).removeprefix(f'{value} · ')
    if field['type'] == 'datetime':
        from .templatetags.desk_tags import local_time
        return local_time(value)
    return value
