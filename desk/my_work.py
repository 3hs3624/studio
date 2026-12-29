"""할 일: one person's work across the process objects (ADR-062).

Four pages share the readers below: todo (assigned to me, to my work groups' queues, or to someone I stand in for),
approvals, my requests and the work I handle. They only narrow what each object's own query already lets the reader
see; every source also needs its menu, so a role without the menu gets no rows and no count from it.

FINAL is also the one definition of "in progress" for the process status lists (OO 현황): everything that is not closed
or cancelled. A fulfilled request waits for the requester's confirmation, so it is still in progress for the process, but it is
no longer something its assignee has to do (AWAITING, left out of 내 할 일).
"""
from urllib.parse import urlencode

from django.db.models import Exists, OuterRef, Q

from django.utils import timezone

from . import services as s
from .menu_access import path_allowed

FINAL = {
    'INCIDENT': ('CLOSED', 'CANCELLED', 'TRANSFERRED'),
    'SERVICE_REQUEST': ('CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED'),
    'PROBLEM': ('CLOSED', 'CANCELLED'),
    'CHANGE': ('CLOSED', 'REJECTED', 'CANCELLED'),
    'RELEASE': ('CLOSED', 'CANCELLED'),
    'WORK_ORDER': ('DONE', 'CANCELLED'),
}
AWAITING = {'SERVICE_REQUEST': 'FULFILLED'}
OPEN_TITLES = {'INCIDENT': '장애 현황', 'SERVICE_REQUEST': '서비스요청 현황', 'PROBLEM': '문제 현황', 'CHANGE': '변경 현황',
               'WORK_ORDER': '작업 현황'}
LABELS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스요청', 'PROBLEM': '문제', 'CHANGE': '변경', 'RELEASE': '릴리스', 'WORK_ORDER': '작업지시', 'KNOWLEDGE': '지식', 'SLA_CONTRACT': 'SLA 계약', 'SLA_EVALUATION': 'SLA 월 평가',
          'WORKFLOW': '워크플로우'}
PAGE = 25


def in_progress(key, qs):
    return qs.exclude(status__in=FINAL[key])


def _sources(p):
    """(object key, visible query, detail base, owner field) of every process object whose menu the person has."""
    from . import change_control as cc, change_work as cw
    from .catalog import request_query
    out = []
    if path_allowed(p, '/portal/incidents'):
        base = '/work/incidents' if path_allowed(p, '/work/incidents') else '/portal/incidents'
        out.append(('INCIDENT', (s.ticket_query(p, True) | s.ticket_query(p, False)).distinct(), base, 'assignee'))
    if path_allowed(p, '/portal/requests'): out.append(('SERVICE_REQUEST', request_query(p), '/portal/requests', 'assignee'))
    if path_allowed(p, '/work/problems'): out.append(('PROBLEM', cc.problem_query(p), '/work/problems', 'assignee'))
    if path_allowed(p, '/work/changes'): out.append(('CHANGE', cc.change_query(p), '/work/changes', 'assignee'))
    if path_allowed(p, '/work/change-tasks'): out.append(('WORK_ORDER', cw.work_query(p), '/work/change-tasks', 'assignee'))
    if path_allowed(p, '/work/releases'): out.append(('RELEASE', cc.release_query(p), '/work/releases', 'owner'))
    return out


def _record(p, key, base, step=None):
    def row(obj):
        from .app_runtime import status_labels
        from .contacts import shown as shown_to
        from .objects import hidden_keys
        hidden = hidden_keys(p, key, obj)
        owner = getattr(obj, {'RELEASE': 'owner', 'KNOWLEDGE': 'edited_by', 'SLA_CONTRACT': 'created_by', 'SLA_EVALUATION': 'created_by'}.get(key, 'assignee'))
        group = getattr(obj, 'group', None)
        name = 'name' if key in ('RELEASE', 'SLA_CONTRACT') else 'title'
        shown = [] if hidden & {'assignee', 'group', 'owner'} else [x for x in (group.name if group else None, owner.display_name if owner else None) if x]
        return dict(type=LABELS[key], number=obj.number, title='(비공개)' if name in hidden else shown_to(p, obj, getattr(obj, name)), url=f'{base}/{obj.id}', status=obj.status,
                    status_label='-' if 'status' in hidden else step or status_labels(p.organization, key).get(obj.status, obj.status), owner=' · '.join(shown) or '-', created_at=obj.created_at, due=due_of(obj))
    return row


def _exception(p, step=None):
    def row(obj):
        from . import standard_exceptions as exceptions
        return dict(type='표준 예외', number=obj.number, title=obj.title, url=f'/standard-exceptions/{obj.id}', status=obj.status, status_label=step or ('기한 초과' if exceptions.overdue(obj) else exceptions.LABELS[obj.status]), owner=obj.responsible.display_name,
                    created_at=obj.created_at, due=due_of(obj))
    return row


DUE = {'Ticket': 'sla_instance__resolution_due_at', 'ChangeRequest': 'planned_end', 'ChangeWorkOrder': 'planned_end', 'Release': 'planned_end', 'ProcessTask': 'due_at'}


def due_of(obj): return getattr(obj, 'due_value', None)


def _by_due(qs):
    """The nearest date first; records without one follow, the newest first (U-10)."""
    from django.db.models import DateTimeField, F, Value
    path = DUE.get(qs.model.__name__)
    return qs.annotate(due_value=F(path) if path else Value(None, output_field=DateTimeField())).order_by(F('due_value').asc(nulls_last=True), '-created_at', '-id')


def _task(p):
    from .contacts import in_run

    def row(task):
        return dict(type=LABELS['WORKFLOW'], number='', title=in_run(p, task.run, task.run.title), url=f'/processes/{task.run_id}', status='IN_PROGRESS',
                    status_label=task.label, owner='-', created_at=task.created_at, due=task.due_at)
    return row


# ---- what each page contains: [(query, row builder)] -------------------------------------------------------

def todo(p, scope=''):
    from .dashboard_tasks import in_workflow, workflow_tasks
    from .itsm_flow import acting_ids
    groups = s.group_ids(p)
    parts = []
    if scope != 'GROUP': parts.append((workflow_tasks(p, 'mine').filter(kind='TASK').select_related('run'), _task(p)))
    for key, qs, base, owner in _sources(p):
        qs = in_progress(key, qs).exclude(pk__in=in_workflow(p))
        if key == 'SERVICE_REQUEST':  # approval waits are in the approval box; workflow-backed requests are their workflow task
            qs = qs.exclude(status='PENDING_APPROVAL').filter(process_run__isnull=True)
        if key in AWAITING: qs = qs.exclude(status=AWAITING[key])
        mine = Q(**{owner + '_id__in': acting_ids(p)})
        if key == 'RELEASE': mine |= Q(status='TESTING', tester_id__in=acting_ids(p))
        queue = Q(group_id__in=groups, assignee__isnull=True) if owner == 'assignee' else Q(pk__in=[])
        parts.append((qs.filter(mine if scope == 'MINE' else queue if scope == 'GROUP' else mine | queue), _record(p, key, base)))
    if scope != 'GROUP':
        from . import resource_steps as steps
        parts.append((steps.tasks(p), steps.task_row))
        from .change_work import failed_cis, failed_row
        parts.append((failed_cis(p).select_related('owner_group'), failed_row))
        from . import standard_exceptions as exceptions
        parts.append((exceptions.tasks(p), _exception(p)))
    return parts


def approvals(p):
    from . import change_control as cc
    from .approval_lines import mine
    from .catalog import request_query, to_decide
    from .dashboard_tasks import in_workflow, workflow_tasks
    from .models import ChangeApproval
    flows = in_workflow(p)
    parts = [(workflow_tasks(p, 'mine').filter(kind='APPROVAL').select_related('run'), _task(p))]
    if path_allowed(p, '/approvals') and path_allowed(p, '/portal/requests'):
        rows = request_query(p).filter(to_decide(p), process_run__isnull=True).exclude(requested_by=p).exclude(pk__in=flows)
        parts.append((rows, _record(p, 'SERVICE_REQUEST', '/portal/requests', '승인 대기')))
    if path_allowed(p, '/work/changes'):
        pending = ChangeApproval.objects.filter(change_id=OuterRef('pk'), approver=p, decision='PENDING')
        rows = cc.change_query(p).filter(status__in=['APPROVAL', 'POST_APPROVAL'])
        parts.append((mine(p, 'CHANGE', rows, rows.filter(Exists(pending))).exclude(pk__in=flows), _record(p, 'CHANGE', '/work/changes', '승인 대기')))
    if path_allowed(p, '/work/releases'):
        from .release_rules import waiting
        parts.append((waiting(p), _record(p, 'RELEASE', '/work/releases', '승인 대기')))
    if path_allowed(p, '/knowledge'):
        from .knowledge_rules import waiting as reviews
        parts.append((reviews(p), _record(p, 'KNOWLEDGE', '/knowledge', '검토 대기')))
    if path_allowed(p, '/slm/contracts'):
        from . import slm, slm_evaluation
        parts.append((slm.waiting(p), _record(p, 'SLA_CONTRACT', '/slm/contracts', '계약 적용')))
        parts.append((slm_evaluation.waiting(p), _record(p, 'SLA_EVALUATION', '/slm/evaluations', '승인 대기')))
    from . import standard_exceptions as exceptions
    parts.append((exceptions.waiting(p), _exception(p, '승인 대기')))
    return parts


def requests(p, scope='OPEN'):
    parts = []
    for key, qs, _, _ in _sources(p):
        if key not in ('INCIDENT', 'SERVICE_REQUEST'): continue
        qs = qs.filter(requested_by=p)
        parts.append((in_progress(key, qs) if scope == 'OPEN' else qs, _record(p, key, '/portal/incidents' if key == 'INCIDENT' else '/portal/requests')))
    return parts


def handled(p, scope='OPEN'):
    """Records I am the assignee of, plus tickets of other requesters whose status I moved before they went to someone else.
    A step of a workflow that waits for me is work in progress too, unless its record is in the list already."""
    from .dashboard_tasks import workflow_tasks
    from .models import StatusHistory
    parts, steps = [], workflow_tasks(p, 'mine').filter(kind='TASK').select_related('run')
    for key, qs, base, owner in _sources(p):
        mine = Q(**{owner: p})
        if key in ('INCIDENT', 'SERVICE_REQUEST') and scope != 'OPEN':
            mine |= Exists(StatusHistory.objects.filter(ticket_id=OuterRef('pk'), actor=p)) & ~Q(requested_by=p)
        qs = qs.filter(mine)
        if scope == 'OPEN': qs = in_progress(key, qs)
        elif scope == 'DONE': qs = qs.filter(status__in=FINAL[key])
        parts.append((qs, _record(p, key, base)))
        if scope == 'OPEN': steps = steps.exclude(run__object_id__in=qs.values('id')).exclude(run__ticket_id__in=qs.values('id')) if key in ('INCIDENT', 'SERVICE_REQUEST') else steps.exclude(run__object_id__in=qs.values('id'))
    if scope == 'OPEN': parts.append((steps, _task(p)))
    return parts


VIEWS = {
    'todo': dict(title='내 할 일', description='나에게 할당된 업무와, 내 작업그룹에 할당되어 담당자를 기다리는 업무입니다. 결재 대기는 결재함에 있습니다.',
                 build=todo, scopes=[('', '전체'), ('MINE', '내 담당'), ('GROUP', '그룹 대기')], empty='처리할 업무가 없습니다.',
                 links=[('/processes#delegation', '부재 · 대결 설정')]),
    'approvals': dict(title='결재함', description='서비스요청 승인, 워크플로우 결재, 변경 승인, 배포 승인 가운데 내 결정을 기다리는 건입니다.',
                      build=lambda p, scope: approvals(p), scopes=[], empty='결재할 건이 없습니다.', links=[('/processes', '워크플로우 시작 · 실행 목록')]),
    'requests': dict(title='내 요청 현황', description='내가 신청한 서비스요청과 등록한 장애의 진행 상황입니다.',
                     build=requests, scopes=[('OPEN', '진행 중'), ('ALL', '전체')], empty='표시할 요청이 없습니다.',
                     links=[('/catalog', '+ 요청 신청'), ('/portal/incidents/new', '+ 장애 등록')]),
    'work': dict(title='내 처리 현황', description='내가 담당자로 처리 중이거나 처리한 건과, 나에게 온 워크플로우 업무입니다.',
                 build=handled, scopes=[('OPEN', '처리 중'), ('DONE', '완료'), ('ALL', '전체')], empty='표시할 처리 건이 없습니다.', links=[]),
}


def count(p, name):
    view = VIEWS[name]
    return sum(qs.count() for qs, _ in view['build'](p, view['scopes'][0][0] if view['scopes'] else ''))


def page(p, name, params):
    view = VIEWS[name]
    scopes = dict(view['scopes'])
    first = view['scopes'][0][0] if scopes else ''
    scope = params.get('scope', first)
    if scopes and scope not in scopes: s.fail('INVALID_SCOPE', '조회 범위를 확인하십시오.', 400)
    parts = view['build'](p, scope)
    total = sum(qs.count() for qs, _ in parts)
    pages = max(1, -(-total // PAGE))
    raw = params.get('page', '1')
    number = min(max(int(raw), 1), pages) if raw.isascii() and raw.isdigit() and len(raw) < 7 else 1
    # Each source is sorted by the database; the newest number*PAGE of each are enough to build this page.
    dated = name in ('todo', 'approvals')  # work to do: by date; the lists of my requests and my work: the newest first
    merged = [(obj.created_at, str(obj.id), obj, build) for qs, build in parts for obj in (_by_due(qs) if dated else qs.order_by('-created_at', '-id'))[:number * PAGE]]
    merged.sort(key=lambda x: x[:2], reverse=True)
    if dated: merged.sort(key=lambda x: (due_of(x[2]) is None, due_of(x[2]).timestamp() if due_of(x[2]) else 0))
    rows = [build(obj) for _, _, obj, build in merged[(number - 1) * PAGE:number * PAGE]]
    link = lambda n: '?' + urlencode({'scope': scope, 'page': n} if scopes else {'page': n})
    from .menu_layout import title_of
    return dict(view_name=name, title=title_of(p.organization, '/tasks/' + name, view['title']), description=view['description'], empty=view['empty'], rows=rows, dated=dated, now=timezone.now(), total=total, page_number=number, pages=pages,
                previous=link(number - 1) if number > 1 else None, following=link(number + 1) if number < pages else None,
                tabs=[dict(label=label, url='?' + urlencode({'scope': key}), active=key == scope) for key, label in view['scopes']],
                links=[(url, label) for url, label in view['links'] if path_allowed(p, url.split('#')[0])])
