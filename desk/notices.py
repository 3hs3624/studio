"""공지 (ADR-077): interruptions, maintenance windows and other news of the services, for everybody of the organization.

A service manager writes them. A notice is shown on the home page while it is running or announced, and on /notices with
the earlier ones. Everybody can be told with an app notice when it is published.
"""
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import services as s
from .api import command, endpoint, query
from .models import NOTICE_KINDS, Person, ServiceNotice

LABELS = dict(zip(NOTICE_KINDS, ['서비스 중단', '점검', '안내']))
AHEAD = timedelta(days=7)  # an announced notice appears on the home page this long before it starts


def current(organization, now=None):
    now = now or timezone.now()
    return ServiceNotice.objects.filter(organization=organization, starts_at__lte=now + AHEAD).filter(Q(ends_at__isnull=True) | Q(ends_at__gte=now)).order_by('starts_at')


def data(row, now=None):
    now = now or timezone.now()
    state = '종료' if row.ends_at and row.ends_at < now else '예정' if row.starts_at > now else '진행 중'
    return dict(id=str(row.id), kind=row.kind, kind_label=LABELS[row.kind], title=row.title, body=row.body, starts_at=row.starts_at.isoformat(), ends_at=row.ends_at.isoformat() if row.ends_at else None,
                state=state, author=row.created_by.display_name, version=row.row_version)


def authorize(p, op, target):
    if op not in ('notice_create', 'notice_update'): s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if not s.manager(p): s.fail('FORBIDDEN', '공지는 서비스 관리자가 등록합니다.', 403)


def _moment(payload, key, required=True):
    raw = payload.get(key)
    if raw in (None, '') and not required: return None
    at = parse_datetime(raw) if isinstance(raw, str) else None
    if not at: s.fail('INVALID_DATE', '시각을 입력하십시오.')
    return timezone.make_aware(at) if timezone.is_naive(at) else at


def _edit(row, payload):
    if 'kind' in payload:
        if payload['kind'] not in LABELS: s.fail('INVALID_FIELD', '공지 종류를 확인하십시오.')
        row.kind = payload['kind']
    for name, size in (('title', 200), ('body', 10000)):
        if name in payload: setattr(row, name, s.text(payload, name, size))
    if 'starts_at' in payload: row.starts_at = _moment(payload, 'starts_at')
    if 'ends_at' in payload: row.ends_at = _moment(payload, 'ends_at', False)
    if row.ends_at and row.ends_at < row.starts_at: s.fail('INVALID_PERIOD', '종료 시각은 시작 시각 이후여야 합니다.')


FIELDS = ['kind', 'title', 'body', 'starts_at', 'ends_at']


def mutate(p, op, payload, request_id, target):
    if op == 'notice_create':
        s.check_fields(payload, [*FIELDS, 'tell'], ['kind', 'title', 'body', 'starts_at'])
        row = ServiceNotice(organization=p.organization, created_by=p)
        _edit(row, payload)
        row.save()
        s.record(p, row, 'SERVICE_NOTICE_PUBLISHED', request_id, after=data(row))
        if payload.get('tell') is True:
            from .process_marks import inform
            inform(row, Person.objects.filter(organization=p.organization, active=True, user__is_active=True).exclude(id=p.id), f'공지 · {LABELS[row.kind]}', f'{row.title}\n{row.body}'[:2000], '/notices')
        return data(row), 201
    s.check_fields(payload, [*FIELDS, 'expected_version'], ['expected_version'])
    row = ServiceNotice.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not row: s.fail('NOT_FOUND', '공지를 찾을 수 없습니다.', 404)
    s.version(row, payload)
    before = data(row)
    _edit(row, payload)
    s.bump(row)
    s.record(p, row, 'SERVICE_NOTICE_UPDATED', request_id, before=before, after=data(row))
    return data(row), 200


@endpoint(['GET', 'POST'])
def api(request, id=None):
    if request.method == 'POST': return command(request, 'notice_update' if id else 'notice_create', id)
    query(request, [])
    return {'items': [data(x) for x in ServiceNotice.objects.filter(organization=request.actor.organization).select_related('created_by').order_by('-starts_at')[:100]]}


@login_required
def page(request):
    from .sam_views import _render

    def build(c, p):
        rows = ServiceNotice.objects.filter(organization=p.organization).select_related('created_by').order_by('-starts_at')[:100]
        c.update(notices=[dict(data(x), row=x) for x in rows], notice_kinds=list(LABELS.items()), can_write=s.manager(p))
    return _render(request, 'notices.html', build)
