"""Service desk common functions (ADR-022).

- Stage stepper: the main status path of incidents, service requests, problems and changes, with the current stage.
- Per-stage comments: every comment is labelled with the stage the record was in when it was written
  (derived from the status history, so comments stay append-only).
- Handling time (처리 소요시간): elapsed, working (IN_PROGRESS), waiting (PENDING) and approval-waiting time from the
  status history, calculated automatically.
- Service request priority: impact × urgency → priority 1..5, same matrix as incidents.
- Rule-based assignment: classification rules (keywords, incident priority, catalog item, requester department)
  route a new incident or service request to a work group or person and notify them.
- Feedback: improvement ideas and defect reports from any user, handled by console operators.
"""
import uuid
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import numbers, services as s
from .release_rules import SWITCH_OF as RELEASE_SWITCHES
from .models import (AssetHistory, AssignmentRule, CatalogItem, ChangeHistory, Department, Feedback, Group, Incident, Membership, Notification, Person,
                     RequestPriority, StatusHistory, Ticket, WorkAssignment, FEEDBACK_STATUSES)

# Process stages (ADR-064). A stage is what people see ("진행 중" or "완료"); the statuses behind it are what the business
# rules use. 등록 is complete as soon as the record exists, the last stage completes with the stage before it. A release, an article,
# an asset and a service level contract have no 등록: registering them opens their first stage of work (ADR-098).
# RESOLVED is the former "waiting for confirmation" status of incidents: nothing enters it any more. A problem is in it while
# its solution is observed (재발 관찰, ADR-070).
STAGES = {
    'INCIDENT': [('REGISTER', '등록', []), ('RECEIVE', '접수', ['NEW', 'ASSIGNED']), ('PROCESS', '처리', ['IN_PROGRESS', 'PENDING']),
                 ('CLOSE', '종료', ['CLOSED', 'RESOLVED'])],
    'SERVICE_REQUEST': [('REGISTER', '등록', []), ('APPROVE', '요청승인', ['PENDING_APPROVAL']), ('RECEIVE', '접수', ['APPROVED']),
                        ('PROCESS', '처리', ['IN_PROGRESS', 'PENDING']), ('CONFIRM', '요청자 확인', ['FULFILLED']), ('CLOSE', '종료', ['CLOSED'])],
    'PROBLEM': [('REGISTER', '등록', []), ('RECEIVE', '접수', ['NEW']), ('ANALYSE', '원인 분석', ['ANALYSIS']), ('PROCESS', '해결', ['KNOWN_ERROR', 'RESOLVED']),
                ('CLOSE', '종료', ['CLOSED', 'CLOSING'])],
    'CHANGE': [('REGISTER', '등록', []), ('RECEIVE', '접수', ['DRAFT']), ('PLAN', '변경계획', ['ASSESSMENT']), ('APPROVE', '변경 승인', ['APPROVAL']),
               ('PROCESS', '처리', ['SCHEDULED', 'IMPLEMENTING']), ('POST_APPROVE', '사후 결재', ['POST_APPROVAL']), ('REVIEW', '사후검토', ['REVIEW']), ('CLOSE', '종료', ['CLOSED'])],
    'RELEASE': [('PLAN', '계획', ['PLANNING']), ('BUILD', '빌드', ['BUILD']), ('TEST', '시험', ['TESTING']), ('APPROVE', '배포 승인', ['DEPLOY_APPROVAL']),
                ('DEPLOY', '배포', ['DEPLOYMENT']), ('REVIEW', '배포 검토', ['DEPLOY_REVIEW']), ('CLOSE', '종료', ['CLOSED'])],
    'KNOWLEDGE': [('WRITE', '작성', ['DRAFT']), ('REVIEW', '검토', ['REVIEW']), ('PUBLISH', '공개', ['PUBLISHED']), ('RETIRE', '폐기', ['RETIRED'])],
    'ASSET': [('RECEIVE', '입고', ['UNVERIFIED']), ('STOCK', '재고', ['STOCK']), ('USE', '사용', ['IN_USE']), ('REPAIR', '수리', ['IN_REPAIR']),
              ('RETURN', '반납', ['RETURNED']), ('DISPOSE', '폐기', ['RETIRED'])],
    'CI': [('REGISTER', '등록', []), ('OPERATE', '운영', ['ACTIVE', 'INACTIVE']), ('RETIRE', '폐기', ['RETIRED'])],
    'SLA_CONTRACT': [('WRITE', '계약 작성', ['DRAFT']), ('APPLY', '계약 적용', ['APPLYING', 'ACTIVE', 'CLOSED'])],
    'SLA_EVALUATION': [('COLLECT', '실적 수집', ['COLLECT']), ('RESULT_APPROVAL', '실적 승인', ['RESULT_APPROVAL']), ('EVALUATE', '평가 작성', ['EVALUATE']),
                       ('FINALIZE', '평가 확정', ['FINALIZE']), ('REPORT', '보고·개선', ['REPORT', 'CLOSED'])],
}
# stages a setting of the workflow switches on: process -> status -> setting (shown on a record that went through them)
SWITCHED = {'RELEASE': RELEASE_SWITCHES, 'KNOWLEDGE': {'REVIEW': 'kb_review'}, 'ASSET': {'IN_REPAIR': 'repair', 'RETURNED': 'return_check'}, 'SLA_CONTRACT': {'APPLYING': 'apply_approval'}}
RETIRED = {'INCIDENT': {'RESOLVED'}, 'PROBLEM': {'CLOSING'}}  # statuses without a node in the workflow: no record enters it any more, or a policy opens it
WAIT_LABEL = '보류'
STOPPED = {'REJECTED', 'CANCELLED', 'TRANSFERRED'}
STOPS_AT_START = ('ASSET', 'SLA_CONTRACT')  # cancelled before the first stage is over (입고 취소, 작성 취소)
FINISHED = {'CLOSED', 'RETIRED'}  # every stage up to the present one is complete; an applied contract too


def _label(key, status):
    if key in ('INCIDENT', 'SERVICE_REQUEST'):
        from .templatetags.desk_tags import state_label
        return state_label(status)
    from .templatetags.desk_tags import asset_label, change_label, cmdb_label
    if key == 'KNOWLEDGE':
        from .knowledge import STATUS_LABELS
        return STATUS_LABELS.get(status, status)
    if key in ('SLA_CONTRACT', 'SLA_EVALUATION'):
        from . import slm, slm_evaluation
        return (slm if key == 'SLA_CONTRACT' else slm_evaluation).STATUS_LABELS.get(status, status)
    return {'ASSET': asset_label, 'CI': cmdb_label}.get(key, change_label)(status)


def stage_index(key, status):
    """Position of the stage a status belongs to, or None (rejected, cancelled, transferred)."""
    return next((i for i, (_, _, statuses) in enumerate(STAGES[key]) if status in statuses), None)


def codes(key):
    """Codes that carry rules of a workflow, in order: 등록 (the form that creates a record) and the stages."""
    return list(dict.fromkeys(['REGISTER', *(code for code, _, _ in STAGES[key])]))


def complete(key, status): return status in FINISHED or (key, status) == ('SLA_CONTRACT', 'ACTIVE')


def place(key, status):
    """The stage a record stands in, also when it was sent back to its requester or stopped."""
    at = stage_index(key, status)
    if at is not None: return at
    return len(STAGES[key]) - 1 if status in STOPPED and key not in STOPS_AT_START else 0


def stage_names(organization, key):
    from .stage_actions import profile
    return profile(organization, key)['names']


def stage_label(key, status, names):
    at = stage_index(key, status)
    return _label(key, status) if at is None else names[STAGES[key][at][0]] + (f' · {WAIT_LABEL}' if status == 'PENDING' else ' · 재발 관찰' if key == 'PROBLEM' and status == 'RESOLVED' else ' · 확인 중' if status == 'CLOSING' else '')


def status_order(key):
    """Statuses a record can be in, in stage order (the workflow designer has one node for each)."""
    return [st for _, _, statuses in STAGES[key] for st in statuses if st not in RETIRED.get(key, ())]


def steps(key, status, approval=True, names=None, mark='', post=False, without=()):
    """Stages with their state: done, current or todo. `mark` (반려됨, 보류) stands on the current stage; a record sent back
    to its requester is at 등록 again. A stopped record ends at the closing stage, with how it ended (종료 구분)."""
    at, out = stage_index(key, status), []
    sent_back = status == 'RETURNED' and key != 'ASSET'  # a returned asset waits in a stage of its own
    for i, (code, label, behind) in enumerate(STAGES[key]):
        if code == 'APPROVE' and not approval or code == 'POST_APPROVE' and not post or behind and set(behind) <= set(without): continue
        state = 'current' if i == 0 and sent_back else 'done' if code == 'REGISTER' or at is not None and (i < at or complete(key, status)) else 'current' if i == at else 'todo'
        out.append(dict(code=code, label=(names or {}).get(code, label), state=state))
        if state == 'current' and (mark or status == 'PENDING' or sent_back): out[-1]['hold'] = mark or (WAIT_LABEL if status == 'PENDING' else '반려됨')
    if status in STOPPED: out[0 if key in STOPS_AT_START else -1].update(state='stopped', hold=_label(key, status))
    return out


def moves(key, obj):
    """[(status, actor, time)] in order; the first row is the registration."""
    if key == 'CI': return []  # its changes are in the audit log and in the changes themselves
    if key == 'ASSET':
        out = []
        for h in AssetHistory.objects.filter(asset=obj).select_related('actor').order_by('created_at', 'id'):
            if not out or out[-1][0] != h.after_data.get('status'): out.append((h.after_data.get('status'), h.actor, h.created_at))
        return out
    if isinstance(obj, Ticket): rows = StatusHistory.objects.filter(ticket=obj)
    else: rows = ChangeHistory.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id)
    return [(h.to_status, h.actor, h.created_at) for h in rows.select_related('actor').order_by('created_at', 'id')]


def left_out(key, obj, line):
    """Statuses of stages the stepper leaves out: switched off in the workflow and never visited by this record."""
    if key not in SWITCHED: return set()
    from .stage_actions import profile
    been, given = {st for st, _, _ in line} | {obj.status}, profile(obj, key)
    return {st for st, name in SWITCHED[key].items() if st not in been and given[name] == 'OFF'}


def approval_used(key, obj, line):
    """The approval stage is shown only on records that need it."""
    codes = {code: statuses for code, _, statuses in STAGES[key]}
    if 'APPROVE' not in codes or obj.status in codes['APPROVE'] or any(st in codes['APPROVE'] for st, _, _ in line): return True
    if key == 'RELEASE': return True  # left_out decides
    if key != 'CHANGE' or stage_index(key, obj.status) is None or stage_index(key, obj.status) > [c for c, _, _ in STAGES[key]].index('APPROVE'): return False
    from .change_work import flags
    return bool(flags(obj)['approval'])  # still ahead: the workflow and the change type decide


DRAWN = ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE')  # records that show the workflow diagram (ADR-103)


def steps_section(key):
    def provider(p, obj, params):
        line = moves(key, obj)
        from .process_marks import mark
        from .change_rules import post_used
        out = steps(key, obj.status, approval_used(key, obj, line), stage_names(obj, key), mark(key, obj), key == 'CHANGE' and post_used(obj, line), left_out(key, obj, line))
        if key != 'ASSET' or _asset_people(p, obj): stage_people(key, obj, out, line)
        from .stages import open_steps
        from .workflow_diagram import for_record
        from .policies import on
        return dict(kind='steps', steps=out, open_steps=open_steps(p, key, obj), diagram=for_record(key, obj, out) if key in DRAWN and on(obj, 'screen.progress') else None)  # U-15
    return provider


def stage_people(key, obj, out, line):
    """Adds to each stage who handled it, from the status history: a finished stage names the person who completed it
    and when; the current stage names who is handling it now."""
    if not line: return
    entered, left, last = {}, {}, None  # stage -> (actor, time) of its latest visit; a pause stays on its stage
    for status, actor, at in line:
        i = stage_index(key, status)
        if i == last: continue
        if last is not None: left[STAGES[key][last][0]] = (actor, at)
        if i is not None: entered[STAGES[key][i][0]] = (actor, at)
        last = i
    done = {**left, 'REGISTER': line[0][1:]}
    if last is not None and complete(key, line[-1][0]): done[STAGES[key][last][0]] = line[-1][1:]
    if 'CLOSE' in entered: done['CLOSE'] = line[-1][1:] if line[-1][0] == 'CLOSED' else entered['CLOSE']
    stopped = line[-1] if obj.status in STOPPED else None
    if stopped:  # what was finished before the record was stopped stays finished; the stage it was stopped in was not
        where = 0
        for status, _, _ in line:
            if status == 'RETURNED' and key != 'ASSET': where = 0  # back at its requester
            elif stage_index(key, status) is not None: where = stage_index(key, status)
        before = {code for code, _, _ in STAGES[key][:where]}
        for step in out:
            if step['state'] == 'todo' and step['code'] in before: step['state'] = 'done'
    for step in out:
        if step['state'] == 'stopped' and stopped: step.update(who=f'{stopped[1].display_name}', at=stopped[2].isoformat())
        elif step['state'] == 'current': step['who'] = f"{'현재' if key in ('ASSET', 'KNOWLEDGE', 'SLA_CONTRACT') else '진행 중'} · {_handler(key, obj)}"
        elif step['state'] == 'done':
            if step['code'] not in done: step.update(state='skip', who='생략')
            else:
                actor, at = done[step['code']]
                step.update(who=f'완료 · {actor.display_name}', at=at.isoformat())
    if key == 'SERVICE_REQUEST' and obj.status == 'CLOSED':
        from .catalog import survey_data
        if (survey_data(obj) or {}).get('automatic'):
            for step in out:
                if step['code'] in ('CONFIRM', 'CLOSE'): step['who'] = '완료 · 미응답 자동 종료'


def _asset_people(p, asset):
    """Who holds or held an asset is for its managers and its holder only."""
    from .assets import data
    return 'custodian' in data(asset, p)


def _handler(key, obj):
    """Who the current stage waits for."""
    from .approval_lines import names
    asked = names(key, obj)
    if asked: return f'{asked} (승인자)'
    if key == 'ASSET':
        holder = obj.custodian or obj.department
        return getattr(holder, 'display_name', None) or getattr(holder, 'name', None) or obj.location
    if key == 'KNOWLEDGE':
        return {'DRAFT': (obj.edited_by or obj.created_by).display_name + ' (작성자)', 'REVIEW': '검토자'}.get(obj.status) or f'{obj.revision}판'
    if key == 'SLA_CONTRACT':
        return {'DRAFT': obj.created_by.display_name + ' (작성자)', 'APPLYING': '적용 승인자', 'ACTIVE': f'{obj.degree}차 적용 중'}.get(obj.status, '')
    if key == 'SLA_EVALUATION':
        return {'COLLECT': '실적 입력자', 'RESULT_APPROVAL': '실적 승인자', 'EVALUATE': '서비스 관리자', 'FINALIZE': '평가 확정자'}.get(obj.status, '서비스 관리자')
    if obj.status == 'PENDING_APPROVAL':
        from .catalog import approval_for
        approval = approval_for(obj)
        if approval: return f'{approval.approver.display_name} (승인자)'
    if obj.status in ('APPROVAL', 'POST_APPROVAL'):
        from .change_control import current_round
        waiting = obj.approvals.filter(round=current_round(obj), decision='PENDING').select_related('approver').order_by('created_at')
        names = [a.approver.display_name for a in waiting]
        if names: return ', '.join(names) + ' (승인자)'
    if obj.status == 'CLOSING': return '문제 관리자'
    if obj.status == 'FULFILLED': return f'{obj.requested_by.display_name} (요청자)'
    if obj.status == 'RETURNED':
        from .process_marks import owner
        return f'{owner(key, obj).display_name} (등록자)'
    return obj.assignee.display_name if obj.assignee_id else f'{obj.group.name} (담당자 미지정)'


def closed_at(key, obj):
    """When the record was closed last, or None while it is open."""
    if obj.status != 'CLOSED': return None
    line = moves(key, obj)
    return next((at for status, _, at in reversed(line) if status == 'CLOSED'), None)


def reopen_days(organization, key):
    from .stage_actions import profile
    return profile(organization, key).get('reopen_days', 0)


def reopenable(key, obj, now=None):
    """Closed within the period the workflow sets on the closing stage (standard: 7 days for incidents)."""
    if obj.status != 'CLOSED': return False
    limit = (now or timezone.now()) - timedelta(days=reopen_days(obj, key))
    if obj.updated_at < limit: return False  # nothing happened since then, so it was closed earlier still
    at = closed_at(key, obj)
    return bool(at and at >= limit)


# ---------------------------------------------------------------- per-stage comments and handling time

def stage_timeline(t):
    """[(changed_at, status)] in order; the first entry is the creation status."""
    return [(h.created_at, h.to_status) for h in StatusHistory.objects.filter(ticket=t).order_by('created_at', 'id')]


def stage_at(timeline, at):
    status = timeline[0][1] if timeline else None
    for when, st in timeline:
        if when <= at: status = st
        else: break
    return status


def with_stages(key, provider):
    """Wraps a comments provider: each comment title gets the stage it was written in."""
    from django.utils.dateparse import parse_datetime

    def wrapped(p, obj, params):
        out = provider(p, obj, params)
        if not out or out.get('kind') != 'timeline': return out
        line = [(at, status) for status, _, at in moves(key, obj)]
        names = stage_names(obj, key)
        for item in out['items']:
            st = stage_at(line, parse_datetime(item['at'])) if item.get('at') else None
            if st: item['title'] = f"[{stage_label(key, st, names)}] {item['title']}"
        out['note'] = '댓글 앞의 [단계]는 작성 당시의 처리 단계입니다.'
        return out
    return wrapped


WAITING = {'PENDING'}
APPROVAL = {'PENDING_APPROVAL'}
WORKING = {'IN_PROGRESS'}
DONE = {'RESOLVED', 'FULFILLED', 'CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED'}


def handling_time(t, now=None):
    """Seconds per bucket from the status history: elapsed until done, working, waiting, approval waiting."""
    now = now or timezone.now()
    line = stage_timeline(t)
    if not line: return None
    buckets = dict(working=0.0, waiting=0.0, approval=0.0)
    end = None
    for i, (when, st) in enumerate(line):
        nxt = line[i + 1][0] if i + 1 < len(line) else now
        span = max((nxt - when).total_seconds(), 0)
        if st in WORKING: buckets['working'] += span
        elif st in WAITING: buckets['waiting'] += span
        elif st in APPROVAL: buckets['approval'] += span
        if st not in DONE: end = None
        elif end is None: end = when  # first completion after the last reopening
    finished = end is not None
    buckets['elapsed'] = max(((end or now) - t.created_at).total_seconds(), 0)
    buckets['finished'] = finished
    return buckets


def duration(seconds):
    minutes = int(seconds // 60)
    d, rem = divmod(minutes, 1440)
    h, m = divmod(rem, 60)
    return (f'{d}일 ' if d else '') + (f'{h}시간 ' if h or d else '') + f'{m}분'


def effort_section(p, obj, params):
    if not (s.staff(p, obj) or s.manager(p)): return None
    b = handling_time(obj)
    if not b: return None
    pairs = [('접수 후 ' + ('완료까지' if b['finished'] else '현재까지'), duration(b['elapsed'])), ('처리 중 시간', duration(b['working']))]
    if b['waiting']: pairs.append(('대기 시간', duration(b['waiting'])))
    if b['approval']: pairs.append(('승인 대기 시간', duration(b['approval'])))
    return dict(kind='pairs', pairs=pairs, note='상태 이력으로 자동 계산합니다. 처리 중 시간은 "처리" 단계(대기 제외)였던 시간의 합(투입 공수 기준)이며 달력 시간입니다.')


# ---------------------------------------------------------------- service request priority

LEVELS = {1: '높음', 2: '보통', 3: '낮음'}


def priority_of(t):
    row = RequestPriority.objects.filter(ticket=t).first()
    return dict(impact=row.impact, urgency=row.urgency, priority=row.priority, version=row.row_version) if row else None


def can_prioritize(p, t):
    """Who sets the priority of a request without a reason: its people at 접수, and in 처리 where nobody adjusts it by hand (C-13)."""
    from .incident_rules import can_adjust, values_of
    if t.status not in ('APPROVED', 'IN_PROGRESS', 'PENDING') or not (s.staff(p, t) or s.manager(p)): return False
    return t.status == 'APPROVED' and not can_adjust(p, 'SERVICE_REQUEST', t) or values_of(t)['use'] != 'ON'


def set_priority(p, data, request_id, target):
    s.check_fields(data, ['impact', 'urgency', 'expected_version'], ['impact', 'urgency', 'expected_version'])
    from .catalog import get_request
    from .data_access import can_write
    t = get_request(p, target, True)
    s.version(t, data)
    if not (s.staff(p, t) or s.manager(p)) or not can_write(p, 'requests', t, 'requested_by', 'assignee_id'):
        s.fail('FORBIDDEN', '우선순위 지정 권한이 없습니다.', 403)
    if not can_prioritize(p, t): s.fail('INVALID_STATE', '우선순위는 접수와 처리 단계에서 정합니다. 그룹 매니저는 [우선순위 조정]을 사용하십시오.', 409)
    impact, urgency = data['impact'], data['urgency']
    if type(impact) is not int or type(urgency) is not int or impact not in (1, 2, 3) or urgency not in (1, 2, 3):
        s.fail('INVALID_PRIORITY', '영향도와 긴급도는 1~3입니다.')
    row = RequestPriority.objects.filter(ticket=t).first()
    before = dict(impact=row.impact, urgency=row.urgency, priority=row.priority) if row else None
    from .itsm_rules import priority as rule_priority  # no-code priority matrix (ADR-030)
    level = rule_priority(p.organization, 'SERVICE_REQUEST', impact, urgency, t)
    if row:
        row.impact, row.urgency, row.priority, row.updated_by = impact, urgency, level, p
        row.row_version += 1; row.save()
    else:
        row = RequestPriority.objects.create(organization=p.organization, ticket=t, impact=impact, urgency=urgency, priority=level, updated_by=p)
    s.bump(t)
    s.record(p, t, 'REQUEST_PRIORITY_SET', request_id, before=before, after=dict(impact=impact, urgency=urgency, priority=row.priority))
    return dict(ticket_id=str(t.id), version=t.row_version, impact=impact, urgency=urgency, priority=row.priority), 200


# ---------------------------------------------------------------- rule-based assignment

def can_rules(p):
    return s.manager(p)


def rule_data(r):
    return dict(id=str(r.id), name=r.name, object_key=r.object_key, order=r.order, keywords=r.keywords, max_priority=r.max_priority,
                catalog_item=dict(id=str(r.catalog_item_id)) if r.catalog_item_id else None,
                department=dict(id=str(r.department_id), name=r.department.name) if r.department_id else None,
                group=dict(id=str(r.group_id), name=r.group.name), assignee=s.person_data(r.assignee) if r.assignee_id else None,
                notify=r.notify, active=r.active, version=r.row_version)


def eligible(group, person):
    """An assignee must be an active agent who is a member of the group (checked on save and again on every use)."""
    return bool(person and person.active and person.user.is_active and Membership.objects.filter(group=group, person=person).exists()
                and 'AGENT' in s.roles(person))


def _words(text):
    return [w.strip().casefold() for w in (text or '').split(',') if w.strip()]


def _rule_fields(p, r, data, create):
    if 'name' in data or create: r.name = s.text(data, 'name', 200)
    if create:
        if data.get('object_key') not in ('INCIDENT', 'SERVICE_REQUEST'): s.fail('INVALID_FIELD', '대상은 INCIDENT 또는 SERVICE_REQUEST입니다.')
        r.object_key = data['object_key']
    if 'order' in data:
        if type(data['order']) is not int or not 0 <= data['order'] <= 999: s.fail('INVALID_FIELD', '순서는 0~999입니다.')
        r.order = data['order']
    if 'keywords' in data: r.keywords = s.text(data, 'keywords', 300, False)
    if 'max_priority' in data:
        v = data['max_priority']
        if v in (None, ''): r.max_priority = None
        elif type(v) is int and 1 <= v <= 5 and r.object_key == 'INCIDENT': r.max_priority = v
        else: s.fail('INVALID_FIELD', '우선순위 조건은 장애에만, 1~5로 지정합니다.')
    if 'catalog_item_id' in data:
        v = data['catalog_item_id']
        if v in (None, ''): r.catalog_item = None
        else:
            item = CatalogItem.objects.filter(organization=p.organization, id=s.identifier(v)).first()
            if not item or r.object_key != 'SERVICE_REQUEST': s.fail('INVALID_FIELD', '서비스 항목 조건은 서비스 요청에만 지정합니다.')
            r.catalog_item = item
    if 'department_id' in data:
        v = data['department_id']
        r.department = None if v in (None, '') else Department.objects.filter(organization=p.organization, id=s.identifier(v), active=True).first()
        if v not in (None, '') and not r.department: s.fail('INVALID_FIELD', '부서를 확인하십시오.')
    if 'group_id' in data or create:
        g = Group.objects.filter(organization=p.organization, id=s.identifier(data.get('group_id')), active=True).first()
        if not g: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
        r.group = g
    if 'assignee_id' in data or create:
        v = data.get('assignee_id')
        r.assignee = None if v in (None, '') else Person.objects.filter(organization=p.organization, id=s.identifier(v)).first()
        if v not in (None, '') and not eligible(r.group, r.assignee): s.fail('INVALID_ASSIGNEE', '담당자는 지정한 작업그룹의 활성 처리자(구성원)여야 합니다.')
    elif 'group_id' in data and r.assignee_id and not eligible(r.group, r.assignee):  # group changed under a kept assignee
        s.fail('INVALID_ASSIGNEE', '담당자는 지정한 작업그룹의 활성 처리자(구성원)여야 합니다.')
    for key in ('notify', 'active'):
        if key in data:
            if type(data[key]) is not bool: s.fail('INVALID_FIELD', f'{key}는 참/거짓입니다.')
            setattr(r, key, data[key])
    if not (r.keywords or r.max_priority or r.catalog_item_id or r.department_id):
        s.fail('INVALID_RULE', '조건(검색어·우선순위·서비스 항목·요청 부서)을 하나 이상 지정하십시오.')


RULE_FIELDS = ['name', 'object_key', 'order', 'keywords', 'max_priority', 'catalog_item_id', 'department_id', 'group_id', 'assignee_id', 'notify', 'active']


def rule_create(p, data, request_id, target):
    if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    s.check_fields(data, RULE_FIELDS, ['name', 'object_key', 'group_id'])
    r = AssignmentRule(organization=p.organization, updated_by=p)
    _rule_fields(p, r, data, True)
    r.save()
    s.record(p, r, 'ASSIGNMENT_RULE_CREATED', request_id, after=rule_data(r))
    return rule_data(r), 201


def rule_update(p, data, request_id, target):
    if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    s.check_fields(data, [*RULE_FIELDS[:1], *RULE_FIELDS[2:], 'expected_version'], ['expected_version'])
    r = AssignmentRule.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not r: s.fail('NOT_FOUND', '규칙을 찾을 수 없습니다.', 404)
    s.version(r, data)
    before = rule_data(r)
    _rule_fields(p, r, data, False)
    r.updated_by = p
    s.bump(r)
    s.record(p, r, 'ASSIGNMENT_RULE_UPDATED', request_id, before=before, after=rule_data(r))
    return rule_data(r), 200


def matches(r, t):
    words = _words(r.keywords)
    if words:
        hay = f'{t.title}\n{t.description}'.casefold()
        if not any(w in hay for w in words): return False
    if r.max_priority:
        from .incident_rules import levels_pending
        if levels_pending('INCIDENT', t): return False  # its priority is settled later, by [접수]
        inc = Incident.objects.filter(ticket=t).first()
        if not inc or inc.priority > r.max_priority: return False
    if r.catalog_item_id:
        sr = getattr(t, 'service_request', None)
        if not sr or sr.catalog_version.item_id != r.catalog_item_id: return False
    if r.department_id and t.requested_by.department_id != r.department_id: return False
    return True


def _apply(p, key, t, group, assignee, reason, request_id, audit):
    old_group, old_status = t.group_id, t.status
    t.group = group
    if assignee: t.assignee = assignee
    if key == 'INCIDENT' and t.status == 'NEW': t.status = 'ASSIGNED'  # same as a manual group assignment: the group can pick it up
    s.bump(t)
    if t.status != old_status: s.history(p, t, old_status, reason)
    WorkAssignment.objects.create(organization=t.organization, object_key=key, object_id=t.id, kind='PERSON' if assignee else 'GROUP',
                                  from_group_id=old_group, to_group=group, to_person=assignee, reason=reason, actor=p)
    s.record(p, t, 'AUTO_ASSIGNED', request_id, after={**audit, 'group': group.name, 'assignee': str(assignee.id) if assignee else None})


def auto_assign(p, key, t, request_id):
    """Apply the active ASSIGNMENT decision table (ADR-036) or, without one, the first matching active rule to a
    just-created record. Returns the rule, the decision table, or None."""
    from . import decision_tables as dt, tenancy
    decided = dt.assignment(t.organization, key, t)
    if decided is not None:
        table, index, row = decided
        if row is None: return None
        group, assignee = dt.choose(table, index, row, key, t)
        if not group: return None
        name = f'{table.name} · {row["label"] or index + 1}'
        _apply(p, key, t, group, assignee, f'결정 테이블: {name}', request_id,
               {'decision_table': table.code, 'row': index, 'strategy': row['then'].get('strategy', 'FIXED')})
        if row['then'].get('notify', True): _notify(t, name, group, assignee, '결정 테이블')
        return table
    for r in AssignmentRule.objects.filter(organization=t.organization, object_key=key, active=True, group__active=True).select_related('group', 'assignee').order_by('order', 'created_at'):
        if not matches(r, t): continue
        assignee = r.assignee if r.assignee_id and eligible(r.group, r.assignee) and tenancy.handlers([r.assignee], t) else None  # otherwise the group queue
        _apply(p, key, t, r.group, assignee, f'자동 할당 규칙: {r.name}', request_id, {'rule': str(r.id)})
        if r.notify: _notify(t, r.name, r.group, assignee, '자동 할당 규칙')
        return r
    return None


def _notify(t, name, group, assignee, source):
    notify_assigned(t, group, assignee, f'{source} "{name}"에 따라')


def notify_assigned(t, group, assignee, why, skip=None, reason=''):
    """Tells the assignee, or everyone in the group whose queue has the record. `t` is a ticket, a problem or a change."""
    people = [assignee] if assignee else [m.person for m in Membership.objects.filter(group=group, person__active=True, person__user__is_active=True).select_related('person')]
    from .contacts import shown
    from .itsm_flow import record_key, url
    object_key = record_key(t)
    if object_key == 'INCIDENT':
        from .secret_incidents import audience
        people = audience(t, people)
    link = url(object_key, t.id)
    label = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청', 'PROBLEM': '문제', 'CHANGE': '변경'}[object_key]
    subject = f'[{label} 배정] {t.number} {t.title}'[:200]
    body = f'{why} {group.name}' + (f' / {assignee.display_name}' if assignee else '') + '에 배정되었습니다.' + (f'\n사유: {reason}' if reason else '')
    key = uuid.uuid4().hex
    from . import tenancy
    for person in {x.id: x for x in tenancy.handlers(people, t) if x.id != skip}.values():
        Notification.objects.create(organization=t.organization, recipient=person, ticket=t if isinstance(t, Ticket) else None, kind='WORK_ASSIGNED',
                                    subject=shown(person, t, subject), body=shown(person, t, body), link=link, object_key=object_key, object_id=t.id, dispatch_key=key)


# ---------------------------------------------------------------- feedback

FEEDBACK_KINDS = {'IMPROVEMENT': '개선 요청', 'DEFECT': '결함 신고'}
FEEDBACK_LABELS = {'NEW': '접수', 'ACCEPTED': '검토 중', 'DONE': '반영 완료', 'REJECTED': '반려'}


def handler(p):
    return s.can_console(p) or 'ORG_ADMIN' in s.roles(p)


def feedback_query(p):
    from .object_security import row_filter
    qs = Feedback.objects.filter(organization=p.organization).select_related('created_by', 'handled_by')
    if not handler(p): qs = qs.filter(created_by=p)
    return row_filter(p, 'FEEDBACK', qs)


def feedback_get(p, ident, lock=False):
    qs = feedback_query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '피드백을 찾을 수 없습니다.', 404)
    return row


def feedback_actions(p, f):
    if not handler(p): return []
    acts = {'NEW': ['ACCEPT', 'REJECT'], 'ACCEPTED': ['COMPLETE', 'REJECT'], 'DONE': [], 'REJECTED': []}[f.status]
    from .statemachine import disabled
    off = disabled(p.organization, 'FEEDBACK')
    return [a for a in acts if a not in off]


def feedback_data(p, f, detail=False):
    d = dict(id=str(f.id), number=f.number, kind=f.kind, title=f.title, status=f.status, page=f.page, created_at=f.created_at.isoformat(),
             updated_at=f.updated_at.isoformat(), version=f.row_version, allowed_actions=feedback_actions(p, f),
             created_by=s.person_data(f.created_by), response=f.response)
    if detail:
        d.update(body=f.body, handled_by=s.person_data(f.handled_by) if f.handled_by_id else None)
    return d


def feedback_create(p, data, request_id, target):
    s.check_fields(data, ['kind', 'title', 'body', 'page'], ['kind', 'title', 'body'])
    if data['kind'] not in FEEDBACK_KINDS: s.fail('INVALID_FIELD', '유형은 IMPROVEMENT 또는 DEFECT입니다.')
    page = s.text(data, 'page', 300, False)
    if page and not page.startswith('/'): s.fail('INVALID_FIELD', '화면 주소는 /로 시작하는 경로입니다.')
    f = Feedback.objects.create(organization=p.organization, number=numbers.new(p.organization, 'FB'), kind=data['kind'],
                                title=s.text(data, 'title', 200), body=s.text(data, 'body', 10000), page=page, created_by=p)
    s.record(p, f, 'FEEDBACK_CREATED', request_id, after={'number': f.number, 'kind': f.kind})
    return feedback_data(p, f, True), 201


def feedback_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'response', 'expected_version'], ['action', 'expected_version'])
    f = feedback_get(p, target, True); s.version(f, data)
    act = data['action']
    if act not in feedback_actions(p, f): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    old = f.status
    f.status = {'ACCEPT': 'ACCEPTED', 'COMPLETE': 'DONE', 'REJECT': 'REJECTED'}[act]
    response = s.text(data, 'response', 4000, act in ('COMPLETE', 'REJECT'))
    if response: f.response = response
    f.handled_by = p
    s.bump(f)
    s.record(p, f, f'FEEDBACK_{act}', request_id, before={'status': old}, after={'status': f.status})
    return feedback_data(p, f, True), 200


# ---------------------------------------------------------------- command plumbing

OPS = {'sd_priority': set_priority, 'sd_rule_create': rule_create, 'sd_rule_update': rule_update,
       'fb_create': feedback_create, 'fb_action': feedback_action}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if op.startswith('sd_rule') and not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)


def replay(p, op, data, result, target):
    if op == 'sd_priority':
        from .catalog import get_request
        from .data_access import can_write
        t = get_request(p, target)
        if not (s.staff(p, t) or s.manager(p)) or not can_write(p, 'requests', t, 'requested_by', 'assignee_id'): s.fail('FORBIDDEN', '우선순위 지정 권한이 없습니다.', 403)
    elif op.startswith('sd_rule'):
        if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    else:
        feedback_get(p, target or result.get('id'))
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
