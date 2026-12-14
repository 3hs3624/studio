"""Metadata catalog (engine phase P0, ADR-011): system object registration, domains, overrides and system properties."""
from django.db.models import Q
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import (MetaObject, MetaAttribute, MetaDomain, MetaCatalogState, SystemProperty, AuditEvent, CommonCodeGroup,
                     CommonCodeItem, EntityDefinition, EntitySchemaVersion)
from . import metadata, objects


def _status_values(model, extra=None):
    """Values allowed by the model's `status__in` CHECK constraint (the single-field one)."""
    for constraint in model._meta.constraints:
        condition = getattr(constraint, 'condition', None)
        if isinstance(condition, Q) and len(condition.children) == 1 and isinstance(condition.children[0], tuple) and condition.children[0][0] == 'status__in':
            return list(condition.children[0][1])
    return None


@override_settings(SECURE_SSL_REDIRECT=False)
class MetadataCatalogTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def get(self, actor, path):
        self.client.force_login(actor.user)
        return self.client.get(path)

    def test_system_objects_registered_from_code_and_idempotent(self):
        self.assertTrue(metadata.ensure(self.org))
        keys = set(MetaObject.objects.filter(organization=self.org, kind='SYSTEM').values_list('key', flat=True))
        self.assertEqual(keys, set(objects.OBJECTS))
        for key in objects.OBJECTS:
            obj = MetaObject.objects.get(organization=self.org, key=key)
            self.assertEqual(obj.package, metadata.OBJECT_PACKAGES[key])
            native = list(obj.attributes.filter(persistence='NATIVE').order_by('position').values_list('key', flat=True))
            self.assertEqual(native, [f['key'] for f in objects.base_fields(key)], key)
        self.assertFalse(metadata.ensure(self.org))
        self.assertEqual(metadata.sync(self.org), dict(objects=0, attributes=0, domains=0, relationships=0, transitions=0, apps=0))
        self.assertFalse(MetaObject.objects.filter(organization=self.other_org).exists())  # organization scoped, lazily synced

    def test_status_domains_match_database_constraints(self):
        metadata.ensure(self.org)
        from .models import Asset, ConfigurationItem, PurchaseRequisition, PurchaseOrder, Problem, ChangeRequest, Release, STATUSES, REQUEST_STATUSES
        expected = {'ASSET': _status_values(Asset), 'CI': _status_values(ConfigurationItem), 'PURCHASE_REQUISITION': _status_values(PurchaseRequisition),
                    'PURCHASE_ORDER': _status_values(PurchaseOrder), 'PROBLEM': _status_values(Problem), 'CHANGE': _status_values(ChangeRequest),
                    'RELEASE': _status_values(Release), 'INCIDENT': STATUSES, 'SERVICE_REQUEST': REQUEST_STATUSES}
        for key, values in expected.items():
            status = MetaAttribute.objects.get(organization=self.org, object__key=key, key='status')
            self.assertEqual(status.domain.type, 'SYNONYM')
            self.assertEqual(list(status.domain.values.values_list('internal_value', flat=True)), list(values), key)
            self.assertTrue(all(label for label in status.domain.values.values_list('label', flat=True)))
        self.assertEqual(MetaDomain.objects.get(organization=self.org, code='INCIDENTSTATUS').values.get(is_default=True).value, 'NEW')

    def test_extension_attributes_domains_and_custom_objects_follow_configuration(self):
        group = CommonCodeGroup.objects.create(organization=self.org, code='TEAM', name='팀')
        CommonCodeItem.objects.create(organization=self.org, group=group, code='NET', label='네트워크')
        self.attribute('owner_team', code_group_id=str(group.id))
        metadata.ensure(self.org)
        row = MetaAttribute.objects.get(organization=self.org, object__key='INCIDENT', key='owner_team')
        self.assertEqual((row.persistence, row.system, row.domain.code, row.searchable), ('EXTENSION', False, 'CC_TEAM', True))
        self.assertEqual(metadata.domain_data(row.domain)['values'][0]['label'], '네트워크')
        entity = EntityDefinition.objects.create(organization=self.org, code='VENDOR_RISK', name='공급사 위험')
        EntitySchemaVersion.objects.create(organization=self.org, entity=entity, version=1, name='공급사 위험', fields=[{'key': 'score', 'label': '점수', 'type': 'integer', 'required': True}],
                                           schema_digest='x', published_by=self.admin, reason='게시', request_id='00000000-0000-0000-0000-000000000001')
        self.assertTrue(metadata.ensure(self.org))
        custom = MetaObject.objects.get(organization=self.org, key='ENT_VENDOR_RISK')
        self.assertEqual((custom.kind, custom.storage, custom.source), ('CUSTOM', 'ENTITY', str(entity.id)))
        self.assertTrue(custom.attributes.get(key='score').required)
        # Deactivating the extension attribute deactivates (never deletes) its catalog row.
        ext = self.ok(self.client.get('/api/v1/object-config/INCIDENT'))['attributes'][0]
        self.attribute('owner_team', active=False, expected_version=ext['version'], code_group_id=str(group.id))
        metadata.ensure(self.org)
        row.refresh_from_db(); self.assertFalse(row.active)
        detail = self.get(self.admin, '/console/objects/ENT_VENDOR_RISK')
        self.assertEqual(detail.status_code, 200)  # custom objects are configured here since engine P4 (fields stay in the entity)
        self.assertNotIn('확장 속성 추가', detail.content.decode())

    def test_label_overrides_apply_to_no_code_fields_and_survive_sync(self):
        detail = self.ok(self.get(self.admin, '/api/v1/metadata/objects/INCIDENT'))
        title = next(a for a in detail['attributes'] if a['key'] == 'title')
        self.assertEqual((title['label'], title['persistence'], title['column'], title['system']), ('제목', 'NATIVE', 'title', True))
        path = '/api/v1/metadata/objects/INCIDENT/attributes/title'
        self.ok(self.post(self.admin, path, dict(label_override='장애 요약', description='', expected_version=title['version'], reason='용어 통일')))
        self.assertEqual(self.post(self.admin, path, dict(label_override='x', description='', expected_version=title['version'], reason='경합')).status_code, 409)
        self.assertEqual(self.post(self.employee, path, dict(label_override='x', description='', expected_version=title['version'] + 1, reason='x')).status_code, 403)
        self.assertEqual(next(f for f in objects.fields(self.org, 'INCIDENT') if f['key'] == 'title')['label'], '장애 요약')
        metadata.sync(self.org)
        self.assertEqual(MetaAttribute.objects.get(organization=self.org, object__key='INCIDENT', key='title').label_override, '장애 요약')
        obj = self.ok(self.post(self.admin, '/api/v1/metadata/objects/INCIDENT', dict(label_override='인시던트', description='ITSM 장애', expected_version=detail['version'], reason='명칭')))
        self.assertEqual(obj['label'], '인시던트')
        listed = {o['key']: o for o in self.ok(self.get(self.admin, '/api/v1/metadata/objects'))['objects']}
        self.assertEqual((listed['INCIDENT']['label'], listed['INCIDENT']['package']), ('인시던트', 'ITSM'))
        self.assertTrue(AuditEvent.objects.filter(action='META_ATTRIBUTE_SAVED').exists())
        self.assertEqual(self.get(self.employee, '/api/v1/metadata/objects').status_code, 403)

    def test_system_properties_defaults_changes_and_reset(self):
        self.assertEqual(metadata.prop(self.org, 'escalation.batch_size'), 2000)
        listed = {p['key']: p for p in self.ok(self.get(self.admin, '/api/v1/system-properties'))['properties']}
        self.assertEqual(set(listed), set(metadata.PROPERTIES))
        path = '/api/v1/system-properties/change.max_approvers'
        self.assertEqual(self.post(self.admin, path, dict(value='11', expected_version=0, reason='x')).status_code, 422)
        self.assertEqual(self.post(self.admin, path, dict(value=True, expected_version=0, reason='x')).status_code, 422)
        self.assertEqual(self.post(self.employee, path, dict(value='3', expected_version=0, reason='x')).status_code, 403)
        self.assertEqual(self.post(self.admin, '/api/v1/system-properties/unknown.key', dict(value='3', expected_version=0, reason='x')).status_code, 404)
        saved = self.ok(self.post(self.admin, path, dict(value='3', expected_version=0, reason='승인자 축소')))
        self.assertEqual((saved['value'], saved['version']), (3, 1))
        self.assertEqual(metadata.prop(self.org, 'change.max_approvers'), 3)
        self.assertEqual(metadata.prop(self.other_org, 'change.max_approvers'), 5)
        self.assertEqual(self.post(self.admin, path, dict(value='4', expected_version=0, reason='경합')).status_code, 409)
        reset = self.ok(self.post(self.admin, path, dict(value=None, expected_version=1, reason='기본값')))
        self.assertEqual((reset['value'], reset['customized'], reset['version']), (5, False, 2))
        self.assertEqual(metadata.prop(self.org, 'change.max_approvers'), 5)
        # a stale form from before the reset must not overwrite (version keeps increasing across resets)
        self.assertEqual(self.post(self.admin, path, dict(value='2', expected_version=1, reason='오래된 화면')).status_code, 409)
        self.assertEqual(self.ok(self.post(self.admin, path, dict(value='2', expected_version=2, reason='재설정')))['version'], 3)
        self.assertEqual(set(AuditEvent.objects.filter(action__startswith='SYSTEM_PROPERTY_').values_list('action', flat=True)), {'SYSTEM_PROPERTY_CHANGED', 'SYSTEM_PROPERTY_RESET'})

    def test_property_limits_reach_business_rules(self):
        from . import object_inbound
        self.ok(self.post(self.admin, '/api/v1/system-properties/import.max_rows', dict(value='2', expected_version=0, reason='제한')))
        self.attribute('owner_team')
        response = self.post(self.admin, '/api/v1/object-config/INCIDENT/import', dict(csv='number,team\nA,1\nB,2\nC,3\n', match_column='number', mapping={'team': 'owner_team'}, dry_run=True, reason='x'))
        self.assertEqual((response.status_code, response.json()['error']['code']), (422, 'TOO_MANY_ROWS'))
        self.assertEqual(object_inbound.MAX_ROWS, 1000)

    def test_console_pages(self):
        for path in ('/console/objects', '/console/objects/INCIDENT', '/console/domains', '/console/domains/INCIDENTSTATUS', '/console/properties'):
            self.assertEqual(self.get(self.admin, path).status_code, 200, path)
            self.assertIn(self.get(self.employee, path).status_code, (302, 403), path)
        page = self.get(self.admin, '/console/properties').content.decode()
        self.assertIn('escalation.batch_size', page)
        self.assertIn('INCIDENTSTATUS', self.get(self.admin, '/console/objects/INCIDENT').content.decode())
        self.assertEqual(self.get(self.admin, '/console/domains/NOPE').status_code, 404)
