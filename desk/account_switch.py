"""통합테스트 계정 전환 (ADR-100): the test administrator goes on as another account without its password.

Only a session that signed in as ADMIN has it, only while that account holds `account.switch` (the system administrator
role), and only in a development or staging environment where nothing was registered in production (ADR-102). The session
remembers who signed in, so the choice stays in the top bar after a switch and leads back. Every switch is written to the
access log with the account that signed in.
"""
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import services as s, tenancy
from .first_accounts import ADMIN, current, old
from .models import LoginSession, Person
from .permissions import allowed

KEY = 'account_switch'  # session: who signed in, and with which authorization
ENVIRONMENTS = ('development', 'staging')


def enabled():
    from .environments import current, used_in_production
    return current() in ENVIRONMENTS and not used_in_production()


def may(person): return enabled() and person.user.username in (ADMIN, old(ADMIN)) and person.user.username == current(ADMIN) and allowed(person, 'account.switch')


def signed_in(request):
    """The account that signed in, when this session may switch; None otherwise."""
    kept = request.session.get(KEY)
    person = Person.objects.select_related('user', 'organization').filter(**({'id': kept['person']} if kept else {'user': request.user})).first()
    return person if person and may(person) else None


def broken(request):
    """A switched session ends when the account that signed in was stopped, revoked or lost the right."""
    from .security import binding
    kept = request.session.get(KEY)
    if not kept: return False
    person = signed_in(request)
    return not person or kept['binding'] != binding(person)


def _usable(person): return person.active and person.user.is_active and not (person.expires_on and person.expires_on < timezone.localdate())


def choices(request, actor):
    """What the top bar of every screen shows, or None."""
    if KEY not in request.session and actor.user.username not in (ADMIN, old(ADMIN)): return None  # nearly every request
    origin = signed_in(request)
    if not origin: return None
    people = Person.objects.filter(organization=origin.organization).select_related('user', 'profile').order_by('user__username')
    return dict(origin=origin, switched=origin.id != actor.id,
                accounts=[dict(id=p.id, username=p.user.username, name=p.display_name, current=p.id == actor.id, usable=_usable(p)) for p in people])


@require_POST
@login_required
def switch(request):
    from .security import SESSION_KEY
    from .security_policy import allowed_ip, expired
    origin = signed_in(request)
    if not origin: return HttpResponse('계정 전환을 쓸 수 없는 계정이거나 환경입니다.', status=403)
    try: target = Person.objects.select_related('user', 'organization').filter(organization=origin.organization, id=s.identifier(request.POST.get('person', ''))).first()
    except s.BusinessError: target = None
    if not target: return HttpResponse('전환할 계정을 고르십시오.', status=422)
    if not _usable(target) or expired(target): return HttpResponse('사용할 수 없는 계정으로는 전환할 수 없습니다.', status=422)
    if not allowed_ip(target, request): return HttpResponse('이 네트워크에서는 그 계정을 쓸 수 없습니다.', status=422)
    if target.user_id == request.user.pk: return redirect('/')
    before = request.user.username
    kept = request.session.get(KEY) or dict(person=str(origin.id), binding=request.session[SESSION_KEY], auth_method=request.session.get('auth_method'), mfa=request.session.get('mfa_verified_for'))
    old = LoginSession.objects.filter(session_key=request.session.session_key).first()
    if old: LoginSession.objects.filter(id=old.id).update(revoked=True)
    request.account_switch = f'{origin.user.username} 로그인 · {before} → {target.user.username}'
    with tenancy.everything():  # the authorization is compared outside the choice of a customer
        login(request, target.user, backend='desk.auth_backend.PolicyBackend')
    if target.id == origin.id:
        if kept['auth_method']: request.session['auth_method'] = kept['auth_method']
        if kept['mfa']: request.session['mfa_verified_for'] = kept['mfa']
    else: request.session[KEY] = kept
    if old: LoginSession.objects.filter(session_key=request.session.session_key).update(started_at=old.started_at)  # switching does not lengthen the session
    return redirect('/')
