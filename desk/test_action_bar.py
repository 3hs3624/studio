"""One row of buttons under the title on every record screen (ADR-108): order, emphasis, and no button left inside a stage."""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from . import app_runtime as r
from .app_dialogs import validate


def stage(action, key='INCIDENT', blocked=None): return dict(action=action, main=r._place(key, action) == 'main', place=r._place(key, action), blocked=blocked)
def command(key, **more): return dict(key=key, blocked=None, **more)


class ActionBarTests(SimpleTestCase):
    def names(self, bar): return [x['a']['action'] if x['kind'] == 'stage' else x['cmd']['key'] if x['kind'] == 'command' else 'edit' for x in bar]

    def test_order(self):
        """완료, 보조, 그 밖의 명령, 수정, 반려, 취소·폐기 순서다. 반려와 취소는 오른쪽 끝이다."""
        bar = r._action_bar([stage('CANCEL'), stage('REJECT'), stage('WAIT'), stage('RESOLVE')],
                            [command('retire', ends=True), command('assign')], dict(title='수정'))
        self.assertEqual(self.names(bar), ['RESOLVE', 'WAIT', 'assign', 'edit', 'REJECT', 'CANCEL', 'retire'])
        # 계획 변경 is not sending back: nothing stands between 승인 반려 and 변경 취소
        bar = r._action_bar([stage(x, 'CHANGE') for x in ('APPROVE', 'REJECT', 'REPLAN', 'CANCEL')], [], None)
        self.assertEqual(self.names(bar), ['APPROVE', 'REPLAN', 'REJECT', 'CANCEL'])

    def test_one_button_is_emphasized(self):
        """강조한 버튼은 하나다. 지금 누를 수 없는 버튼은 강조하지 않는다."""
        bar = r._action_bar([stage('SUBMIT', blocked='남은 일'), stage('PUBLISH'), stage('APPROVE'), stage('RETIRE')], [command('decide', main=True)], None)
        self.assertEqual([self.names([x])[0] for x in bar if x['style'] == 'primary'], ['PUBLISH'])
        bar = r._action_bar([stage('REVISE', 'KNOWLEDGE'), stage('RETIRE', 'KNOWLEDGE')], [], None)
        self.assertEqual({x['style'] for x in bar}, {'secondary'})
        self.assertEqual(r._action_bar([], [command('decide', main=True)], None)[0]['style'], 'primary')

    def test_giving_up_is_never_the_emphasized_button(self):
        for key in r.SCREENS:
            spec = r.screen(key).get('actions') or {}
            for action in spec.get('inputs', {}):
                if action in r.END_ACTIONS: self.assertEqual(r._place(key, action), 'end', f'{key}.{action}')
        self.assertEqual([r._place('ASSET', 'RETURN'), r._place('INCIDENT', 'RETURN'), r._place('SLA_CONTRACT', 'CLOSE'), r._place('CHANGE', 'CLOSE')], ['main', 'back', 'end', 'main'])

    def test_table_buttons_name_a_table_of_their_screen(self):
        for key in r.SCREENS:
            sc = r.screen(key); tabs = sc['tabs']()
            for c in sc.get('commands', []):
                if c.get('section') and c['section'] != 'recommendations': self.assertIn(c['section'], tabs, f"{key}.{c['key']}")

    def test_no_card_of_buttons_inside_a_stage(self):
        text = (Path(settings.BASE_DIR) / 'desk/templates/desk/system-record.html').read_text(encoding='utf-8')
        self.assertNotIn('할 수 있는 작업', text)

    def test_audience_is_edited_with_the_article(self):
        sc = r.screen('KNOWLEDGE')
        self.assertTrue({'audience', 'group_ids'} <= {f['key'] for f in sc['edit']['fields']})
        self.assertNotIn('kb_scope', [c['key'] for c in sc['commands']])
        # an application saved with the former dialog can still be saved and imported
        self.assertEqual(validate('KNOWLEDGE', {'commands': {'kb_scope': {'label': '범위'}, 'kb_rate': {'label': '의견'}}}), {'commands': {'kb_rate': {'label': '의견'}}})
