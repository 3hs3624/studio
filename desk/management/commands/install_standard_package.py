"""Install a standard package (ADR-042) for an organization from the command line, once (D3, ADR-060).

Used at deploy time to give an organization the standard dashboards (DASHBOARD_STD). A package that is already
installed is left alone, unless --upgrade-unchanged is given: then a newer shipped version replaces the definitions
nobody changed here, exactly as the console's upgrade does. What the organization changed itself always stays and is
decided on the console compare screen (ADR-112).
"""
import json
import time
import uuid

from django.core.management.base import BaseCommand, CommandError

from desk.models import InstalledPackage, Person
from desk.services import BusinessError, execute
from desk.standard_packages import compare


class Command(BaseCommand):
    help = 'Install a standard package once for the organization of --actor (skips when already installed).'

    def add_arguments(self, parser):
        parser.add_argument('--code', default='DASHBOARD_STD', help='Standard package code (desk/package_library/<CODE>.json).')
        parser.add_argument('--actor', required=True, help='Username of a person with config.manage in the target organization.')
        parser.add_argument('--upgrade-unchanged', action='store_true', help='Bring an installed package to the shipped version; definitions changed locally are kept.')
        parser.add_argument('--if-present', action='store_true', help='Exit quietly when the actor account does not exist.')

    def handle(self, *args, **options):
        actor = Person.objects.select_related('user', 'organization').filter(user__username=options['actor'], active=True).first()
        if not actor:
            if options['if_present']:
                self.stdout.write('STANDARD_PACKAGE skipped: actor not present.')
                return
            raise CommandError('Actor account not found.')
        code = options['code']
        installed = InstalledPackage.objects.filter(organization=actor.organization, code=code).first()
        if installed:
            state = compare(actor.organization, code)['state']
            if state != 'UPGRADE_AVAILABLE' or not options['upgrade_unchanged']:
                self.stdout.write(f'STANDARD_PACKAGE {code} already installed; use the console to compare and upgrade.')
                return
        actor._recent_auth = time.time()  # operator at the server console (command line)
        try:  # the same business command as the console (permission check, audit, idempotency)
            result, _ = execute(actor, 'pkg_std_install', dict(code=code, reason='명령행 표준 패키지 업그레이드(바꾸지 않은 항목)' if installed else '명령행 표준 패키지 설치',
                                     expected_version=installed.row_version if installed else 0),
                                'std-install-' + uuid.uuid4().hex, uuid.uuid4())
        except BusinessError as exc:
            raise CommandError(f'{exc.code}: {exc.message}') from None
        if not result['applied']:  # the import rolled back
            failed = [r for r in result['results'] if r['status'] == 'FAILED']
            raise CommandError(f'{code}: ' + '; '.join(f"{r['kind']}:{r['key']} {r.get('code')}" for r in failed[:5]))
        self.stdout.write(f'STANDARD_PACKAGE {code} ' + json.dumps(dict(version=result['version'], counts=result['counts'], kept=result['kept']), ensure_ascii=False))
