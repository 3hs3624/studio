"""Related tables defined by relationships (engine R5, ADR-058)."""
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import MetaApp, TicketResource, Ticket
from .objects import spec


@override_settings(SECURE_SSL_REDIRECT=False)
class RelationTableTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def config(self, action, object_key='INCIDENT', expected=200, **data):
        data.setdefault('expected_version', 0); data.setdefault('reason', '구성')
        response = self.post(self.admin, f'/api/v1/object-config/{object_key}/{action}', data)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def save(self, sections, status=200):
        from .metadata import ensure
        ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        response = self.post(self.admin, '/api/v1/metadata/apps/INCIDENT', dict(title=app.title, sections=sections, expected_version=app.row_version, reason='관계 표'))
        self.assertEqual(response.status_code, status, response.content.decode()[:400])
        return response.json()

    def page(self, person, url):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, person.user.username + response.content.decode()[:300])
        return response

    def test_relationship_sections_are_validated_and_render_visible_rows(self):
        self.config('relationship', key='assets', name='연결 자산', target_key='ASSET', source='BUILTIN', source_name='assets', active=True)
        ticket = self.incident()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{ticket.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=ticket.row_version)))
        for asset in (self.asset, self.private_asset):
            TicketResource.objects.create(organization=self.org, ticket=ticket, asset=asset)
        base = [dict(title='장애 정보', attributes=['number', 'title', 'status'])]
        self.assertEqual(self.save(base + [dict(title='x', relationship='nope', columns=['name'])], 422)['error']['code'], 'INVALID_APP')
        self.save(base + [dict(title='x', relationship='assets', columns=['nope'])], 422)
        self.save(base + [dict(title='x', relationship='assets', columns=[])], 422)
        self.save(base + [dict(title='x', relationship='assets', columns=['name']), dict(title='y', relationship='assets', columns=['name'])], 422)
        self.save(base + [dict(title='x', relationship='assets', columns=['name'], condition={'field': 'nope', 'op': 'eq', 'value': 1})], 422)
        saved = self.save(base + [dict(title='연결 자산', relationship='assets', columns=['asset_no', 'name', 'status'])])
        self.assertEqual(saved['sections'][1], dict(title='연결 자산', relationship='assets', columns=['asset_no', 'name', 'status']))
        for person in (self.manager, self.agent):
            page = self.page(person, f'/work/incidents/{ticket.id}')
            section = next((x for x in page.context['sections'] if x['title'] == '연결 자산'), None)
            visible = set(spec('ASSET')['query'](person).values_list('asset_no', flat=True))
            shown = [row[0]['text'] for row in section['related']['rows']] if section else []
            self.assertEqual(sorted(shown), sorted({'A1', 'A2'} & visible), person.user.username)
            if shown:
                self.assertTrue(section['related']['rows'][0][0]['url'].startswith('/assets/'))
                self.assertEqual(section['related']['columns'][:2], ['자산번호', '자산 이름'])
        # the condition narrows the related rows like a relationship where clause
        app = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        sections = list(app.sections)
        sections[1] = dict(sections[1], condition={'field': 'asset_no', 'op': 'eq', 'value': 'A1'})
        self.save(sections)
        page = self.page(self.manager, f'/work/incidents/{ticket.id}')
        section = next(x for x in page.context['sections'] if x['title'] == '연결 자산')
        self.assertEqual([row[0]['text'] for row in section['related']['rows']], ['A1'])
        # designer offers the relationship with the target's fields
        editor = self.page(self.admin, '/console/apps/INCIDENT').context['editor']
        rel = next(r for r in editor['relationships'] if r['key'] == 'assets')
        self.assertTrue(rel['many']); self.assertIn('asset_no', [f['key'] for f in rel['fields']])
        # a deactivated relationship drops the section instead of failing the screen
        self.config('relationship', key='assets', name='연결 자산', target_key='ASSET', source='BUILTIN', source_name='assets', active=False, expected_version=1)
        page = self.page(self.manager, f'/work/incidents/{ticket.id}')
        self.assertNotIn('연결 자산', [x['title'] for x in page.context['sections']])

    def test_custom_apps_refuse_relationship_sections(self):
        from .applications import _layout
        from .models import MetaObject
        from .metadata import ensure
        ensure(self.org)
        obj = MetaObject.objects.get(organization=self.org, key='INCIDENT')
        from . import services as s
        with self.assertRaises(s.BusinessError):
            _layout(obj, [], [dict(title='x', relationship='assets', columns=['name'])])  # no actor: only the designer save may place them
