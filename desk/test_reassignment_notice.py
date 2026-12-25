"""Notices of a changed owner (WORK_ASSIGNED): the new assignee, or the group whose queue received the record."""
import uuid

from django.test import TestCase, override_settings

from . import services as s, test_itsm_flow as flow
from .models import Membership, Notification, Problem
from .notification_delivery import message, record_number
from .sla import visible_notifications
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class ReassignmentNoticeTests(CatalogFixtures, TestCase):
    base = next(c for c in vars(flow).values() if isinstance(c, type) and 'request_in_progress' in vars(c))
    setUpTestData = base.__dict__['setUpTestData']
    call, itsm, incident, request_in_progress = base.call, base.itsm, base.incident, base.request_in_progress

    def notices(self, record): return Notification.objects.filter(kind='WORK_ASSIGNED', object_id=record['id'])

    def told(self, record):
        """Recipients of the notices so far; forgets them so that the next step starts clean."""
        rows = self.notices(record)
        people = self.names(*(n.recipient for n in rows.select_related('recipient')))
        rows.delete()
        return people

    def names(self, *people): return sorted(p.display_name for p in people)

    def records(self):
        """One record of each process that the agent works."""
        group = str(self.group.id)
        t = self.incident()
        t = self.call(self.manager, 'assign', {'group_id': group, 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        out = {'INCIDENT': self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id'])),
               'SERVICE_REQUEST': self.request_in_progress()}
        for key, op in (('PROBLEM', 'prb_create'), ('CHANGE', 'chg_create')):
            r = self.call(self.agent, op, {'title': '반복 장애', 'description': 'x', 'group_id': group})
            out[key] = self.itsm(self.agent, 'itsm_assign', key, r, group_id=group, assignee_id=str(self.agent.id))
        return out

    def test_every_process_tells_the_new_assignee_once_with_the_reason(self):
        paths = {'INCIDENT': '/work/incidents/', 'SERVICE_REQUEST': '/portal/requests/', 'PROBLEM': '/work/problems/', 'CHANGE': '/work/changes/'}
        labels = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청', 'PROBLEM': '문제', 'CHANGE': '변경'}
        for key, r in self.records().items():
            with self.subTest(key):
                self.told(r)
                self.itsm(self.agent, 'itsm_assign', key, r, group_id=str(self.group.id), assignee_id=str(self.manager.id), reason='휴가 인계')
                n = self.notices(r).get()
                self.assertEqual((n.recipient_id, n.object_key, n.link), (self.manager.id, key, paths[key] + r['id']))
                self.assertTrue(n.subject.startswith(f'[{labels[key]} 배정] '))
                self.assertIn(self.agent.display_name, n.body); self.assertIn('사유: 휴가 인계', n.body)
                self.assertTrue(visible_notifications(self.manager).filter(id=n.id).exists())
                # channels: the reason and the title stay out of shared rooms
                content = message(n)
                self.assertTrue(content['number']); self.assertEqual(content['number'], record_number(n))
                self.assertIn('휴가 인계', content['personal'])
                self.assertNotIn('휴가 인계', content['shared']); self.assertIn(content['number'], content['shared'])

    def test_group_queue_tells_the_members_and_nobody_hears_of_the_own_action(self):
        for key, r in self.records().items():
            with self.subTest(key):
                self.told(r)
                # to the queue of the own group: everyone but the person who did it
                members = [m.person for m in Membership.objects.filter(group=self.group).select_related('person') if m.person_id != self.agent.id]
                r = self.itsm(self.agent, 'itsm_assign', key, r, group_id=str(self.group.id), reason='작업함으로')
                self.assertEqual(self.told(r), self.names(*members))
                r = self.itsm(self.agent, 'itsm_assign', key, r, group_id=str(self.group.id), assignee_id=str(self.agent.id))  # takes it back
                self.assertEqual(self.told(r), [])

    def test_the_older_assign_commands_tell_too(self):
        rows = self.records()
        for key, op in (('INCIDENT', 'assign'), ('SERVICE_REQUEST', 'req_assign'), ('PROBLEM', 'prb_assign'), ('CHANGE', 'chg_assign')):
            with self.subTest(key):
                r = rows[key]; self.told(r)
                data = {} if key == 'SERVICE_REQUEST' else {'group_id': str(self.group.id)}
                r = self.call(self.agent, op, {**data, 'assignee_id': str(self.manager.id), 'expected_version': r['version']}, uuid.UUID(r['id']))
                self.assertEqual(self.told(r), self.names(self.manager))
                self.call(self.manager, op, {**data, 'assignee_id': str(self.manager.id), 'expected_version': r['version']}, uuid.UUID(r['id']))
                self.assertEqual(self.told(r), [])  # the owner stays the same

    def test_receiving_a_problem_for_somebody_else_tells_that_person(self):
        pr = self.call(self.agent, 'prb_create', {'title': '반복 장애', 'description': 'x', 'group_id': str(self.group.id)})
        self.told(pr)
        self.call(self.agent, 'prb_action', {'action': 'START', 'assignee_id': str(self.manager.id), 'expected_version': pr['version']}, uuid.UUID(pr['id']))
        self.assertEqual(Problem.objects.get(id=pr['id']).assignee_id, self.manager.id)
        self.assertEqual(self.told(pr), self.names(self.manager))

    def test_a_refused_change_tells_nobody(self):
        r = self.records()['INCIDENT']; self.told(r)
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', r, expected='INVALID_FIELD', group_id=str(self.group.id), assignee_id=str(self.manager.id))
        self.assertEqual(self.told(r), [])

    def test_the_inbox_and_the_delivery_log_show_a_problem_notice(self):
        r = self.records()['PROBLEM']; self.told(r)
        self.itsm(self.agent, 'itsm_assign', 'PROBLEM', r, group_id=str(self.group.id), assignee_id=str(self.manager.id), reason='휴가')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/notifications'), f'/work/problems/{r["id"]}')
