"""Single sign-on: protocol adapters behind one login contract.

Only OpenID Connect (authorization code + PKCE) is implemented. It covers Microsoft Entra ID,
Okta, Keycloak, Google Workspace, Naver Works and AD FS 2016+, so no customer IdP is assumed.
A SAML 2.0 adapter can be added to PROTOCOLS without changing the login contract
(docs/adr/003-sso-oidc-first.md).

Login contract, whatever the protocol:
1. The IdP proves *who* the user is (verified `sub`, optional e-mail/name claims).
2. studio decides *whether* they may enter: linked identity, or e-mail link / provisioning
   restricted to allowed domains, then the same account, organization, expiry, IP and MFA
   checks as local login. Roles are never taken from the IdP; new accounts get no role.
3. Outbound calls (discovery, JWKS, token) use the organization's allow-listed HTTPS transport.
"""
import base64, hashlib, json, re, secrets, time
from urllib.parse import urlencode
import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from .models import IdentityProvider, ExternalIdentity, Person, UserProfile, Organization, SSO_PROTOCOLS
from .integrations.transport import request as http_request, seal, unseal, address, TransportError
from . import services as s

STATE_TTL = 600
ALGORITHMS = ['RS256', 'RS384', 'RS512', 'PS256', 'PS384', 'PS512', 'ES256', 'ES384', 'ES512']
MFA_AMR = {'mfa', 'otp', 'hwk', 'swk', 'sms', 'fpt', 'face', 'iris', 'retina', 'pop'}


class SSOError(Exception):
    """`code` is shown to the user only through a fixed message table, never echoed raw."""
    def __init__(self, code):
        self.code = code; super().__init__(code)


MESSAGES = {
    'DISABLED': 'SSO 로그인이 활성화되어 있지 않습니다.',
    'STATE_INVALID': 'SSO 로그인 요청이 만료되었거나 올바르지 않습니다. 다시 시도하십시오.',
    'IDP_ERROR': 'IdP에서 로그인을 완료하지 못했습니다.',
    'IDP_UNREACHABLE': 'IdP에 연결하지 못했습니다. 관리자에게 문의하십시오.',
    'TOKEN_INVALID': 'IdP 인증 정보를 검증하지 못했습니다.',
    'DOMAIN_NOT_ALLOWED': '허용되지 않은 이메일 도메인입니다.',
    'NOT_LINKED': '연결된 계정이 없습니다. 관리자에게 계정 연결을 요청하십시오.',
    'ACCOUNT_UNAVAILABLE': '사용할 수 없는 계정입니다. 관리자에게 문의하십시오.',
    'OTHER_ACCOUNT': '지금 로그인한 계정과 다른 계정입니다. 같은 계정으로 다시 로그인하십시오.',
    'NOT_AGAIN': '통합 로그인 제공자가 다시 로그인한 시각을 알려 주지 않아 확인할 수 없습니다. 내 계정 보안에서 MFA를 등록하면 인증번호로 확인할 수 있습니다.',
    'MFA_REQUIRED': '관리 권한 계정은 IdP의 다중 인증(MFA)을 거쳐야 합니다.',
}


def enabled():
    return settings.AUTH_MODE in ('hybrid', 'sso')


def redirect_uri(request, provider):
    base = getattr(settings, 'STUDIO_BASE_URL', '').rstrip('/')
    path = f'/sso/{provider.slug}/callback'
    return base + path if base else request.build_absolute_uri(path)


def _get_json(provider, url):
    try:
        _, payload, _ = http_request(provider.organization, 'GET', url, {'Accept': 'application/json'}, None, 10)
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (TransportError, ValueError):
        raise SSOError('IDP_UNREACHABLE') from None


def discovery(provider):
    key = f'sso:discovery:{provider.id}:{provider.row_version}'
    value = cache.get(key)
    if value is None:
        value = _get_json(provider, provider.issuer.rstrip('/') + '/.well-known/openid-configuration')
        if value.get('issuer') != provider.issuer:
            raise SSOError('IDP_UNREACHABLE')
        for name in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
            if not isinstance(value.get(name), str) or not value[name].startswith('https://'):
                raise SSOError('IDP_UNREACHABLE')
        cache.set(key, value, 3600)
    return value


def signing_key(provider, config, kid):
    key = f'sso:jwks:{provider.id}:{provider.row_version}'
    for refresh in (False, True):
        data = None if refresh else cache.get(key)
        if data is None:
            data = _get_json(provider, config['jwks_uri']); cache.set(key, data, 3600)
        try:
            keys = jwt.PyJWKSet.from_dict(data).keys
        except jwt.PyJWTError:
            raise SSOError('TOKEN_INVALID') from None
        match = [k for k in keys if kid is None or k.key_id == kid]
        if match:
            return match[0].key
    raise SSOError('TOKEN_INVALID')


class OIDCAdapter:
    def authorization_url(self, request, provider, again=False):
        """`again`: the person is signed in and has to enter the account once more (C-47)."""
        config = discovery(provider)
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        request.session['sso_pending'] = {'provider': str(provider.id), 'state': state, 'nonce': nonce,
                                          'verifier': verifier, 'at': time.time(), **({'again': True} if again else {})}
        query = urlencode({**({'prompt': 'login', 'max_age': 0} if again else {}), 'response_type': 'code', 'client_id': provider.client_id, 'redirect_uri': redirect_uri(request, provider),
                           'scope': provider.scopes, 'state': state, 'nonce': nonce,
                           'code_challenge': challenge, 'code_challenge_method': 'S256'})
        return config['authorization_endpoint'] + ('&' if '?' in config['authorization_endpoint'] else '?') + query

    def claims(self, request, provider, pending):
        if request.GET.get('error'):
            raise SSOError('IDP_ERROR')
        code = request.GET.get('code', '')
        if not code or len(code) > 4096:
            raise SSOError('STATE_INVALID')
        config = discovery(provider)
        secret = unseal(provider.encrypted_secret)['client_secret'] if provider.encrypted_secret else ''
        headers = {'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'}
        form = {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect_uri(request, provider),
                'code_verifier': pending['verifier'], 'client_id': provider.client_id}
        if secret:
            headers['Authorization'] = 'Basic ' + base64.b64encode(
                (provider.client_id + ':' + secret).encode()).decode()
        try:
            _, payload, _ = http_request(provider.organization, 'POST', config['token_endpoint'], headers, urlencode(form).encode(), 15)
            token = json.loads(payload)['id_token']
            if not isinstance(token, str):
                raise ValueError()
        except TransportError:
            raise SSOError('IDP_UNREACHABLE') from None
        except (ValueError, KeyError, TypeError):
            raise SSOError('TOKEN_INVALID') from None
        try:
            header = jwt.get_unverified_header(token)
            if header.get('alg') not in ALGORITHMS:
                raise SSOError('TOKEN_INVALID')
            key = signing_key(provider, config, header.get('kid'))
            claims = jwt.decode(token, key, algorithms=[header['alg']], audience=provider.client_id, issuer=provider.issuer,
                                leeway=60, options={'require': ['exp', 'iat', 'iss', 'aud', 'sub']})
        except jwt.PyJWTError:
            raise SSOError('TOKEN_INVALID') from None
        if not constant_time_compare(str(claims.get('nonce', '')), pending['nonce']):
            raise SSOError('TOKEN_INVALID')
        audience = claims['aud']
        if isinstance(audience, list) and len(audience) > 1 and claims.get('azp') != provider.client_id:
            raise SSOError('TOKEN_INVALID')
        return claims


PROTOCOLS = {'OIDC': OIDCAdapter()}
assert set(PROTOCOLS) == set(SSO_PROTOCOLS)


def provider_by_slug(slug):
    provider = IdentityProvider.objects.select_related('organization').filter(slug=slug, active=True, organization__active=True).first()
    if not provider or not enabled():
        raise SSOError('DISABLED')
    return provider


def start(request, slug, again=False):
    provider = provider_by_slug(slug)
    return PROTOCOLS[provider.protocol].authorization_url(request, provider, again)


def consume_state(request, provider):
    pending = request.session.pop('sso_pending', None)
    if (not pending or pending.get('provider') != str(provider.id) or time.time() - pending.get('at', 0) > STATE_TTL
            or not constant_time_compare(request.GET.get('state', ''), pending.get('state', ''))):
        raise SSOError('STATE_INVALID')
    return pending


def email_of(provider, claims):
    email = claims.get(provider.email_claim)
    if not isinstance(email, str) or '@' not in email or len(email) > 254:
        return ''
    if claims.get('email_verified') is False:  # explicit "unverified" is never trusted
        return ''
    return email.strip().lower()


def domain_allowed(provider, email):
    return not provider.allowed_domains or (bool(email) and email.rsplit('@', 1)[1] in provider.allowed_domains)


def username_for(provider, claims, email):
    raw = claims.get(provider.username_claim) or email or claims['sub']
    base = re.sub(r'[^\w.@+-]', '', str(raw))[:120] or 'sso-user'
    User = get_user_model(); candidate = base; n = 1
    while User.objects.filter(username=candidate).exists():
        n += 1; candidate = f'{base[:110]}-{n}'
    return candidate


def resolve_person(request, provider, claims):
    """Find or (if allowed) create the Person for verified claims. Caller holds the org lock."""
    from .security import evidence
    email = email_of(provider, claims)
    subject = str(claims['sub'])[:255]
    if not domain_allowed(provider, email):
        raise SSOError('DOMAIN_NOT_ALLOWED')
    link = ExternalIdentity.objects.select_related('person__user', 'person__organization').filter(provider=provider, subject=subject).first()
    if link:
        person = link.person
    else:
        person = None
        if provider.link_by_email and email:
            matches = list(Person.objects.select_related('user', 'organization').filter(
                organization=provider.organization, profile__email__iexact=email)[:2])
            if len(matches) == 1 and not ExternalIdentity.objects.filter(provider=provider, person=matches[0]).exists():
                person = matches[0]
        if person is None and provider.auto_provision and email:
            user = get_user_model().objects.create_user(username=username_for(provider, claims, email))
            user.set_unusable_password(); user.save(update_fields=['password'])
            from datetime import timedelta
            from .security_policy import policy
            days = policy(provider.organization, 'account')['default_expiry_days']
            # Same account lifetime as console-created users (identity_management.manage_user_create).
            person = Person.objects.create(user=user, organization=provider.organization,
                                           expires_on=timezone.localdate() + timedelta(days=days) if days else None)
            name = claims.get(provider.name_claim)
            UserProfile.objects.create(organization=provider.organization, person=person, email=email,
                                       full_name=(name if isinstance(name, str) else '')[:200] or user.username)
            evidence('SSO_PROVISIONED', person, request)
        if person is None:
            evidence('SSO_NOT_LINKED', None, request)
            raise SSOError('NOT_LINKED')
        link = ExternalIdentity.objects.create(organization=provider.organization, provider=provider, subject=subject, person=person)
        evidence('SSO_LINKED', person, request)
    if person.organization_id != provider.organization_id:
        raise SSOError('ACCOUNT_UNAVAILABLE')
    link.last_login_at = timezone.now(); link.save(update_fields=['last_login_at'])
    return person


def complete(request, slug):
    """Return (person, mfa_satisfied). Raises SSOError; never logs the user in itself."""
    from .security import evidence
    from .security_policy import expired, allowed_ip, state, policy, management_actor
    provider = provider_by_slug(slug)
    pending = consume_state(request, provider)
    claims = PROTOCOLS[provider.protocol].claims(request, provider, pending)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=provider.organization_id)
        person = resolve_person(request, provider, claims)
        person = Person.objects.select_related('user', 'organization').get(pk=person.pk)
        credential = state(person)
        locked = credential.locked_until and credential.locked_until > timezone.now()
        if (locked or not person.active or not person.user.is_active or not person.organization.active
                or expired(person) or not allowed_ip(person, request)):
            evidence('SSO_DENIED', person, request)
            raise SSOError('ACCOUNT_UNAVAILABLE')
    amr = claims.get('amr') if isinstance(claims.get('amr'), list) else []
    idp_mfa = provider.trust_idp_mfa and bool(MFA_AMR & {str(v).lower() for v in amr})
    if not idp_mfa and not credential.mfa_secret and management_actor(person) and policy(person.organization, 'access')['admin_mfa_required']:
        evidence('SSO_MFA_REQUIRED', person, request)
        raise SSOError('MFA_REQUIRED')
    return person, idp_mfa


def complete_again(request, slug, person):
    """본인 확인 (C-47): the provider says that the person of this session has just signed in there again. The time of that login
    has to be in the answer; a provider that leaves it out cannot tell it from the login of this morning."""
    provider = provider_by_slug(slug)
    pending = consume_state(request, provider)
    claims = PROTOCOLS[provider.protocol].claims(request, provider, pending)
    if not pending.get('again') or not ExternalIdentity.objects.filter(provider=provider, person=person, subject=str(claims['sub'])[:255]).exists():
        raise SSOError('OTHER_ACCOUNT')
    at = claims.get('auth_time')
    if isinstance(at, bool) or not isinstance(at, (int, float)) or at < pending['at'] - 60: raise SSOError('NOT_AGAIN')


# ---- console commands (sso_*) ----

def authorize(actor, operation, target):
    from .permissions import require
    require(actor, 'security.manage')


FIELDS = ['slug', 'name', 'protocol', 'active', 'issuer', 'client_id', 'client_secret', 'scopes', 'username_claim',
          'email_claim', 'name_claim', 'allowed_domains', 'link_by_email', 'auto_provision', 'trust_idp_mfa',
          'expected_version', 'reason']


def mutate(actor, operation, data, request_id, target):
    if operation != 'sso_provider':
        s.fail('INVALID_OPERATION', '지원하지 않는 작업입니다.')
    s.check_fields(data, FIELDS, [f for f in FIELDS if f != 'client_secret'])
    reason = s.text(data, 'reason', 500)
    if data['protocol'] not in PROTOCOLS:
        s.fail('PROTOCOL_NOT_SUPPORTED', 'SSO 프로토콜은 OIDC만 쓸 수 있습니다.')
    for flag in ('active', 'link_by_email', 'auto_provision', 'trust_idp_mfa'):
        if type(data[flag]) is not bool:
            s.fail('INVALID_PROVIDER', '사용 여부 항목을 확인하십시오.')
    slug = data['slug']
    if not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,39}', slug):
        s.fail('INVALID_PROVIDER', '식별자는 영문 소문자·숫자·하이픈 2~40자입니다.')
    issuer = s.text(data, 'issuer', 300)
    try:
        address(actor.organization, issuer, False)
    except TransportError:
        s.fail('HOST_NOT_ALLOWED', 'Issuer는 HTTPS이며, 호스트를 API · 데이터 연계 > 허용 호스트에 먼저 등록해야 합니다.')
    domains = data['allowed_domains']
    if not isinstance(domains, list) or len(domains) > 20 or any(
            not isinstance(d, str) or not re.fullmatch(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+', d) for d in domains):
        s.fail('INVALID_PROVIDER', '허용 도메인은 소문자 도메인 목록입니다.')
    if (data['link_by_email'] or data['auto_provision']) and not domains:
        s.fail('DOMAIN_REQUIRED', '이메일 연결·자동 생성을 쓰려면 허용 도메인을 지정하십시오.')
    claims = {}
    for name in ('username_claim', 'email_claim', 'name_claim'):
        claims[name] = s.text(data, name, 60)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.:-]*', claims[name]):
            s.fail('INVALID_PROVIDER', '클레임 이름을 확인하십시오.')
    scopes = s.text(data, 'scopes', 200)
    if 'openid' not in scopes.split():
        s.fail('INVALID_PROVIDER', 'scope에 openid가 필요합니다.')
    value = IdentityProvider.objects.filter(organization=actor.organization, id=s.identifier(target)).first() if target else None
    if target and not value:
        s.fail('NOT_FOUND', 'SSO 연동을 찾을 수 없습니다.', 404)
    if data['expected_version'] != (value.row_version if value else 0):
        s.fail('VERSION_CONFLICT', 'SSO 연동이 변경되었습니다.', 409)
    if IdentityProvider.objects.filter(slug=slug).exclude(id=value.id if value else None).exists():
        s.fail('DUPLICATE_SLUG', '이미 사용 중인 식별자입니다.', 409)
    if value and value.slug != slug and value.identities.exists():
        s.fail('INVALID_PROVIDER', '연결된 계정이 있는 연동의 식별자는 바꿀 수 없습니다.')
    if not value:
        value = IdentityProvider(organization=actor.organization, updated_by=actor, row_version=0)
    secret = data.get('client_secret')
    if secret is not None:
        if not isinstance(secret, str) or len(secret) > 2048 or any(c in secret for c in '\r\n'):
            s.fail('INVALID_PROVIDER', 'Client secret을 확인하십시오.')
        value.encrypted_secret = seal({'client_secret': secret}) if secret else ''
    value.slug = slug; value.name = s.text(data, 'name', 100); value.protocol = data['protocol']; value.active = data['active']
    value.issuer = issuer; value.client_id = s.text(data, 'client_id', 200); value.scopes = scopes
    for name, claim in claims.items():
        setattr(value, name, claim)
    value.allowed_domains = sorted(set(domains)); value.link_by_email = data['link_by_email']
    value.auto_provision = data['auto_provision']; value.trust_idp_mfa = data['trust_idp_mfa']
    value.updated_by = actor; value.row_version += 1; value.save()
    s.record(actor, value, 'SSO_PROVIDER_CHANGED', request_id, after={
        'slug': value.slug, 'protocol': value.protocol, 'active': value.active, 'issuer': value.issuer,
        'allowed_domains': value.allowed_domains, 'link_by_email': value.link_by_email,
        'auto_provision': value.auto_provision, 'trust_idp_mfa': value.trust_idp_mfa, 'reason': reason})
    return {'id': str(value.id), 'version': value.row_version}, 200
