"""운영 시작 전 확인 (C-44, ADR-092, ADR-094): settings to look at before the first record.

Two kinds, kept apart on every screen: `locks` can never be changed after the first record (the form of the record numbers and
whether customers are kept apart); the others can be changed at any time and only the records already registered keep what they had.

Each item says what it is now, what the first record does to it and where it is changed. An administrator confirms it with
the value shown and can take the confirmation back, with a reason, until the first record; when the value changes afterwards
the item is open again. The first record of any kind closes every item: `starting`, called where every record takes its
number, writes down that it happened.

In the production environment nobody can register before the settings that lock are confirmed, on whichever way the record
comes in. Elsewhere, and for the settings that can be changed later, an administrator who registers on a screen is asked once;
anyone else registers without being stopped and the administrators are told.
"""
import uuid

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone

from . import numbers, services as s, tenancy
from .request_context import LAUNCH_PROMPT

HEADER = 'HTTP_X_LAUNCH_PROMPT'  # `ask`: the screen can show the question; `yes`: it was answered
URL = '/console/launch-checks'
KINDS = {'SR': '서비스 요청', 'INC': '장애', 'PRB': '문제', 'CHG': '변경', 'REL': '릴리스', 'WO': '작업지시'}
OPEN, CONFIRMED, CLOSED = 'OPEN', 'CONFIRMED', 'CLOSED'


# ---------------------------------------------------------------- the items

def _number_value(org):
    """What is confirmed: without the example, whose year changes by itself."""
    from .metadata import prop
    if not prop(org, 'number.sequential'): return '임의 문자'
    return f'순번 {prop(org, "number.digits")}자리 · 연도 {"넣음" if prop(org, "number.year") else "넣지 않음"}'


def _number(org):
    from .metadata import prop
    if not prop(org, 'number.sequential'): return 'INC-7F3A… · 임의 문자'
    return f'INC-{f"{timezone.localdate().year}-" if prop(org, "number.year") else ""}{"1".zfill(prop(org, "number.digits"))} · {_number_value(org)}'


def _latest(rows, key):
    out = {}
    for row in rows.filter(tenant__isnull=True).order_by('version'): out[getattr(row, key)] = row
    return out


def _span(minutes): return f'{minutes // 60}시간' if minutes % 60 == 0 else f'{minutes}분' if minutes < 60 else f'{minutes // 60}시간 {minutes % 60}분'


def _targets(org):
    from .itsm_rules import lowest
    from .models import SLAPolicy
    found = _latest(SLAPolicy.objects.filter(organization=org).select_related('calendar'), 'priority')
    if not found: return '정한 목표 없음 (장애의 응답·해결 시간을 재지 않음)'
    return ' / '.join(f'P{n} 응답 {_span(found[n].response_minutes)}, 해결 {_span(found[n].resolution_minutes)}' if n in found else f'P{n} 목표 없음' for n in range(1, lowest(org, 'INCIDENT') + 1))


def _deadlines(org):
    from .models import TimelinessPolicy
    from .timeliness import DEFAULT
    found = _latest(TimelinessPolicy.objects.filter(organization=org), 'ticket_type')
    def one(kind, label): return f'{label} {_span(found[kind].target_minutes)} ({found[kind].name})' if kind in found else f'{label} {_span(DEFAULT["target_minutes"])} (제품 기본값)'
    return ' / '.join([one('SERVICE_REQUEST', '서비스 요청'), one('INCIDENT', '장애')])


RECORDS = ('Ticket', 'Problem', 'ChangeRequest', 'Release', 'ChangeWorkOrder')


def first_record(org):
    """When the first record of any kind was registered; None before that."""
    from . import models
    with tenancy.everything():
        found = [getattr(models, name).objects.filter(organization=org).order_by('created_at').values_list('created_at', flat=True).first() for name in RECORDS]
    return min((at for at in found if at), default=None)


def _customer_mode(org):
    from .metadata import prop
    return '여러 고객사' if prop(org, 'customer.several') else '한 고객사'


def _calendars(org):
    from .models import BusinessCalendar
    rows = BusinessCalendar.objects.filter(organization=org).order_by('name')
    return ' / '.join(f'{c.name} {"".join("월화수목금토일"[d] for d in sorted(c.weekdays) if 0 <= d < 7)} {str(c.starts_at)[:5]}~{str(c.ends_at)[:5]}, 휴일 {len(c.holidays)}일' for c in rows) or '등록한 업무 달력 없음'


def _priorities(org):
    from .itsm_rules import matrix
    levels = ('상', '중', '하')
    def one(process, label): return f'{label} ' + ', '.join(f'영향 {levels[i]} ' + '·'.join(f'P{v}' for v in row) for i, row in enumerate(matrix(org, process)))
    return ' / '.join([one('INCIDENT', '장애'), one('SERVICE_REQUEST', '서비스 요청')]) + ' (긴급 상·중·하 순)'


def _lines(org):
    from .models import ProcessDefinition
    names = list(ProcessDefinition.objects.filter(organization=org, kind='APPROVAL', active=True, published__isnull=False).order_by('name').values_list('name', flat=True))
    return f'게시한 결재선 {len(names)}개: ' + ', '.join(names) if names else '게시한 결재선 없음'


def minimums(raw):
    """'ORG_ADMIN=2, AGENT=1' -> dict, or None. Roles are those of the product."""
    from .permissions import BUILTIN
    found = {}
    for pair in filter(None, (x.strip() for x in str(raw).split(','))):
        role, _, count = (x.strip() for x in pair.partition('='))
        if role not in BUILTIN or role == 'EVERYONE' or not count.isdigit() or int(count) > 99: return None
        found[role] = int(count)
    return found


def _staff(org):
    """Real people, whichever way they got the role."""
    from .metadata import prop
    from .admin_access import added, only_added
    from .models import Person
    from .role_members import Holders, usable
    from .templatetags.desk_tags import role_label
    wanted = minimums(prop(org, 'role.minimums')) or {}
    extra = Person.objects.filter(id__in=added(org)[0]).select_related('organization')
    def count(role): return usable(Holders(org, role).people()).exclude(id__in=[x.id for x in extra if only_added(x, [role])]).count()
    short = [(role, count(role), least) for role, least in wanted.items()]
    short = [f'{role_label(role)} {count}명(최소 {least}명)' for role, count, least in short if count < least]
    return '부족한 역할: ' + ', '.join(short) if short else '모든 역할이 최소 인원을 채웠습니다.'


def _item(no, label, url, locks, value, why, stored=None, owner='시스템 관리자'): return dict(no=no, label=label, url=url, locks=locks, value=value, stored=stored or value, why=why, owner=owner)


LATER = '언제든 바꿀 수 있습니다. '
SERVICE = '서비스 관리자'
ITEMS = {
    'number': _item('C-39', '건 번호 형식', '/console/properties', True, _number, '첫 건을 등록하면 자릿수, 연도, 순번 사용 여부를 바꿀 수 없습니다.', _number_value),
    'customers': _item('C-40', '고객사 구분', '/console/properties', True, _customer_mode, '첫 건을 등록하면 한 고객사로 쓸지 여러 고객사로 쓸지 바꿀 수 없습니다. 여러 고객사로 정하면 고객사는 운영 중에도 추가할 수 있습니다. 나중에 고객사가 늘 수 있으면 여러 고객사로 정하십시오.'),
    'calendar': _item('C-14', '업무 달력', '/console/sla', False, _calendars, LATER + '바꾼 달력은 그 뒤에 등록한 건부터 적용됩니다.', owner=SERVICE),
    'sla': _item('INC-15', '장애 응답·해결 목표', '/console/sla', False, _targets, LATER + '바꾼 목표는 그 뒤에 등록한 장애부터 적용됩니다.', owner=SERVICE),
    'deadline': _item('SR-14', '처리 기한 기준 (적기처리)', '/console/slm', False, _deadlines, LATER + '바꾼 기준은 그 뒤에 등록한 건부터 적용됩니다.', owner=SERVICE),
    'priority': _item('C-12', '우선순위 표', '/console/itsm-rules', False, _priorities, LATER + '바꾼 표는 그 뒤에 접수한 건부터 적용됩니다.', owner=SERVICE),
    'approval': _item('C-11', '결재선', '/console/approval-lines', False, _lines, LATER + '바꾼 결재선은 다음 상신부터 적용됩니다.'),
    'staff': _item('C-44', '역할별 최소 인원', '/console/access?tab=roles', False, _staff, LATER + '배정한 역할은 바로 적용됩니다.'),
}


LABELS = {True: {OPEN: '확정 필요', CONFIRMED: '확정', CLOSED: '잠김'}, False: {OPEN: '확인 필요', CONFIRMED: '확인함', CLOSED: '변경 가능'}}


def _confirmed(org, key):
    """The last confirmation, unless it was taken back."""
    from .models import LaunchCheck
    last = LaunchCheck.objects.filter(organization=org, item=key, action__in=['CONFIRMED', 'REOPENED']).select_related('actor').order_by('-created_at').first()
    return last if last and last.action == 'CONFIRMED' else None


def state(org, key, started=None):
    """`started`: whether the first record exists, when the caller knows."""
    item, last = ITEMS[key], _confirmed(org, key)
    stored = item['stored'](org)
    closed = bool(first_record(org)) if started is None else started
    same = bool(last and last.value == stored)
    now = CLOSED if closed else CONFIRMED if same else OPEN
    return dict(key=key, no=item['no'], label=item['label'], url=item['url'], locks=item['locks'], owner=item['owner'], value=item['value'](org), stored=stored,
                why='첫 건을 등록해 바꿀 수 없습니다.' + (' 고객사는 추가할 수 있습니다.' if key == 'customers' and stored == '여러 고객사' else '') if closed and item['locks'] else item['why'],
                state=now, changed=bool(last and not same and not closed),
                state_label=LABELS[item['locks']][now], tone=now if item['locks'] or now == CONFIRMED else 'FREE',
                confirmed_by=last.actor.display_name if last and same else None, confirmed_at=last.created_at if last and same else None)


def listing(org):
    started = bool(first_record(org))
    with tenancy.everything(): return [state(org, key, started) for key in ITEMS]


def waiting(org): return [row for row in listing(org) if row['state'] == OPEN]


def locked(org): return first_record(org) is not None


def refuse_locked(org, key):
    """For the command that changes a setting which the first record locks, whichever way it comes in."""
    at = first_record(org)
    if at: s.fail('SETTING_LOCKED', f"{ITEMS[key]['no']} {ITEMS[key]['label']}: 첫 건을 등록한 뒤에는 바꿀 수 없습니다.", 409, dict(setting=ITEMS[key]['no'], locked_at=at.isoformat()))


def badge(org, key):
    """For the page where the setting is changed (G-09)."""
    with tenancy.everything(): row = state(org, key)
    if not row['locks']: return dict(row, text='언제든 변경 (새 건부터)', tone='FREE')
    return dict(row, text='잠김' if row['state'] == CLOSED else '첫 건 이후 변경 불가')


# Settings that can be changed at any time, and from when a change counts (G-09). First matching address. The settings with
# locks show badge() instead, policies the time of the policy itself.
EFFECTS = (('/console/environment', '즉시'), ('/console/sso', '다음 로그인부터'), ('/console/security', '즉시'), ('/console/menus', '즉시'), ('/console/itsm-rules', '다음 등록·처리부터'),
           ('/console/decision-tables', '다음 등록·처리부터'), ('/console/scheduler', '다음 실행부터'), ('/console/automation', '다음 실행부터'), ('/console/conditions', '다음 판단부터'),
           ('/console/start-centers', '즉시'), ('/console/domains', '다음 저장부터'), ('/console/codes', '다음 저장부터'), ('/console/catalog', '새 신청부터'), ('/console/access', '즉시'),
           ('/console/notification-channels', '다음 발송부터'), ('/console/integrations', '다음 호출부터'), ('/console/external-systems', '다음 호출부터'), ('/console/publish-channels', '다음 발행부터'),
           ('/console/workflows', '게시할 때 적용 대상 선택'), ('/console/approval-lines', '다음 상신부터'), ('/console/screens', '게시부터'))


def effect(path):
    return next((text for start, text in EFFECTS if path == start or path.startswith(start + '/')), '')


def policy_rows(org):
    """The two settings on the list of policies."""
    with tenancy.everything(): rows = [state(org, key) for key, item in ITEMS.items() if item['locks']]
    return [dict(key='', no=r['no'], area='공통', label=r['label'], effect='첫 건 등록 전까지', current=r['value'], range='', url=URL, locked=r['state'] == CLOSED,
                 changed_by=r['confirmed_by'], changed_at=r['confirmed_at'].isoformat() if r['confirmed_at'] else None, reason=r['why']) for r in rows]


# ---------------------------------------------------------------- the first record

def starting(org, prefix):
    """A record of this kind is about to be registered. Costs one query once the first one is known."""
    from .models import LaunchCheck
    if prefix not in KINDS: return
    known = set(LaunchCheck.objects.filter(organization=org, item__in=ITEMS, action='STARTED').values_list('item', flat=True))
    left = [key for key in ITEMS if key not in known]
    if not left: return
    started = bool(first_record(org))  # registered before this list was kept, or before an item was added to it
    with tenancy.everything(): rows = [state(org, key, started) for key in left]
    undecided = [row for row in rows if row['state'] == OPEN]
    person, answer = _asker()
    must = [row for row in undecided if row['locks']]
    if must and _production():
        s.fail('GO_LIVE_NOT_CONFIRMED', '\n'.join(['운영 시작을 확정하지 않아 등록할 수 없습니다. 시스템 관리자가 [운영 시작 전 확인]에서 아래 설정을 먼저 확정해야 합니다.', *(f'· {row["no"]} {row["label"]}: {row["value"]}' for row in must)]),
               409, dict(settings=[row['no'] for row in must]))
    if undecided and answer == 'ask' and _administrator(person):
        s.fail('LAUNCH_NOT_CONFIRMED', '\n'.join(['첫 건입니다. 등록하기 전에 아래 설정이 맞는지 확인하십시오.', *(_line(row) for row in undecided)]), 409)
    made = [LaunchCheck(organization=org, item=row['key'], action='STARTED', value=row['stored'], actor=person if person and person.organization_id == org.id else None) for row in rows]
    LaunchCheck.objects.bulk_create(made, ignore_conflicts=True)
    if undecided and not (answer == 'yes' and _administrator(person)): _tell(org, made[0], prefix, undecided, person)


def _production():
    from .environments import current
    return current() == 'production'


def _line(row): return f'· {row["label"]}: {row["value"]}. ' + ('등록한 뒤에는 바꿀 수 없습니다.' if row['locks'] else row['why'])


def _asker():
    """(person, answer) of the request being served; (None, None) for work nobody asked for on a screen."""
    request = LAUNCH_PROMPT.get()
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated: return None, None
    from .models import Person
    return Person.objects.filter(user=user, active=True).first(), request.META.get(HEADER)


def _administrator(person):
    from .permissions import allowed
    return bool(person) and allowed(person, 'config.manage')


def _tell(org, row, prefix, undecided, person):
    from .models import Notification
    from .permissions import people_with
    body = '\n'.join([f'{person.display_name if person else "자동 처리"}: 첫 {KINDS[prefix]} 등록. 확인하지 않은 설정이 있습니다.', *(_line(x) for x in undecided)])
    for one in people_with(org, 'config.manage'):
        Notification.objects.create(organization=org, recipient=one, kind='RECORD_NOTICE', subject='[운영 시작] 확인하지 않은 설정이 있습니다', body=body, link=URL,
                                    object_key='SYSTEM', object_id=row.id, dispatch_key=uuid.uuid4().hex)


# ---------------------------------------------------------------- command, API and page

def require(p):
    from .permissions import require as need
    need(p, 'config.manage')


def authorize(p, operation, target):
    require(p)
    if target not in ITEMS: s.fail('NOT_FOUND', '확인할 설정을 찾을 수 없습니다.', 404)


def mutate(p, operation, given, request_id, target): return (reopen if operation == 'launch_reopen' else confirm)(p, given, request_id, target)


def confirm(p, given, request_id, target):
    from .models import LaunchCheck
    s.check_fields(given, ['value'], ['value'])
    row = _open_state(p, target)
    if given['value'] != row['stored']: s.fail('SETTING_CHANGED', '그 사이에 설정이 바뀌었습니다. 화면을 새로 고쳐 지금 값을 확인하십시오.', 409)
    if row['state'] == OPEN:
        made = LaunchCheck.objects.create(organization=p.organization, item=target, action='CONFIRMED', value=row['stored'], actor=p)
        s.record(p, made, 'LAUNCH_SETTING_CONFIRMED', request_id, after=dict(item=target, value=row['value']))
    return _answer(p, target, _did(row['locks']))


def reopen(p, given, request_id, target):
    """확정 풀기: until the first record, with a reason."""
    from .models import LaunchCheck
    s.check_fields(given, ['reason'], ['reason'])
    reason = s.text(given, 'reason', 500)
    row = _open_state(p, target)
    if row['state'] != CONFIRMED: s.fail('NOT_CONFIRMED', '확정하지 않은 설정입니다. 화면을 새로 고치십시오.', 409)
    made = LaunchCheck.objects.create(organization=p.organization, item=target, action='REOPENED', value=row['stored'], reason=reason, actor=p)
    s.record(p, made, 'LAUNCH_SETTING_REOPENED', request_id, after=dict(item=target, value=row['value'], reason=reason))
    return _answer(p, target, _undid(row['locks']))


def _open_state(p, target):
    with tenancy.everything(): row = state(p.organization, target)
    if row['state'] == CLOSED: s.fail('ALREADY_STARTED', '이미 등록한 건이 있어 확정하거나 풀 수 없습니다. 화면을 새로 고치십시오.', 409)
    return row


def _answer(p, target, what):
    from .models import LaunchCheck
    with tenancy.everything(): row = state(p.organization, target)
    last = LaunchCheck.objects.filter(organization=p.organization, item=target).select_related('actor').order_by('-created_at').first()
    return dict(public(row), item=target, what=what, by=last.actor.display_name, shown=timezone.localtime(last.created_at).strftime('%Y-%m-%d %H:%M'), reason=last.reason), 200


def _did(locks): return '확정' if locks else '확인'
def _undid(locks): return '확정 풀기' if locks else '확인 풀기'


def public(row): return {**{k: v for k, v in row.items() if k != 'stored'}, 'value_key': row['stored'], 'confirmed_at': row['confirmed_at'].isoformat() if row['confirmed_at'] else None}


def for_page(c):
    """The rows with the links this person may follow."""
    from .menu_access import path_allowed
    from .permissions import allowed
    may = {'/console/sla': c['is_service_manager'], '/console/slm': c['is_service_manager'], '/console/itsm-rules': c['is_service_manager'], '/console/approval-lines': allowed(c['actor'], 'workflow.manage'), '/console/access?tab=roles': c['can_iam']}
    return [dict(row, can_open=may.get(row['url'], True) and path_allowed(c['actor'], row['url'].partition('?')[0]), link=row['url'] + ('&' if '?' in row['url'] else '?')) for row in listing(c['org'])]


def show_list(request, c):
    """The settings still open, for the list on the home and on the console home. It opens by itself once in a login, on
    whichever of the two comes first, and on the way back from a setting."""
    c['launch_rows'] = [row for row in for_page(c) if row['state'] == OPEN]
    c['launch_now'] = bool(c['launch_rows']) and (request.GET.get('launch') == 'open' or not request.session.get('launch_shown'))
    if c['launch_now']: request.session['launch_shown'] = True
    return c['launch_rows']


def _history(x):
    locks = ITEMS[x.item]['locks']
    what = _did(locks) if x.action == 'CONFIRMED' else _undid(locks) if x.action == 'REOPENED' else '첫 건 등록으로 정해짐' if locks else '첫 건 등록'
    return dict(label=ITEMS[x.item]['label'], what=what, value=x.value, reason=x.reason, by=x.actor.display_name if x.actor else '자동 처리', at=x.created_at)


@login_required
def page(request):
    from django.http import HttpResponse
    from .models import LaunchCheck
    from .views import context
    try:
        c = context(request)
        require(c['actor'])
        c['launch_rows'] = for_page(c)
        c['launch_production'] = _production()
        c['launch_history'] = [_history(x) for x in LaunchCheck.objects.filter(organization=c['org'], item__in=ITEMS).select_related('actor').order_by('-created_at')[:100]]
        return render(request, 'desk/launch-checks.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
