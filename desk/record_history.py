"""The history of a record as a reader of an audit needs it (ADR-095): the latest first, to the second, who, what, the value
before and after, all in the words of the screen.

The status changes come from the business history. For those who handle the record, the changes of its group, assignee,
priority, title and planned times are added from the audit trail; an attribute hidden from the reader stays out.
"""
from . import services as s
from .models import AuditEvent, Group, Person

ITEMS = {'group_id': ('담당 그룹', 'group'), 'assignee_id': ('담당자', 'assignee'), 'priority': ('우선순위', 'priority'), 'title': ('제목', 'title'),
         'planned_start': ('시작 예정', 'planned_start'), 'planned_end': ('종료 예정', 'planned_end')}


def _handles(person, key, obj):
    if key in ('INCIDENT', 'SERVICE_REQUEST'): return s.staff(person, obj) or s.manager(person)
    from . import change_control as cc
    return cc.staff(person)


def changes(person, key, obj):
    if not _handles(person, key, obj): return []
    from .object_security import hidden_candidates
    hidden = hidden_candidates(person, key)
    found = []
    for e in AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id).select_related('actor').order_by('created_at'):
        before, after = e.before_data or {}, e.after_data or {}
        lines = [(k, before[k], after[k]) for k in ITEMS if k in before and k in after and before[k] != after[k] and ITEMS[k][1] not in hidden]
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
    return [dict(title=', '.join(f'{ITEMS[k][0]}: {shown(k, a)} → {shown(k, b)}' for k, a, b in lines), at=e.created_at.isoformat(), actor=e.actor.display_name) for e, lines in found]


def _by_system(obj, items):
    """What a scheduled job did is written as 시스템 (G-29): the record keeps the person in whose name the job ran."""
    reasons = {(e.after_data or {}).get('reason') for e in AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id, after_data__automatic=True)}
    if not reasons: return items
    return [dict(h, actor='시스템') if h.get('text') and h['text'] in reasons else h for h in items]


def present(person, key, obj, tab, related):
    """What a side tab shows: a history in full, newest first; comments with how long ago they were written."""
    if not related or related.get('kind') != 'timeline': return related
    if tab == 'comments': return dict(related, comments=True)
    if tab != 'history': return related
    from .process_lists import KEYS
    items = list(related['items'])
    if related.get('next_cursor') is None:
        if key in KEYS and key != 'WORK_ORDER': items += changes(person, key, obj)
        items.sort(key=lambda h: str(h.get('at') or ''), reverse=True)
    return dict(related, items=_by_system(obj, items), history=True)
