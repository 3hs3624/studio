import json, time, uuid
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import TestCase, override_settings
from .tests import Fixtures
from .models import IdentityProvider, ExternalIdentity, IntegrationNetworkPolicy, Person, UserProfile, RoleGrant, SecurityEvent
from .integrations.transport import seal
from .security_policy import state

ISSUER = 'https://idp.example.com/realms/corp'
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = {**jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True), 'kid': 'k1', 'use': 'sig', 'alg': 'RS256'}


@override_settings(SECURE_SSL_REDIRECT=False, AUTH_MODE='hybrid', STUDIO_BASE_URL='https://itsm.example.com')
class SSOTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        IntegrationNetworkPolicy.objects.create(organization=cls.org, allowed_hosts=['idp.example.com'], updated_by=cls.admin)
        cls.provider = IdentityProvider.objects.create(organization=cls.org, slug='corp', name='사내 계정', active=True, issuer=ISSUER,
            client_id='studio', encrypted_secret=seal({'client_secret': 'synthetic-client-secret'}), allowed_domains=['example.com'],
            link_by_email=True, updated_by=cls.admin)
        UserProfile.objects.filter(person=cls.employee).update(email='employee@example.com')

    def setUp(self):
        cache.clear(); self.claims = {}

    def token(self, nonce, **override):
        now = int(time.time())
        claims = {'iss': ISSUER, 'aud': 'studio', 'sub': 'u-1', 'iat': now, 'exp': now + 300, 'nonce': nonce,
                  'email': 'employee@example.com', 'preferred_username': 'kim', 'name': '김사원', **override}
        return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm='RS256', headers={'kid': 'k1'})

    def fake_http(self, organization, method, url, headers, body, timeout):
        if url.endswith('/.well-known/openid-configuration'):
            return 200, json.dumps({'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/auth', 'token_endpoint': ISSUER + '/token',
                                    'jwks_uri': ISSUER + '/certs'}).encode(), 'application/json'
        if url.endswith('/certs'):
            return 200, json.dumps({'keys': [JWK]}).encode(), 'application/json'
        if url.endswith('/token'):
            self.token_request = (headers, body)
            return 200, json.dumps({'id_token': self.token(self.nonce, **self.claims)}).encode(), 'application/json'
        raise AssertionError(url)

    def login_via_sso(self, state_override=None, **claims):
        self.claims = claims
        with patch('desk.sso.http_request', side_effect=self.fake_http):
            start = self.client.get('/sso/corp/start?next=/portal/requests')
            self.assertEqual(start.status_code, 302)
            query = parse_qs(urlsplit(start['Location']).query)
            self.nonce = query['nonce'][0]
            return self.client.get('/sso/corp/callback', {'code': 'abc', 'state': state_override or query['state'][0]}), query

    def logged_in(self):
        return self.client.session.get('_auth_user_id')

    def test_authorization_request_uses_pkce_state_and_nonce(self):
        with patch('desk.sso.http_request', side_effect=self.fake_http):
            response = self.client.get('/sso/corp/start')
        location = urlsplit(response['Location']); query = parse_qs(location.query)
        self.assertEqual(location.netloc, 'idp.example.com')
        self.assertEqual(query['code_challenge_method'], ['S256']); self.assertEqual(query['redirect_uri'], ['https://itsm.example.com/sso/corp/callback'])
        self.assertTrue(query['state'][0] and query['nonce'][0]); self.assertNotIn('verifier', location.query)

    def test_first_login_links_by_verified_email_then_by_subject(self):
        response, _ = self.login_via_sso()
        self.assertEqual(response.status_code, 302); self.assertEqual(response['Location'], '/portal/requests')
        self.assertEqual(self.logged_in(), str(self.employee.user_id)); self.assertEqual(self.client.session['auth_method'], 'SSO')
        link = ExternalIdentity.objects.get(provider=self.provider, subject='u-1'); self.assertEqual(link.person, self.employee)
        self.assertIn('code_verifier', self.token_request[1].decode()); self.assertTrue(self.token_request[0]['Authorization'].startswith('Basic '))
        self.client.logout()
        response, _ = self.login_via_sso(email='renamed@example.com')
        self.assertEqual(self.logged_in(), str(self.employee.user_id))
        self.assertTrue(SecurityEvent.objects.filter(action='SSO_LOGIN', person=self.employee).exists())

    def test_state_nonce_audience_and_issuer_are_enforced(self):
        response, _ = self.login_via_sso(state_override='forged')
        self.assertIn('sso_error=STATE_INVALID', response['Location']); self.assertIsNone(self.logged_in())
        for claims in ({'nonce': 'other'}, {'aud': 'someone-else'}, {'iss': 'https://evil.example.com'}, {'exp': int(time.time()) - 3600}):
            self.claims = claims
            with patch('desk.sso.http_request', side_effect=self.fake_http):
                start = self.client.get('/sso/corp/start'); query = parse_qs(urlsplit(start['Location']).query)
                self.nonce = query['nonce'][0]
                if 'nonce' in claims: self.claims = {}; self.nonce = 'other'
                response = self.client.get('/sso/corp/callback', {'code': 'abc', 'state': query['state'][0]})
            self.assertIn('sso_error=TOKEN_INVALID', response['Location'], claims); self.assertIsNone(self.logged_in())

    def test_unsigned_token_rejected(self):
        unsigned = jwt.encode({'iss': ISSUER, 'aud': 'studio', 'sub': 'u-1', 'iat': int(time.time()), 'exp': int(time.time()) + 60}, None, algorithm='none')
        with patch('desk.sso.http_request', side_effect=self.fake_http):
            start = self.client.get('/sso/corp/start'); query = parse_qs(urlsplit(start['Location']).query)
            with patch.object(self, 'token', return_value=unsigned):
                self.nonce = query['nonce'][0]
                response = self.client.get('/sso/corp/callback', {'code': 'abc', 'state': query['state'][0]})
        self.assertIn('sso_error=TOKEN_INVALID', response['Location'])

    def test_domain_unlinked_and_unverified_email(self):
        response, _ = self.login_via_sso(email='someone@other.org')
        self.assertIn('sso_error=DOMAIN_NOT_ALLOWED', response['Location'])
        response, _ = self.login_via_sso(email='nobody@example.com')
        self.assertIn('sso_error=NOT_LINKED', response['Location'])
        response, _ = self.login_via_sso(email_verified=False)
        self.assertIn('sso_error=DOMAIN_NOT_ALLOWED', response['Location']); self.assertIsNone(self.logged_in())

    def test_auto_provision_creates_roleless_account_without_password(self):
        IdentityProvider.objects.filter(id=self.provider.id).update(auto_provision=True)
        from .models import SecurityPolicy
        SecurityPolicy.objects.update_or_create(organization=self.org, category='account', defaults=dict(
            configuration={'default_expiry_days': 30}, applied_by=self.admin))
        response, _ = self.login_via_sso(sub='new-1', email='new.user@example.com', preferred_username='new.user')
        self.assertEqual(response.status_code, 302); person = Person.objects.get(user__username='new.user')
        self.assertFalse(person.user.has_usable_password()); self.assertFalse(RoleGrant.objects.filter(person=person).exists())
        self.assertEqual(person.profile.full_name, '김사원'); self.assertIsNotNone(person.expires_on)
        self.assertEqual(self.logged_in(), str(person.user_id))
        # SSO sessions are not forced into local password rotation.
        self.assertEqual(self.client.get('/portal/requests').status_code, 200)

    def test_inactive_account_denied(self):
        Person.objects.filter(id=self.employee.id).update(active=False)
        response, _ = self.login_via_sso()
        self.assertIn('sso_error=ACCOUNT_UNAVAILABLE', response['Location']); self.assertIsNone(self.logged_in())

    def test_local_mfa_still_applies_unless_idp_mfa_trusted(self):
        credential = state(self.employee); credential.mfa_secret = 'enrolled'; credential.save()
        response, _ = self.login_via_sso()
        self.assertEqual(response['Location'], '/login/mfa/'); self.assertIsNone(self.logged_in())
        IdentityProvider.objects.filter(id=self.provider.id).update(trust_idp_mfa=True)
        response, _ = self.login_via_sso(amr=['pwd', 'mfa'])
        self.assertEqual(self.logged_in(), str(self.employee.user_id)); self.assertEqual(self.client.session['mfa_verified_for'], str(self.employee.id))

    @override_settings(AUTH_MODE='local')
    def test_local_mode_disables_sso(self):
        response = self.client.get('/sso/corp/start'); self.assertIn('sso_error=DISABLED', response['Location'])
        self.assertNotContains(self.client.get('/login/'), '/sso/corp/start')

    def test_login_page_lists_provider_and_maps_error_text(self):
        page = self.client.get('/login/?sso_error=NOT_LINKED')
        self.assertContains(page, '/sso/corp/start'); self.assertContains(page, '연결된 계정이 없습니다')
        self.assertNotContains(self.client.get('/login/?sso_error=<script>'), '<script>')

    @override_settings(AUTH_MODE='sso', SSO_BREAK_GLASS_USERS=['orgadmin'])
    def test_sso_only_mode_reserves_password_login_for_break_glass(self):
        response = self.client.post('/login/', {'username': 'employee', 'password': 'test-only-password'})
        self.assertEqual(response.status_code, 200); self.assertIsNone(self.logged_in())
        response = self.client.post('/login/', {'username': 'orgadmin', 'password': 'test-only-password'})
        self.assertEqual(response.status_code, 302); self.assertEqual(self.logged_in(), str(self.admin.user_id))

    def test_console_command_validation_and_permission(self):
        self.client.force_login(self.admin.user)
        base = dict(slug='entra', name='Entra ID', protocol='OIDC', active=True, issuer='https://idp.example.com/tenant/v2.0', client_id='app',
                    client_secret='synthetic', scopes='openid email profile', username_claim='preferred_username', email_claim='email',
                    name_claim='name', allowed_domains=[], link_by_email=True, auto_provision=False, trust_idp_mfa=True,
                    expected_version=0, reason='연동 등록')
        post = lambda data, actor=None: (self.client.force_login((actor or self.admin).user), self.client.post('/api/v1/sso-providers', json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex))[1]
        self.assertEqual(post(base).json()['error']['code'], 'DOMAIN_REQUIRED')
        self.assertEqual(post({**base, 'allowed_domains': ['example.com'], 'issuer': 'https://login.other.com/x'}).json()['error']['code'], 'HOST_NOT_ALLOWED')
        self.assertEqual(post({**base, 'allowed_domains': ['example.com'], 'protocol': 'SAML'}).json()['error']['code'], 'PROTOCOL_NOT_SUPPORTED')
        response = post({**base, 'allowed_domains': ['example.com']}); self.assertEqual(response.status_code, 200, response.content)
        provider = IdentityProvider.objects.get(id=response.json()['id']); self.assertNotIn('synthetic', provider.encrypted_secret)
        self.assertEqual(post({**base, 'slug': 'x2', 'allowed_domains': ['example.com']}, actor=self.employee).status_code, 403)
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/sso/' + str(provider.id)); self.assertContains(page, 'https://itsm.example.com/sso/entra/callback')

    def test_the_identity_check_is_a_new_login_of_the_same_account(self):
        """C-47, ADR-094"""
        self.login_via_sso()
        asked = self.client.get('/account/reauth').json()
        self.assertEqual((asked['way'], asked['url'], asked['provider']), ('SSO', '/sso/corp/recheck', '사내 계정'))

        def again(**claims):
            self.claims = claims
            with patch('desk.sso.http_request', side_effect=self.fake_http):
                query = parse_qs(urlsplit(self.client.get('/sso/corp/recheck')['Location']).query)
                self.assertEqual((query['prompt'], query['max_age']), (['login'], ['0']))
                self.nonce = query['nonce'][0]
                return self.client.get('/sso/corp/callback', {'code': 'abc', 'state': query['state'][0]})
        for refused in ({}, {'auth_time': int(time.time()) - 3600}, {'auth_time': int(time.time()), 'sub': 'someone-else'}):
            again(**refused)
            self.assertNotIn('identity_checked_at', self.client.session, refused)
        self.assertEqual(SecurityEvent.objects.filter(action='REAUTH_FAILED', person=self.employee).count(), 3)
        self.assertContains(again(auth_time=int(time.time())), '본인 확인')
        self.assertIn('identity_checked_at', self.client.session)
        self.assertEqual(self.logged_in(), str(self.employee.user_id))
