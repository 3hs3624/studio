"""Incidents, requests, problems and changes start at 등록 and go on (ADR-097, ADR-098). A screen, menu entry or button that creates a record is
therefore named after 등록 (or 작성), never after 접수; and a list screen carries the name its menu entry has."""
import re

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from . import menu_layout, service_desk
from .models import MenuLayout, Organization, Person
from .test_stale_wording import APP, product_texts

# '장애 접수' as the name of an action or a screen; '장애 접수번호' and sentences about the stage itself are fine.
WRONG = re.compile(r'(?:장애|문제|변경|요청|릴리스)\s?접수(?:하기|$)')


class RegistrationNameTests(SimpleTestCase):
    def test_first_stage_of_every_process(self):
        self.assertEqual({key: stages[0][1] for key, stages in service_desk.STAGES.items()}, {
            'INCIDENT': '등록', 'SERVICE_REQUEST': '등록', 'PROBLEM': '등록', 'CHANGE': '등록', 'CI': '등록', 'RELEASE': '계획',
            'KNOWLEDGE': '작성', 'ASSET': '입고', 'SLA_CONTRACT': '계약 작성', 'SLA_EVALUATION': '실적 수집'})

    def test_a_first_stage_of_work_is_open_and_an_applied_contract_complete(self):
        states = lambda key, status: [(x['label'], x['state']) for x in service_desk.steps(key, status)]
        self.assertEqual(states('RELEASE', 'PLANNING')[:2], [('계획', 'current'), ('빌드', 'todo')])
        self.assertEqual(states('SLA_CONTRACT', 'ACTIVE'), [('계약 작성', 'done'), ('계약 적용', 'done')])
        self.assertEqual(states('SLA_CONTRACT', 'CANCELLED')[0], ('계약 작성', 'stopped'))
        self.assertEqual({x for _, x in states('SLA_EVALUATION', 'CLOSED')}, {'done'})
        # a workflow that leaves the apply stage out still shows that the contract applies
        self.assertEqual(len(service_desk.steps('SLA_CONTRACT', 'ACTIVE', without={'APPLYING'})), 2)

    def test_no_registration_is_called_receiving(self):
        found = []
        for path, texts in product_texts():
            for text in texts:
                pieces = re.findall(r'>([^<>]+)<', text) if path.suffix == '.html' else re.findall(r'"([^"\n]+)"', text) if path.suffix == '.json' else [text]
                found += [f'{path.relative_to(APP)}: {p.strip()!r}' for p in pieces if WRONG.search(p.strip()) and len(p.strip()) < 20]
        self.assertEqual(found, [])
        for label, *_ in menu_layout.ITEMS.values(): self.assertNotRegex(label, WRONG)

    def test_follow_up_buttons_say_what_happens_to_the_source(self):
        """이관 hands work over to another process, 장애 등록 is a new incident after a failure (ADR-110); the button and the designer
        agree, and the dialog says whether the source record ends."""
        from .itsm_flow import ENDING_TRANSFERS, ROUTES, screen_commands
        from .stage_actions import designer, label_of
        self.assertEqual({(key, to): label_of(key, to) for key, targets in ROUTES.items() for to in targets}, {
            ('SERVICE_REQUEST', 'INCIDENT'): '장애 이관', ('INCIDENT', 'SERVICE_REQUEST'): '서비스 요청 이관',
            ('SERVICE_REQUEST', 'CHANGE'): '변경 이관', ('INCIDENT', 'CHANGE'): '변경 이관', ('PROBLEM', 'CHANGE'): '변경 이관',
            ('INCIDENT', 'PROBLEM'): '문제 이관', ('CHANGE', 'INCIDENT'): '장애 등록', ('RELEASE', 'INCIDENT'): '장애 등록'})
        for key, targets in ROUTES.items():
            shown = {a['key']: a['label'] for a in designer(key)['actions']}
            commands = {c['decision']: c for c in screen_commands(key) if c['key'].startswith('itsm_transfer_')} if key != 'RELEASE' else {}
            for to in targets:
                self.assertEqual(shown[to], label_of(key, to))
                self.assertNotRegex(label_of(key, to), '전환|만들기')
                if to not in commands: continue
                self.assertEqual(commands[to]['label'], label_of(key, to))
                self.assertEqual('이관으로 종료' in commands[to]['note'], (key, to) in ENDING_TRANSFERS)
        names = {c['key']: c['label'] for c in screen_commands('INCIDENT')}
        self.assertEqual((names['itsm_dispatch'], names['itsm_assign']), ('담당자 이관', '담당자 이관'))


class ScreenNameTests(TestCase):
    def test_the_list_has_the_name_of_its_menu_entry(self):
        org = Organization.objects.create(name='이름 회사')
        self.assertEqual(menu_layout.title_of(org, '/work/incidents', '장애 관리'), '장애 관리')
        groups = menu_layout.default_groups('SERVICE')
        for group in groups:
            for item in group['items']:
                if item.get('key') == 'incident-all': item['label'] = '장애목록'
        operator = Person.objects.create(organization=org, user=get_user_model().objects.create_user(username='menu-op', password='test-only-password'), display_name='운영자')
        MenuLayout.objects.create(organization=org, area='SERVICE', groups=groups, updated_by=operator)
        self.assertEqual(menu_layout.title_of(org, '/work/incidents', '장애 관리'), '장애목록')
        self.assertEqual(menu_layout.title_of(org, '/work/problems', '문제 관리'), '문제 관리')
