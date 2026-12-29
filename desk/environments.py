"""운영 환경 선택 (ADR-102): whether this installation is the development, the staging or the production environment.

A system administrator chooses it on the screen, for the first time right after the installation. Until somebody does, the
server setting STUDIO_ENVIRONMENT applies, as before. An installation that was in use before this choice existed is not asked
(migration 0101 leaves a row without a value: "follow the server setting") and keeps its environment.

`current()` is the only reader; nothing else looks at settings.STUDIO_ENVIRONMENT. The choice belongs to the installation, not
to an organization, and is never carried by a configuration package.
"""
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from . import services as s, tenancy
from .access_cache import read_cached

URL = '/console/environment'
LABELS = {'development': '개발 환경', 'staging': '검증 환경', 'production': '운영 환경'}
UNNAMED = '환경 미지정'
ABOUT = {
    'development': '기능과 설정을 만들고 시험합니다. temp-admin이 다른 계정으로 바로 전환할 수 있습니다.',
    'staging': '운영에 올리기 전에 확인합니다. temp-admin이 다른 계정으로 바로 전환할 수 있습니다.',
    'production': '실제 업무에 씁니다. 계정 전환을 쓸 수 없고, 건 번호 형식과 고객사 구분을 확정해야 건을 등록할 수 있습니다.',
}


# ---------------------------------------------------------------- reading

@read_cached('environment_choices')
def _choices():
    """[(value, when)], oldest first; an empty value follows the server setting."""
    from .models import EnvironmentChoice
    return list(EnvironmentChoice.objects.order_by('created_at').values_list('value', 'created_at'))


def current():
    rows = _choices()
    return rows and rows[-1][0] or settings.STUDIO_ENVIRONMENT


def chosen(): return bool(_choices())


def label(value): return LABELS.get(value, UNNAMED)


def administrator(p): return 'ORG_ADMIN' in s.roles(p)


def shown(p):
    """What the screens say to this person: system administrators see all three, everyone else only 개발 and 검증."""
    now = current()
    return label(now) if administrator(p) or now in ('development', 'staging') else ''


def used_in_production():
    """A record of the business was registered while this installation was the production environment. Going on as another
    account without its password stays closed then, whatever is chosen later."""
    from . import models
    from .launch_checks import RECORDS
    spans, now, since = [], settings.STUDIO_ENVIRONMENT, None
    for value, at in _choices():
        value = value or settings.STUDIO_ENVIRONMENT
        if value == now: continue
        if now == 'production': spans.append((since, at))
        now, since = value, at
    if now == 'production': spans.append((since, None))
    with tenancy.everything():
        for start, end in spans:
            inside = {**({'created_at__gte': start} if start else {}), **({'created_at__lt': end} if end else {})}
            if any(getattr(models, name).objects.filter(**inside).exists() for name in RECORDS): return True
    return False


# ---------------------------------------------------------------- command

def require(p):
    if not administrator(p): s.fail('FORBIDDEN', '운영 환경은 시스템 관리자만 선택할 수 있습니다.', 403)


def authorize(p, operation, target): require(p)


def mutate(p, operation, given, request_id, target):
    from .models import EnvironmentChoice, Organization
    s.check_fields(given, ['value', 'expected', 'reason'], ['value', 'expected'])
    list(Organization.objects.select_for_update().order_by('id').values_list('id', flat=True))  # one choice at a time for the installation
    first, before = not chosen(), current()
    if given['value'] not in LABELS: s.fail('INVALID_FIELD', '개발 환경, 검증 환경, 운영 환경 가운데 하나를 고르십시오.')
    if given['expected'] != ('' if first else before): s.fail('SETTING_CHANGED', '그 사이에 다른 관리자가 환경을 선택했습니다. 화면을 새로 고쳐 확인하십시오.', 409)
    if first: reason = '최초 설치 시 선택'
    else:
        reason = s.text(given, 'reason', 500)
        if given['value'] == before: s.fail('NOT_CHANGED', f'지금도 {label(before)}입니다. 다른 환경을 고르십시오.', 409)
    made = EnvironmentChoice.objects.create(value=given['value'], before=before, reason=reason, actor=p)
    s.record(p, made, 'ENVIRONMENT_CHOSEN', request_id, dict(value=label(before)), dict(value=label(made.value), reason=reason))
    return dict(value=made.value, label=label(made.value)), 200


# ---------------------------------------------------------------- pages

def options(selected): return [dict(value=k, label=v, about=ABOUT[k], selected=k == selected) for k, v in LABELS.items()]


def ask(c):
    """On the home and the console home, until the environment of a new installation is chosen."""
    if chosen() or not administrator(c['actor']): return False
    c['environment_ask'] = options(current())
    c['environment_next'] = ('/console' if c['console_mode'] else '/') + '?launch=open'  # then the settings to confirm
    return True


@login_required
def page(request):
    from django.http import HttpResponse
    from .models import EnvironmentChoice
    from .views import context
    try:
        c = context(request)
        require(c['actor'])
        now = current()
        c.update(environment_now=now, environment_label=label(now), environment_first=not chosen(), environment_expected=now if chosen() else '',
                 environment_options=options(now), environment_production_records=used_in_production(),
                 environment_history=[dict(at=x.created_at, before=label(x.before), after=label(x.value), reason=x.reason, by=x.actor.display_name)
                                      for x in EnvironmentChoice.objects.exclude(value='').select_related('actor').order_by('-created_at')[:100]])
        return render(request, 'desk/environment.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
