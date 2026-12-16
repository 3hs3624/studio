"""Connectivity check for real integrations (roadmap phase A, extended in G2 / ADR-034).

Read-only by default: for every identity provider it fetches the OIDC discovery
document and JWKS through the organization's allow-listed transport, and for
every notification channel it checks that connection settings are stored.
Outbound connectors (API · data integrations, groupware, deployment pipelines)
are checked without sending anything: published version, allow-listed HTTPS host
and DNS resolution to a permitted address. Inbound entry points (intake channels,
discovery collectors) are checked for an issued token.
``--send-test --actor <username>`` additionally sends one test message per
active channel through the same audited ``ntf_test`` command the console uses.

Secrets are never printed. Exit status is 1 when any check fails, so the
command can be used as an acceptance step with a customer's sandbox.
"""
import json
import time
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from desk import services as s
from desk.integrations.transport import TransportError, address
from desk.models import (DiscoveryCollector, GroupwareConnector, IdentityProvider, IntakeChannel, IntegrationClient, IntegrationDefinition,
                         NotificationChannel, Organization, Person, PipelineConnector)
from desk.notification_delivery import ADAPTERS
from desk.sso import SSOError, discovery, _get_json


class Command(BaseCommand):
    help = 'Check SSO discovery/JWKS reachability and notification channel settings; optionally send test messages.'

    def add_arguments(self, parser):
        parser.add_argument('--organization', help='Organization id (default: the only organization).')
        parser.add_argument('--include-inactive', action='store_true', help='Also check inactive providers and channels.')
        parser.add_argument('--send-test', action='store_true', help='Send one test message per channel (audited).')
        parser.add_argument('--actor', help='Username of the integration manager performing --send-test.')
        parser.add_argument('--json', action='store_true', help='Print the result as JSON.')

    def handle(self, *args, **options):
        org = self.organization(options['organization'])
        results = self.check_providers(org, options['include_inactive']) + \
            self.check_channels(org, options['include_inactive'], options['send_test'] and self.actor(org, options['actor'])) + \
            self.check_connectors(org, options['include_inactive'])
        if options['json']:
            self.stdout.write(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            for r in results:
                line = f"[{r['status']}] {r['kind']} {r['name']}" + (f" - {r['detail']}" if r.get('detail') else '')
                self.stdout.write(self.style.SUCCESS(line) if r['status'] in ('OK', 'SENT') else
                                  self.style.WARNING(line) if r['status'] == 'SKIPPED' else self.style.ERROR(line))
            if not results:
                self.stdout.write('No integrations configured.')
        if any(r['status'] == 'FAILED' for r in results):
            raise SystemExit(1)

    def organization(self, value):
        if value:
            try:
                return Organization.objects.get(id=value)
            except (Organization.DoesNotExist, ValueError, ValidationError):
                raise CommandError('Organization not found.')
        orgs = list(Organization.objects.all()[:2])
        if len(orgs) != 1:
            raise CommandError('Pass --organization when there is not exactly one organization.')
        return orgs[0]

    def actor(self, org, username):
        if not username:
            raise CommandError('--send-test requires --actor.')
        person = Person.objects.filter(organization=org, user__username=username, user__is_active=True).first()
        if not person:
            raise CommandError('Actor not found in this organization.')
        # A command-line operator has just authenticated to the host; treat as a fresh re-authentication.
        person._recent_auth = time.time()
        return person

    def check_providers(self, org, include_inactive):
        out = []
        query = IdentityProvider.objects.filter(organization=org)
        if not include_inactive:
            query = query.filter(active=True)
        for provider in query.order_by('slug'):
            item = {'kind': f'SSO/{provider.protocol}', 'name': provider.slug}
            if provider.protocol != 'OIDC':
                out.append({**item, 'status': 'SKIPPED', 'detail': 'protocol adapter not implemented'})
                continue
            try:
                config = discovery(provider)
                keys = _get_json(provider, config['jwks_uri']).get('keys') or []
                if not keys:
                    raise SSOError('JWKS_EMPTY')
                out.append({**item, 'status': 'OK', 'detail': f'discovery and {len(keys)} signing key(s) reachable'})
            except SSOError as exc:
                out.append({**item, 'status': 'FAILED', 'detail': exc.args[0] if exc.args else 'IDP_UNREACHABLE'})
        return out

    def check_channels(self, org, include_inactive, actor):
        out = []
        query = NotificationChannel.objects.filter(organization=org)
        if not include_inactive:
            query = query.filter(active=True)
        for channel in query.order_by('name'):
            item = {'kind': f'NOTIFY/{channel.kind}', 'name': channel.name}
            if not channel.encrypted_config and ADAPTERS[channel.kind][2]:
                out.append({**item, 'status': 'FAILED', 'detail': 'connection settings missing'})
                continue
            if channel.kind == 'EMAIL' and settings.EMAIL_BACKEND != 'django.core.mail.backends.smtp.EmailBackend':
                # Console/dummy backends never reach an SMTP server; reporting success would be a false positive.
                out.append({**item, 'status': 'FAILED', 'detail': 'SMTP not configured (set EMAIL_HOST)'})
                continue
            if not actor:
                out.append({**item, 'status': 'OK', 'detail': 'settings stored (use --send-test to send)'})
                continue
            try:
                result, _ = s.execute(actor, 'ntf_test', {'reason': 'check_integrations 연결 시험'},
                                      f'check-integrations:{uuid.uuid4().hex}', uuid.uuid4(), channel.id)
            except s.BusinessError as exc:
                out.append({**item, 'status': 'FAILED', 'detail': exc.code})
                continue
            out.append({**item, 'status': result.get('status', 'FAILED'), 'detail': result.get('error', '')})
        return out

    def check_connectors(self, org, include_inactive):
        def active(query):
            return query if include_inactive else query.filter(active=True)

        def reach(kind, name, url):
            try:
                address(org, url)
                return {'kind': kind, 'name': name, 'status': 'OK', 'detail': 'host allowed and resolves to a permitted address'}
            except TransportError as exc:
                return {'kind': kind, 'name': name, 'status': 'FAILED', 'detail': exc.code}

        out = []
        for d in active(IntegrationDefinition.objects.filter(organization=org)).select_related('published').order_by('code'):
            kind = f'API/{d.protocol}'
            if not d.published_id:
                out.append({'kind': kind, 'name': d.code, 'status': 'FAILED', 'detail': 'no published version'})
            elif d.protocol == 'WEBHOOK':  # inbound: callers come to studio
                # Clients stay pinned to the version they were issued for, so count every version of the definition.
                clients = IntegrationClient.objects.filter(version__definition=d, active=True, issued=True).count()
                out.append({'kind': kind, 'name': d.code, 'status': 'OK' if clients else 'FAILED',
                            'detail': f'{clients} active client(s) with issued secret' if clients else 'no active client with issued secret'})
            else:
                out.append(reach(kind, d.code, d.published.settings.get('url', '')))
        gw = GroupwareConnector.objects.filter(organization=org).first()
        if gw and (gw.active or include_inactive):
            out.append(reach('GROUPWARE', 'groupware', gw.url))
        for p in active(PipelineConnector.objects.filter(organization=org)).order_by('code'):
            out.append(reach(f'PIPELINE/{p.kind}', p.code, p.url))
        for c in active(IntakeChannel.objects.filter(organization=org)).order_by('code'):
            out.append({'kind': f'INTAKE/{c.kind}', 'name': c.code, 'status': 'OK' if c.issued else 'FAILED',
                        'detail': 'token issued' if c.issued else 'token not issued'})
        for c in active(DiscoveryCollector.objects.filter(organization=org)).order_by('code'):
            out.append({'kind': 'DISCOVERY', 'name': c.code, 'status': 'OK' if c.issued else 'FAILED',
                        'detail': 'token issued' if c.issued else 'token not issued'})
        return out
