"""The history of a record as a reader of an audit needs it (ADR-095): the latest first, to the second, who, what, the value
before and after, all in the words of the screen.

The status changes come from the business history, or from the audit trail for records that keep none (`logged`). For
those who handle the record, 처리 이력 also holds what leaves the status as it is (ADR-111): assignments with their reason,
every vote of an approval, records it was transferred to or from, and the changes of priority, title and planned times.
An attribute hidden from the reader stays out.
"""
from datetime import timedelta

from .models import ApprovalSeat, AuditEvent, ChangeApproval, Group, Person, WorkAssignment
from .record_comments import handles

ITEMS = {'group_id': ('담당 그룹', 'group'), 'assignee_id': ('담당자', 'assignee'), 'priority': ('우선순위', 'priority'), 'title': ('제목', 'title'),
         'planned_start': ('시작 예정', 'planned_start'), 'planned_end': ('종료 예정', 'planned_end')}


ASSIGNED = {'GROUP': '작업그룹 할당', 'PERSON': '담당자 이관', 'TAKE': '담당 접수'}
ONCE = timedelta(seconds=2)  # rows of one command


def _by(row, name='actor'):
    return getattr(row, name).display_name + (f' (대결: {row.on_behalf_of.display_name})' if row.on_behalf_of_id else '')


def assignments(key, obj):
    def side(group, who): return (group.name if group else '-') + (f' / {who.display_name}' if who else ' (담당자 미지정)')
    rows = WorkAssignment.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).select_related('from_group', 'to_group', 'from_person', 'to_person', 'actor', 'on_behalf_of')
    return [(r.created_at, dict(title=f'{ASSIGNED[r.kind]}: {side(r.from_group, r.from_person)} → {side(r.to_group, r.to_person)}', at=r.created_at.isoformat(), actor=_by(r), text=r.reason)) for r in rows]


def votes(key, obj):
    """Each decision of an approval line, and of the approvals of a change that runs without one."""
    from .approval_lines import STATES
    out = []
    for x in ApprovalSeat.objects.filter(organization_id=obj.organization_id, round__object_key=key, round__object_id=obj.id, state__in=['APPROVED', 'REJECTED'], decided_at__isnull=False).select_related('person', 'decided_by'):
        word = {'APPROVED': '동의', 'REJECTED': '부동의'}[x.state] if x.kind == 'AGREE' else STATES[x.state]
        who = x.decided_by or x.person
        out.append(dict(title=f'결재 · {x.label}: {word}', at=x.decided_at.isoformat(), actor=who.display_name + (f' ({x.person.display_name} 대리)' if who.id != x.person_id else ''), text=x.reason))
    if key == 'CHANGE':
        for x in ChangeApproval.objects.filter(change=obj, decided_at__isnull=False).exclude(decision='PENDING').select_related('approver', 'decided_by'):
            out.append(dict(title=f"변경 승인 · {x.round}차: {'승인' if x.decision == 'APPROVED' else '반려'}", at=x.decided_at.isoformat(), actor=x.decided_by.display_name + f' (대결: {x.approver.display_name})' if x.decided_by_id else x.approver.display_name, text=x.reason))
    return out


def transfers(person, key, obj):
    from .itsm_flow import transfer_items
    return [dict(x, title='이관 · ' + x['title']) for x in transfer_items(person, key, obj)]


def changes(person, key, obj):
    if not handles(person, key, obj): return []
    from .object_security import hidden_candidates
    hidden = hidden_candidates(person, key)
    given = [] if hidden & {'group', 'assignee'} else assignments(key, obj)
    found = []
    for e in AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id).select_related('actor').order_by('created_at'):
        before, after = e.before_data or {}, e.after_data or {}
        lines = [(k, before[k], after[k]) for k in ITEMS if (k not in ('group_id', 'assignee_id') or not any(abs(e.created_at - at) < ONCE for at, _ in given)) and k in before and k in after and before[k] != after[k] and ITEMS[k][1] not in hidden]
        if lines: found.append((e, lines))
    ids = {str(v) for _, lines in found for k, *pair in lines if k in ('group_id', 'assignee_id') for v in pair if v}
    names = {str(g.id): g.name for g in Group.objects.filter(id__in=ids)} | {str(p.id): p.display_name for p in Person._base_manager.filter(id__in=ids).select_related('profile')}

    def shown(k, value):
        if value in (None, ''): return '미지정' if k in ('group_id', 'assignee_id') else '-'
        if k in ('group_id', 'assignee_id'): return names.get(str(value), '-')
        if k == 'priority': return f'P{value}'.replace('PP', 'P')
        if k.startswith('planned_'):
            from .templatetags.desk_tags import local_time
            return local_time(value)
        return value
    return [dict(title=', '.join(f'{ITEMS[k][0]}: {shown(k, a)} → {shown(k, b)}' for k, a, b in lines), at=e.created_at.isoformat(), actor=e.actor.display_name) for e, lines in found] + [item for _, item in given]


def _by_system(obj, items):
    """What a scheduled job did is written as 시스템 (G-29): the record keeps the person in whose name the job ran."""
    reasons = {(e.after_data or {}).get('reason') for e in AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id, after_data__automatic=True)}
    if not reasons: return items
    return [dict(h, actor='시스템') if h.get('text') and h['text'] in reasons else h for h in items]


# ---------------------------------------------------------------- records without a history of their own

EVENTS = {
    'WORK_ORDER_CREATED': '작업지시 등록', 'WORK_ORDER_ARRANGED': '순서 · 일정 변경', 'WORK_ORDER_TAKE': '담당 접수', 'WORK_ORDER_START': '작업 시작', 'WORK_ORDER_DONE': '작업 완료',
    'WORK_ORDER_GIVE_BACK': '그룹에 되돌림', 'WORK_ORDER_CANCEL': '작업지시 취소', 'WORK_ORDER_FOLLOW_UP': '실패 처리 결정',
    'CI_CREATED': '구성항목 등록', 'CI_UPDATED': '정보 변경', 'CI_UPDATED_BY_CHANGE': '변경으로 반영', 'CI_MERGED': '중복 항목 병합',
    'PURCHASE_REQUESTED': '구매 요청', 'PURCHASE_REQUEST_DECIDED': '구매 요청 처리', 'PURCHASE_ORDER_DRAFTED': '발주 초안 작성', 'PURCHASE_ORDER_RELEASE': '발주 확정', 'PURCHASE_ORDER_CANCEL': '발주 취소',
    'BUY_CONTRACT': '계약 등록', 'CONTRACT_RENEWED': '갱신 계약 등록',
    'FEEDBACK_CREATED': '피드백 등록', 'FEEDBACK_ACCEPT': '검토 시작', 'FEEDBACK_COMPLETE': '반영 완료', 'FEEDBACK_REJECT': '반려',
}
FIRST = ('WORK_ORDER_CREATED', 'CI_CREATED', 'PURCHASE_REQUESTED', 'PURCHASE_ORDER_DRAFTED', 'BUY_CONTRACT', 'CONTRACT_RENEWED', 'FEEDBACK_CREATED')
FACTS = {'status': '상태', 'name': '이름', 'type': '유형', 'serial_number': '일련번호', 'owner_group': '담당 그룹', 'critical': '핵심 서비스', 'location': '위치', 'description': '설명'}


def logged(key):
    """처리 이력 from the audit trail. Whoever does not handle the record sees what happened and when, not the reasons."""
    def provider(person, obj, params):
        from .app_runtime import labels
        from .object_security import hidden_candidates
        inside, hidden = handles(person, key, obj), hidden_candidates(person, key)
        states, names = _states(person, key), {**FACTS, **labels(person, key)}
        if key == 'CI':
            names = {**names, **_ci_names(person.organization)}

        def word(k, v):
            if v in (None, ''): return '-'
            return {True: '예', False: '아니오'}.get(v, str(v)) if isinstance(v, bool) else states.get(v, v) if k == 'status' else v
        items, first = [], False
        for e in AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id, action__in=EVENTS).select_related('actor').order_by('created_at'):
            before, after = e.before_data or {}, e.after_data or {}
            title, first = EVENTS[e.action], first or e.action in FIRST
            if e.action == 'PURCHASE_REQUEST_DECIDED': title = states.get(after.get('status'), title)
            lines = [f'{names.get(k, k)}: {word(k, before[k])} → {word(k, after[k])}' for k in before if k in after and before[k] != after[k] and k not in hidden and (inside or k == 'status')]
            if key in ('WORK_ORDER', 'FEEDBACK'): lines = []  # the name of the step says it
            items.append(dict(title=title + (f" · {', '.join(lines)}" if lines else ''), at=e.created_at.isoformat(), actor=e.actor.display_name, text=(after.get('note') or after.get('reason') or '') if inside else ''))
        if key == 'PURCHASE_ORDER': items += _goods(obj, inside)
        if not first:  # loaded without a command: the record itself says when it began
            who = getattr(obj, 'created_by', None) or getattr(obj, 'requester', None)
            items.append(dict(title='등록', at=obj.created_at.isoformat(), actor=who.display_name if who else None))
        return dict(kind='timeline', empty='처리 이력이 없습니다.', items=items)
    return provider


def _states(person, key):
    from .app_runtime import status_labels
    if key in ('PURCHASE_REQUISITION', 'PURCHASE_ORDER'):
        from .templatetags.desk_tags import purchase_label
        return {k: purchase_label(k) for k in ('PENDING', 'APPROVED', 'REJECTED', 'ORDERED', 'CANCELLED', 'DRAFT', 'PART_RECEIVED', 'RECEIVED')} | status_labels(person.organization, key)
    return status_labels(person.organization, key)


def _ci_names(organization):
    from .models import CiTypeAttribute
    return dict(CiTypeAttribute.objects.filter(organization=organization).values_list('key', 'label'))


def _goods(order, inside):
    text = lambda r: r.reason if inside else ''
    return [dict(title=f'입고 · {r.quantity}개 ({r.reference})', at=r.created_at.isoformat(), actor=r.received_by.display_name, text=text(r)) for r in order.goodsreceipt_set.select_related('received_by')] + \
           [dict(title=f'반품 · {r.quantity}개 ({r.reference})', at=r.created_at.isoformat(), actor=r.returned_by.display_name, text=text(r)) for r in order.returns.select_related('returned_by')]


def _without(items, base):
    """Leaves out a transfer whose status change stands in the history already."""
    ended = [h['at'] for h in base if '이관' in h['title']]
    from django.utils.dateparse import parse_datetime
    at = lambda v: v if hasattr(v, 'tzinfo') else parse_datetime(v)
    return [x for x in items if not any(abs(at(x['at']) - at(e)) < ONCE for e in ended)]


def present(person, key, obj, tab, related):
    """What a side tab shows: a history in full, newest first; comments with how long ago they were written."""
    if not related or related.get('kind') != 'timeline': return related
    if tab == 'comments': return dict(related, comments=True)
    if tab != 'history': return related
    from .process_lists import KEYS
    items = list(related['items'])
    if related.get('next_cursor') is None:
        if handles(person, key, obj):
            items += votes(key, obj)
            if key in KEYS and key != 'WORK_ORDER': items += _without(transfers(person, key, obj), related['items']) + changes(person, key, obj)
        items.sort(key=lambda h: h['at'] if isinstance(h.get('at'), str) else h['at'].isoformat() if h.get('at') else '', reverse=True)
    return dict(related, items=_by_system(obj, items), history=True)
