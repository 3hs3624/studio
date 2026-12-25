"""Work groups (ADR-069): role -> group -> member, deactivating, deleting with a handover, and the assignment mode of [접수]."""
import uuid

from django.test import TestCase, override_settings

from . import services as s, test_process_stages as ps, test_request_change_stages as rc, work_groups as wg
from .models import (AuditEvent, ChangeRequest, Group, Membership, Notification, Person, Problem, ProcessDefinition, RoleGrant, ScopedRoleGrant,
                     Ticket, WorkAssignment)
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class WorkGroupTests(CatalogFixtures, TestCase):
    base, more = ps.ProcessStageTests, rc.RequestChangeStageTests
    setUpTestData = base.__dict__['setUpTestData']
    call, itsm, incident, fresh, post, problem = base.call, base.itsm, base.incident, base.fresh, base.post, base.problem
    operators, workflow, edit, settings, screen, start, queued = (base.operators, base.workflow, base.edit, base.settings, base.screen, base.start, base.queued)
    request, act, decide, change, step = more.request, more.act, more.decide, more.change, more.step

    # ---- helpers

    def manage(self, kind, data, target=None, expected=200, actor=None):
        path = f'/api/v1/management/{kind}' + (f'/{target}' if target else '')
        return self.post(actor or self.admin, path, {'reason': '시험', **data}, expected)

    def version(self, group): return Group.objects.get(id=group.id).row_version

    def make(self, name, role='AGENT', people=()):
        out = self.manage('groups', dict(name=name, role_key=role, active=True, expected_version=0))
        group = Group.objects.get(id=out['id'])
        if people: self.members(group, add=people)
        return group

    def members(self, group, add=(), remove=(), expected=200):
        return self.manage('group-members', dict(add_ids=[str(p.id) for p in add], remove_ids=[str(p.id) for p in remove], expected_version=self.version(group)), group.id, expected)

    def active(self, group, value, expected=200):
        return self.manage('group-active', dict(active=value, expected_version=self.version(group)), group.id, expected)

    def delete(self, group, successor=None, expected=200):
        return self.manage('group-delete', dict(expected_version=self.version(group), **({'successor_id': str(successor.id)} if successor else {})), group.id, expected)

    def roles(self, person): return s.roles(Person.objects.get(id=person.id))

    def assign(self, key, value):
        self.settings(key, lambda nodes: nodes[{'SERVICE_REQUEST': 'APPROVED', 'CHANGE': 'DRAFT'}.get(key, 'NEW')]['settings'].update(assign=value))

    def inputs(self, person, key, ident):
        return {i['key']: i for i in self.screen(person, ident, key)['stage_buttons'][0]['inputs']}

    # ---- role -> group -> member

    def test_name_and_role_are_enough_and_members_get_the_role(self):
        network = self.make('네트워크 처리그룹')
        self.assertTrue(network.code)
        self.assertEqual(wg.role_keys(network), ['AGENT'])
        self.assertNotIn('AGENT', self.roles(self.employee))
        self.members(network, add=[self.employee, self.peer])
        self.assertIn('AGENT', self.roles(self.employee))
        # a second group gives the same role: leaving one keeps it, leaving both takes it away
        server = self.make('서버 처리그룹', people=[self.employee])
        self.members(network, remove=[self.employee])
        self.assertIn('AGENT', self.roles(self.employee))
        self.members(server, remove=[self.employee])
        self.assertNotIn('AGENT', self.roles(self.employee))
        # a role granted to the person stays
        self.members(network, add=[self.agent]); self.members(network, remove=[self.agent])
        self.assertIn('AGENT', self.roles(self.agent))

    def test_a_group_belongs_to_one_role(self):
        group = self.make('접수그룹', 'INTAKE', [self.employee])
        self.assertIn('INTAKE', self.roles(self.employee))
        self.manage('groups', dict(name=group.name, role_key='AGENT', active=True, expected_version=self.version(group)), group.id)
        self.assertEqual(wg.role_keys(group), ['AGENT'])
        self.assertFalse(self.roles(self.employee) & {'INTAKE'})
        for key in ('ORG_ADMIN', 'EVERYONE', 'NOPE'):
            out = self.manage('groups', dict(name='잘못된 그룹', role_key=key, active=True, expected_version=0), expected=422)
            self.assertIn('error', out)
        self.manage('groups', dict(name='권한 없음', role_key='AGENT', active=True, expected_version=0), expected=403, actor=self.agent)

    def test_member_with_work_in_progress_cannot_leave(self):
        group = self.make('네트워크', people=[self.employee])
        t = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(group.id), assignee_id=str(self.employee.id))
        self.assertEqual(self.members(group, remove=[self.employee], expected=409)['error']['code'], 'OPEN_ASSIGNMENTS')
        t = self.start(self.employee, t)
        self.call(self.employee, 'transition', {'action': 'RESOLVE', 'resolution': '조치', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.members(group, remove=[self.employee])

    # ---- deactivating

    def test_inactive_group_finishes_its_work_and_gets_nothing_new(self):
        group, spare = self.make('네트워크', people=[self.employee]), self.make('예비')
        t = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(group.id))
        self.active(group, False)
        # not offered and not accepted for another record
        self.assertNotIn(group.id, [g.id for g in wg.work_groups(self.org)])
        other = self.incident()
        self.assertNotIn(str(group.id), [o['value'] for o in self.inputs(self.manager, 'INCIDENT', other['id'])['group_id']['options']])
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', other, expected='INVALID_GROUP', group_id=str(group.id))
        # its own record is handled to the end by the members, who keep the role until then
        self.assertIn('AGENT', self.roles(self.employee))
        t = self.start(self.employee, t)
        self.call(self.employee, 'transition', {'action': 'RESOLVE', 'resolution': '조치', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertNotIn('AGENT', self.roles(self.employee))
        self.active(group, True)
        self.assertIn(group.id, [g.id for g in wg.work_groups(self.org)])
        self.assertIn('AGENT', self.roles(self.employee))
        self.assertTrue(spare.active)

    def test_last_active_group_of_a_role_stays(self):
        only = self.make('접수그룹', 'INTAKE')
        self.assertEqual(self.active(only, False, 409)['error']['code'], 'GROUP_REQUIRED')
        self.assertEqual(self.delete(only, expected=409)['error']['code'], 'GROUP_REQUIRED')
        self.make('접수그룹 2', 'INTAKE')
        self.active(only, False)
        self.delete(only)  # an inactive one is not the last active group

    def test_designated_group_stays(self):
        group = self.make('네트워크', people=[self.manager]); self.make('예비')
        line = {'stages': [dict(key='lead', label='검토', selector=dict(kind='GROUP', ids=[str(group.id)]), mode='ANY')]}
        RoleGrant.objects.create(organization=self.org, person=self.peer, role='SOLUTION_OPERATOR')
        v = self.post(self.admin, '/api/v1/processes/save', dict(code='LINE', kind='APPROVAL', name='네트워크 결재', graph=line, active=True, expected_version=0, reason='구성'))
        self.assertEqual(v['validation_errors'], [])  # an approval line may name a group
        self.active(group, False); self.active(group, True)  # a draft is not in force
        self.post(self.peer, f"/api/v1/processes/review/{v['id']}", dict(expected_version=v['version'], reason='검토'))
        self.post(self.admin, f"/api/v1/processes/publish/{v['id']}", dict(expected_version=v['version'], reason='게시'))
        self.assertIsNotNone(ProcessDefinition.objects.get(id=v['id']).published)
        out = self.active(group, False, 409)
        self.assertEqual(out['error']['code'], 'GROUP_REQUIRED')
        self.assertIn('네트워크 결재', out['error']['message'])
        self.delete(group, expected=409)
        # the group of a catalog item and the default receiving group are designations as well
        self.assertIn('장애 기본 접수 그룹', wg.designations(self.group))
        self.assertTrue(any('노트북 신청' in x for x in wg.designations(self.group)))

    # ---- deleting

    def test_deleting_hands_the_work_over_and_keeps_the_name(self):
        group, taker = self.make('네트워크', people=[self.employee, self.peer]), self.make('서버', people=[self.peer])
        outsider = self.make('접수그룹', 'INTAKE')
        done = self.start(self.employee, self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(group.id)))
        done = self.call(self.employee, 'transition', {'action': 'RESOLVE', 'resolution': '조치', 'expected_version': done['version']}, uuid.UUID(done['id']))
        mine = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(group.id), assignee_id=str(self.employee.id))
        both = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(group.id), assignee_id=str(self.peer.id))
        self.assertEqual(self.delete(group, expected=409)['error']['code'], 'SUCCESSOR_REQUIRED')
        self.assertEqual(self.delete(group, outsider, 422)['error']['code'], 'INVALID_SUCCESSOR')
        self.delete(group, taker)
        self.assertEqual(AuditEvent.objects.filter(entity_id=group.id, action='GROUP_DELETED').latest('created_at').after_data['moved'], 2)
        rows = {str(t.id): (t.group_id, t.assignee_id) for t in Ticket.objects.filter(id__in=[x['id'] for x in (done, mine, both)])}
        self.assertEqual(rows, {done['id']: (group.id, self.employee.id), mine['id']: (taker.id, None), both['id']: (taker.id, self.peer.id)})
        self.assertNotIn('AGENT', self.roles(self.employee))
        # the finished record still shows the name; the group is gone from every list and its name is free again
        self.assertEqual(Ticket.objects.get(id=done['id']).group.name, '네트워크')
        self.assertIn('네트워크', WorkAssignment.objects.filter(object_id=mine['id']).latest('created_at').reason)
        self.client.force_login(self.admin.user)
        self.assertNotContains(self.client.get('/console/groups'), f'/console/groups/{group.id}')
        self.assertEqual(self.client.get(f'/console/groups/{group.id}').status_code, 404)
        self.assertNotEqual(self.make('네트워크').id, group.id)
        # reopened later: the group that took over handles it
        t = self.call(self.employee, 'transition', {'action': 'REOPEN', 'reason': '재발', 'expected_version': done['version']}, uuid.UUID(done['id']))
        self.assertEqual(Ticket.objects.get(id=t['id']).group_id, taker.id)

    # ---- assignment mode

    def records(self):
        """One record of each process waiting for [접수] in the helpdesk group."""
        return {'INCIDENT': self.queued(), 'SERVICE_REQUEST': self.decide(self.peer, self.request()), 'PROBLEM': self.problem(), 'CHANGE': self.change()}

    def receive(self, person, key, r, code=None, **extra):
        if key == 'INCIDENT': return self.start(person, r, code, **extra)
        if key == 'SERVICE_REQUEST': return self.act(person, r, 'START', code, **extra)
        if key == 'CHANGE': return self.step(person, r, 'SUBMIT', code, **extra)
        return self.call(person, 'prb_action', {'action': 'START', 'expected_version': r['version'], **extra}, uuid.UUID(r['id']), code)

    def owner(self, key, r):
        obj = {'PROBLEM': Problem, 'CHANGE': ChangeRequest}.get(key, Ticket).objects.get(id=r['id'])
        return obj.group_id, obj.assignee_id

    def test_default_mode_offers_group_and_person_in_every_process(self):
        network = self.make('네트워크', people=[self.employee])
        for key, r in self.records().items():
            with self.subTest(key):
                fields = self.inputs(self.agent, key, r['id'])
                self.assertLessEqual({'group_id', 'assignee_id'}, set(fields))
                self.assertFalse(fields['assignee_id'].get('required'))
                self.assertIn(str(network.id), [o['value'] for o in fields['group_id']['options']])
                self.receive(self.agent, key, r, 'INVALID_ASSIGNEE', group_id=str(network.id), assignee_id=str(self.agent.id))
                self.receive(self.agent, key, r, group_id=str(network.id))  # no person: the queue of the group
                self.assertEqual(self.owner(key, r), (network.id, None))
        ticket = Ticket.objects.filter(type='INCIDENT').latest('created_at')
        self.assertTrue(Notification.objects.filter(ticket=ticket, recipient=self.employee).exists())
        self.itsm(self.employee, 'itsm_assign', 'INCIDENT', self.fresh(Ticket, ticket.id), group_id=str(network.id), assignee_id=str(self.employee.id))
        self.assertEqual(Ticket.objects.get(id=ticket.id).assignee_id, self.employee.id)

    def test_group_only_and_person_only(self):
        network = self.make('네트워크', people=[self.employee])
        for key in ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE'): self.assign(key, 'GROUP')
        for key, r in self.records().items():
            with self.subTest(key, mode='GROUP'):
                fields = self.inputs(self.agent, key, r['id'])
                self.assertIn('group_id', fields); self.assertNotIn('assignee_id', fields)
                self.receive(self.agent, key, r, 'ASSIGN_MODE', group_id=str(network.id), assignee_id=str(self.employee.id))
                self.receive(self.agent, key, r, group_id=str(network.id))
                self.assertEqual(self.owner(key, r), (network.id, None))
        for key in ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE'): self.assign(key, 'PERSON')
        for key, r in self.records().items():
            with self.subTest(key, mode='PERSON'):
                fields = self.inputs(self.agent, key, r['id'])
                self.assertTrue(fields['assignee_id']['required']); self.assertNotIn('group_id', fields)
                self.receive(self.agent, key, r, 'ASSIGN_MODE', group_id=str(network.id))
                self.receive(self.agent, key, r, assignee_id=str(self.employee.id))
                self.assertEqual(self.owner(key, r), (network.id, self.employee.id))

    def test_queue_needs_somebody(self):
        empty = self.make('빈 그룹')
        self.start(self.agent, self.queued(), 'EMPTY_GROUP', group_id=str(empty.id))

    def test_wrong_mode_is_refused_by_the_designer(self):
        with self.assertRaises(AssertionError): self.assign('INCIDENT', 'NOBODY')

    # ---- receiving role

    def test_intake_role_receives_new_records_for_any_group(self):
        network = self.make('네트워크', people=[self.employee])
        desk = self.make('접수그룹', 'INTAKE', [self.other_agent])
        self.manage('group-triage', dict(expected_version=self.version(desk)), desk.id)
        t = self.incident()  # in the default receiving group, not triaged yet
        self.assertEqual(self.owner('INCIDENT', t), (desk.id, None))
        self.assertFalse(s.receives_new(self.agent)); self.assertTrue(s.receives_new(self.other_agent))
        self.receive(self.other_agent, 'INCIDENT', t, group_id=str(network.id), assignee_id=str(self.employee.id))
        self.assertEqual(self.owner('INCIDENT', t), (network.id, self.employee.id))

    # ---- screens

    def test_screens(self):
        group = self.make('네트워크', people=[self.employee]); self.make('예비')
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/groups')
        for text in ('네트워크', '배정 방식', '그룹과 담당자', '그룹 추가'): self.assertContains(page, text)
        self.assertContains(self.client.get('/console/groups/new'), '접수 담당')
        page = self.client.get(f'/console/groups/{group.id}')
        for text in ('비활성화', '담당자 넣기', '넘겨받을 그룹', '예비'): self.assertContains(page, text)
        self.assertContains(self.client.get(f'/console/groups/{self.group.id}'), '장애 기본 접수 그룹')
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/console/groups').status_code, 403)
