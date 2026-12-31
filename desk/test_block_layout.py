"""Blocks beside each other on record screens and entry forms, set in the Application Designer (ADR-096)."""
from django.test import SimpleTestCase, TestCase, override_settings
from . import block_layout as b, metadata, packages
from .models import MetaApp
from .templatetags.desk_tags import none_text
from .test_objects import NoCodeHelpers
from .tests import Fixtures


def pairs(*values, **extra): return dict(type='section', section=dict(pairs=[(str(i), v) for i, v in enumerate(values)], **extra))
def table(columns, rows=1, **extra): return dict(type='section', section=dict(related=dict(kind='table', columns=['c'] * columns, rows=[['v'] * columns] * rows), **extra))


class PlacingTests(SimpleTestCase):
    def test_width_follows_what_a_block_shows(self):
        self.assertEqual([b.natural(x) for x in (pairs('짧음'), pairs('가' * 200), table(3), table(4), table(6), table(6, rows=0), dict(type='links'))], [1, 3, 1, 3, 3, 1, 1])

    def test_rows_are_filled(self):
        self.assertEqual(b.pack([1, 1, 3, 2], 3), [1, 2, 3, 3])
        self.assertEqual(b.pack([1, 1, 3], 1), [1, 1, 1])
        self.assertEqual(b.pack([1, 3], 3, fixed={0}), [1, 3])  # a width that was set stays

    def test_groups_stand_beside_each_other_only_when_wanted(self):
        def groups(): return [dict(items=[pairs('a'), pairs('b')]), dict(items=[pairs('c')]), dict(items=[table(6)])]
        self.assertEqual([(g['wide'], g['medium']) for g in b.place(groups(), {**b.DEFAULT, 'columns': 3})], [(2, 2), (1, 2), (3, 2)])
        self.assertEqual([g['wide'] for g in b.place(groups(), {**b.DEFAULT, 'columns': 3, 'side': False})], [3, 3, 3])
        self.assertEqual([g['wide'] for g in b.place(groups(), {**b.DEFAULT, 'columns': 1})], [1, 1, 1])

    def test_a_short_block_fills_the_row_before_a_wide_one(self):
        items = b.place([dict(items=[pairs('a'), table(6), pairs('b')])], {**b.DEFAULT, 'columns': 3})[0]['items']
        self.assertEqual([i['wide'] for i in items], [1, 2, 3])

    def test_every_row_of_a_form_fits(self):
        fields = [dict(key='title'), dict(key='description', type='textarea'), dict(key='a', type='select'), dict(key='c'), dict(key='x', type='textarea'), dict(key='y', type='textarea'), dict(key='z', type='textarea')]
        self.assertEqual([f['span'] for f in b.form(fields, 3)], [6, 6, 2, 2, 2, 2, 2])
        self.assertEqual({f['span'] for f in b.form(fields, 1)}, {6})
        self.assertEqual([f['key'] for f in b.form(fields, 2)], [f['key'] for f in fields])

    def test_required_inputs_of_the_stage_stand_behind_the_required_ones(self):
        fields = [dict(key='title', required=True), dict(key='group', required=True), dict(key='plan')]
        self.assertEqual([f['key'] for f in b.required_first(fields, [dict(key='kind'), dict(key='service', required=True)])], ['title', 'group', 'service', 'plan', 'kind'])
        self.assertEqual(b.required_first(fields, []), fields)

    def test_an_empty_block_says_none_and_keeps_the_advice(self):
        self.assertEqual([none_text(x) for x in ('이력이 없습니다.', '연결된 변경이 없습니다. 변경 관리에서 등록하십시오.', '서비스그룹을 먼저 등록하십시오.', '')],
                         ['없음', '없음. 변경 관리에서 등록하십시오.', '서비스그룹을 먼저 등록하십시오.', ''])


@override_settings(SECURE_SSL_REDIRECT=False)
class DesignerTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_fixtures()

    def save(self, code='INCIDENT', **data):
        metadata.ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code=code)
        return self.post(self.admin, f'/api/v1/metadata/apps/{code}', dict(title=app.title, expected_version=app.row_version, reason='배치', **data))

    def test_layout_is_saved_shown_and_carried_by_a_package(self):
        saved = self.ok(self.save(layout=dict(columns=3, side=True), sections=[dict(title='장애 내용', related='content', width=2)]))
        self.assertEqual((saved['layout'], saved['sections'][0]['width']), ({'columns': 3}, 2))  # only what differs from the default
        incident = self.incident()
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/work/incidents/{incident.id}')
        self.assertContains(page, 'class="stage-flow" data-columns="3"')
        carried = [d for kind, key, _, d in packages.components(self.org) if (kind, key) == ('app', 'INCIDENT')]
        self.assertEqual(carried[0]['layout'], {'columns': 3})
        self.assertEqual(self.ok(self.save(layout={}))['layout'], {})
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/incidents/{incident.id}'), 'class="stage-flow" data-columns="2"')

    def test_only_the_arrangement_of_a_record_goes_without_approval(self):
        from .applications import only_arranges
        from .app_runtime import screen
        metadata.ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        sections, columns = list(screen('INCIDENT')['sections']), list(screen('INCIDENT')['list_columns'])
        moved = [dict(sections[-1], width=3), *sections[:-1]]
        def free(**data): return only_arranges(self.org, 'INCIDENT', dict(title=app.title, list_columns=columns, reason='배치', **data))
        self.assertTrue(free(layout=dict(columns=3), sections=moved))
        self.assertTrue(free(layout=dict(board=dict(folded=False))))  # which counts the status screen shows (ADR-117)
        self.assertFalse(free(layout=dict(form_columns=3)))
        self.assertFalse(free(sections=sections[:-1]))
        self.assertFalse(free(roles=['AGENT']))
        self.assertFalse(only_arranges(self.org, 'INCIDENT', dict(title='다른 이름', layout=dict(columns=3))))

    def test_wrong_layouts_are_refused(self):
        for bad in (dict(columns=4), dict(columns=True), dict(side=1), dict(other=1), []):
            self.assertEqual(self.save(layout=bad).status_code, 422, bad)
        self.assertEqual(self.save(sections=[dict(title='x', attributes=[], width=5)]).status_code, 422)

    def test_list_keeps_the_common_conditions_and_counts_the_others(self):
        self.client.force_login(self.manager.user)
        page = self.client.get('/work/incidents?priority=1')
        self.assertEqual(page.status_code, 200, page.headers)
        self.assertEqual([c['param'] for c in page.context['controls'] if c['common']][:2], ['stage', 'scope'])
        self.assertContains(page, '상세 조건 <b>1</b>')
        self.assertContains(page, f'<span class="list-count">{page.context["pages"]["total"]}건</span>')
