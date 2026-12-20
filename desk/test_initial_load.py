"""Initial data load (L4, ADR-050): template, dry run, apply through business commands, re-run, errors."""
import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

from . import initial_load, xlsx
from .models import (Asset, AuditEvent, CIRelation, ConfigurationItem, Contract, Department, Group, Membership, Person,
                     RoleGrant, Supplier)
from .tests import Fixtures


def book(**sheets):
    return {name: rows for name, rows in sheets.items()}


DATA = book(
    DEPARTMENTS=[['code', 'name', 'parent_code'], ['IT_OPS', 'IT 운영팀', 'IT'], ['IT', 'IT본부', '']],
    PEOPLE=[['username', 'full_name', 'email', 'department_code'], ['kim.ops', '김운영', 'kim@example.com', 'IT_OPS'],
            ['lee.ops', '이운영', '', 'IT_OPS']],
    GROUPS=[['code', 'name'], ['NET_DESK', '네트워크 데스크']],
    GROUP_MEMBERS=[['group_code', 'username'], ['NET_DESK', 'kim.ops'], ['NET_DESK', 'lee.ops']],
    ROLE_ASSIGNMENTS=[['role', 'username'], ['AGENT', 'kim.ops']],
    SUPPLIERS=[['code', 'name'], ['SUP1', '한빛네트웍스']],
    CONTRACTS=[['code', 'name', 'supplier_code', 'starts_on', 'ends_on', 'amount'], ['C-2027', '유지보수', 'SUP1', '2027-01-01', '2027-12-31', '1200000']],
    ASSETS=[['asset_no', 'name', 'location', 'portal_visible'], ['A-100', '코어 스위치', '전산실', 'N']],
    CIS=[['ci_no', 'name', 'type', 'asset_no'], ['CI-SW', '코어 스위치', 'NETWORK', 'A-100'], ['CI-APP', '메일 서비스', 'SERVICE', '']],
    CI_RELATIONS=[['source_ci_no', 'target_ci_no', 'type'], ['CI-APP', 'CI-SW', 'DEPENDS_ON']],
)


@override_settings(SECURE_SSL_REDIRECT=False)
class InitialLoadTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        for role in ('ASSET_MANAGER', 'PROCUREMENT_MANAGER', 'CONFIGURATION_MANAGER'):
            RoleGrant.objects.get_or_create(organization=cls.org, person=cls.admin, role=role)

    def actor(self):
        return Person.objects.select_related('organization').get(id=self.admin.id)

    def test_template_round_trips_through_the_reader(self):
        sheets = xlsx.read(initial_load.template())
        self.assertEqual(list(sheets)[0], '안내')
        self.assertEqual(sheets['ASSETS'][0], [c for c, _, _ in initial_load.SHEETS['ASSETS'][1]])
        parsed, errors = initial_load.parse(sheets)
        self.assertEqual(errors, [])
        self.assertTrue(all(rows == [] for rows in parsed.values()))

    def test_dry_run_reports_everything_and_keeps_nothing(self):
        result = initial_load.run(self.actor(), DATA, apply=False)
        self.assertEqual(result['errors'], [], result['errors'])
        self.assertEqual(result['counts']['DEPARTMENTS']['created'], 2)  # parent listed after child
        self.assertEqual(result['counts']['CI_RELATIONS']['created'], 1)
        self.assertFalse(Department.objects.filter(code='IT_OPS').exists())
        self.assertFalse(Asset.objects.filter(asset_no='A-100').exists())

    def test_apply_uses_business_commands_and_rerun_skips(self):
        result = initial_load.run(self.actor(), DATA, apply=True)
        self.assertEqual(result['errors'], [], result['errors'])
        child = Department.objects.get(organization=self.org, code='IT_OPS')
        self.assertEqual(child.parent.code, 'IT')
        kim = Person.objects.get(user__username='kim.ops')
        self.assertEqual(kim.organization, self.org)
        self.assertEqual(kim.department, child)
        self.assertFalse(kim.user.has_usable_password())  # invitation or SSO
        group = Group.objects.get(organization=self.org, code='NET_DESK')
        self.assertEqual(Membership.objects.filter(group=group).count(), 2)
        self.assertTrue(RoleGrant.objects.filter(person=kim, role='AGENT').exists())
        self.assertEqual(Contract.objects.get(code='C-2027').supplier, Supplier.objects.get(code='SUP1'))
        app, sw = ConfigurationItem.objects.get(ci_no='CI-APP'), ConfigurationItem.objects.get(ci_no='CI-SW')
        self.assertEqual(sw.asset.asset_no, 'A-100')
        self.assertTrue(CIRelation.objects.filter(source=app, target=sw, type='DEPENDS_ON').exists())
        self.assertTrue(AuditEvent.objects.filter(organization=self.org, actor=self.admin, action='USER_CREATED').exists())
        again = initial_load.run(self.actor(), DATA, apply=True)
        self.assertEqual(again['errors'], [])
        self.assertEqual(sum(c['created'] for c in again['counts'].values()), 0)
        self.assertEqual(again['counts']['ASSETS']['skipped'], 1)
        self.assertEqual(again['counts']['GROUP_MEMBERS']['skipped'], 2)

    def test_row_errors_are_reported_and_other_rows_still_load(self):
        data = book(
            ASSETS=[['asset_no', 'name', 'location', 'portal_visible'], ['A-1', '정상', '전산실', 'N'], ['A-2', '', '전산실', 'N'], ['A-3', '플래그', '전산실', 'maybe']],
            CIS=[['ci_no', 'name', 'type', 'asset_no'], ['CI-X', '없는 자산', 'SERVER', 'NOPE']],
            WRONG=[['x'], ['1']],
            CONTRACTS=[['code', 'name', 'supplier_code', 'starts_on', 'ends_on', 'amount', 'extra'], ['C', 'n', 'S', '2027-01-01', '2027-02-01', '1', 'x']],
        )
        result = initial_load.run(self.actor(), data, apply=True)
        codes = {(e['sheet'], e['row'], e['code']) for e in result['errors']}
        self.assertIn(('ASSETS', 3, 'REQUIRED'), codes)
        self.assertIn(('ASSETS', 4, 'INVALID_FLAG'), codes)
        self.assertIn(('CIS', 2, 'NOT_FOUND'), codes)
        self.assertIn(('WRONG', 0, 'UNKNOWN_SHEET'), codes)
        self.assertIn(('CONTRACTS', 1, 'INVALID_HEADER'), codes)
        self.assertTrue(Asset.objects.filter(asset_no='A-1').exists())
        self.assertIn('| ASSETS (자산) | 1 | 0 | 2 |', initial_load.markdown(result))

    def test_permissions_come_from_the_actor(self):
        agent = Person.objects.select_related('organization').get(id=self.agent.id)
        result = initial_load.run(agent, book(SUPPLIERS=[['code', 'name'], ['S9', '권한 없음']]), apply=True)
        self.assertEqual(result['errors'][0]['code'], 'FORBIDDEN')
        self.assertFalse(Supplier.objects.filter(code='S9').exists())

    def test_command_template_dry_run_and_apply(self):
        folder = tempfile.mkdtemp()
        template = os.path.join(folder, 'template.xlsx')
        call_command('initial_load', template=template, stdout=StringIO())
        sheets = xlsx.read(open(template, 'rb').read())
        sheets['SUPPLIERS'] += [['SUP-X', '명령 공급업체', '']]
        path = os.path.join(folder, 'load.xlsx')
        open(path, 'wb').write(xlsx.workbook([(name, rows) for name, rows in sheets.items()]))
        out = StringIO()
        call_command('initial_load', file=path, actor='orgadmin', json=True, stdout=out)
        self.assertEqual(json.loads(out.getvalue())['counts']['SUPPLIERS']['created'], 1)
        self.assertFalse(Supplier.objects.filter(code='SUP-X').exists())
        call_command('initial_load', file=path, actor='orgadmin', apply=True, stdout=StringIO())
        self.assertTrue(Supplier.objects.filter(code='SUP-X').exists())
        csv_path = os.path.join(folder, 'ASSETS.csv')
        open(csv_path, 'w', encoding='utf-8-sig').write('asset_no,name,location\nA-CSV,CSV 자산,본사\n')
        call_command('initial_load', file=csv_path, actor='orgadmin', apply=True, stdout=StringIO())
        self.assertTrue(Asset.objects.filter(asset_no='A-CSV').exists())
        bad = os.path.join(folder, 'bad.xlsx')
        open(bad, 'wb').write(b'not a zip')
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('initial_load', file=bad, actor='orgadmin', stdout=StringIO())
