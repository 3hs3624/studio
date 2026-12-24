"""Configuration packages: export and import (engine P5, ADR-015)."""
import uuid
from unittest.mock import patch
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import (CommonCodeGroup, CommonCodeItem, EntityDefinition, EntitySchemaVersion, ObjectAttribute, ConditionDefinition, ActionDefinition,
                     Escalation, DataRestriction, MetaStatusTransition, MetaApp, SystemProperty, AuditEvent)
from . import packages, metadata


def allow_direct_import(organization, person):
    """These tests import without a release; the approval flow is tested in test_package_releases."""
    SystemProperty.objects.create(organization=organization, key='package.approval_required', value='false', updated_by=person)


@override_settings(SECURE_SSL_REDIRECT=False)
class PackageTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        from .models import RoleGrant
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')
        allow_direct_import(cls.other_org, cls.foreign)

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
        self.assertEqual(kinds - set(packages.business.KINDS), {'code_group', 'entity', 'attribute', 'condition', 'action', 'escalation', 'restriction', 'transition', 'app', 'property'})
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

    def test_packages_larger_than_the_default_request_limit(self):
        self.build_source()
        manifest = packages.export(self.org)
        manifest['note'] = 'x' * 100_000  # DATA_UPLOAD_MAX_MEMORY_SIZE is 64 KB
        self.assertTrue(self.importing(self.foreign, manifest=manifest, reason='이관')['applied'])
        self.assertEqual(self.post(self.employee, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='x')).status_code, 403)
        self.assertEqual(self.post(self.peer, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')).status_code, 201)
        with patch.object(packages, 'MAX_BYTES', 1000):
            self.assertEqual(self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='x')).status_code, 413)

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

    def publish_as(self, code, graph, kind):
        from .models import ProcessDefinition
        saved = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code=code, kind=kind, name=code, graph=graph, active=True, expected_version=0, reason='구성')))
        definition = ProcessDefinition.objects.get(id=saved['id'])
        self.assertEqual(definition.validation_errors, [])
        self.ok(self.post(self.peer, '/api/v1/processes/review/' + saved['id'], dict(expected_version=definition.row_version, reason='검토')))
        self.ok(self.post(self.admin, '/api/v1/processes/publish/' + saved['id'], dict(expected_version=definition.row_version, reason='게시')))
        definition.refresh_from_db()
        return definition.published

    def build_process_source(self):
        from .models import Group
        self.attribute('note', type_='textarea')
        Group.objects.filter(id=self.group.id).update(code='DESK')
        Group.objects.filter(id=self.foreign_group.id).update(code='DESK')
        screen = self.publish(dict(fields=[dict(key='status', label='상태', type='text', required=False), dict(key='note', label='메모', type='textarea', required=False)],
                                   read_only=['status'], columns=2), 'SCREEN')
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/screen', dict(version_id=str(screen.id), expected_version=0, reason='연결')))
        flow = self.publish(dict(start='start', object_key='INCIDENT', fields=[dict(key='status', label='상태', type='text', required=False), dict(key='note', label='메모', type='textarea', required=False)], nodes=[
            dict(key='start', label='시작', type='START', next='work'),
            dict(key='work', label='처리', type='TASK', selector=dict(kind='GROUP', ids=[str(self.group.id)]), mode='ANY', screen_version_id=str(screen.id), next='end'),
            dict(key='end', label='종료', type='END')]))
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(flow.id), auto_start=True, active=True, expected_version=0, reason='연결')))
        return screen, flow

    def foreign_reviewer(self):
        from django.contrib.auth import get_user_model
        from .models import Person, RoleGrant
        user = get_user_model().objects.create_user(username='foreign-reviewer', password='test-only-password')
        person = Person.objects.create(user=user, organization=self.other_org, display_name='검토자')
        RoleGrant.objects.create(organization=self.other_org, person=person, role='ORG_ADMIN')
        return person

    def test_workflow_and_screen_definitions_publish_as_new_versions_after_package_review(self):
        from .models import ProcessDefinition, ObjectScreen, ObjectProcessBinding, PackageReview
        screen, flow = self.build_process_source()
        manifest = packages.export(self.org)
        kinds = [c['kind'] for c in manifest['components']]
        self.assertTrue({'process', 'object_screen', 'object_workflow'} <= set(kinds))
        work = next(c for c in manifest['components'] if c['key'] == flow.definition.code)['data']['graph']['nodes'][1]
        self.assertEqual((work['selector']['ids'], work['screen_version_id']), (['@group:DESK'], '@process:' + screen.definition.code))
        # dry run validates without a review; a real import needs one by another person
        dry = self.importing(self.foreign, manifest=manifest, dry_run=True, reason='검증')
        self.assertEqual((dry['counts']['FAILED'], dry['review_required'], dry['reviewed']), (0, True, False), dry)
        self.assertEqual(self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='이관')).status_code, 409)
        self.assertEqual(self.post(self.foreign, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='자기 검토')).status_code, 201)
        self.assertEqual(self.post(self.foreign, '/api/v1/metadata/packages/import', dict(manifest=manifest, reason='이관')).status_code, 409)  # own review does not count
        reviewer = self.foreign_reviewer()
        self.assertEqual(self.post(reviewer, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')).status_code, 201)
        done = self.importing(self.foreign, manifest=manifest, reason='이관')
        self.assertTrue(done['applied'], done)
        imported = ProcessDefinition.objects.get(organization=self.other_org, code=flow.definition.code)
        self.assertEqual((imported.published.version, imported.published.reviewed_by_id), (1, reviewer.id))
        node = next(n for n in imported.published.graph['nodes'] if n['key'] == 'work')
        self.assertEqual(node['selector']['ids'], [str(self.foreign_group.id)])
        target_screen = ProcessDefinition.objects.get(organization=self.other_org, code=screen.definition.code).published
        self.assertEqual(node['screen_version_id'], str(target_screen.id))
        self.assertEqual(ObjectScreen.objects.get(organization=self.other_org, object_key='INCIDENT').version_id, target_screen.id)
        self.assertTrue(ObjectProcessBinding.objects.get(organization=self.other_org, object_key='INCIDENT').auto_start)
        self.assertFalse(PackageReview.objects.filter(organization=self.other_org, reviewer=reviewer, consumed_at__isnull=True).exists())  # single use
        # unchanged definitions need no review; a changed one publishes version 2 and rebinds
        again = self.importing(self.foreign, manifest=manifest, reason='재실행')
        self.assertEqual((again['applied'], again['review_required']), (True, False), again)
        component = next(c for c in manifest['components'] if c['key'] == flow.definition.code)
        component['data']['name'] = '변경된 흐름'
        self.ok(self.post(reviewer, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')), 201)
        changed = self.importing(self.foreign, manifest=manifest, reason='변경')
        self.assertTrue(changed['applied'], changed)
        imported.refresh_from_db()
        self.assertEqual((imported.published.version, imported.name), (2, '변경된 흐름'))
        self.assertEqual(ObjectProcessBinding.objects.get(organization=self.other_org, object_key='INCIDENT').version_id, imported.published_id)

    def test_stage_workflow_travels_with_its_binding(self):
        """A workflow that moves the stages of a record (ADR-065) keeps its stages, record assignees and binding."""
        from . import process_engine as engine, stages
        from .models import ObjectProcessBinding, ProcessDefinition, ProcessRun, Ticket
        flow = ProcessDefinition(organization=self.org, kind='WORKFLOW', code='INC_FLOW', name='장애 흐름', row_version=0, draft_author=self.admin)
        flow.draft = engine.validate(self.admin, 'WORKFLOW', stages.default_graph(self.org, 'INCIDENT')); flow.save()
        engine.publish_version(self.admin, flow, flow.draft, engine.digest(flow.draft), self.peer, '게시', uuid.uuid4())
        ObjectProcessBinding.objects.create(organization=self.org, object_key='INCIDENT', version=flow.published, auto_start=True, active=True, updated_by=self.admin, reason='연결')
        manifest = packages.export(self.org)
        self.ok(self.post(self.foreign_reviewer(), '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')), 201)
        self.assertTrue((done := self.importing(self.foreign, manifest=manifest, reason='이관'))['applied'], done)
        imported = ProcessDefinition.objects.get(organization=self.other_org, code='INC_FLOW').published
        self.assertEqual(imported.graph, flow.published.graph)
        made = self.ok(self.post(self.foreign, '/api/v1/incidents', dict(title='이관 확인', description='설명', impact=2, urgency=2)), 201)
        self.assertEqual(ProcessRun.objects.get(object_id=made['id']).version_id, imported.id)
        self.assertEqual(Ticket.objects.get(id=made['id']).status, 'NEW')

    def test_changed_dependency_republishes_consumers_in_dependency_order(self):
        from .models import ProcessDefinition
        self.attribute('note', type_='textarea')
        screen = self.publish_as('Z_SCREEN', dict(fields=[dict(key='note', label='메모', type='textarea', required=False)], read_only=[], columns=2), 'SCREEN')
        self.publish_as('A_FLOW', dict(start='start', object_key='INCIDENT', fields=[dict(key='note', label='메모', type='textarea', required=False)], nodes=[
            dict(key='start', label='시작', type='START', next='work'),
            dict(key='work', label='처리', type='TASK', selector=dict(kind='ROLE', ids=['AGENT']), mode='ANY', screen_version_id=str(screen.id), next='end'),
            dict(key='end', label='종료', type='END')]), 'WORKFLOW')
        manifest = packages.export(self.org)
        reviewer = self.foreign_reviewer()
        self.ok(self.post(reviewer, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')), 201)
        self.assertTrue(self.importing(self.foreign, manifest=manifest, reason='이관')['applied'])
        for c in manifest['components']:
            if c['key'] == 'Z_SCREEN': c['data']['name'] = '화면 v2'
        self.ok(self.post(reviewer, '/api/v1/metadata/packages/review', dict(manifest=manifest, reason='검토')), 201)
        result = self.importing(self.foreign, manifest=manifest, reason='화면 변경')
        statuses = {r['key']: r['status'] for r in result['results'] if r['kind'] == 'process'}
        self.assertEqual(statuses, {'Z_SCREEN': 'UPDATED', 'A_FLOW': 'UPDATED'}, result)
        target_screen = ProcessDefinition.objects.get(organization=self.other_org, code='Z_SCREEN').published
        flow = ProcessDefinition.objects.get(organization=self.other_org, code='A_FLOW').published
        self.assertEqual((target_screen.version, flow.version), (2, 2))
        self.assertEqual(next(n for n in flow.graph['nodes'] if n['key'] == 'work')['screen_version_id'], str(target_screen.id))

    def test_generated_system_app_layout_travels(self):
        from .models import MetaApp
        metadata.ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code='ASSET')
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ASSET', dict(title='자산', list_columns=['asset_no', 'name'], sections=[dict(title='이력', related='history')],
                                                                         expected_version=app.row_version, reason='화면')))
        manifest = packages.export(self.org)
        component = next(c for c in manifest['components'] if c['kind'] == 'app' and c['key'] == 'ASSET')
        self.assertEqual(component['data']['list_columns'], ['asset_no', 'name'])
        self.assertTrue(self.importing(self.foreign, manifest=manifest, reason='이관')['applied'])
        target = MetaApp.objects.get(organization=self.other_org, code='ASSET')
        self.assertEqual((target.list_columns, target.sections), (['asset_no', 'name'], [dict(title='이력', related='history')]))

    def test_console_page(self):
        self.build_source()
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/packages').content.decode()
        self.assertIn('구성 패키지', page); self.assertIn('ITSM', page)
