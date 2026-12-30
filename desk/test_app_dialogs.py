"""Dialogs of generated SYSTEM screens as application metadata (engine R2, ADR-055)."""
import uuid

from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import MetaApp, RoleGrant
from . import app_dialogs, app_runtime, services as s


@override_settings(SECURE_SSL_REDIRECT=False)
class AppDialogTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.manager, role='ASSET_MANAGER')

    def page(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:500])
        return response

    def app(self, code='ASSET'):
        from .metadata import ensure
        ensure(self.org)
        return MetaApp.objects.get(organization=self.org, code=code)

    def save(self, dialogs, code='ASSET', status=200):
        app = self.app(code)
        response = self.post(self.admin, f'/api/v1/metadata/apps/{code}', dict(title=app.title, dialogs=dialogs, expected_version=app.row_version, reason='대화상자 정비'))
        self.assertEqual(response.status_code, status, response.content.decode()[:500])
        return response.json()

    def test_defaults_cover_every_generated_application(self):
        for key in app_runtime.SCREENS:
            base = app_dialogs.defaults(key)
            self.assertEqual(app_dialogs.validate(key, {}), {})
            for group in ('actions', 'commands'):
                for name, dialog in base[group].items():
                    keys = [f['key'] for f in dialog['inputs']]
                    self.assertEqual(len(keys), len(set(keys)), f'{key} {group}.{name}')
        asset = app_dialogs.defaults('ASSET')
        self.assertEqual(set(asset['actions']), {'VERIFY', 'ISSUE', 'RETURN', 'MOVE', 'RETIRE', 'REPAIR', 'REPAIRED', 'CHECK', 'CANCEL', 'REASSIGN', 'ACCEPT', 'LOSE', 'FOUND'})
        self.assertEqual([f['key'] for f in asset['actions']['ISSUE']['inputs']], ['person_id', 'department_id', 'location', 'return_due', 'service_request_id', 'reason'])

    def test_validation_keeps_business_inputs(self):
        def refused(dialogs, code='ASSET'):
            body = self.save(dialogs, code, status=422)
            self.assertEqual(body['error']['code'], 'INVALID_APP')
        refused({'actions': {'NOPE': {'label': 'x'}}})
        refused({'actions': {'ISSUE': {'inputs': [{'key': 'nope'}]}}})
        refused({'actions': {'ISSUE': {'inputs': [{'key': 'person_id', 'required': False}]}}})  # the command needs it
        refused({'actions': {'ISSUE': {'inputs': [{'key': 'person_id', 'hidden': True}]}}})
        refused({'actions': {'ISSUE': {'inputs': [{'key': 'location'}, {'key': 'location'}]}}})
        refused({'actions': {'ISSUE': {'label': ''}}})
        refused({'actions': {'ISSUE': {'color': 'red'}}})
        refused({'create': {'inputs': [{'key': 'portal_visible', 'required': True}]}})  # a checkbox cannot be required
        refused({'widgets': {}})
        refused({'edit': {'title': 'x'}}, code='PURCHASE_ORDER')  # this application has no edit form
        self.assertEqual(app_dialogs.validate('ASSET', {'actions': {'ISSUE': {}}}), {})

    def test_actions_are_renamed_reordered_explained_and_hidden(self):
        saved = self.save({'actions': {
            'VERIFY': {'label': '실물 확인 완료', 'note': '실사 담당자가 확인한 뒤 누르십시오.',
                       'inputs': [{'key': 'reason', 'label': '확인 내용', 'help': '실사 번호를 적으십시오.'}, {'key': 'location'}]},
            'MOVE': {'hidden': True}}})
        self.assertEqual(saved['dialogs']['actions']['MOVE'], {'hidden': True})
        detail = self.page(self.manager, f'/assets/{self.private_asset.id}')  # UNVERIFIED: VERIFY is allowed
        verify = next(a for a in detail.context['actions'] if a['action'] == 'VERIFY')
        self.assertEqual(verify['label'], '실물 확인 완료')
        self.assertEqual([f['key'] for f in verify['inputs']], ['reason', 'location'])
        self.assertEqual(verify['inputs'][0]['label'], '확인 내용')
        self.assertContains(detail, '실사 번호를 적으십시오.'); self.assertContains(detail, '실사 담당자가 확인한 뒤 누르십시오.')
        # the business command is unchanged: the renamed dialog still posts the same action
        self.ok(self.post(self.manager, f'/api/v1/assets/{self.private_asset.id}/actions',
                          dict(action='VERIFY', location='창고', reason='확인', expected_version=self.private_asset.row_version)))
        self.private_asset.refresh_from_db()
        detail = self.page(self.manager, f'/assets/{self.private_asset.id}')
        actions = [a['action'] for a in detail.context['actions']]
        self.assertNotIn('MOVE', actions)
        self.assertIn('ISSUE', actions)

    def test_optional_inputs_become_required_or_hidden(self):
        self.save({'actions': {'ISSUE': {'inputs': [{'key': 'service_request_id', 'hidden': True}]}},
                   'create': {'title': '장비 등록', 'note': '자산번호는 라벨과 같아야 합니다.',
                              'inputs': [{'key': 'model', 'required': True, 'label': '모델명'}, {'key': 'manufacturer', 'hidden': True}]},
                   'edit': {'title': '장비 정보 수정', 'inputs': [{'key': 'portal_visible', 'hidden': True}]}})
        create = self.page(self.manager, '/assets/new')
        fields = create.context['create']['fields']
        self.assertEqual(fields[0]['key'], 'model'); self.assertTrue(fields[0]['required']); self.assertEqual(fields[0]['label'], '모델명')
        self.assertNotIn('manufacturer', [f['key'] for f in fields])
        self.assertContains(create, '장비 등록'); self.assertContains(create, '자산번호는 라벨과 같아야 합니다.')
        detail = self.page(self.manager, f'/assets/{self.asset.id}')
        self.assertEqual(detail.context['edit']['title'], '장비 정보 수정')
        self.assertNotIn('portal_visible', [f['key'] for f in detail.context['edit']['fields']])
        issue = [a for a in detail.context['actions'] if a['action'] == 'ISSUE']
        for a in issue:
            self.assertNotIn('service_request_id', [f['key'] for f in a['inputs']])

    def test_commands_and_stale_definitions(self):
        self.save({'commands': {'comment': {'label': '의견 남기기', 'title': '처리 의견',
                                            'inputs': [{'key': 'body', 'help': '고객에게 공개되지 않습니다.'}]}}}, code='INCIDENT')
        effective = app_dialogs.effective(self.app('INCIDENT'), 'INCIDENT')
        self.assertEqual(effective['commands']['comment']['label'], '의견 남기기')
        self.assertTrue(effective['commands']['comment']['changed'])
        # a definition the code no longer offers is ignored at runtime and reported in the designer
        app = self.app('ASSET')
        app.dialogs = {'actions': {'GONE': {'label': 'x'}, 'ISSUE': {'inputs': [{'key': 'old_field', 'label': 'x'}]}}}
        app.save()
        self.assertEqual(app_dialogs.stale(app, 'ASSET'), ['actions.GONE', 'actions.ISSUE.old_field'])
        self.page(self.manager, f'/assets/{self.asset.id}')
        console = self.page(self.admin, '/console/apps/ASSET')
        self.assertContains(console, 'actions.GONE'); self.assertContains(console, 'data-dialogs')

    def test_custom_apps_refuse_dialogs_and_packages_carry_them(self):
        from .test_applications import ApplicationTests
        ApplicationTests.entity(self)
        metadata_app = ApplicationTests.app(self)
        self.assertEqual(metadata_app.status_code, 201, metadata_app.content.decode()[:300])
        vrisk = MetaApp.objects.get(organization=self.org, code='VRISK')
        refused = self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(title='x', dialogs={'create': {'title': 'x'}}, expected_version=vrisk.row_version, reason='x'))
        self.assertEqual(refused.status_code, 422)
        self.save({'actions': {'RETIRE': {'label': '불용 처리'}}})
        from .packages import components
        rows = [r for r in components(self.org) if r[0] == 'app' and r[1] == 'ASSET']
        self.assertEqual(rows[0][3]['dialogs'], {'actions': {'RETIRE': {'label': '불용 처리'}}})
        self.save({})
        rows = [r for r in components(self.org) if r[0] == 'app' and r[1] == 'ASSET']
        self.assertNotIn('dialogs', rows[0][3])


@override_settings(SECURE_SSL_REDIRECT=False)
class AppDesignerEditorTests(NoCodeHelpers, Fixtures, TestCase):
    """Visual editor data of the Application Designer (engine R1, ADR-056)."""
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def test_every_shipped_screen_can_be_saved_from_the_designer(self):
        """The default sections of a generated screen must fit the designer's limits (ADR-068)."""
        from .app_runtime import generated, screen
        from .applications import MAX_SECTIONS, SYSTEM_APPS, _layout, save
        from .app_runtime import columns_of, related_keys, screen_fields
        from .metadata import ensure
        from .models import MetaApp
        ensure(self.org)
        for key in filter(generated, SYSTEM_APPS):
            app = MetaApp.objects.get(organization=self.org, code=key)
            sections = screen(key)['sections']
            with self.subTest(app=key):
                self.assertLessEqual(len(sections), MAX_SECTIONS)
                self.assertEqual(_layout(app.object, columns_of(app, screen(key)), sections, related_keys(key), actor=self.admin, extra=screen_fields(key))[1], sections)
        app = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        sections = list(screen('INCIDENT')['sections'])
        self.assertGreater(len(sections), 10)
        sections.append(dict(title='추가 섹션', attributes=['number']))
        data, _ = save(self.admin, 'INCIDENT', dict(title=app.title, list_columns=screen('INCIDENT')['list_columns'], sections=sections, expected_version=app.row_version, reason='섹션 추가'), uuid.uuid4())
        self.assertEqual(data['sections'], sections)
        over = [dict(title=f'섹션 {i}', attributes=[]) for i in range(MAX_SECTIONS + 1)]
        with self.assertRaises(s.BusinessError) as caught:
            save(self.admin, 'INCIDENT', dict(title=app.title, sections=over, expected_version=data['version'], reason='한도 초과'), uuid.uuid4())
        self.assertEqual(caught.exception.code, 'INVALID_APP')

    def test_the_designer_knows_the_buttons_that_complete_a_stage(self):
        from .metadata import ensure
        ensure(self.org)
        ends = {key: app_dialogs.stage_ends(self.org, key) for key in app_runtime.SCREENS}
        self.assertEqual(ends['INCIDENT']['actions']['START'], ['접수'])
        self.assertIn('RESOLVE', ends['INCIDENT']['actions'])
        self.assertIn('RESUME', ends['INCIDENT']['actions'])  # a paused record goes on with it only
        self.assertIn('PUBLISH', ends['KNOWLEDGE']['actions'])  # without the review stage
        self.assertIn('RELEASE', ends['PURCHASE_ORDER']['actions'])
        for key, action in (('INCIDENT', 'CANCEL'), ('INCIDENT', 'WAIT'), ('INCIDENT', 'REOPEN'), ('CHANGE', 'REJECT'), ('KNOWLEDGE', 'RETIRE'), ('ASSET', 'MOVE'), ('WORK_ORDER', 'GIVE_BACK')):
            self.assertNotIn(action, ends[key]['actions'], key)
        for key, found in ends.items():
            known = app_dialogs.defaults(key)
            self.assertLessEqual(set(found['commands']), set(known['commands']), key)
            self.assertTrue(all(found['actions'].values()), key)

    def test_editor_data_and_save_history(self):
        from .metadata import ensure
        ensure(self.org)
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/apps/ASSET')
        editor = page.context['editor']
        self.assertContains(page, 'id="app-designer-data"'); self.assertContains(page, 'desk/app-designer.js')
        self.assertTrue(editor['generated'])
        self.assertIn('asset_no', [a['key'] for a in editor['attributes']])
        self.assertIn('history', [r['key'] for r in editor['related']])
        self.assertEqual(editor['default_columns'], app_runtime.screen('ASSET')['list_columns'])
        self.assertIn('ISSUE', editor['dialog_defaults']['actions'])
        self.assertEqual(editor['history'], [])
        app = MetaApp.objects.get(organization=self.org, code='ASSET')
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ASSET', dict(title=app.title, list_columns=['name', 'asset_no'], dialogs={'actions': {'MOVE': {'hidden': True}}},
                                                                          expected_version=app.row_version, reason='편집기 저장')))
        history = self.client.get('/console/apps/ASSET').context['editor']['history']
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]['reason'], history[0]['list_columns'], history[0]['dialogs']), ('편집기 저장', ['name', 'asset_no'], {'actions': {'MOVE': {'hidden': True}}}))
        self.assertEqual(history[0]['actor'], self.admin.display_name)
        # a system app without generated screens has no visual editor; the console still opens
        self.assertIsNotNone(self.client.get('/console/apps/INCIDENT').context['editor'])
