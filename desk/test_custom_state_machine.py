"""Custom-object state machine: status attribute, transitions, enforcement on every write path (K3, ADR-045)."""
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .test_packages import allow_direct_import
from .models import EntityRecord, MetaObject, MetaStatusTransition
from . import packages

KEY = 'ENT_ACCESS_REQUEST'


@override_settings(SECURE_SSL_REDIRECT=False)
class CustomStateMachineTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        from .models import RoleGrant
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')  # workflow reviewer
        allow_direct_import(cls.other_org, cls.foreign)

    def setUp(self):
        self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code='ACCESS_REQUEST_APP', expected_version=0, reason='설치')))

    def version(self):
        return MetaObject.objects.get(organization=self.org, key=KEY).row_version

    def status_attribute(self, attribute, expected=200):
        return self.ok(self.post(self.admin, f'/api/v1/metadata/objects/{KEY}/status-attribute',
                                 dict(status_attribute=attribute, expected_version=self.version(), reason='상태 속성')), expected)

    def transition(self, action, sources, target, expected=200, roles=(), condition=None, label=None):
        row = MetaStatusTransition.objects.filter(organization=self.org, object__key=KEY, action=action).first()
        data = dict(from_values=list(sources), to_value=target, label=label or action, label_override='', roles=list(roles), active=True,
                    expected_version=row.row_version if row else 0, reason='전이')
        if condition: data['condition'] = condition
        return self.ok(self.post(self.admin, f'/api/v1/metadata/objects/{KEY}/transitions/{action}', data), expected)

    def model(self):
        self.status_attribute('state')
        self.transition('SUBMIT', [], 'REQUESTED')
        self.transition('APPROVE', ['REQUESTED'], 'APPROVED', roles=['SERVICE_MANAGER'])
        self.transition('REJECT', ['REQUESTED'], 'REJECTED', roles=['SERVICE_MANAGER'])
        self.transition('GRANT', ['APPROVED'], 'GRANTED', condition={'field': 'access_level', 'op': 'ne', 'value': 'ADMIN'})

    def create(self, state='REQUESTED', level='READ', expected=201):
        return self.ok(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(
            target_system='ERP', account='a', access_level=level, justification='업무', valid_until='2030-01-01',
            approver=str(self.manager.id), state=state))), expected)

    def fire(self, actor, record, action):
        return self.post(actor, f"/api/v1/objects/{KEY}/{record['id']}/transitions", dict(action=action))

    def state(self, record):
        return EntityRecord.objects.get(id=record['id']).values['state']

    def test_configuration_validation(self):
        self.transition('EARLY', [], 'REQUESTED', expected=409)          # status attribute first
        self.status_attribute('justification', expected=422)            # not a choice/code attribute
        self.status_attribute('state')
        self.transition('bad', [], 'REQUESTED', expected=422)            # code shape
        self.transition('LOOP', ['APPROVED'], 'APPROVED', expected=422)  # target among sources
        self.transition('ODD', ['NOPE'], 'APPROVED', expected=422)       # unknown value
        self.transition('APPROVE', ['REQUESTED'], 'APPROVED')
        self.status_attribute('access_level', expected=409)              # transitions use values the new attribute lacks
        self.ok(self.post(self.admin, f'/api/v1/metadata/objects/INCIDENT/status-attribute',
                          dict(status_attribute='status', expected_version=0, reason='x')), 409)  # system objects keep their commands
        # the catalog sync keeps the operator's choice
        from .metadata import sync
        sync(self.org)
        self.assertEqual(MetaObject.objects.get(organization=self.org, key=KEY).status_attribute, 'state')

    def test_without_transitions_status_is_free(self):
        self.status_attribute('state')
        record = self.create('APPROVED')
        self.ok(self.post(self.agent, f"/api/v1/apps/ACCESS_REQ/records/{record['id']}", dict(values=dict(state='GRANTED'), expected_version=1)))

    def test_enforced_on_every_write_path(self):
        self.model()
        self.assertEqual(self.create('APPROVED', expected=409)['error']['code'], 'TRANSITION_NOT_ALLOWED')  # creation transitions decide the first status
        record = self.create()
        # generated app edit, entity value write and no-code SET_ATTRIBUTE all refuse an undefined change
        self.ok(self.post(self.agent, f"/api/v1/apps/ACCESS_REQ/records/{record['id']}", dict(values=dict(state='GRANTED'), expected_version=1)), 409)
        self.ok(self.post(self.admin, '/api/v1/automation/actions', dict(code='AR_FORCE', name='강제 부여', object_key=KEY, kind='SET_ATTRIBUTE',
                                                                        params={'attribute': 'state', 'value': 'GRANTED'}, invocable=True, active=True, expected_version=0, reason='액션')))
        self.assertEqual(self.ok(self.post(self.manager, f"/api/v1/objects/{KEY}/{record['id']}/actions", dict(code='AR_FORCE', values={})), 409)['error']['code'], 'TRANSITION_NOT_ALLOWED')
        # a defined transition needs its role
        self.assertEqual(self.ok(self.fire(self.agent, record, 'APPROVE'), 403)['error']['code'], 'TRANSITION_FORBIDDEN')
        self.assertEqual(self.state(record), 'REQUESTED')
        self.assertEqual(self.ok(self.fire(self.manager, record, 'GRANT'), 409)['error']['code'], 'TRANSITION_NOT_ALLOWED')  # not from REQUESTED
        self.ok(self.fire(self.manager, record, 'APPROVE'))
        self.assertEqual(self.state(record), 'APPROVED')
        # the same change through the edit screen is allowed once a transition covers it
        self.ok(self.post(self.agent, f"/api/v1/apps/ACCESS_REQ/records/{record['id']}", dict(values=dict(state='GRANTED'), expected_version=2)))
        self.assertEqual(self.state(record), 'GRANTED')

    def test_condition_and_change_status_action(self):
        self.model()
        admin_level = self.create(level='ADMIN')
        self.ok(self.fire(self.manager, admin_level, 'APPROVE'))
        self.assertEqual(self.ok(self.fire(self.manager, admin_level, 'GRANT'), 409)['error']['code'], 'TRANSITION_CONDITION')  # not ADMIN access
        self.ok(self.post(self.admin, '/api/v1/automation/actions', dict(code='AR_APPROVE', name='승인', object_key=KEY, kind='CHANGE_STATUS',
                                                                        params={'action': 'APPROVE'}, invocable=True, active=True, expected_version=0, reason='액션')))
        self.ok(self.post(self.admin, '/api/v1/automation/actions', dict(code='AR_BAD', name='잘못', object_key=KEY, kind='CHANGE_STATUS',
                                                                        params={'action': 'EXPLODE'}, invocable=True, active=True, expected_version=0, reason='액션')), 422)
        record = self.create()
        self.ok(self.post(self.manager, f"/api/v1/objects/{KEY}/{record['id']}/actions", dict(code='AR_APPROVE', values={})))
        self.assertEqual(self.state(record), 'APPROVED')

    def test_screen_buttons(self):
        self.model()
        record = self.create()
        self.client.force_login(self.manager.user)
        page = self.client.get(f"/apps/ACCESS_REQ/{record['id']}").content.decode()
        self.assertIn('/transitions', page)
        self.assertIn('>APPROVE</button>', page)
        self.assertNotIn('>GRANT</button>', page)  # not from the current status
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/apps/ACCESS_REQ/{record['id']}").content.decode()
        self.assertNotIn('>APPROVE</button>', page)  # role missing
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get(f'/console/objects/{KEY}'), '사용자 객체 상태 머신')

    def test_package_round_trip(self):
        self.model()
        manifest = packages.export(self.org)
        kinds = [(c['kind'], c['key']) for c in manifest['components']]
        self.assertIn(('state', KEY), kinds)
        self.assertIn(('transition', KEY + '.GRANT'), kinds)
        self.assertLess(kinds.index(('transition', KEY + '.GRANT')), next(i for i, k in enumerate(kinds) if k[0] == 'action'))
        grant = next(c for c in manifest['components'] if c['kind'] == 'transition' and c['key'] == KEY + '.GRANT')
        self.assertEqual((grant['data']['from_values'], grant['data']['to_value']), (['APPROVED'], 'GRANTED'))
        # import into another organization recreates the state model; importing again changes nothing
        response = self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='이관'))
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.assertEqual(MetaObject.objects.get(organization=self.other_org, key=KEY).status_attribute, 'state')
        copied = MetaStatusTransition.objects.get(organization=self.other_org, object__key=KEY, action='GRANT')
        self.assertEqual((copied.from_values, copied.to_value, copied.system, copied.condition['op']), (['APPROVED'], 'GRANTED', False, 'ne'))
        again = self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='재실행')).json()
        self.assertEqual(again['counts']['UNCHANGED'], len(manifest['components']), again)

    def test_workflow_node_runs_a_transition(self):
        self.model()
        version = self.publish(dict(start='start', object_key=KEY, fields=[], nodes=[
            dict(key='start', label='시작', type='START', next='approve'),
            dict(key='approve', label='승인', type='ACTION', action='CHANGE_OBJECT_STATUS', status_action='APPROVE', inputs={}, next='end'),
            dict(key='end', label='종료', type='END')]))
        self.ok(self.post(self.admin, f'/api/v1/object-config/{KEY}/workflow', dict(version_id=str(version.id), auto_start=False, active=True, expected_version=0, reason='연결')))
        record = self.create()
        self.ok(self.post(self.manager, f"/api/v1/objects/{KEY}/{record['id']}/workflow", {}), 201)
        self.assertEqual(self.state(record), 'APPROVED')
