"""Naming guide of codes (ADR-091)."""
import json
import re
from pathlib import Path

from django.test import TestCase, override_settings

from . import code_rules, metadata, models
from .models import CatalogItem, Group, ProcessDefinition, SystemProperty
from .test_objects import NoCodeHelpers
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class CodeRuleTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def ask(self, actor, key, **params):
        self.client.force_login(actor.user)
        return self.client.get(f'/api/v1/code-rules/{key}', params)

    def test_every_default_is_a_valid_rule_and_every_target_can_be_looked_up(self):
        for key, t in code_rules.TARGETS.items():
            with self.subTest(key):
                self.assertTrue(code_rules.valid_rule(key, metadata.PROPERTIES[f'code_rule.{key}']['default']))
                self.assertFalse(code_rules.exists(self.org, key, 'NO_SUCH_CODE'))
                self.assertIn(code_rules.check(self.org, key, code_rules.rule(self.org, key)['example'])['state'], ('ok',))
                self.assertTrue(re.fullmatch(t['pattern'], code_rules.suggest(self.org, key, '장애 부서 현황')))

    def test_names_become_codes_that_follow_the_rule(self):
        for key, name, code in [('approval_line', '서비스 요청 부서장 결재선', 'APR_SR_DEPT_HEAD'), ('workflow', '장애 긴급 처리 워크플로우', 'WF_INC_URGENT_PROCESS'),
                                ('group', '네트워크 운영 그룹', 'GRP_NETWORK_OPS'), ('report', 'SLA 월간 현황', 'RPT_SLA_MONTHLY_STATUS'), ('stock_item', 'USB 케이블', 'ITEM_USB_CABLE'),
                                ('field_key', '희망 일자', 'desired_date'), ('department', '전산팀', 'JEONSAN_TEAM'), ('stockroom', '용산 창고', 'WH_YONGSAN'),
                                ('approval_line', 'APR 부서', 'APR_DEPT'), ('department', '1본부', ''), ('group', '!!', '')]:
            with self.subTest(name): self.assertEqual(code_rules.suggest(self.org, key, name), code)
        long = code_rules.suggest(self.org, 'workflow', '장애 긴급 처리 데이터베이스 네트워크 서버 애플리케이션 보안 백업')
        self.assertLessEqual(len(long), 40)
        self.assertFalse(long.endswith('_'))

    def test_existing_codes_are_told_and_avoided(self):
        self.assertEqual(code_rules.suggest(self.org, 'group', '보안'), 'GRP_SECURITY')
        g = Group.objects.create(organization=self.org, name='보안', code='GRP_SECURITY')
        self.assertEqual(code_rules.suggest(self.org, 'group', '보안'), 'GRP_SECURITY_2')
        self.assertEqual(code_rules.check(self.org, 'group', 'grp_security')['state'], 'error')
        self.assertEqual(code_rules.check(self.other_org, 'group', 'GRP_SECURITY')['state'], 'ok')
        from django.utils import timezone
        g.deleted_at = timezone.now(); g.active = False; g.save()
        self.assertEqual(code_rules.check(self.org, 'group', 'GRP_SECURITY')['state'], 'error')  # the code of a deleted group stays used (C-45)
        self.assertEqual(code_rules.check(self.org, 'role', 'ORG_ADMIN')['state'], 'error')

    def test_check_tells_format_rule_and_reserved_codes(self):
        check = lambda key, code: code_rules.check(self.org, key, code)
        self.assertEqual(check('workflow', '1ABC')['state'], 'error')
        self.assertEqual((check('workflow', 'SR_FLOW')['state'], check('workflow', 'SR_FLOW')['short']), ('warn', 'WF_ 권장'))
        self.assertEqual(check('workflow', 'WF_SR')['state'], 'ok')
        self.assertEqual(check('domain', 'CC_X')['state'], 'error')
        self.assertEqual(check('field_key', 'Team')['state'], 'error')

    def test_rule_and_terms_are_settings_of_the_organization(self):
        path = '/api/v1/system-properties/code_rule.approval_line'
        for wrong in ['APPR_업무', 'APPR_업무 | WRONG_SR', 'APPR_업무 | APPR_한글']:
            self.assertEqual(self.post(self.admin, path, dict(value=wrong, expected_version=0, reason='x')).status_code, 422)
        self.ok(self.post(self.admin, path, dict(value='결재-용도 | GYEOL_SR', expected_version=0, reason='접두어 없음')))
        self.assertEqual(code_rules.rule(self.org, 'approval_line')['prefix'], '')
        self.ok(self.post(self.admin, path, dict(value='APPR_업무_용도 | APPR_SR_DEPT', expected_version=1, reason='우리 표준')))
        terms = '/api/v1/system-properties/code_rule.terms'
        self.assertEqual(self.post(self.admin, terms, dict(value='그룹웨어', expected_version=0, reason='x')).status_code, 422)
        self.ok(self.post(self.admin, terms, dict(value='그룹웨어=GW, 부서장=HEAD', expected_version=0, reason='용어')))
        self.assertEqual(code_rules.suggest(self.org, 'approval_line', '그룹웨어 부서장'), 'APPR_GW_HEAD')
        self.assertEqual(code_rules.suggest(self.other_org, 'approval_line', '부서장'), 'APR_DEPT_HEAD')

    def test_settings_screen_shows_prefix_format_and_example_apart(self):
        rows = lambda: {r['key']: r for r in code_rules.settings_rows(metadata.properties(self.org))}
        self.assertEqual(set(rows()), {f'code_rule.{k}' for k in code_rules.TARGETS})
        for key, r in rows().items():
            with self.subTest(key): self.assertEqual(f"{r['prefix']}{r['rest']} | {r['example']}", r['value'])
        self.ok(self.post(self.admin, '/api/v1/system-properties/code_rule.approval_line', dict(value='AP_업무 | AP_SR', expected_version=0, reason='회사 표준')))
        r = rows()['code_rule.approval_line']
        self.assertEqual((r['prefix'], r['rest'], r['example'], r['customized']), ('AP_', '업무', 'AP_SR', True))
        self.assertEqual(json.loads(r['data'])['default']['prefix'], 'APR_')
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/properties').content.decode()
        self.assertEqual(page.count('data-rule-edit="'), len(code_rules.TARGETS))
        self.assertIn('data-custom="1"', page)

    def test_api_answers_only_those_who_may_create(self):
        self.client.force_login(self.employee.user)
        listed = self.client.get('/api/v1/code-rules', {'targets': 'workflow,group'})
        self.assertEqual(set(listed.json()['rules']), {'workflow', 'group'})
        self.assertEqual(self.client.get('/api/v1/code-rules', {'targets': 'nothing'}).status_code, 400)
        self.assertEqual(self.ask(self.employee, 'group', code='GRP_X').status_code, 403)
        self.assertEqual(self.ask(self.admin, 'nothing', code='X').status_code, 404)
        answer = self.ok(self.ask(self.admin, 'group', name='보안', code='GRP_X'))
        self.assertEqual((answer['suggestion'], answer['check']['state']), ('GRP_SECURITY', 'ok'))

    def test_every_typed_code_on_a_screen_names_a_known_target(self):
        """A new create screen with a code field must carry the guide."""
        root = Path(__file__).parent
        found = set()
        for path in (root / 'templates' / 'desk').glob('*.html'):
            for tag in re.findall(r'<input (?:[^>{]|\{\{.*?\}\}|\{%.*?%\}|\{)*>', path.read_text()):
                target = re.search(r'data-code-target="([^"]*)"', tag)
                if target and 'f.code_target' in tag: continue  # generated forms, below
                if target: found |= set(re.findall(r'[a-z_]+', re.sub(r'\{%.*?%\}', ' ', target.group(1))))
                elif re.search(r'(?<![\w-])(?:name|data-field|data-code)="code"', tag) and 'type="hidden"' not in tag and 'readonly' not in tag:
                    self.assertIn('value="{{ t.code }}"', tag, f'{path.name}: {tag}')  # the edit form of a customer
        source = (root / 'app_runtime.py').read_text() + (root / 'slm_views.py').read_text()
        self.assertEqual(re.findall(r"dict\(key='code', label='[^']*', type='text'(?!, code_target=)", source), [])
        found |= set(re.findall(r"code_target='([a-z_]+)'", source))
        self.assertEqual(found, set(code_rules.TARGETS))
