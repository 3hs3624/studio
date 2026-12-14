"""Configuration packages: export and import (engine P5, ADR-015)."""
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import (CommonCodeGroup, CommonCodeItem, EntityDefinition, EntitySchemaVersion, ObjectAttribute, ConditionDefinition, ActionDefinition,
                     Escalation, DataRestriction, MetaStatusTransition, MetaApp, SystemProperty, AuditEvent)
from . import packages, metadata


@override_settings(SECURE_SSL_REDIRECT=False)
class PackageTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def config(self, path, actor=None, expected=200, **data):
        data.setdefault('expected_version', 0); data.setdefault('reason', '구성')
        response = self.post(actor or self.admin, path, data)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def importing(self, actor, **data):
        response = self.post(actor, '/api/v1/metadata/packages/import', data)
        self.assertEqual(response.status_code, 200, response.content.decode())
        return response.json()

    def build_source(self):
        group = CommonCodeGroup.objects.create(organization=self.org, code='TEAM', name='팀')
        CommonCodeItem.objects.create(organization=self.org, group=group, code='NET', label='네트워크')
        self.attribute('owner_team', code_group_id=str(group.id))
        self.attribute('score', 'integer')
        entity = EntityDefinition.objects.create(organization=self.org, code='VENDOR_RISK', name='공급사 위험')
        EntitySchemaVersion.objects.create(organization=self.org, entity=entity, version=1, name='공급사 위험',
            fields=[{'key': 'vendor', 'label': '공급사', 'type': 'text', 'required': True}, {'key': 'team', 'label': '팀', 'type': 'choice', 'required': False, 'code_group_id': str(group.id)}],
            schema_digest='x', published_by=self.admin, reason='게시', request_id=uuid.uuid4())
        self.config('/api/v1/conditions/save', code='HIGH', name='높음', object_key='INCIDENT', expression={'field': 'score', 'op': 'gte', 'value': 5}, active=True)
        self.config('/api/v1/automation/actions', code='MARK', name='표시', object_key='INCIDENT', kind='SET_ATTRIBUTE', params={'attribute': 'score', 'value': 9}, active=True)
        self.config('/api/v1/automation/escalations', code='LATE', name='지연', object_key='INCIDENT', active=True, interval_minutes=5, condition={'ref': 'HIGH'},
                    points=[{'key': 'p', 'elapsed_attribute': 'created_at', 'elapsed_minutes': 60, 'actions': ['MARK']}])
        self.config('/api/v1/object-config/INCIDENT/restriction', code='NO_SCORE', kind='HIDDEN', attribute='score', roles=['AGENT'], active=True)
        metadata.ensure(self.org)
        row = MetaStatusTransition.objects.get(organization=self.org, object__key='INCIDENT', action='REOPEN')
        self.config('/api/v1/metadata/objects/INCIDENT/transitions/REOPEN', active=False, label_override='', roles=[], expected_version=row.row_version)
        self.config('/api/v1/metadata/apps/VRISK', expected=201, object='ENT_VENDOR_RISK', title='공급사 위험')
        self.config('/api/v1/system-properties/change.max_approvers', value='3')

    def test_export_round_trip_into_another_organization(self):
        self.build_source()
        self.client.force_login(self.admin.user)
        manifest = self.client.get('/api/v1/metadata/packages').json()
        kinds = {c['kind'] for c in manifest['components']}
        self.assertEqual(kinds, {'code_group', 'entity', 'attribute', 'condition', 'action', 'escalation', 'restriction', 'transition', 'app', 'property'})
        entity = next(c for c in manifest['components'] if c['kind'] == 'entity')
        self.assertEqual(entity['data']['fields'][1]['code_group_id'], '@code:TEAM')  # symbolic, not the source id
        download = self.client.get('/api/v1/metadata/packages?package=ITSM&download=1')
        self.assertIn('attachment', download['Content-Disposition'])
        itsm = self.client.get('/api/v1/metadata/packages?package=ITSM').json()
        self.assertNotIn('entity', {c['kind'] for c in itsm['components']}); self.assertIn('code_group', {c['kind'] for c in itsm['components']})
        # dry run in the other organization: everything would be created, nothing is kept
        dry = self.importing(self.foreign, manifest=manifest, dry_run=True, reason='검증')
        self.assertEqual((dry['applied'], dry['counts']['FAILED']), (False, 0), dry)
        self.assertFalse(ConditionDefinition.objects.filter(organization=self.other_org).exists())
        done = self.importing(self.foreign, manifest=manifest, dry_run=False, reason='이관')
        self.assertTrue(done['applied'], done)
        self.assertEqual(ObjectAttribute.objects.get(organization=self.other_org, key='owner_team').options['code_group_id'],
                         str(CommonCodeGroup.objects.get(organization=self.other_org, code='TEAM').id))
        self.assertTrue(Escalation.objects.filter(organization=self.other_org, code='LATE').exists())
        self.assertTrue(DataRestriction.objects.filter(organization=self.other_org, code='NO_SCORE').exists())
        self.assertFalse(MetaStatusTransition.objects.get(organization=self.other_org, object__key='INCIDENT', action='REOPEN').active)
        self.assertEqual(MetaApp.objects.get(organization=self.other_org, code='VRISK').object.key, 'ENT_VENDOR_RISK')
        self.assertEqual(metadata.prop(self.other_org, 'change.max_approvers'), 3)
        self.assertTrue(AuditEvent.objects.filter(organization=self.other_org, action='PACKAGE_IMPORTED').exists())
        again = self.importing(self.foreign, manifest=manifest, reason='재실행')
        self.assertEqual(again['counts']['UNCHANGED'], len(manifest['components']), again)

    def test_failed_component_rolls_back_everything(self):
        self.build_source()
        manifest = packages.export(self.org)
        broken = dict(manifest, components=manifest['components'] + [dict(kind='condition', key='BAD', object_key='INCIDENT',
                      data=dict(code='BAD', name='x', description='', object_key='INCIDENT', expression={'field': 'nope', 'op': 'eq', 'value': 1}, active=True))])
        result = self.importing(self.foreign, manifest=broken, reason='이관')
        self.assertFalse(result['applied'])
        self.assertEqual([r['key'] for r in result['results'] if r['status'] == 'FAILED'], ['BAD'])
        self.assertFalse(ConditionDefinition.objects.filter(organization=self.other_org).exists())
        self.assertFalse(ActionDefinition.objects.filter(organization=self.other_org).exists())
        self.assertEqual(self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest={'format': 'x'}, reason='x')).status_code, 422)
        self.assertEqual(self.post(self.employee, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='x')).status_code, 403)

    def test_dependencies_within_a_kind_import_in_any_order(self):
        self.attribute('score', 'integer')
        self.config('/api/v1/automation/actions', code='Z_MEMBER', name='멤버', object_key='INCIDENT', kind='SET_ATTRIBUTE', params={'attribute': 'score', 'value': 1}, active=True)
        self.config('/api/v1/automation/actions', code='A_GROUP', name='그룹', object_key='INCIDENT', kind='GROUP', params={'actions': ['Z_MEMBER']}, active=True)
        manifest = packages.export(self.org)
        keys = [c['key'] for c in manifest['components'] if c['kind'] == 'action']
        self.assertEqual(keys, ['A_GROUP', 'Z_MEMBER'])  # the group sorts before its member
        result = self.importing(self.foreign, manifest=manifest, reason='이관')
        self.assertTrue(result['applied'], result)
        self.assertEqual(ActionDefinition.objects.get(organization=self.other_org, code='A_GROUP').params, {'actions': ['Z_MEMBER']})

    def test_changed_condition_refreshes_consumer_snapshots(self):
        self.build_source()
        manifest = packages.export(self.org)
        self.assertTrue(self.importing(self.foreign, manifest=manifest, reason='이관')['applied'])
        changed = {'field': 'score', 'op': 'gte', 'value': 8}
        for c in manifest['components']:
            if c['kind'] == 'condition' and c['key'] == 'HIGH': c['data'] = dict(c['data'], expression=changed)
        result = self.importing(self.foreign, manifest=manifest, reason='조건 변경')
        statuses = {(r['kind'], r['key']): r['status'] for r in result['results']}
        self.assertEqual((statuses[('condition', 'HIGH')], statuses[('escalation', 'LATE')]), ('UPDATED', 'UPDATED'), result)
        self.assertEqual(statuses[('action', 'MARK')], 'UNCHANGED')
        self.assertEqual(Escalation.objects.get(organization=self.other_org, code='LATE').definition['condition']['snapshot'], changed)

    def test_console_page(self):
        self.build_source()
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/packages').content.decode()
        self.assertIn('구성 패키지', page); self.assertIn('ITSM', page)
