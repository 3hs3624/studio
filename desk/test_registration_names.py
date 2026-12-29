"""Every process starts at 등록 and goes on to 접수 (ADR-097). A screen, menu entry or button that creates a record is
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
    def test_every_process_starts_with_registration(self):
        for kind, stages in service_desk.STAGES.items():
            self.assertEqual(stages[0][0], 'REGISTER', kind)

    def test_no_registration_is_called_receiving(self):
        found = []
        for path, texts in product_texts():
            for text in texts:
                pieces = re.findall(r'>([^<>]+)<', text) if path.suffix == '.html' else re.findall(r'"([^"\n]+)"', text) if path.suffix == '.json' else [text]
                found += [f'{path.relative_to(APP)}: {p.strip()!r}' for p in pieces if WRONG.search(p.strip()) and len(p.strip()) < 20]
        self.assertEqual(found, [])
        for label, *_ in menu_layout.ITEMS.values(): self.assertNotRegex(label, WRONG)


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
