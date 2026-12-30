"""Comments on every record (C-18, G-53, ADR-111).

Incidents and service requests keep theirs in `Comment`, because an answer of the requester also moves their clock; every
other record uses `RecordComment`, which names the record by object_key and object_id. Both are append-only.

Whoever may open a record may comment on it. INTERNAL is read and written only by those who handle records of its kind
(`handles`); a reader who does not, such as the requester of a purchase or an employee reading an article, sees and
writes PUBLIC comments only. A record that is over takes no more of them (`closed`); what the product itself notes, such as
the result of a transferred record, still comes in through `note`. A comment changes nothing on the record: its version stays, and nobody who has a form open
is refused because of it.
"""
from . import contacts, services as s
from .models import RecordComment, Ticket

TICKETS = ('INCIDENT', 'SERVICE_REQUEST')
KEYS = ('PROBLEM', 'CHANGE', 'RELEASE', 'WORK_ORDER', 'KNOWLEDGE', 'SLA_CONTRACT', 'SLA_EVALUATION', 'ASSET', 'CI', 'CONTRACT', 'PURCHASE_REQUISITION', 'PURCHASE_ORDER', 'FEEDBACK')
NOTICED = ('PROBLEM', 'CHANGE', 'RELEASE', 'WORK_ORDER', 'KNOWLEDGE', 'SLA_CONTRACT', 'SLA_EVALUATION', 'ASSET')  # a notice names these records itself
OVER = {'KNOWLEDGE': ('RETIRED',), 'SLA_CONTRACT': ('CLOSED', 'CANCELLED'), 'SLA_EVALUATION': ('CLOSED',), 'ASSET': ('RETIRED', 'CANCELLED'), 'CI': ('RETIRED', 'MERGED'),
        'PURCHASE_REQUISITION': ('REJECTED', 'CANCELLED'), 'PURCHASE_ORDER': ('RECEIVED', 'CANCELLED'), 'FEEDBACK': ('DONE', 'REJECTED')}  # the processes: my_work.FINAL; a purchase contract has no end state
PEOPLE = ('requested_by', 'created_by', 'requester', 'assignee', 'owner', 'custodian')


def handles(p, key, obj):
    """Reads and writes internal comments and sees the reasons in the history."""
    if key in TICKETS: return s.staff(p, obj) or s.manager(p)
    if key in ('PROBLEM', 'CHANGE', 'RELEASE', 'KNOWLEDGE'):
        from .change_control import staff
        return staff(p)
    if key == 'ASSET':
        from .assets import full_reader
        return full_reader(p)
    if key == 'CI':
        from .cmdb import reader
        return reader(p)
    if key in ('PURCHASE_REQUISITION', 'PURCHASE_ORDER'):
        from .procurement import buyer, stock_manager
        return buyer(p) or key == 'PURCHASE_ORDER' and stock_manager(p)
    if key == 'FEEDBACK':
        from .service_desk import handler
        return handler(p)
    return True  # work orders, service level contracts, their evaluations and purchase contracts open only for those who handle them


def closed(key, obj):
    """Why the record takes no more comments, or None while it is open (C-18: none at the 종료 stage)."""
    from .my_work import FINAL
    if getattr(obj, 'status', None) not in (FINAL.get(key) or OVER.get(key, ())): return None
    if key in TICKETS and obj.status == 'CLOSED': more = ' 남길 내용이 있으면 재처리를 요청하거나 새로 등록하십시오.'
    elif key in FINAL and key != 'WORK_ORDER': more = ' 남길 내용이 있으면 새로 등록하십시오.'
    else: more = ''
    return '종료된 건에는 댓글을 쓸 수 없습니다.' + more


def check_open(key, obj):
    why = closed(key, obj)
    if why: s.fail('RECORD_CLOSED', why, 409)


def record(p, key, ident):
    """The record, when this person may open its page: the menu, the application and the record itself."""
    if key not in KEYS: s.fail('NOT_FOUND', '댓글을 쓸 수 있는 기록이 아닙니다.', 404)
    from .app_runtime import app_for, screen
    from .itsm_flow import url
    from .menu_access import path_allowed
    if not path_allowed(p, url(key, ident)): s.fail('FORBIDDEN', '이 기록을 볼 권한이 없습니다.', 403)
    app_for(p, key)
    return screen(key)['get'](p, ident)


def rows(p, key, obj):
    found = RecordComment.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).select_related('author')
    return found if handles(p, key, obj) else found.filter(visibility='PUBLIC')


def tab(key):
    def provider(p, obj, params):
        return dict(kind='timeline', empty='아직 댓글이 없습니다.',
                    items=[dict(title=c.author.display_name, at=c.created_at.isoformat(), actor=None, internal=c.visibility == 'INTERNAL', text=c.body) for c in rows(p, key, obj).order_by('created_at', 'id')])
    return provider


def until_closed(key, provider):
    """The 댓글 tab of a record that is over says why there is no form."""
    def wrapped(p, obj, params):
        out, why = provider(p, obj, params), closed(key, obj)
        if out and why: out['notice'] = why
        return out
    return wrapped


def command(key):
    """The form of the 댓글 tab: 내부 comes first and is what is saved when nothing else is picked (G-53)."""
    def choices(p, obj):
        inside = [dict(value='INTERNAL', label='내부 · 담당자만 표시')] if handles(p, key, obj) else []
        return {'visibility': inside + [dict(value='PUBLIC', label='공개 · 이 기록을 볼 수 있는 사람에게 표시')]}
    return dict(key='comment', label='댓글 등록', title='댓글 작성', url=f'/api/v1/records/{key}/{{id}}/comments', when=lambda p, d: True, choices=choices,
                fields=[dict(key='body', label='댓글', type='textarea', required=True),
                        dict(key='visibility', label='공개 범위', type='select', choices='visibility', required=True, no_blank=True)])


def note(p, key, obj, body):
    """An internal comment that a step of the product leaves, such as the result of a transferred record."""
    if isinstance(obj, Ticket):
        from .models import Comment
        return Comment.objects.create(organization_id=obj.organization_id, ticket=obj, author=p, visibility='INTERNAL', body=body)
    return RecordComment.objects.create(organization_id=obj.organization_id, object_key=key, object_id=obj.id, author=p, visibility='INTERNAL', body=body)


def authorize(p, op, target):
    record(p, op.removeprefix('cmt_'), target)


def mutate(p, op, data, request_id, target):
    key = op.removeprefix('cmt_')
    s.check_fields(data, ['body', 'visibility'], ['body', 'visibility'])
    obj = record(p, key, target)
    check_open(key, obj)
    visibility = data['visibility']
    if visibility not in ('PUBLIC', 'INTERNAL'): s.fail('INVALID_VISIBILITY', '댓글 공개 범위를 확인하십시오.')
    if visibility == 'INTERNAL' and not handles(p, key, obj): s.fail('FORBIDDEN', '내부 댓글 작성 권한이 없습니다.', 403)
    c = RecordComment.objects.create(organization=p.organization, object_key=key, object_id=obj.id, author=p, visibility=visibility, body=s.text(data, 'body'))
    s.record(p, obj, 'COMMENT_ADDED', request_id, after={'comment_id': str(c.id), 'visibility': visibility})
    if visibility == 'PUBLIC': _announce(p, key, obj)
    return s.comment_data(c), 201


def replay(p, op, data, result, target):
    key = op.removeprefix('cmt_')
    if not rows(p, key, record(p, key, target)).filter(id=s.identifier(result['id'])).exists(): s.fail('FORBIDDEN', '현재 댓글 접근 권한이 없습니다.', 403)
    return result


def listed(p, key, ident, params):
    obj = record(p, key, ident)
    return s.page(p, rows(p, key, obj), params, lambda c: contacts.shown(p, obj, s.comment_data(c)), f'comments:{key}:{ident}')


def _announce(p, key, obj):
    """N-66: a public comment reaches who registered the record and who handles it, when they may open it."""
    from .process_marks import inform, tell
    found = {x.id: x for x in (getattr(obj, name, None) for name in PEOPLE) if x is not None and x.id != p.id}
    people = [x for x in found.values() if x.active and _opens(x, key, obj)]
    if not people: return
    words = f'{p.display_name}님이 공개 댓글을 남겼습니다.'
    if key in NOTICED: return tell(key, obj, people, '댓글', words, skip=p.id)
    from .itsm_flow import url
    inform(obj, people, '댓글', words, url(key, obj.id))


def _opens(person, key, obj):
    try: return bool(record(person, key, obj.id))
    except s.BusinessError: return False
