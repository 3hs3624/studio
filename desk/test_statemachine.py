"""Configurable state machine (engine P2, ADR-012): registered transitions, disable, roles, conditions."""
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import MetaStatusTransition, MetaDomain, AuditEvent
from . import metadata, statemachine
from .object_actions import STATUS_ACTIONS


@override_settings(SECURE_SSL_REDIRECT=False)
class StateMachineTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def configure(self, action, expected=200, key='INCIDENT', **changes):
        metadata.ensure(self.org)
        row = MetaStatusTransition.objects.get(organization=self.org, object__key=key, action=action)
        payload = dict(active=row.active, label_override=row.label_override, roles=row.roles, condition=row.condition, expected_version=row.row_version, reason='상태 머신 구성')
        payload.update(changes)
        response = self.post(self.admin, f'/api/v1/metadata/objects/{key}/transitions/{action}', payload)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def assigned(self):
        ticket = self.incident()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{ticket.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=ticket.row_version)))
        ticket.refresh_from_db()
        return ticket

    def start(self, ticket, actor=None):
        ticket.refresh_from_db()
        return self.post(actor or self.agent, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='START', expected_version=ticket.row_version))

    def test_transitions_registered_and_consistent_with_code(self):
        metadata.ensure(self.org)
        for key, actions in statemachine.TRANSITIONS.items():
            domain = MetaDomain.objects.get(organization=self.org, code=metadata.STATUS_DOMAINS[key][0])
            statuses = set(domain.values.values_list('internal_value', flat=True))
            for action, (sources, target, _) in actions.items():
                self.assertTrue(set(sources) <= statuses and target in statuses, (key, action))
            self.assertTrue(set(STATUS_ACTIONS.get(key, {})) - {'MOVE'} <= set(actions), key)  # every no-code status action is governed
            self.assertEqual(set(MetaStatusTransition.objects.filter(organization=self.org, object__key=key).values_list('action', flat=True)), set(actions))
        from .services import TRANSITIONS
        self.assertEqual({a: (tuple(v[0]), v[1]) for a, v in statemachine.TRANSITIONS['INCIDENT'].items()}, TRANSITIONS)

    def test_disabled_transition_is_refused_and_hidden(self):
        ticket = self.assigned()
        self.configure('START', active=False)
        response = self.start(ticket)
        self.assertEqual((response.status_code, response.json()['error']['code']), (409, 'TRANSITION_DISABLED'))
        self.client.force_login(self.agent.user)
        self.assertNotIn('START', self.client.get(f'/api/v1/incidents/{ticket.id}').json()['allowed_actions'])
        self.configure('START', active=True)
        self.ok(self.start(ticket))
        self.assertTrue(AuditEvent.objects.filter(action='STATUS_TRANSITION_SAVED').exists())

    def test_roles_and_condition_restrict_transition(self):
        ticket = self.assigned()
        self.configure('START', roles=['CHANGE_MANAGER'])
        self.assertEqual(self.start(ticket).json()['error']['code'], 'TRANSITION_FORBIDDEN')
        self.configure('START', roles=[], condition={'field': 'priority', 'op': 'lte', 'value': 1})
        self.assertEqual(self.start(ticket).json()['error']['code'], 'TRANSITION_CONDITION')
        self.configure('START', condition={'field': 'priority', 'op': 'gte', 'value': 1}, label_override='착수')
        self.ok(self.start(ticket))
        self.assertEqual(statemachine.transition(self.org, 'INCIDENT', 'START').label_override, '착수')

    def test_configuration_validation_and_permissions(self):
        metadata.ensure(self.org)
        row = MetaStatusTransition.objects.get(organization=self.org, object__key='INCIDENT', action='START')
        base = dict(active=True, label_override='', roles=[], expected_version=row.row_version, reason='x')
        self.assertEqual(self.post(self.employee, '/api/v1/metadata/objects/INCIDENT/transitions/START', base).status_code, 403)
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/objects/INCIDENT/transitions/NOPE', base).status_code, 404)
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/objects/INCIDENT/transitions/START', dict(base, roles=['NOT_A_ROLE'])).status_code, 422)
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/objects/INCIDENT/transitions/START', dict(base, expected_version=99)).status_code, 409)
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/objects/INCIDENT').content.decode()
        self.assertIn('상태와 전이', page); self.assertIn('IN_PROGRESS', page)
        detail = self.client.get('/api/v1/metadata/objects/CHANGE').json()
        self.assertIn('REQUEST_APPROVAL', {t['action'] for t in detail['transitions']})

    def test_disabled_change_actions_filtered(self):
        metadata.ensure(self.org)
        from .change_control import _enabled
        self.configure('CANCEL', key='CHANGE', active=False)
        self.assertEqual(_enabled(self.manager, 'CHANGE', ['SUBMIT', 'CANCEL']), ['SUBMIT'])

    def test_nested_status_changes_from_actions_and_workflows_are_guarded(self):
        from .object_actions import change_status
        from .services import BusinessError
        ticket = self.assigned()
        self.configure('START', active=False)
        with self.assertRaises(BusinessError) as caught:
            change_status(self.agent, 'INCIDENT', ticket, 'START', {})
        self.assertEqual(caught.exception.code, 'TRANSITION_DISABLED')
        self.configure('START', active=True, roles=['CHANGE_MANAGER'])
        with self.assertRaises(BusinessError) as caught:
            change_status(self.agent, 'INCIDENT', ticket, 'START', {})
        self.assertEqual(caught.exception.code, 'TRANSITION_FORBIDDEN')
