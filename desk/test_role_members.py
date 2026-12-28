"""Assigning roles when there are many users (ADR-088) and the identity check in front of sensitive work (ADR-089, ADR-094)."""
import io
import json
import uuid
import zipfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from . import services as s
from .access_graph import role_rows
from .models import (AuditEvent, CustomRoleGrant, Department, DownloadLog, Group, GroupDepartment, Membership, Person, RoleDefinition, RoleGrant,
                     ScopedRoleGrant, SecurityEvent, Ticket)
from .role_members import Holders
from .tests import Fixtures


class Base(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        cls.top = Department.objects.create(organization=cls.org, code='HQ', name='본부')
        cls.team = Department.objects.create(organization=cls.org, code='TEAM', name='운영팀', parent=cls.top)
        cls.closed = Department.objects.create(organization=cls.org, code='OLD', name='없어진 부서', parent=cls.top, active=False)
        cls.role = RoleDefinition.objects.create(organization=cls.org, code='AUDITOR', name='감사 담당', permissions=['asset.read'])

    def setUp(self): self.client.force_login(self.admin.user)

    def post(self, kind, target, expected=200, **data):
        self.org.refresh_from_db()
        response = self.client.post(f'/api/v1/management/{kind}' + (f'/{target}' if target else ''), json.dumps({'expected_version': self.org.access_version, 'reason': '시험', **data}),
                                    content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def people(self, n, prefix='user', department=None):
        users = get_user_model().objects.bulk_create([get_user_model()(username=f'{prefix}{i:04}', password='!') for i in range(n)])
        out = []
        for i, user in enumerate(users): out.append(Person.objects.create(organization=self.org, user=user, display_name=f'{prefix} 직원{i:04}', department=department))
        return out

    def direct(self, key): return set(RoleGrant.objects.filter(organization=self.org, role=key).values_list('person_id', flat=True))


@override_settings(SECURE_SSL_REDIRECT=False)
class RoleMemberTests(Base):
    def test_one_window_gives_the_role_to_people_groups_and_departments(self):
        """G-08: how many people get the role is known before it is saved, and all of it is saved together."""
        inside = self.people(12, 'group')
        group = Group.objects.create(organization=self.org, name='현장 그룹')
        Membership.objects.bulk_create([Membership(organization=self.org, group=group, person=p) for p in inside])
        staff = self.people(2, 'team', self.team)
        one = self.people(1, 'one')[0]
        def preview(expected=200, **data):
            r = self.client.post('/api/v1/organization-access/role-give', json.dumps({'role': 'RESOURCE_READER', **data}), content_type='application/json')
            self.assertEqual(r.status_code, expected, r.content.decode()); return r.json()
        self.assertEqual(preview(add_group_ids=[str(group.id)]), {'total': 12, 'new': 12})
        self.assertEqual(preview(add_department_ids=[str(self.top.id)]), {'total': 0, 'new': 0})
        self.assertEqual(preview(), {'total': 0, 'new': 0})
        chosen = dict(add_ids=[str(one.id), str(inside[0].id)], add_group_ids=[str(group.id)], add_department_ids=[str(self.top.id)], include_children=True)
        self.assertEqual(preview(**chosen), {'total': 15, 'new': 15})
        self.post('org-role-give', 'RESOURCE_READER', **chosen)
        self.assertLessEqual({p.id for p in (*inside, *staff, one)}, set(Holders(self.org, 'RESOURCE_READER').people().values_list('id', flat=True)))
        self.assertEqual(preview(**chosen), {'total': 15, 'new': 0})
        self.post('org-role-give', 'RESOURCE_READER', 422)
        other = self.people(1, 'late')[0]
        self.post('org-role-give', 'RESOURCE_READER', 409, add_ids=[str(other.id)], add_group_ids=[str(group.id)])  # the group has a role already
        self.assertNotIn(other.id, self.direct('RESOURCE_READER'))  # nothing of it was saved
        self.client.force_login(self.employee.user); preview(403)

    def test_holders_follow_the_same_rules_as_the_roles_of_a_person(self):
        self.employee.department, self.peer.department, self.agent.department = self.team, self.closed, self.top
        for p in (self.employee, self.peer, self.agent): p.save()
        idle = Group.objects.create(organization=self.org, name='쉬는 그룹', active=False)
        Membership.objects.create(organization=self.org, group=idle, person=self.peer)
        GroupDepartment.objects.create(organization=self.org, group=self.other_group, department=self.top, include_children=True)
        for grant in (dict(group=self.other_group), dict(group=idle), dict(department=self.top, include_children=True), dict(department=self.closed)):
            ScopedRoleGrant.objects.create(organization=self.org, role_key='RESOURCE_READER', **grant)
        ScopedRoleGrant.objects.create(organization=self.org, role_key=str(self.role.id), role=self.role, department=self.top)
        CustomRoleGrant.objects.create(organization=self.org, role=self.role, person=self.peer)
        for key in ('RESOURCE_READER', 'AGENT', str(self.role.id)):
            found = {r['person'].id: set(r['paths']) for r in Holders(self.org, key).rows(Holders(self.org, key).people())}
            expected = {}
            for p in Person.objects.filter(organization=self.org):
                row = next((r for r in role_rows(p) if r['key'] == key), None)
                if row: expected[p.id] = set(row['paths'])
            self.assertTrue(expected)
            self.assertEqual(found, expected, key)

    def test_a_change_touches_only_the_people_it_names(self):
        many = self.people(620)
        RoleGrant.objects.bulk_create([RoleGrant(organization=self.org, person=p, role='ASSET_MANAGER') for p in many])
        many[0].active = False; many[0].save()
        self.post('org-role-members', 'ASSET_MANAGER', add_ids=[str(self.employee.id)], remove_ids=[str(many[1].id)])
        self.assertEqual(self.direct('ASSET_MANAGER'), {p.id for p in many} - {many[1].id} | {self.employee.id})
        events = AuditEvent.objects.filter(entity_type='Person', action__in=['ROLE_ASSIGNED', 'ROLE_REVOKED'])
        self.assertEqual({(e.entity_id, e.action) for e in events}, {(self.employee.id, 'ROLE_ASSIGNED'), (many[1].id, 'ROLE_REVOKED')})
        page = self.client.get('/console/access?tab=roles&selected=ASSET_MANAGER')
        self.assertEqual(len(page.context['holder_rows']), 50)
        self.assertEqual(page.context['holder_page'].paginator.count, 620)
        self.assertNotContains(page, 'peer')  # someone without the role is not on the page
        page = self.client.get('/console/access?tab=roles&selected=ASSET_MANAGER&q=직원0600&route=direct')
        self.assertEqual([r['person'].id for r in page.context['holder_rows']], [many[600].id])
        self.assertContains(self.client.get('/console/access?tab=history'), '자산 관리자 · 배정 1명 · 회수 1명')
        self.assertContains(self.client.get(f'/console/users/{self.employee.id}?tab=history'), '역할 배정: 자산 관리자')

    def test_the_page_costs_the_same_for_many_people(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        url = '/console/access?tab=roles&selected=ASSET_MANAGER'
        def cost():
            with CaptureQueriesContext(connection) as found: self.assertEqual(self.client.get(url).status_code, 200)
            return len(found)
        few = self.people(2, 'few')
        RoleGrant.objects.bulk_create([RoleGrant(organization=self.org, person=p, role='ASSET_MANAGER') for p in few])
        cost(); before = cost()
        more = self.people(60, 'more')
        RoleGrant.objects.bulk_create([RoleGrant(organization=self.org, person=p, role='ASSET_MANAGER') for p in more])
        self.assertLessEqual(cost(), before + 2)

    def test_the_search_finds_people_by_name_id_and_department(self):
        self.people(45, 'staff', self.team)
        def find(**params): return self.client.get('/api/v1/organization-access/people', {'role': 'AGENT', **params}).json()
        first = find(q='운영팀')
        self.assertEqual((first['total'], len(first['items']), first['next']), (45, 20, 2))
        self.assertEqual(len(find(q='운영팀', page='3')['items']), 5)
        self.assertEqual([x['note'] for x in find(q='staff0007 운영팀')['items']], ['staff0007'])
        self.assertTrue(find(q='other-agent')['items'][0]['taken'])
        self.assertEqual(find(q='foreign')['total'], 0)
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/api/v1/organization-access/people', {'role': 'AGENT', 'q': 'a'}).status_code, 403)

    def test_what_must_not_happen_is_refused(self):
        self.assertEqual(self.post('org-role-members', 'ORG_ADMIN', 409, remove_ids=[str(self.admin.id)])['error']['code'], 'SELF_LOCKOUT')
        self.assertEqual(self.post('org-role-members', 'AGENT', 422, add_ids=[str(self.foreign.id)])['error']['code'], 'INVALID_SELECTION')
        self.assertEqual(self.post('org-role-members', 'AGENT', 409, remove_ids=[str(self.employee.id)])['error']['code'], 'INVALID_SELECTION')
        self.post('org-role-members', 'EVERYONE', 422, add_ids=[str(self.employee.id)])
        self.post('org-role-members', 'NO_SUCH_ROLE', 404, add_ids=[str(self.employee.id)])
        self.assertEqual(self.post('org-role-members', 'AGENT', 409, add_ids=[str(self.employee.id)], expected_version=99999)['error']['code'], 'VERSION_CONFLICT')
        # someone who only manages access cannot hand out what they do not have
        role = RoleDefinition.objects.create(organization=self.org, code='IAM', name='권한 담당', permissions=['console.access', 'iam.manage', 'users.manage'])
        CustomRoleGrant.objects.create(organization=self.org, role=role, person=self.peer)
        self.client.force_login(self.peer.user)
        self.post('org-role-members', 'ORG_ADMIN', 403, add_ids=[str(self.peer.id)])
        self.post('org-person-roles', self.peer.id, 403, add_keys=['ASSET_MANAGER'])
        self.post('org-role-bulk', None, 422, csv='로그인 ID,역할,구분\npeer,ORG_ADMIN,배정\n', digest='x')
        self.assertContains(self.client.get('/console/access?tab=roles&selected=ORG_ADMIN'), '배정을 바꿀 수 없습니다')

    def test_the_assignee_of_open_work_keeps_the_role(self):
        ticket = Ticket.objects.create(organization=self.org, type='INCIDENT', number='INC-1', title='장애', description='x', status='IN_PROGRESS', requested_by=self.employee, group=self.other_group, assignee=self.other_agent)
        self.assertEqual(self.post('org-role-members', 'AGENT', 409, remove_ids=[str(self.other_agent.id)])['error']['code'], 'OPEN_ASSIGNMENTS')
        self.assertIn(self.other_agent.id, self.direct('AGENT'))
        ScopedRoleGrant.objects.create(organization=self.org, role_key='AGENT', group=self.other_group)  # the group gives it as well
        self.post('org-role-members', 'AGENT', remove_ids=[str(self.other_agent.id)])
        self.assertIn('AGENT', s.roles(Person.objects.get(id=self.other_agent.id)))
        self.assertEqual(ticket.assignee_id, self.other_agent.id)

    def test_groups_and_departments_are_added_and_taken_back_one_by_one(self):
        for department in (self.top, self.team): self.post('org-role-scopes', 'RESOURCE_READER', add_department_ids=[str(department.id)], include_children=department is self.team)
        self.post('org-role-scopes', 'RESOURCE_READER', add_group_ids=[str(self.other_group.id)])
        grants = ScopedRoleGrant.objects.filter(role_key='RESOURCE_READER')
        self.assertEqual({(g.department_id or g.group_id, g.include_children) for g in grants}, {(self.top.id, True), (self.team.id, True), (self.other_group.id, False)})
        self.assertEqual(self.post('org-role-scopes', 'ASSET_MANAGER', 409, add_group_ids=[str(self.other_group.id)])['error']['code'], 'GROUP_HAS_ROLE')
        self.post('org-role-scopes', 'RESOURCE_READER', remove_department_ids=[str(self.team.id)])
        self.assertEqual(grants.all().count(), 2)
        self.post('org-role-scopes', 'RESOURCE_READER', include_children=False)
        self.assertFalse(grants.filter(include_children=True).exists())
        self.post('org-role-scopes', 'ORG_ADMIN', 422, add_group_ids=[str(self.group.id)])
        self.post('org-role-scopes', 'RESOURCE_READER', 422)
        self.assertEqual(self.direct('RESOURCE_READER'), {self.agent.id, self.manager.id})  # people are left alone

    def test_the_roles_of_one_person(self):
        self.post('org-person-roles', self.employee.id, add_keys=['ASSET_MANAGER', str(self.role.id)])
        page = self.client.get(f'/console/users/{self.employee.id}?tab=roles')
        self.assertContains(page, '보유 역할'); self.assertContains(page, '감사 담당 회수')
        self.post('org-person-roles', self.employee.id, remove_keys=[str(self.role.id)])
        self.assertNotIn(str(self.role.id), {r['key'] for r in role_rows(Person.objects.get(id=self.employee.id))})
        self.post('org-person-roles', self.employee.id, add_keys=[str(self.role.id)])  # given again after it was taken back
        self.assertEqual(CustomRoleGrant.objects.get(role=self.role, person=self.employee).active, True)

    def test_the_file_of_the_list(self):
        response = self.client.get('/console/access?tab=roles&selected=AGENT&format=xlsx&q=other')
        with zipfile.ZipFile(io.BytesIO(response.content)) as z: sheet = z.read('xl/worksheets/sheet1.xml').decode()
        self.assertIn('other-agent', sheet); self.assertNotIn('manager', sheet)
        self.assertEqual(DownloadLog.objects.get().count, 1)

    def test_copying_a_role(self):
        self.employee.department = self.team; self.employee.save()
        ScopedRoleGrant.objects.create(organization=self.org, role_key='AGENT', department=self.team)
        def preview(route): return self.client.get('/api/v1/organization-access/role-copy', dict(source='AGENT', target='ASSET_MANAGER', route=route)).json()
        self.assertEqual((preview('DIRECT')['count'], preview('ALL')['count']), (3, 4))
        old = preview('ALL')
        RoleGrant.objects.create(organization=self.org, person=self.peer, role='AGENT')
        self.assertEqual(self.post('org-role-copy', 'AGENT', 409, target_key='ASSET_MANAGER', route='ALL', digest=old['digest'])['error']['code'], 'COPY_CHANGED')
        self.post('org-role-copy', 'AGENT', target_key='ASSET_MANAGER', route='ALL', digest=preview('ALL')['digest'])
        self.assertEqual(self.direct('ASSET_MANAGER'), {self.agent.id, self.other_agent.id, self.manager.id, self.employee.id, self.peer.id})

    def test_the_csv(self):
        def check(text): return self.client.post('/api/v1/organization-access/role-bulk', json.dumps({'csv': text}), content_type='application/json')
        bad = check('\ufeff로그인 ID,역할,구분\nemployee,자산 관리자,배정\nnobody,AGENT,배정\nagent,없는 역할,배정\nagent,AGENT,배정\npeer,AGENT,삭제\nemployee,ASSET_MANAGER,회수\norgadmin,ORG_ADMIN,회수\n').json()
        self.assertEqual([r['status'] for r in bad['rows']], ['ADD', 'ERROR', 'ERROR', 'SAME', 'ERROR', 'ERROR', 'ERROR'])
        self.assertFalse(self.direct('ASSET_MANAGER'))
        text = 'username,role,action\nemployee,AUDITOR,add\npeer,감사 담당,배정\nmanager,AGENT,회수\n'
        good = check(text).json()
        self.assertEqual(good['count'], {'ADD': 2, 'REMOVE': 1, 'SAME': 0, 'ERROR': 0})
        self.post('org-role-bulk', None, csv=text, digest=good['digest'])
        self.assertEqual(set(CustomRoleGrant.objects.filter(role=self.role, active=True).values_list('person_id', flat=True)), {self.employee.id, self.peer.id})
        self.assertNotIn(self.manager.id, self.direct('AGENT'))
        self.assertEqual(self.post('org-role-bulk', None, 409, csv=text.replace('manager,AGENT,회수', 'manager,AGENT,배정'), digest=good['digest'])['error']['code'], 'COPY_CHANGED')
        self.assertEqual(check('이름,역할\na,b\n').status_code, 422)
        self.assertEqual(check('username,role,action\n' + 'employee,AGENT,add\n' * 1001).status_code, 422)
        self.assertEqual(self.client.get('/console/access?tab=bulk').status_code, 200)


POLICY = dict(use='ON', period='10', targets=['ROLES'], skip=[], login_minutes='10', networks='', skip_tasks=[])


@override_settings(SECURE_SSL_REDIRECT=False)
class ReauthDialogTests(Base):
    def setUp(self):
        super().setUp()
        from .test_policies import in_force
        in_force(self.org, self.admin, 'common.identity_check', **POLICY)

    def confirm(self, password, **data): return self.client.post('/account/reauth', {'current_password': password, **data})

    def test_the_same_request_goes_through_after_the_password(self):
        self.assertEqual(self.client.get('/account/reauth').json(), {'recent': False, 'way': 'PASSWORD', 'otp': False, 'minutes': 10, 'provider': '', 'url': ''})
        self.assertEqual(self.post('org-role-members', 'AGENT', 403, add_ids=[str(self.employee.id)])['error']['code'], 'IDENTITY_CHECK_REQUIRED')
        self.assertEqual(self.confirm('wrong').status_code, 422)
        self.post('org-role-members', 'AGENT', 403, add_ids=[str(self.employee.id)])  # a wrong password opens nothing
        before = self.client.session.session_key
        self.assertEqual(self.confirm('test-only-password').status_code, 200)
        self.assertNotEqual(self.client.session.session_key, before)
        self.post('org-role-members', 'AGENT', add_ids=[str(self.employee.id)])
        self.assertTrue(self.client.get('/account/reauth').json()['recent'])
        self.assertEqual(set(SecurityEvent.objects.filter(person=self.admin, action__startswith='REAUTH').values_list('action', flat=True)), {'REAUTH_FAILED', 'REAUTHENTICATED'})

    def test_too_many_failures_lock_the_account(self):
        from .security_policy import policy
        for _ in range(policy(self.org, 'login')['max_failures']): response = self.confirm('wrong')
        self.assertIn('잠갔습니다', response.json()['error']['message'])
        self.assertEqual(self.confirm('test-only-password').status_code, 423)
        self.post('org-role-members', 'AGENT', 403, add_ids=[str(self.employee.id)])

    def test_a_second_factor_is_asked_for_and_checked(self):
        from . import mfa
        from .security_policy import state
        credential = state(self.admin); secret = mfa.new_secret(); credential.mfa_secret = mfa.encrypt(secret); credential.save()
        session = self.client.session; session['mfa_verified_for'] = str(self.admin.id); session.save()
        self.assertTrue(self.client.get('/account/reauth').json()['otp'])
        self.assertIn('MFA', self.confirm('test-only-password', otp='000000').json()['error']['message'])
        self.assertFalse(self.client.get('/account/reauth').json()['recent'])
        import time
        self.assertEqual(self.confirm('test-only-password', otp=mfa.token(secret, int(time.time()) // 30)).status_code, 200)
        self.assertTrue(self.client.get('/account/reauth').json()['recent'])

    def test_only_for_the_signed_in_person(self):
        self.client.logout()
        self.assertEqual(self.client.get('/account/reauth').status_code, 302)
