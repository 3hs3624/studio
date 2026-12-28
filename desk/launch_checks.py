"""운영 시작 전 확인 (ADR-092): settings to look at before the first record.

Two kinds, kept apart on every screen: `locks` can never be changed after the first record; the others can be changed at any
time and only the records already registered keep what they had.

Each item says what it is now, what the first record does to it and where it is changed. An administrator confirms it with
the value shown; when the value changes afterwards the item is open again. The first record of a kind closes the item:
`starting`, called where every record takes its number, writes down that it happened. An administrator who registers it on
a screen while items are open is asked once; anyone else registers without being stopped and the administrators are told.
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


def _customers(org):
    from .models import Tenant
    names = list(Tenant.objects.filter(organization=org).order_by('-is_default', 'name').values_list('name', flat=True))
    return f'고객사 {len(names)}곳: ' + ', '.join(names[:5]) + (' 외' if len(names) > 5 else '')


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


def _any(*names):
    def passed(org):
        from . import models
        return any(getattr(models, name).objects.filter(organization=org).exists() for name in names)
    return passed


def _incident(org):
    from .models import Incident
    return Incident.objects.filter(ticket__organization=org).exists()


ITEMS = {
    'number': dict(label='건 번호 형식', url='/console/properties', prefixes=tuple(KINDS), locks=True, value=_number, stored=_number_value, passed=numbers.fixed,
                   why='첫 건을 등록하면 자릿수, 연도, 순번 사용 여부를 바꿀 수 없습니다.', closed='순번으로 등록한 건이 있어 바꿀 수 없습니다.'),
    'customers': dict(label='고객사 구분', url='/console/customers', prefixes=tuple(KINDS), locks=False, value=_customers, stored=_customers, passed=_any('Ticket', 'Problem', 'ChangeRequest', 'Release', 'ChangeWorkOrder'),
                      why='운영 중에도 언제든 추가할 수 있습니다. 이미 등록한 건, 자산, 구성항목은 등록할 때의 고객사에 남습니다.'),
    'sla': dict(label='장애 SLA 목표와 업무 달력', url='/console/sla', prefixes=('INC',), locks=False, value=_targets, stored=_targets, passed=_incident,
                why='언제든 바꿀 수 있습니다. 바꾼 목표는 그 뒤에 등록한 장애부터 적용됩니다.'),
    'deadline': dict(label='처리 기한 기준 (적기처리)', url='/console/slm', prefixes=('SR', 'INC'), locks=False, value=_deadlines, stored=_deadlines, passed=_any('Ticket'),
                     why='언제든 바꿀 수 있습니다. 바꾼 기준은 그 뒤에 등록한 건부터 적용됩니다.'),
}


LABELS = {True: {OPEN: '확정 필요', CONFIRMED: '확정', CLOSED: '잠김'}, False: {OPEN: '확인 필요', CONFIRMED: '확인함', CLOSED: '변경 가능'}}


def _applies(org, key):
    """The random form of numbers can be left at any time, so nothing is decided by a record."""
    from .metadata import prop
    return key != 'number' or prop(org, 'number.sequential')


def _confirmed(org, key):
    from .models import LaunchCheck
    return LaunchCheck.objects.filter(organization=org, item=key, action='CONFIRMED').select_related('actor').order_by('-created_at').first()


def state(org, key):
    item, last = ITEMS[key], _confirmed(org, key)
    stored = item['stored'](org)
    closed = item['passed'](org)
    same = bool(last and last.value == stored)
    now = CLOSED if closed else CONFIRMED if same else OPEN
    return dict(key=key, label=item['label'], url=item['url'], locks=item['locks'], value=item['value'](org), stored=stored, why=item['closed'] if closed and item['locks'] else item['why'],
                state=now, changed=bool(last and not same and not closed),
                state_label=LABELS[item['locks']][now], tone=now if item['locks'] or now == CONFIRMED else 'FREE',
                confirmed_by=last.actor.display_name if last and same else None, confirmed_at=last.created_at if last and same else None)


def listing(org):
    with tenancy.everything(): return [state(org, key) for key in ITEMS]


def waiting(org): return [row for row in listing(org) if row['state'] == OPEN]


def badge(org, key):
    """For the page where the setting is changed."""
    with tenancy.everything(): row = state(org, key)
    if not row['locks']: return dict(row, text='변경 가능', tone='FREE')
    return dict(row, text=row['state_label'] if row['state'] == CLOSED else '운영 전 결정')


# ---------------------------------------------------------------- the first record

def starting(org, prefix):
    """A record of this kind is about to be registered. Costs one query once the first one is known."""
    from .models import LaunchCheck
    keys = [key for key, item in ITEMS.items() if prefix in item['prefixes']]
    known = set(LaunchCheck.objects.filter(organization=org, item__in=keys, action='STARTED').values_list('item', flat=True)) if keys else set()
    left = [key for key in keys if key not in known and _applies(org, key)]
    if not left: return
    with tenancy.everything(): rows = [state(org, key) for key in left]
    undecided = [row for row in rows if row['state'] == OPEN]
    person, answer = _asker()
    if undecided and answer == 'ask' and _administrator(person):
        s.fail('LAUNCH_NOT_CONFIRMED', '\n'.join([f'첫 {KINDS[prefix]}입니다. 등록하기 전에 아래 설정이 맞는지 확인하십시오.', *(_line(row) for row in undecided)]), 409)
    made = [LaunchCheck(organization=org, item=row['key'], action='STARTED', value=row['stored'], actor=person if person and person.organization_id == org.id else None) for row in rows]
    LaunchCheck.objects.bulk_create(made, ignore_conflicts=True)
    if undecided and not (answer == 'yes' and _administrator(person)): _tell(org, made[0], prefix, undecided, person)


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


def mutate(p, operation, given, request_id, target):
    from .models import LaunchCheck
    s.check_fields(given, ['value'], ['value'])
    with tenancy.everything(): row = state(p.organization, target)
    if row['state'] == CLOSED: s.fail('ALREADY_STARTED', '이미 등록한 건이 있어 확정할 수 없습니다. 화면을 새로 고치십시오.', 409)
    if given['value'] != row['stored']: s.fail('SETTING_CHANGED', '그 사이에 설정이 바뀌었습니다. 화면을 새로 고쳐 지금 값을 확인하십시오.', 409)
    if row['state'] == OPEN:
        made = LaunchCheck.objects.create(organization=p.organization, item=target, action='CONFIRMED', value=row['stored'], actor=p)
        s.record(p, made, 'LAUNCH_SETTING_CONFIRMED', request_id, after=dict(item=target, value=row['value']))
    with tenancy.everything(): row = state(p.organization, target)
    return dict(public(row), item=target, confirmed_what=_did(row['locks']), confirmed_shown=timezone.localtime(row['confirmed_at']).strftime('%Y-%m-%d %H:%M')), 200


def _did(locks): return '확정' if locks else '확인'


def public(row): return {**{k: v for k, v in row.items() if k != 'stored'}, 'value_key': row['stored'], 'confirmed_at': row['confirmed_at'].isoformat() if row['confirmed_at'] else None}


def for_page(c):
    """The rows with the links this person may follow."""
    from .menu_access import path_allowed
    may = {'/console/properties': True, '/console/customers': c['can_iam'], '/console/sla': c['is_service_manager'], '/console/slm': c['is_service_manager']}
    return [dict(row, owner='서비스 관리자' if row['key'] in ('sla', 'deadline') else '사용자·권한 관리자', can_open=may[row['url']] and path_allowed(c['actor'], row['url'])) for row in listing(c['org'])]


@login_required
def page(request):
    from django.http import HttpResponse
    from .models import LaunchCheck
    from .views import context
    try:
        c = context(request)
        require(c['actor'])
        c['launch_rows'] = for_page(c)
        c['launch_history'] = [dict(label=ITEMS[x.item]['label'], what=_did(ITEMS[x.item]['locks']) if x.action == 'CONFIRMED' else '첫 건 등록으로 정해짐' if ITEMS[x.item]['locks'] else '첫 건 등록', value=x.value, by=x.actor.display_name if x.actor else '자동 처리', at=x.created_at)
                               for x in LaunchCheck.objects.filter(organization=c['org'], item__in=ITEMS).select_related('actor').order_by('-created_at')[:100]]
        return render(request, 'desk/launch-checks.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
