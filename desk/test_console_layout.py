"""Every /console page uses the console layout: the console menu on the left and no portal menu.

The console hides the "운영 콘솔" switch in the top bar, so a console page drawn with the portal layout leaves the
user without any console menu. The routes come from the URL configuration: a new console page is checked, or reported
as not covered, without editing this file.
"""
import re

from django.test import TestCase, override_settings
from django.urls import get_resolver
from django.utils import timezone

from .models import (ROLES, CommonCodeGroup, ConditionDefinition, DecisionTable, EntityDefinition, ExternalSystem, IntegrationDefinition,
                     ObjectStructure, PublishChannel, RoleGrant, StandardException, StartCenter)
from .tests import Fixtures

CONSOLE_LINK = re.compile(r'href="(/console/[^"?#]+)')
# Detail pages that need a record this test does not create. Each is drawn with a template that takes the layout from
# the view context. A new route with a parameter must get a sample record in setUpTestData or a line here.
NOT_SAMPLED = {
    'console/sso/<uuid:id>', 'console/notification-channels/<uuid:id>',
    'console/slm/reports/<uuid:report_id>/csv',  # a file, not a page
    'console/slm/agreements/<uuid:id>', 'console/packages/releases/<uuid:id>', 'console/setting-changes/<uuid:id>',
    'console/screens/<uuid:id>', 'console/workflows/<uuid:id>', 'console/approval-lines/<uuid:id>',
    'console/retention/<uuid:id>',
}


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_PLATFORM_OPERATORS=['orgadmin'])
class ConsoleLayoutTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        for role in ROLES:
            RoleGrant.objects.get_or_create(organization=cls.org, person=cls.admin, role=role)
        common = dict(organization=cls.org, code='SAMPLE', name='표본')
        by = dict(updated_by=cls.admin)
        structure = ObjectStructure.objects.create(**common, **by, object_key='INCIDENT', fields=['number'])
        integration = IntegrationDefinition.objects.create(**common, **by, protocol='REST', run_as=cls.admin)
        channel = PublishChannel.objects.create(**common, **by, structure=structure, integration=integration)
        day = timezone.localdate()
        exception = StandardException.objects.create(organization=cls.org, number='EXC-SAMPLE', kind='SET', grade='NORMAL', standards=['C-30'], standard_text='표준', applied_text='적용', reason='사유', alternatives='대안',
                                                     risk='위험', scope='범위', starts_on=day, expires_on=day, created_by=cls.admin, responsible=cls.admin)
        cls.samples = [
            f'/console/start-centers/{StartCenter.objects.create(**common, **by).id}',
            f'/console/external-systems/{ExternalSystem.objects.create(**common, **by).id}',
            f"/console/decision-tables/{DecisionTable.objects.create(**common, **by, object_key='INCIDENT', purpose='PRIORITY').id}",
            f'/console/publish-channels/{channel.id}',
            f'/console/integrations/{integration.id}',
            f'/console/entities/{EntityDefinition.objects.create(**common).id}',
            f"/console/conditions/{ConditionDefinition.objects.create(**common, **by, expression={}).code}",
            f'/console/codes/{CommonCodeGroup.objects.create(**common).id}',
            f'/console/standard-exceptions/{exception.id}',
        ]

    def assert_console_layout(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        page = response.content.decode()
        self.assertIn('aria-label="운영 콘솔 메뉴"', page, path)
        self.assertNotIn('aria-label="시스템 전환"', page, path)
        self.assertEqual({key.split(':')[0] for key in re.findall(r'data-nav-group="([^"]*)', page)}, {'console'}, path)  # none of the user menu
        return page

    def test_every_console_page_shows_the_console_menu(self):
        self.client.force_login(self.admin.user)
        routes = {str(p.pattern): p.pattern for p in get_resolver().url_patterns if re.match(r'console(/|$)', str(p.pattern))}
        waiting = {name for name in routes if '<' in name}
        paths = ['/' + name for name in routes if name not in waiting]
        self.assertGreater(len(paths), 30)
        linked = list(self.samples)
        for path in paths:
            linked += CONSOLE_LINK.findall(self.assert_console_layout(path))
        for path in linked:  # one page of each route that takes a parameter
            if path in paths: continue
            found = {name for name in waiting if routes[name].match(path[1:])}
            if found:
                self.assert_console_layout(path)
                waiting -= found
        self.assertEqual(waiting, NOT_SAMPLED)
