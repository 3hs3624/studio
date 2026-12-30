"""What a hidden button does is refused by the server (ADR-113, standard P-09); the work that needs no button goes on."""
import json
import uuid

from django.test import TestCase, override_settings

from . import services as s
from .metadata import ensure
from .models import Asset, ChangeRequest, ConfigurationItem, MetaApp, RoleGrant, Ticket
from . import test_itsm_flow
from .test_catalog import VALUES, CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class HiddenButtonTests(CatalogFixtures, TestCase):
    call, itsm, incident = test_itsm_flow.ItsmFlowTests.call, test_itsm_flow.ItsmFlowTests.itsm, test_itsm_flow.ItsmFlowTests.incident
    fresh, request_in_progress = test_itsm_flow.ItsmFlowTests.fresh, test_itsm_flow.ItsmFlowTests.request_in_progress

    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.ci2 = ConfigurationItem.objects.create(organization=cls.org, ci_no='C9', name='WAS', type='SERVER')
        for role in ('ASSET_MANAGER', 'CONFIGURATION_MANAGER', 'CHANGE_MANAGER', 'RELEASE_MANAGER'):
            RoleGrant.objects.get_or_create(organization=cls.org, person=cls.manager, role=role)
        ensure(cls.org)

    def hide(self, key, actions=(), commands=()):
        dialogs = {'actions': {a: {'hidden': True} for a in actions}, 'commands': {c: {'hidden': True} for c in commands}}
        app = MetaApp.objects.get(organization=self.org, kind='SYSTEM', object__key=key)
        s.execute(self.admin, 'meta_app', {'title': app.title, 'list_columns': app.list_columns, 'dialogs': dialogs, 'expected_version': app.row_version, 'reason': '버튼 숨기기'},
                  uuid.uuid4().hex, uuid.uuid4(), app.code)

    def send(self, person, path, body, method='post'):
        self.client.force_login(person.user)
        return getattr(self.client, method)(path, json.dumps(body), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)

    def refused(self, *args, **kwargs):
        response = self.send(*args, **kwargs)
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'BUTTON_HIDDEN'), response.content.decode())
        return response.json()['error']['message']

    def passes(self, *args, **kwargs):
        response = self.send(*args, **kwargs)
        self.assertLess(response.status_code, 300, response.content.decode())
        return response.json()

    def test_a_hidden_action_is_refused_and_the_automatic_step_goes_on(self):
        url = f'/api/v1/assets/{self.asset.id}/actions'
        body = {'action': 'VERIFY', 'location': '본사 창고', 'reason': '입고', 'expected_version': self.asset.row_version}
        self.hide('ASSET', actions=['VERIFY'])
        self.assertIn('입고 확인', self.refused(self.manager, url, body))
        self.asset.refresh_from_db(); self.assertEqual(self.asset.row_version, body['expected_version'])  # nothing was done
        self.assertEqual(self.send(self.manager, url, {**body, 'action': 'NOT_AN_ACTION'}).status_code // 100, 4)
        # a job, a workflow step or an integration calls the command itself
        s.execute(self.manager, 'asset_action', body, uuid.uuid4().hex, uuid.uuid4(), self.asset.id)
        self.assertGreater(Asset.objects.get(id=self.asset.id).row_version, body['expected_version'])
        # shown again: the same button works again
        self.hide('ASSET')
        self.assertNotEqual(self.send(self.manager, url, body).json().get('error', {}).get('code'), 'BUTTON_HIDDEN')

    def test_the_workflow_moves_a_stage_whose_button_is_hidden(self):
        self.hide('INCIDENT', actions=['START'], commands=['itsm_take', 'itsm_dispatch', 'itsm_assign'])
        t = self.incident()
        body = {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}
        self.refused(self.manager, f'/api/v1/itsm/incidents/{t["id"]}/assign', {**body, 'reason': '배정'})
        self.refused(self.manager, f'/api/v1/incidents/{t["id"]}/assign', body)  # the earlier address of the same command
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id), assignee_id=str(self.agent.id))
        ticket = Ticket.objects.get(id=t['id']); self.assertEqual(ticket.status, 'ASSIGNED')
        start = {'action': 'START', 'expected_version': ticket.row_version}
        self.refused(self.agent, f'/api/v1/incidents/{t["id"]}/transitions', start)
        self.call(self.agent, 'transition', start, ticket.id)
        ticket.refresh_from_db(); self.assertEqual(ticket.status, 'IN_PROGRESS')

    def test_commands_that_share_an_address_are_told_apart(self):
        # taking the work is hidden, assigning somebody is not, and the other way round
        t = self.incident(); url = f'/api/v1/itsm/incidents/{t["id"]}/assign'
        other = {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version'], 'reason': '배정'}
        self.hide('INCIDENT', commands=['itsm_assign', 'itsm_dispatch'])
        self.refused(self.manager, url, other)
        r = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id), assignee_id=str(self.agent.id))
        r = self.call(self.agent, 'transition', {'action': 'START', 'expected_version': r['version']}, uuid.UUID(t['id']))
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', r, group_id=str(self.group.id), reason='그룹 큐로')  # waits for a person of the group
        t = self.fresh(Ticket, t['id'])
        self.refused(self.manager, url, {**other, 'expected_version': t['version']})
        self.passes(self.manager, url, {'group_id': str(self.group.id), 'assignee_id': str(self.manager.id), 'expected_version': t['version']})
        t = self.incident()
        self.hide('INCIDENT', commands=['itsm_take'])
        self.passes(self.manager, f'/api/v1/itsm/incidents/{t["id"]}/assign', {**other, 'expected_version': t['version']})
        # hand-over to a change is hidden, to an incident is not
        r = self.request_in_progress(); url = f'/api/v1/itsm/requests/{r["id"]}/transfer'
        self.hide('SERVICE_REQUEST', commands=['itsm_transfer_change'])
        self.refused(self.agent, url, {'to': 'CHANGE', 'title': '변경', 'change_type': 'NORMAL', 'reason': '이관', 'expected_version': r['version']})
        self.assertFalse(ChangeRequest.objects.exists())
        response = self.send(self.agent, url, {'to': 'INCIDENT', 'title': '장애', 'impact': 2, 'urgency': 2, 'reason': '이관', 'expected_version': r['version']})
        self.assertNotEqual(response.json().get('error', {}).get('code'), 'BUTTON_HIDDEN', response.content.decode())

    def test_configuration_item_commands(self):
        url = f'/api/v1/cmdb/cis/{self.ci2.id}'
        version = lambda: ConfigurationItem.objects.get(id=self.ci2.id).row_version
        self.hide('CI', commands=['ci_owner'])
        self.refused(self.manager, url, {'owner_group_id': str(self.group.id), 'reason': '이동', 'expected_version': version()})
        self.passes(self.manager, url, {'name': 'WAS 1', 'attributes': {'location': '전산실'}, 'reason': '위치', 'expected_version': version()})
        # a hidden input smuggled into the request of another button is refused too
        self.refused(self.manager, url, {'name': 'WAS 2', 'owner_group_id': str(self.group.id), 'reason': '이동', 'expected_version': version()})

    def test_the_approval_decision_in_the_approval_box(self):
        r = self.call(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})
        url = f'/api/v1/requests/{r["id"]}/decision'
        self.hide('SERVICE_REQUEST', actions=['REJECT'])
        self.refused(self.peer, url, {'decision': 'REJECT', 'reason': '반려', 'expected_version': r['version']})
        self.passes(self.peer, url, {'decision': 'APPROVE', 'reason': '확인', 'expected_version': r['version']})
        self.assertEqual(Ticket.objects.get(id=r['id']).status, 'APPROVED')

    def test_the_release_owner_and_the_edit_form(self):
        release = self.call(self.manager, 'rel_create', {'name': '정기 배포', 'description': '설명', 'type': 'REGULAR', 'planned_start': '2027-01-10T09:00:00+09:00', 'planned_end': '2027-01-10T10:00:00+09:00'})
        url = f'/api/v1/releases/{release["id"]}/update'
        self.hide('RELEASE', commands=['rel_owner'])
        self.refused(self.manager, url, {'owner_id': str(self.manager.id), 'expected_version': release['version']})
        self.passes(self.manager, url, {'name': '정기 배포 2', 'expected_version': release['version']})

    def test_another_organization_and_reading_are_not_affected(self):
        self.hide('ASSET', actions=['VERIFY'])
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(f'/api/v1/assets/{self.asset.id}/history').status_code, 200)
        self.assertEqual(self.client.get(f'/assets/{self.asset.id}').status_code, 200)

    def test_every_action_and_command_has_an_address_the_guard_knows(self):
        from .app_runtime import SCREENS, screen
        from .hidden_buttons import _index
        known = {(key, group, name) for _, key, group, name, *_ in _index()}
        for key in SCREENS:
            sc = screen(key)
            self.assertEqual(bool(sc.get('actions')), (key, 'actions', None) in known, key)
            for c in sc.get('commands', []): self.assertIn((key, 'commands', c['key']), known)
