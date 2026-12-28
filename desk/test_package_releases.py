"""Business settings in packages and releases into another environment: compare, approve, apply (ADR-067)."""
import copy
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from . import metadata, package_releases as releases, packages, services as s
from .models import (AssignmentRule, AuditEvent, BusinessCalendar, CatalogItem, CatalogVersion, ConditionDefinition, CustomRoleGrant, DataRestriction, DecisionTable,
                     Department, Group, GroupDepartment, Membership, PackageRelease, Person, PriorityRule, ProcessDefinition, ProcessVariant, RoleDefinition,
                     RoleGrant, RoleMenuPolicy, ScopedRoleGrant, SLAPolicy, SlaKpiDefinition, SystemProperty, TimelinessPolicy)
from .test_objects import NoCodeHelpers
from .tests import Fixtures

CALENDAR = dict(name='평일', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=['2026-12-25'])
BASE = '/api/v1/metadata/package-releases'


@override_settings(SECURE_SSL_REDIRECT=False)
class ReleaseTests(NoCodeHelpers, Fixtures, TestCase):
    """org is the development environment, other_org is production."""

    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        for role in ('SERVICE_MANAGER', 'CONFIGURATION_MANAGER'): RoleGrant.objects.create(organization=cls.org, person=cls.admin, role=role)
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')
        RoleGrant.objects.create(organization=cls.other_org, person=cls.foreign, role='CONFIGURATION_MANAGER')
        Group.objects.filter(id=cls.group.id).update(code='DESK', name='서비스 데스크')
        Group.objects.filter(id=cls.other_group.id).update(code='NETWORK')
        Group.objects.filter(id=cls.foreign_group.id).update(code='DESK', name='서비스 데스크')
        cls.reviewer = cls.person_in(cls.other_org, 'prod-reviewer', 'SOLUTION_OPERATOR')

    @classmethod
    def person_in(cls, organization, username, *roles):
        user = get_user_model().objects.create_user(username=username, password='test-only-password')
        person = Person.objects.create(user=user, organization=organization, display_name=username)
        for role in roles: RoleGrant.objects.create(organization=organization, person=person, role=role)
        return person

    def run_command(self, operation, payload, target=None, actor=None):
        actor = actor or self.admin
        from django.utils import timezone
        actor._recent_auth = timezone.now().timestamp()
        return s.execute(actor, operation, payload, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def access_version(self):
        self.org.refresh_from_db()
        return self.org.access_version

    def build_source(self):
        """One setting of every business kind in the development organization."""
        run = self.run_command
        hq = run('manage_org_department', dict(code='A_TEAM', name='운영팀', active=True, expected_version=self.access_version(), reason='구성'))['id']
        top = run('manage_org_department', dict(code='Z_HQ', name='본부', active=True, expected_version=self.access_version(), reason='구성'))['id']
        run('manage_org_department', dict(code='A_TEAM', name='운영팀', parent_id=top, active=True, expected_version=self.access_version(), reason='구성'), hq)
        role = run('manage_role_save', dict(code='AUDITOR', name='감사', description='', permissions=['asset.read', 'console.access'], active=True, expected_version=0, reason='구성'))['id']
        run('manage_org_role-targets', dict(person_ids=[str(self.peer.id)], department_ids=[hq], group_ids=[str(self.other_group.id)], include_children=True, expected_version=self.access_version(), reason='구성'), role)
        run('manage_org_group-targets', dict(person_ids=[str(self.other_agent.id)], department_ids=[hq], include_children=True, expected_version=self.access_version(), reason='구성'), str(self.other_group.id))
        run('manage_org_menus', dict(menu_keys=['incidents', 'assets'], console_button=False, data_scopes={'incidents': {'read': 'SUBTREE', 'write': 'NONE'}}, expected_version=self.access_version(), reason='구성'), role)
        calendar = run('sla_calendar', dict(CALENDAR))['id']
        run('sla_policy', dict(name='긴급', calendar_id=calendar, priority=1, response_minutes=10, resolution_minutes=60, warning_percent=80, pause_on_pending=True))
        run('kpi_policy', dict(name='적기', ticket_type='SERVICE_REQUEST', basis='RECEIPT', target_minutes=480, calendar_id=calendar, expected_version=0, reason='구성'))
        run('slm_kpidef_create', dict(code='DESK_SCORE', name='만족도', measure='MANUAL', unit='점'))
        run('cmdb_type_attr_create', dict(ci_type='SERVER', key='cpu', label='CPU', data_type='NUMBER', required=False, order=5))
        run('rule_priority', dict(process='INCIDENT', matrix=[[1, 1, 2], [2, 3, 4], [3, 4, 5]], reason='구성'))
        run('rule_route', dict(source='INCIDENT', target='CHANGE', active=False, from_statuses=['IN_PROGRESS'], expected_version=0, reason='구성'))
        item = run('catalog_publish', dict(code='VPN', name='VPN 신청', description='원격 접속', fulfillment_group_id=str(self.other_group.id), approval_required=True, approver_id=str(self.manager.id),
                                           public_to_org=False, audience_group_ids=[str(self.group.id)], available=True, expected_version=0,
                                           fields=[dict(key='period', label='기간', type='choice', required=True, options=['1개월', '1년'])]))['id']
        for order in (1, 2):
            run('sd_rule_create', dict(name='네트워크', object_key='SERVICE_REQUEST', order=order, keywords=f'vpn{order}', catalog_item_id=item, department_id=hq, group_id=str(self.other_group.id)))
        table = run('dt_create', dict(code='INC_ASSIGN', name='장애 할당', object_key='INCIDENT', purpose='ASSIGNMENT', rows=[
            dict(label='네트워크', when={'field': 'department', 'op': 'eq', 'value': 'A_TEAM'}, then=dict(group_id=str(self.other_group.id), strategy='LEAST_LOADED'))]))
        run('dt_update', dict(active=True, expected_version=1, reason='구성'), table['id'])
        from .change_work import ensure
        ensure(self.org)
        row = ProcessVariant.objects.get(organization=self.org, object_key='CHANGE', value='STANDARD')
        row_payload = dict(name='단순 변경', review_required=True, expected_version=row.row_version, reason='구성')
        run('vrt_save', row_payload, str(row.id))
        self.post(self.admin, '/api/v1/object-config/INCIDENT/restriction', dict(code='NO_PRIORITY', kind='HIDDEN', attribute='priority', roles=[role], active=True, expected_version=0, reason='구성'))
        self.assertTrue(DataRestriction.objects.filter(organization=self.org, code='NO_PRIORITY').exists())
        return role

    def release(self, manifest, actor=None, title='1월 이관'):
        return self.ok(self.post(actor or self.foreign, BASE, dict(title=title, manifest=manifest)), 201)

    def act(self, actor, release, action, expected=200, **data):
        data.setdefault('reason', '이관')
        version = PackageRelease.objects.get(id=release['id']).row_version
        return self.ok(self.post(actor, f"{BASE}/{release['id']}/{action}", dict(data, expected_version=version)), expected)

    def view(self, release, actor=None):
        self.client.force_login((actor or self.foreign).user)
        return self.ok(self.client.get(f"{BASE}/{release['id']}"))

    def moved(self, manifest, excluded=()):
        """Compare, submit, approve and apply."""
        release = self.release(manifest)
        submitted = self.act(self.foreign, release, 'submit', excluded=list(excluded))
        self.assertEqual((submitted['status'], submitted['failed']), ('SUBMITTED', []))
        self.act(self.reviewer, release, 'decision', decision='APPROVE')
        done = self.act(self.foreign, release, 'apply')
        self.assertEqual((done['applied'], done['status'], done['failed']), (True, 'APPLIED', []))
        return release

    # ---- business settings ----

    def test_every_business_setting_travels(self):
        self.build_source()
        manifest = packages.export(self.org)
        kinds = {c['kind'] for c in manifest['components']}
        self.assertEqual(set(packages.business.KINDS) - kinds, set())
        text = packages.dumps(manifest)
        for row in (self.org, self.group, self.other_group, self.manager, *RoleDefinition.objects.filter(organization=self.org), *Department.objects.filter(organization=self.org),
                    *BusinessCalendar.objects.filter(organization=self.org), *CatalogItem.objects.filter(organization=self.org)):
            self.assertNotIn(str(row.id), text)  # nothing refers to an identifier of the source environment
        # The catalog approver is a person: production lacks that login ID, which the validation reports.
        release = self.release(manifest)
        self.assertEqual({f['ref'] for f in self.view(release)['failed']}, {'catalog:VPN', 'assignment_rule:SERVICE_REQUEST.네트워크', 'assignment_rule:SERVICE_REQUEST.네트워크#2'})
        self.assertFalse(Department.objects.filter(organization=self.other_org).exists())
        for component in manifest['components']:
            if component['kind'] == 'catalog': component['data']['approver'] = '@user:prod-reviewer'
        holder = self.person_in(self.other_org, 'prod-auditor')
        self.moved(manifest)
        org = self.other_org
        team = Department.objects.get(organization=org, code='A_TEAM')
        self.assertEqual(team.parent.code, 'Z_HQ')  # the parent sorts after its child
        role = RoleDefinition.objects.get(organization=org, code='AUDITOR')
        network = Group.objects.get(organization=org, code='NETWORK')
        self.assertEqual({(g.department_id, g.group_id) for g in ScopedRoleGrant.objects.filter(organization=org, role=role)}, {(team.id, None), (None, network.id)})
        self.assertTrue(GroupDepartment.objects.filter(group=network, department=team, include_children=True).exists())
        self.assertEqual(sorted(RoleMenuPolicy.objects.get(organization=org, role=role).menu_keys), ['assets', 'incidents'])
        self.assertEqual(DataRestriction.objects.get(organization=org, code='NO_PRIORITY').roles, [str(role.id)])
        policy = SLAPolicy.objects.get(organization=org, priority=1)
        self.assertEqual((policy.resolution_minutes, policy.calendar.holidays), (60, ['2026-12-25']))
        self.assertEqual(TimelinessPolicy.objects.get(organization=org).calendar_id, policy.calendar_id)  # one calendar, not two
        self.assertTrue(SlaKpiDefinition.objects.filter(organization=org, code='DESK_SCORE').exists())
        self.assertEqual(PriorityRule.objects.get(organization=org, process='INCIDENT', impact=1, urgency=2).priority, 1)
        version = CatalogVersion.objects.get(organization=org, item__code='VPN')
        self.assertEqual((version.fulfillment_group_id, version.approver_id, [a.group_id for a in version.audiences.all()]), (network.id, self.reviewer.id, [self.foreign_group.id]))
        self.assertEqual(sorted(AssignmentRule.objects.filter(organization=org, catalog_item=version.item).values_list('keywords', flat=True)), ['vpn1', 'vpn2'])
        table = DecisionTable.objects.get(organization=org, code='INC_ASSIGN')
        self.assertEqual((table.active, table.rows[0]['then']['group_id']), (True, str(network.id)))
        self.assertTrue(ProcessVariant.objects.get(organization=org, object_key='CHANGE', value='STANDARD').review_required)
        # people were not carried, and those already here keep what they have
        self.assertFalse(CustomRoleGrant.objects.filter(organization=org).exists() or Membership.objects.filter(group=network).exists())
        self.assertTrue(Membership.objects.filter(group=self.foreign_group, person=self.foreign).exists())
        self.assertTrue(Person.objects.filter(id=holder.id, active=True).exists())
        # the two environments are now equal
        again = self.view(self.release(manifest, title='재비교'))
        self.assertEqual((again['counts']['NEW'], again['counts']['CHANGED']), (0, 0), [r for r in again['rows'] if r['state'] != 'SAME'])

    def test_role_assignment_leaves_holders_and_removes_extra_scopes(self):
        self.build_source()
        manifest = packages.export(self.org)
        manifest['components'] = [c for c in manifest['components'] if c['kind'] in packages.business.FIRST + packages.business.ACCESS]
        self.moved(manifest)
        role = RoleDefinition.objects.get(organization=self.other_org, code='AUDITOR')
        holder = self.person_in(self.other_org, 'prod-auditor')
        CustomRoleGrant.objects.create(organization=self.other_org, person=holder, role=role)
        for c in manifest['components']:
            if c['kind'] == 'role_menu': c['data']['data_scopes'] = {}
            if c['kind'] == 'role_scope': c['data'].update(groups=[])
        self.moved(manifest)
        self.assertTrue(CustomRoleGrant.objects.get(person=holder, role=role).active)
        self.assertFalse(ScopedRoleGrant.objects.filter(role=role, group__isnull=False).exists())
        self.assertEqual(self.view(self.release(manifest))['counts'], {'NEW': 0, 'CHANGED': 0, 'SAME': len(manifest['components'])})

    def test_variant_and_catalog_follow_the_republished_workflow(self):
        graph = dict(start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next='work'),
                     dict(key='work', label='처리', type='TASK', selector=dict(kind='ROLE', ids=['AGENT']), mode='ANY', next='end'), dict(key='end', label='종료', type='END')])
        flow = self.publish(graph)
        variant = self.run_command('vrt_save', dict(object='INCIDENT', attribute='impact', value='1', name='중대', workflow_version_id=str(flow.id), expected_version=0, reason='구성'))
        self.assertEqual(variant['workflow_version_id'], str(flow.id))
        self.run_command('catalog_publish', dict(code='VPN', name='VPN', description='신청', fulfillment_group_id=str(self.group.id), approval_required=False, approver_id=None, public_to_org=True,
                                                 audience_group_ids=[], available=True, expected_version=0, fields=[], workflow_version_id=str(flow.id)))
        manifest = packages.export(self.org)
        self.moved(manifest)
        definition = ProcessDefinition.objects.get(organization=self.other_org, code=flow.definition.code)
        self.assertEqual(definition.published.reviewed_by_id, self.reviewer.id)  # the approval is the independent review
        for c in manifest['components']:
            if c['kind'] == 'process': c['data']['name'] = '흐름 v2'
        self.moved(manifest)
        definition.refresh_from_db()
        self.assertEqual(definition.published.version, 2)
        self.assertEqual(ProcessVariant.objects.get(organization=self.other_org, object_key='INCIDENT').workflow_id, definition.published_id)
        self.assertEqual(CatalogVersion.objects.filter(organization=self.other_org).order_by('-version').first().workflow_version_id, definition.published_id)

    # ---- releases ----

    def simple(self, priority=1):
        self.run_command('rule_priority', dict(process='INCIDENT', matrix=[[priority, 1, 2], [2, 3, 4], [3, 4, 5]], reason='구성'))
        self.config_condition()
        manifest = packages.export(self.org)
        manifest['components'] = [c for c in manifest['components'] if c['kind'] in ('priority_matrix', 'condition')]
        return manifest

    def config_condition(self):
        if not ConditionDefinition.objects.filter(organization=self.org).exists():
            self.ok(self.post(self.admin, '/api/v1/conditions/save', dict(code='TOP', name='최우선', object_key='INCIDENT', expression={'field': 'impact', 'op': 'eq', 'value': 1}, active=True, expected_version=0, reason='구성')))

    def test_compare_changes_nothing_and_shows_both_values(self):
        manifest = self.simple()
        self.run_command('rule_priority', dict(process='INCIDENT', matrix=[[5, 1, 2], [2, 3, 4], [3, 4, 5]], reason='운영'), actor=self.foreign)
        release = self.release(manifest)
        view = self.view(release)
        rows = {r['ref']: r for r in view['rows']}
        self.assertEqual((rows['condition:TOP']['state'], rows['priority_matrix:INCIDENT']['state']), ('NEW', 'CHANGED'))
        self.assertEqual(rows['priority_matrix:INCIDENT']['changes'], [dict(path='matrix[1]', before='[5, 1, 2]', after='[1, 1, 2]')])
        self.assertFalse(ConditionDefinition.objects.filter(organization=self.other_org).exists())
        self.assertIn('group:DESK', self.view(self.release(manifest, title='전체'))['only_here'])
        self.assertEqual(view['source'], 'Alpha')

    def test_four_eyes_and_states(self):
        release = self.release(self.simple())
        self.act(self.foreign, release, 'apply', expected=409)  # not submitted
        self.act(self.foreign, release, 'submit', excluded=[])
        self.act(self.foreign, release, 'decision', expected=403, decision='APPROVE')  # SELF_APPROVAL
        self.act(self.foreign, release, 'apply', expected=409)  # not approved
        self.act(self.reviewer, release, 'decision', decision='REJECT')
        self.act(self.foreign, release, 'apply', expected=409)
        self.act(self.foreign, release, 'submit', excluded=['condition:TOP'])
        self.act(self.reviewer, release, 'decision', decision='APPROVE')
        self.act(self.reviewer, release, 'apply', expected=403)  # the approver may not apply
        self.act(self.foreign, release, 'apply')
        self.assertFalse(ConditionDefinition.objects.filter(organization=self.other_org).exists())  # left out
        self.assertEqual(PriorityRule.objects.filter(organization=self.other_org).count(), 9)
        self.act(self.foreign, release, 'cancel', expected=409)
        actions = set(AuditEvent.objects.filter(organization=self.other_org, entity_id=release['id']).values_list('action', flat=True))
        self.assertEqual(actions, {'PACKAGE_RELEASE_' + a for a in ('CREATED', 'SUBMITTED', 'REJECTED', 'APPROVED', 'APPLIED')})

    def test_approval_ends_when_the_environment_changes(self):
        release = self.release(self.simple())
        self.act(self.foreign, release, 'submit', excluded=[])
        self.act(self.reviewer, release, 'decision', decision='APPROVE')
        self.run_command('rule_priority', dict(process='INCIDENT', matrix=[[4, 1, 2], [2, 3, 4], [3, 4, 5]], reason='운영'), actor=self.foreign)
        self.assertEqual(self.act(self.foreign, release, 'apply', expected=409)['error']['code'], 'TARGET_CHANGED')
        self.assertTrue(self.view(release)['drifted'])
        self.act(self.foreign, release, 'submit', excluded=[])
        self.assertEqual(self.view(release)['status'], 'SUBMITTED')  # approval has to be given again
        self.act(self.reviewer, release, 'decision', decision='APPROVE')
        self.act(self.foreign, release, 'apply')

    def test_failures_and_nothing_to_apply_are_not_submitted(self):
        manifest = self.simple()
        broken = copy.deepcopy(manifest)
        next(c for c in broken['components'] if c['kind'] == 'priority_matrix')['data'].pop('matrix')  # a hand-edited file
        release = self.release(broken)
        self.assertEqual([f['ref'] for f in self.view(release)['failed']], ['priority_matrix:INCIDENT'])
        self.assertEqual(self.act(self.foreign, release, 'submit', excluded=[])['status'], 'DRAFT')
        self.assertEqual(self.act(self.foreign, release, 'submit', excluded=['priority_matrix:INCIDENT'])['status'], 'SUBMITTED')
        self.act(self.foreign, release, 'submit', expected=409, excluded=[packages_ref(c) for c in broken['components']])
        self.act(self.foreign, release, 'submit', expected=422, excluded=['condition:OTHER'])
        self.ok(self.post(self.foreign, BASE, dict(title='중복', manifest=dict(manifest, components=manifest['components'] * 2))), 422)

    def test_previous_configuration_restores_changed_components(self):
        self.run_command('rule_priority', dict(process='INCIDENT', matrix=[[5, 1, 2], [2, 3, 4], [3, 4, 5]], reason='운영'), actor=self.foreign)
        release = self.moved(self.simple())
        self.client.force_login(self.foreign.user)
        previous = self.ok(self.client.get(f"{BASE}/{release['id']}/previous"))
        self.assertEqual([c['kind'] for c in previous['components']], ['priority_matrix'])  # the new condition had no previous state
        self.moved(previous)
        self.assertEqual(PriorityRule.objects.get(organization=self.other_org, impact=1, urgency=1).priority, 5)

    def test_permissions_and_direct_import(self):
        manifest = self.simple()
        path = '/api/v1/metadata/packages/import'
        self.assertEqual(self.ok(self.post(self.foreign, path, dict(manifest=manifest, reason='직접')), 409)['error']['code'], 'PACKAGE_APPROVAL_REQUIRED')
        self.ok(self.post(self.foreign, path, dict(manifest=manifest, dry_run=True, reason='검증')))
        release = self.release(manifest)
        self.assertEqual(self.post(self.employee, BASE, dict(title='x', manifest=manifest)).status_code, 403)
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get(f"{BASE}/{release['id']}").status_code, 404)  # another organization
        RoleGrant.objects.filter(person=self.foreign, role='SERVICE_MANAGER').delete()
        view = self.view(self.release(manifest, title='권한 부족'))
        self.assertEqual((view['missing_permissions'], [f['code'] for f in view['failed']]), (['서비스 운영 관리'], ['FORBIDDEN']))

    def test_approval_setting_stays_in_its_environment(self):
        SystemProperty.objects.create(organization=self.org, key='package.approval_required', value='false', updated_by=self.admin)
        manifest = packages.export(self.org)
        self.assertNotIn('package.approval_required', packages.dumps(manifest))
        manifest['components'] = [dict(kind='property', key='package.approval_required', object_key='', data=dict(value='false'))]
        self.assertEqual([f['code'] for f in self.view(self.release(manifest))['failed']], ['ENVIRONMENT_PROPERTY'])
        self.assertTrue(metadata.prop(self.other_org, 'package.approval_required'))

    def test_console_pages(self):
        release = self.release(self.simple())
        self.client.force_login(self.foreign.user)
        self.assertContains(self.client.get('/console/packages'), '1월 이관')
        page = self.client.get('/console/packages/releases/' + release['id'])
        self.assertContains(page, 'data-ref="priority_matrix:INCIDENT"'); self.assertContains(page, '다시 비교하고 승인 요청')
        self.assertNotContains(page, 'id="release-decide-dialog"')
        self.act(self.foreign, release, 'submit', excluded=[])
        self.client.force_login(self.reviewer.user)
        self.assertContains(self.client.get('/console/packages/releases/' + release['id']), 'id="release-decide-dialog"')
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/console/packages/releases/' + release['id']).status_code, 403)


def packages_ref(component):
    return releases.ref(component)
