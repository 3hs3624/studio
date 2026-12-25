from datetime import timedelta
from unittest import mock
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import (RoleGrant, ProcessRun, ProcessTask, Notification, NotificationChannel, NotificationDelivery, ObjectExtension,
                     Escalation, EscalationLog, Delegation, AuditEvent, Ticket)
from . import automation, process_engine as engine


@override_settings(SECURE_SSL_REDIRECT=False)
class AutomationTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')

    def save(self, section, code, expected=200, version=0, object_key='INCIDENT', **definition):
        response = self.post(self.admin, f'/api/v1/automation/{section}', dict(code=code, name=code, object_key=object_key, active=True, expected_version=version, reason='구성', **definition))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def template(self, code='LATE', **extra):
        definition = dict(subject='[{{number}}] 지연', body='{{object_label}} {{title}} · 담당 {{assignee}}', recipients=[{'kind': 'OBJECT_ROLE', 'role': 'requester'}])
        definition.update(extra)
        return self.save('templates', code, **definition)

    def assigned_incident(self):
        ticket = self.incident()
        ticket.assignee = self.agent; ticket.status = 'ASSIGNED'; ticket.save(update_fields=['assignee', 'status'])
        return ticket

    def test_template_validation_and_rendering(self):
        self.save('templates', 'BAD', subject='{{unknown}}', body='x', recipients=[{'kind': 'OBJECT_ROLE', 'role': 'requester'}], expected=422)
        self.save('templates', 'BAD2', subject='x', body='x', recipients=[{'kind': 'OBJECT_ROLE', 'role': 'custodian'}], expected=422)
        self.template()
        ticket = self.assigned_incident()
        from .models import CommTemplate
        template = CommTemplate.objects.get(code='LATE')
        subject, body, link = automation.render(template, self.org, 'INCIDENT', ticket)
        self.assertEqual(subject, f'[{ticket.number}] 지연')
        self.assertIn('agent', body)  # person rendered as display name, not id
        self.assertEqual(link, f'/work/incidents/{ticket.id}')
        self.assertEqual(self.post(self.manager, '/api/v1/automation/templates', dict(code='X', name='x', object_key='INCIDENT', active=True, expected_version=0, reason='r', subject='x', body='x', recipients=[{'kind': 'OBJECT_ROLE', 'role': 'requester'}])).status_code, 403)

    def test_escalation_fires_once_repeats_and_respects_conditions(self):
        self.attribute('escalated', type_='boolean')
        self.template()
        self.save('actions', 'MARK', kind='SET_ATTRIBUTE', params={'attribute': 'escalated', 'value': True})
        self.save('actions', 'MARK_AND_TELL', kind='GROUP', params={'actions': ['MARK']})
        self.save('actions', 'NESTED', kind='GROUP', params={'actions': ['MARK_AND_TELL']}, expected=422)
        self.save('escalations', 'OVERDUE', condition={'field': 'status', 'op': 'not_in', 'value': ['RESOLVED', 'CLOSED']}, interval_minutes=5,
                  points=[{'key': 'late', 'elapsed_attribute': 'created_at', 'elapsed_minutes': 60, 'actions': ['MARK_AND_TELL'], 'template': 'LATE'},
                          {'key': 'nag', 'elapsed_attribute': 'created_at', 'elapsed_minutes': 120, 'repeat_minutes': 30, 'template': 'LATE'}])
        self.save('escalations', 'BAD', interval_minutes=5, points=[{'key': 'x', 'elapsed_attribute': 'title', 'elapsed_minutes': 1, 'template': 'LATE'}], expected=422)
        open_ticket = self.incident(); closed = self.incident()
        Ticket.objects.filter(id=closed.id).update(status='CLOSED')
        escalation = Escalation.objects.get(code='OVERDUE')
        start = timezone.now()
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=30)), 0)
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=61)), 1)
        self.assertEqual(ObjectExtension.objects.get(object_id=open_ticket.id).values, {'escalated': True})
        self.assertFalse(ObjectExtension.objects.filter(object_id=closed.id).exists())
        self.assertEqual(Notification.objects.filter(kind='TEMPLATE', recipient=self.employee).count(), 1)
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=90)), 0)  # point fires once
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=121)), 1)  # nag starts
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=140)), 0)
        self.assertEqual(automation.process(escalation, start + timedelta(minutes=152)), 1)  # repeat after 30 min
        self.assertEqual(list(EscalationLog.objects.filter(point_key='nag').order_by('sequence').values_list('sequence', flat=True)), [0, 1])
        escalation.refresh_from_db()
        self.assertEqual(escalation.next_run_at, start + timedelta(minutes=157))
        # the requester sees the in-app notification
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get('/notifications'), open_ticket.number)

    def test_template_notification_fans_out_to_channels_without_leaking_to_shared_rooms(self):
        self.template()
        email = NotificationChannel.objects.create(organization=self.org, kind='EMAIL', name='메일', updated_by=self.admin)
        slack = NotificationChannel.objects.create(organization=self.org, kind='SLACK', name='슬랙', updated_by=self.admin, event_kinds=['SLA'])
        webhook = NotificationChannel.objects.create(organization=self.org, kind='WEBHOOK', name='훅', updated_by=self.admin)
        from .models import CommTemplate
        ticket = self.assigned_incident()
        template = CommTemplate.objects.get(code='LATE')
        template.recipients = [{'kind': 'OBJECT_ROLE', 'role': 'requester'}, {'kind': 'OBJECT_ROLE', 'role': 'assignee'}]; template.save()
        created = automation.send(self.admin, template, 'INCIDENT', ticket)
        self.assertEqual(len(created), 2)
        self.assertEqual(NotificationDelivery.objects.filter(channel=email, notification__in=created).count(), 2)  # personal: per recipient
        self.assertEqual(NotificationDelivery.objects.filter(channel=webhook, notification__in=created).count(), 1)  # shared: once per send
        self.assertFalse(NotificationDelivery.objects.filter(channel=slack).exists())  # channel filtered to SLA only
        from .notification_delivery import message
        content = message(created[0])
        self.assertIn(ticket.title, content['personal'])
        self.assertNotIn(ticket.title, content['shared'])

    def test_manual_run_endpoint_and_worker_cycle(self):
        self.template()
        self.save('escalations', 'NOW', interval_minutes=5, points=[{'key': 'p', 'elapsed_attribute': 'created_at', 'elapsed_minutes': -5, 'template': 'LATE'}])
        self.incident()
        result = self.ok(self.post(self.admin, '/api/v1/automation/escalations/NOW/run', dict(reason='점검')))
        self.assertEqual(result['fired'], 1)
        Escalation.objects.filter(code='NOW').update(next_run_at=None)
        self.incident()
        call_command('run_platform_worker', '--once')
        self.assertEqual(EscalationLog.objects.count(), 2)
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/console/automation/escalations?code=NOW').status_code, 200)
        self.assertEqual(self.client.get('/console/automation/templates').status_code, 200)

    def test_delegation_adds_delegate_to_new_tasks(self):
        start = timezone.now() - timedelta(minutes=1)
        self.assertEqual(self.post(self.agent, '/api/v1/delegations', dict(delegate_id=str(self.agent.id), starts_at=start.isoformat(), ends_at=(start + timedelta(days=1)).isoformat(), reason='휴가')).status_code, 422)
        self.assertEqual(self.post(self.employee, '/api/v1/delegations', dict(person_id=str(self.agent.id), delegate_id=str(self.peer.id), starts_at=start.isoformat(), ends_at=(start + timedelta(days=1)).isoformat(), reason='x')).status_code, 403)
        self.ok(self.post(self.agent, '/api/v1/delegations', dict(delegate_id=str(self.other_agent.id), starts_at=start.isoformat(), ends_at=(start + timedelta(days=1)).isoformat(), reason='휴가')), 201)
        version = self.publish(dict(start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next='work'),
                                    dict(key='work', label='처리', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end'), dict(key='end', label='종료', type='END')]))
        run = ProcessRun.objects.get(id=self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='위임', values={})), 201)['id'])
        task = run.tasks.get()
        self.assertEqual(set(task.person_ids), {str(self.agent.id), str(self.other_agent.id)})
        self.ok(self.post(self.other_agent, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=run.row_version, task_id=str(task.id), decision='COMPLETE', values={}, reason='대리 처리')))
        run.refresh_from_db(); self.assertEqual(run.status, 'COMPLETED')
        delegation = Delegation.objects.get()
        self.ok(self.post(self.agent, f'/api/v1/delegations/{delegation.id}/end', dict(reason='복귀')))
        self.assertEqual(engine.recipients(self.agent, dict(kind='USER', ids=[str(self.agent.id)])), [self.agent.id])

    def test_delegate_fills_the_absent_persons_slot_in_all_mode(self):
        start = timezone.now() - timedelta(minutes=1)
        Delegation.objects.create(organization=self.org, person=self.agent, delegate=self.other_agent, starts_at=start, ends_at=start + timedelta(days=1), reason='휴가', created_by=self.agent)
        version = self.publish(dict(start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next='work'),
                                    dict(key='work', label='처리', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id), str(self.peer.id)]), mode='ALL', next='end'), dict(key='end', label='종료', type='END')]))
        run = ProcessRun.objects.get(id=self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='위임', values={})), 201)['id'])
        task = run.tasks.get()
        self.assertEqual(set(task.person_ids), {str(self.agent.id), str(self.peer.id), str(self.other_agent.id)})
        self.assertEqual(set(task.required_ids), {str(self.agent.id), str(self.peer.id)})
        act = lambda who: self.post(who, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=ProcessRun.objects.get(id=run.id).row_version, task_id=str(task.id), decision='COMPLETE', values={}, reason='처리'))
        self.ok(act(self.other_agent))
        run.refresh_from_db(); self.assertEqual(run.status, 'ACTIVE')  # the delegate covered the agent, the peer still has to act
        self.assertEqual(act(self.agent).status_code, 409)  # the agent's slot is already filled by the delegate
        self.ok(act(self.peer))
        run.refresh_from_db(); self.assertEqual(run.status, 'COMPLETED')

    def test_escalation_scan_continues_past_one_batch(self):
        self.template()
        self.save('escalations', 'ALL', interval_minutes=60, points=[{'key': 'p', 'elapsed_attribute': 'created_at', 'elapsed_minutes': -5, 'template': 'LATE'}])
        tickets = [self.incident() for _ in range(5)]
        escalation = Escalation.objects.get(code='ALL')
        now = timezone.now()
        with mock.patch.object(automation, 'MAX_OBJECTS_PER_RUN', 2):
            self.assertEqual(automation.process(escalation, now), 2)
            escalation.refresh_from_db(); self.assertEqual(escalation.next_run_at, now); self.assertTrue(escalation.scan_cursor)
            self.assertEqual(automation.process(escalation, now), 2)
            self.assertEqual(automation.process(escalation, now), 1)  # short batch: end of population
            escalation.refresh_from_db(); self.assertEqual(escalation.scan_cursor, {}); self.assertEqual(escalation.next_run_at, now + timedelta(minutes=60))
        self.assertEqual(set(EscalationLog.objects.values_list('object_id', flat=True)), {t.id for t in tickets})

    def test_task_timeout_route_and_reassign(self):
        nodes = [dict(key='start', label='시작', type='START', next='work'),
                 dict(key='work', label='처리', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end',
                      timeout_minutes=60, timeout_action='ROUTE', timeout='escalate'),
                 dict(key='escalate', label='상위 처리', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end',
                      timeout_minutes=30, timeout_action='REASSIGN', timeout_selector=dict(kind='USER', ids=[str(self.manager.id)])),
                 dict(key='end', label='종료', type='END')]
        version = self.publish(dict(start='start', fields=[], nodes=nodes))
        run = ProcessRun.objects.get(id=self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='기한', values={})), 201)['id'])
        first = run.tasks.get(); self.assertIsNotNone(first.due_at)
        self.assertEqual(engine.process_timeouts(timezone.now()), 0)
        self.assertEqual(engine.process_timeouts(timezone.now() + timedelta(minutes=61)), 1)
        first.refresh_from_db(); self.assertEqual(first.status, 'CANCELLED')
        second = run.tasks.get(status='OPEN'); self.assertEqual(second.node_key, 'escalate')
        self.assertEqual(engine.process_timeouts(timezone.now() + timedelta(minutes=200)), 1)
        second.refresh_from_db(); self.assertEqual(second.person_ids, [str(self.manager.id)]); self.assertIsNotNone(second.timed_out_at)
        self.assertEqual(engine.process_timeouts(timezone.now() + timedelta(minutes=400)), 0)  # once only
        # NOTIFY needs an object workflow and a template of that object
        bad = dict(start='start', fields=[], nodes=[nodes[0], dict(nodes[1], timeout_action='NOTIFY', timeout_template='LATE'), nodes[3]])
        bad['nodes'][1].pop('timeout')
        from .models import ProcessDefinition
        saved = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code='P_BAD_TIMEOUT', kind='WORKFLOW', name='x', graph=bad, active=True, expected_version=0, reason='r')))
        self.assertTrue(ProcessDefinition.objects.get(id=saved['id']).validation_errors)

    def test_task_timeout_notify_on_object_workflow(self):
        self.template()
        graph = dict(start='start', object_key='INCIDENT', fields=[], nodes=[dict(key='start', label='시작', type='START', next='work'),
                     dict(key='work', label='처리', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end', timeout_minutes=10, timeout_action='NOTIFY', timeout_template='LATE'),
                     dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(version.id), auto_start=True, active=True, expected_version=0, reason='연결')))
        ticket = self.incident()
        self.assertEqual(engine.process_timeouts(timezone.now() + timedelta(minutes=11)), 1)
        recipients = set(Notification.objects.filter(kind='TEMPLATE', object_id=ticket.id).values_list('recipient_id', flat=True))
        self.assertEqual(recipients, {self.employee.id, self.agent.id})  # template requester + current assignee
