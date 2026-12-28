"""SSO login routes and the console pages for SSO providers and notification channels."""
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET
from . import services as s, sso
from .api import endpoint, body
from .models import IdentityProvider, NotificationChannel, NotificationDelivery, Person
from .notification_delivery import ADAPTERS, EVENT_KINDS, record_number
from .permissions import require
from .views import context


@require_GET
def sso_start(request, slug):
    try:
        destination = request.GET.get('next', '/')
        if not url_has_allowed_host_and_scheme(destination, {request.get_host()}, require_https=request.is_secure()):
            destination = '/'
        url = sso.start(request, slug)
        request.session['sso_next'] = destination
        return redirect(url)
    except sso.SSOError as exc:
        return redirect('/login/?sso_error=' + exc.code)


@require_GET
def sso_callback(request, slug):
    from .security import evidence
    if (request.session.get('sso_pending') or {}).get('again'): return recheck_done(request, slug)
    try:
        person, idp_mfa = sso.complete(request, slug)
    except sso.SSOError as exc:
        # Recorded after complete() rolled back, and under the provider's organization so the integration
        # operations console (ADR-033) can count SSO failures; denials raised inside the transaction do not persist.
        import uuid
        from .models import IdentityProvider, SecurityEvent
        provider = IdentityProvider.objects.filter(slug=slug).only('organization_id').first()
        SecurityEvent.objects.create(organization_id=provider.organization_id if provider else None, person=None, action='SSO_FAILED',
                                     request_id=getattr(request, 'request_id', uuid.uuid4()))
        return redirect('/login/?sso_error=' + exc.code)
    from .views import resumed
    destination = resumed(request.session, person.user_id, request.session.pop('sso_next', '/'))
    from .security_policy import state
    if not idp_mfa and state(person).mfa_secret:
        # Existing local second factor still applies when the IdP did not assert MFA.
        evidence('MFA_CHALLENGE', person, request)
        request.session['pending_mfa_user'] = person.user_id
        request.session['pending_mfa_time'] = timezone.now().timestamp()
        request.session['pending_mfa_next'] = destination
        request.session['pending_auth_method'] = 'SSO'
        return redirect('/login/mfa/')
    login(request, person.user, backend='desk.auth_backend.PolicyBackend')
    request.session['auth_method'] = 'SSO'
    if idp_mfa:
        request.session['mfa_verified_for'] = str(person.id)
    evidence('SSO_LOGIN', person, request)
    return redirect(destination)


@require_GET
@login_required
def recheck_start(request, slug):
    """The window the identity check opens for a person who signs in through SSO (ADR-094)."""
    try: return redirect(sso.start(request, slug, again=True))
    except sso.SSOError as exc: return _recheck_page(request, exc)


def _recheck_page(request, refused=None):
    response = render(request, 'desk/sso-recheck.html', dict(refused=sso.MESSAGES.get(refused.code, sso.MESSAGES['IDP_ERROR']) if refused else ''))
    response['Cache-Control'] = 'no-store'
    return response


def recheck_done(request, slug):
    from .account_views import confirmed
    from .security import evidence
    if not request.user.is_authenticated: return redirect('/login/')
    person = Person.objects.select_related('user', 'organization').get(user=request.user)
    try: sso.complete_again(request, slug, person)
    except sso.SSOError as exc:
        evidence('REAUTH_FAILED', person, request, detail='통합 로그인')
        return _recheck_page(request, exc)
    confirmed(request, person)
    evidence('REAUTHENTICATED', person, request, detail='통합 로그인')
    return _recheck_page(request)


def login_providers():
    if not sso.enabled():
        return []
    return list(IdentityProvider.objects.filter(active=True, organization__active=True).order_by('name').values('slug', 'name'))


# ---- console: notification channels ----

@login_required
def notification_channels(request, id=None):
    try:
        c = context(request); actor = c['actor']; require(actor, 'integration.manage')
        selected = NotificationChannel.objects.filter(organization=actor.organization, id=id).first() if id else None
        if id and not selected:
            raise Http404()
        c.update(channels=NotificationChannel.objects.filter(organization=actor.organization).order_by('name'),
                 channel=selected, channel_kinds=[(k, v[0], v[1], sorted(v[2])) for k, v in ADAPTERS.items()],
                 event_kinds=EVENT_KINDS,
                 deliveries=NotificationDelivery.objects.filter(organization=actor.organization, **({'channel': selected} if selected else {}))
                 .select_related('channel', 'notification__ticket').order_by('-created_at')[:50])
        c['deliveries'] = list(c['deliveries'])
        for d in c['deliveries']: d.number = record_number(d.notification)
        return render(request, 'desk/notification-channels.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@endpoint(['POST'])
def notification_command(request, action, id=None):
    if action not in ('save', 'test'):
        s.fail('INVALID_OPERATION', '지원하지 않는 작업입니다.')
    operation = 'ntf_channel' if action == 'save' else 'ntf_test'
    if action == 'test' and not id:
        s.fail('NOT_FOUND', '알림 채널을 찾을 수 없습니다.', 404)
    result, status = s.execute(request.actor, operation, body(request), request.headers.get('Idempotency-Key'),
                               getattr(request, 'request_id', ''), id)
    return JsonResponse(result, status=status)


# ---- console: SSO providers ----

@login_required
def sso_providers(request, id=None):
    try:
        c = context(request); actor = c['actor']; require(actor, 'security.manage')
        selected = IdentityProvider.objects.filter(organization=actor.organization, id=id).first() if id else None
        if id and not selected:
            raise Http404()
        from django.conf import settings
        c.update(providers=IdentityProvider.objects.filter(organization=actor.organization).order_by('name'),
                 provider=selected, auth_mode=settings.AUTH_MODE, protocols=list(sso.PROTOCOLS),
                 callback_url=sso.redirect_uri(request, selected) if selected else '',
                 linked=selected.identities.select_related('person__user').order_by('-last_login_at')[:100] if selected else [])
        return render(request, 'desk/sso-providers.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@endpoint(['POST'])
def sso_command(request, id=None):
    result, status = s.execute(request.actor, 'sso_provider', body(request), request.headers.get('Idempotency-Key'),
                               getattr(request, 'request_id', ''), id)
    return JsonResponse(result, status=status)
