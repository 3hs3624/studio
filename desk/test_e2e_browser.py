"""Browser end-to-end tests (roadmap phase A).

These tests drive a real Chromium through Playwright against Django's live test
server, using the same synthetic demo data as ``setup_demo``. They are skipped
unless ``E2E=1`` is set and the optional ``requirements-e2e.txt`` packages are
installed, so the regular ``manage.py test`` run stays browser-free.

Run locally (see docs/e2e-testing.md):

    pip install -r requirements.txt -r requirements-e2e.txt
    python -m playwright install chromium
    E2E=1 DEBUG=1 python manage.py test desk.test_e2e_browser --verbosity 2
"""
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import override_settings

from . import services

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright, expect
except ImportError:  # optional dependency
    sync_playwright = None

E2E_ENABLED = os.environ.get('E2E') == '1' and sync_playwright is not None
DEMO_PASSWORD = 'E2e-Only-Synthetic-Pass-2026!'
DEMO_USERS = ['employee', 'agent', 'manager', 'assetadmin', 'buyer', 'stockadmin', 'orgadmin']
UUID_PATH = re.compile(r'/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')

if E2E_ENABLED:
    # Playwright's sync API runs an event loop in this thread; the live server
    # and ORM calls in the test body are still synchronous.
    os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')


MEASURE_SEARCH_BARS = """forms => forms.map(form => {
    const boxes = [...form.querySelectorAll('input,select,button,a.primary,a.secondary')]
        .filter(e => e.offsetParent && !['hidden', 'checkbox', 'radio'].includes(e.type))
        .map(e => { const b = e.getBoundingClientRect(); return {name: e.name || e.textContent.trim(), top: b.top, bottom: b.bottom}; });
    const uneven = boxes.filter(a => boxes.some(b => a.top < b.bottom && b.top < a.bottom
        && (Math.abs(a.bottom - b.bottom) > 0.5 || Math.abs(a.top - b.top) > 0.5)));
    return {count: boxes.length, uneven};
})"""


# Puts a plausible value in every visible box of a form that is asked for and still empty.
FILL_FORM = r"""form => {
    const seen = e => e.getClientRects().length && !e.disabled && !e.readOnly, n = Date.now() % 100000;
    const put = (e, v) => { e.value = v; for (const kind of ['input', 'change']) e.dispatchEvent(new Event(kind, {bubbles: true})); };
    for (const e of form.querySelectorAll('select:not([data-lookup])')) {
        if (!seen(e) || !e.required || e.selectedOptions.length && e.value) continue;
        const o = [...e.options].find(o => o.value && !o.disabled && !o.hidden);
        if (o) { o.selected = true; put(e, o.value); }
    }
    const kinds = {date: '2030-12-31', 'datetime-local': '2030-12-31T10:00', time: '09:00', email: `a${n}@example.com`, url: 'https://example.com/x'};
    for (const e of form.querySelectorAll('input,textarea')) {
        const key = e.name || e.dataset.field || e.dataset.value || e.dataset.code || '';
        if (!seen(e) || ['hidden', 'file', 'radio'].includes(e.type) || e.closest('.lookup')) continue;
        if (e.type === 'checkbox') { if (e.required && !e.checked) e.click(); continue; }
        if (e.value !== '' || !e.required && !/reason|comment|note|name|title|code/.test(key)) continue;
        put(e, kinds[e.type] || (e.type === 'number' ? e.min || '1' : /\[a-z\]/.test(e.pattern) || e.dataset.codeTarget === 'field_key' ? 'f' + n
            : /code|key/i.test(key) || e.dataset.codeTarget ? 'T' + n : /password/.test(key) ? 'Qx9!zebra-lamp-' + n : /path|url/.test(key) ? '/catalog' : 'E2E ' + n));
    }
}"""
# What a person sees after pressing the button when nothing was sent: a message, or the first box the browser objects to.
SAID = """() => [...document.querySelectorAll('.form-error,.desk-toast')].filter(e => !e.hidden && e.getClientRects().length).map(e => e.textContent.trim())
    .concat([...document.querySelectorAll('#main form :invalid')].filter(e => e.tagName !== 'FIELDSET' && (e.getClientRects().length || e.classList.contains('lookup-value'))).map(e => e.name || e.id || e.type)).join(' / ')"""


@skipUnless(E2E_ENABLED, 'Browser E2E runs only with E2E=1 and requirements-e2e.txt installed')
@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class BrowserFlowTests(StaticLiveServerTestCase):
    host = '127.0.0.1'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        with patch('getpass.getpass', return_value=DEMO_PASSWORD), override_settings(DEBUG=True):
            call_command('setup_demo', stdout=open(os.devnull, 'w'))
        from .models import EnvironmentChoice
        if 'test_28_' not in self._testMethodName: EnvironmentChoice.objects.create()  # as an installation in use: the first choice has a test of its own
        self.problems = []
        self.context = self.browser.new_context(locale='ko-KR')
        self.context.set_default_timeout(15000)
        self.page = self.new_page(self.context)

    def tearDown(self):
        self.context.close()

    def _fixture_teardown(self):
        # Audit/comment tables are append-only and source documents keep identity through DB triggers. PostgreSQL
        # flushes with TRUNCATE (row triggers do not fire); SQLite flushes with
        # DELETE, so lift those triggers for the flush of this disposable test
        # database only and put the identical SQL back afterwards.
        if connection.vendor != 'sqlite':
            return super()._fixture_teardown()
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND (sql LIKE '%append only%' OR sql LIKE '%immutable source fields%' OR sql LIKE '%immutable custody record%')")
            triggers = cursor.fetchall()
            for name, _ in triggers:
                cursor.execute(f'DROP TRIGGER "{name}"')
        try:
            super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for _, sql in triggers:
                    cursor.execute(sql)

    # -- helpers ---------------------------------------------------------
    def new_page(self, context):
        page = context.new_page()
        page.on('pageerror', lambda e: self.problems.append(f'pageerror {page.url}: {e}'))
        page.on('console', lambda m: self.problems.append(f'console {page.url}: {m.text}')
                if m.type == 'error' and 'status of 403' not in m.text else None)
        page.on('response', lambda r: self.problems.append(f'http {r.status} {r.request.method} {r.url}')
                if r.status >= 500 else None)
        return page

    def url(self, path):
        return self.live_server_url + path

    def login(self, username, page=None):
        page = page or self.page
        page.context.clear_cookies()
        page.goto(self.url('/login/'))
        page.fill('input[name=username]', username)
        page.fill('input[name=password]', DEMO_PASSWORD)
        with page.expect_navigation():
            page.click('button[type=submit]')
        self.assertNotIn('/login/', page.url, f'{username} login failed')
        return page

    def submit(self, form_selector, page=None):
        """Submit a JS api-form and wait for the page to show the result: the same one brought up to date, or the next one."""
        page = page or self.page
        self.opened(form_selector, page)
        with self.saving(page):
            page.click(f'{form_selector} button[type=submit], {form_selector} button:not([type])')

    @contextmanager
    def saving(self, page=None):
        """What is saved in a dialog shows on the page without loading it again (ADR-093); other saves lead to a page."""
        page = page or self.page
        page.evaluate("document.documentElement.dataset.saving='1';document.addEventListener('desk-refreshed',()=>{delete document.documentElement.dataset.saving;},{once:true})")
        yield
        page.wait_for_selector('html:not([data-saving])')
        page.wait_for_load_state()

    def opened(self, selector, page=None):
        """The form with this selector, after opening the dialog it stands in."""
        page = page or self.page
        form = page.locator(selector).first
        ident = form.evaluate("e=>{const d=e.closest('dialog');return d&&!d.open?d.id:null}")
        if ident: page.locator(f'[data-dialog-open="{ident}"]').first.click()
        return form

    def assert_clean(self):
        self.assertEqual(self.problems, [], '\n'.join(self.problems))

    def assert_search_bars_aligned(self):
        forms = self.page.eval_on_selector_all('form.search-bar', MEASURE_SEARCH_BARS)
        self.assertTrue([f for f in forms if f['count'] > 1], f'search bar missing: {self.page.url}')
        self.assertEqual([f['uneven'] for f in forms if f['uneven']], [], self.page.url)

    def create_incident(self, title='E2E 접속 장애'):
        self.login('employee')
        self.page.goto(self.url('/portal/incidents/new'))
        self.page.fill('[name=title]', title)
        self.page.fill('[name=description]', '브라우저 E2E에서 접수한 장애입니다.')
        self.page.select_option('[name=impact]', index=2); self.page.select_option('[name=urgency]', index=1)  # nothing is chosen beforehand (G-34)
        with self.page.expect_navigation(url='**/portal/incidents/*-*'):  # generated create screen (ADR-017)
            self.page.click('main form[data-config-form] button.primary')
        match = UUID_PATH.search(self.page.url)
        self.assertIsNotNone(match, self.page.url)
        return match.group(0)[1:]

    def transition(self, user, incident_id, action, **fields):
        self.login(user)
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        self.act(action, **fields)

    def pick(self, scope, field, text=''):
        """Choose in a search field (ADR-090): type, wait for the answer, take the first candidate; returns its id."""
        select = scope.locator(f'select[data-lookup]:is([name={field}],[data-field={field}])')
        box = select.locator('xpath=preceding-sibling::span[1]')
        before = select.evaluate('e=>[...e.selectedOptions].map(o=>o.value)')
        with self.page.expect_response(lambda x: '/api/v1/lookups' in x.url and f'q={quote(text)}&' in x.url):
            box.locator('input').click()
            box.locator('input').fill(text)
        option = box.locator('[role=option][aria-selected=false]', has_text=text).first
        option.click()
        if box.locator('.lookup-panel').is_visible(): box.locator('input').press('Escape')
        chosen = select.evaluate('e=>[...e.selectedOptions].map(o=>o.value)')
        self.assertTrue(set(chosen) - set(before), chosen)
        return (set(chosen) - set(before)).pop()

    def act(self, action, **fields):
        """Run a generated screen action: a stage button with its dialog (ADR-064)."""
        form = self.opened(f'dialog[data-action={action}] form')
        for name, value in fields.items():
            field = form.locator(f'[name={name}]')
            field.select_option(value) if field.evaluate('e=>e.tagName') == 'SELECT' else field.fill(value)
        with self.saving():
            form.locator('button.primary').click()

    def command(self, key, selects=None, fills=None, picks=None):
        """Submit a generated screen command dialog ([data-command]), opening its side tab first when it sits in one."""
        choice = self.page.locator(f'[data-command={key}][data-choice]')
        if choice.count():  # "... 여부 (Y/N)" first, then the button that opens the confirm/cancel dialog (ADR-063)
            choice.locator('input[value=Y]').check()
            choice.locator('[data-dialog-open]').click()
        form = self.page.locator(f'[data-command={key}] form')
        panel = self.page.locator(f'[role=tabpanel]:has([data-command={key}])')
        if panel.count() and not form.is_visible():
            self.page.locator(f'#{panel.get_attribute("aria-labelledby")}').click()
        self.opened(f'[data-command={key}] form')
        for name, value in (selects or {}).items():
            form.locator(f'[name={name}]').select_option(**value)
        for name, value in (picks or {}).items(): self.pick(form, name, value)
        for name, value in (fills or {}).items():
            form.locator(f'[name={name}]').fill(value)
        with self.saving():
            form.locator('button:not([type=button])').click()

    # -- flows -----------------------------------------------------------
    def test_process_menu_status_board_and_layout_editor(self):
        self.create_incident('현황 E2E 장애')
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        with self.saving():
            self.page.click('.sidebar nav a:has-text("장애 현황")')
        board, card = self.page.locator('.status-board > details'), self.page.locator('.status-board a[href="?stage=RECEIVE"]')
        expect(card).to_be_hidden()  # the counts are folded, the list stands right below (ADR-117)
        expect(self.page.locator('table.list-cards tbody')).to_contain_text('현황 E2E 장애')
        board.locator('summary').click()
        expect(card).to_be_visible()
        with self.page.expect_navigation(url='**/work/incidents/open?stage=RECEIVE'): card.click()
        expect(self.page.locator('table.list-cards tbody')).to_contain_text('현황 E2E 장애')
        expect(card).to_be_visible()  # what this browser opened stays open
        for path in ('requests', 'problems', 'changes', 'change-tasks'):  # each screen for itself
            self.page.goto(self.url(f'/work/{path}/open'))
            expect(board).not_to_have_attribute('open', '')
            expect(board.locator('.metric-card').first).to_be_hidden()
            board.locator('summary').click()
            expect(board.locator('.metric-card').first).to_be_visible()
            for gone in ('월별 추이', '최근 등록'): expect(self.page.locator('main')).not_to_contain_text(gone)
        self.page.goto(self.url('/work/incidents/open'))
        board.locator('summary').click()
        self.page.reload()
        expect(card).to_be_hidden()  # and what it folded stays folded
        self.page.goto(self.url('/systems/asset'))
        figures = self.page.locator('.portlet-board details')
        expect(figures.locator('.metric-card').first).to_be_hidden()
        figures.locator('summary').click()
        expect(figures.locator('.portlet-metrics').first).to_contain_text('내 지급 자산')
        expect(figures.locator('.metric-card').first).to_be_visible()
        expect(self.page.locator('main')).not_to_contain_text('최근 등록 자산')
        self.login('orgadmin')
        self.page.goto(self.url('/console/menus'))
        self.page.click('button[aria-label="장애 관리 그룹 위로"]')
        form = self.page.locator('form', has=self.page.locator('[data-menu-editor]'))
        form.locator('[data-field=reason]').fill('장애 관리를 앞으로')
        with self.saving():
            form.locator('button[type=submit]').click()
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        self.assertEqual(self.page.locator('.sidebar nav .nav-label').all_inner_texts()[:3], ['할 일', '장애 관리', '서비스요청 관리'])
        self.assert_clean()

    def test_the_count_board_is_arranged_in_the_application_designer(self):  # ADR-117
        self.create_incident('건수판 E2E')
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps/INCIDENT'))
        editor, preview = self.page.locator('[data-board-editor]'), self.page.locator('[data-preview]')
        expect(preview.locator('[data-board-preview=line]')).to_contain_text('진행 중')
        editor.get_by_label('표시 보이기', exact=True).uncheck()
        editor.get_by_label('P5 보이기', exact=True).uncheck()
        editor.get_by_label('조치 대상 줄 위로', exact=True).click()
        editor.get_by_label('재처리 앞으로', exact=True).click()
        editor.locator('.app-editor-adder select').select_option('rework.YES')
        editor.locator('.app-editor-adder button').click()
        editor.get_by_label('SLA 초과 빼기', exact=True).click()
        editor.locator('[data-board=folded]').uncheck()
        expect(preview.locator('[data-board-preview=mark]')).to_have_count(0)
        expect(preview.locator('[data-board-preview=line]')).to_contain_text('재처리')
        self.page.fill('[data-field=reason]', '건수 현황 정리')
        with self.saving():
            self.page.get_by_role('button', name='앱 저장').click()
        expect(editor.get_by_label('표시 보이기', exact=True)).not_to_be_checked()
        self.login('agent')
        self.page.goto(self.url('/work/incidents/open'))
        board = self.page.locator('.status-board > details')
        expect(board.locator('.metric-card').first).to_be_visible()  # open, as the setting says
        self.assertEqual(board.locator('.panel-header h2').all_inner_texts(), ['단계별', '우선순위별', '조치 대상', 'SLA'])
        self.assertEqual([x.split('\n')[0] for x in board.locator('.portlet-metrics').nth(2).locator('.metric-card').all_inner_texts()], ['재처리', '담당자 미지정'])
        board.locator('summary').click()
        self.assertEqual(board.locator('.fold-line > span').evaluate_all("x => x.map(n => n.firstChild.textContent.trim())"), ['진행 중', '담당자 미지정', '재처리'])
        self.page.reload()
        expect(board.locator('.metric-card').first).to_be_hidden()  # what the person chose last wins
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps/INCIDENT'))
        editor.get_by_label('건수 현황을 기본값으로', exact=True).click()
        self.page.fill('[data-field=reason]', '기본값으로')
        with self.saving():
            self.page.get_by_role('button', name='앱 저장').click()
        self.assertEqual(self.page.locator('[data-json=layout]').input_value(), '{}')
        self.assert_clean()

    def test_an_operator_makes_a_count_with_an_own_condition(self):  # ADR-118
        from datetime import timedelta
        from django.utils import timezone
        from .models import Ticket
        self.create_incident('오래된 건 E2E'); self.create_incident('새 건 E2E')
        Ticket.objects.filter(title='오래된 건 E2E').update(created_at=timezone.now() - timedelta(days=4))
        self.login('orgadmin')
        self.page.goto(self.url('/console/objects/INCIDENT'))
        self.page.get_by_role('button', name='목록 등록').click()
        form = self.page.locator('dialog[open] form')
        form.locator('[data-field=name]').fill('등록 후 3일 지난 건')
        form.locator('[data-field=code]').fill('OLDER_THAN_3')
        form.locator('[data-field=reason]').fill('현황에 넣을 항목')
        form.locator('[data-condition-add]').click()
        rows = form.locator('[data-condition-row]')
        rows.nth(0).get_by_label('비교', exact=True).select_option(label='n일 이상 지남')
        rows.nth(0).get_by_label('등록 시각 값').fill('3')
        form.locator('[data-condition-add]').click()
        rows.nth(1).get_by_label('항목', exact=True).select_option('status')
        rows.nth(1).get_by_label('비교', exact=True).select_option(label='다음이 아님')
        rows.nth(1).locator('.condition-picks input').last.check()
        with self.saving():
            form.get_by_role('button', name='등록', exact=True).click()
        self.page.locator('#lists tr', has_text='OLDER_THAN_3').get_by_role('button', name='수정').click()
        again = self.page.locator('dialog[open] [data-condition-row]')
        expect(again).to_have_count(2)  # the saved condition opens in the same fields
        expect(again.nth(0).get_by_label('등록 시각 값')).to_have_value('3')
        self.page.goto(self.url('/console/apps/INCIDENT'))
        editor = self.page.locator('[data-board-editor]')
        expect(editor.get_by_label('등록 후 3일 지난 건 보이기', exact=True)).not_to_be_checked()
        editor.get_by_label('등록 후 3일 지난 건 보이기', exact=True).check()
        editor.locator('.app-editor-adder select').select_option('made.OLDER_THAN_3')
        editor.locator('.app-editor-adder button').click()
        self.page.fill('[data-field=reason]', '직접 만든 항목 넣기')
        with self.saving():
            self.page.get_by_role('button', name='앱 저장').click()
        expect(editor.get_by_label('등록 후 3일 지난 건 보이기', exact=True)).to_be_checked()
        self.login('manager')
        self.page.goto(self.url('/work/incidents/open'))
        board = self.page.locator('.status-board > details')
        expect(board.locator('.fold-line')).to_contain_text('등록 후 3일 지난 건 1')
        board.locator('summary').click()
        board.locator('.metric-card', has_text='등록 후 3일 지난 건').click()
        expect(self.page.locator('main')).to_contain_text('오래된 건 E2E')
        expect(self.page.locator('main')).not_to_contain_text('새 건 E2E')
        self.assert_clean()

    def test_folded_side_menu(self):  # ADR-114
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        toggle, menu = self.page.locator('.sidebar-toggle'), self.page.locator('#primary-navigation')
        expect(menu.locator('.portal-link')).to_have_count(0)
        button, line = toggle.bounding_box(), menu.bounding_box()
        self.assertLessEqual(button['width'], 28)
        self.assertLess(line['x'] + line['width'] - button['x'] - button['width'], 16)  # at the right end
        expect(toggle.locator('.to-fold')).to_be_visible(); expect(toggle.locator('.to-open')).to_be_hidden()  # « folds, ☰ opens
        toggle.click()
        expect(toggle.locator('.to-open')).to_be_visible(); expect(toggle.locator('.to-fold')).to_be_hidden()
        self.assertEqual(round(menu.bounding_box()['width']), 52)
        heads = menu.locator('.nav-group-toggle')
        for i in range(heads.count()):
            icon, box = heads.nth(i).locator('.nav-icon').bounding_box(), heads.nth(i).bounding_box()
            self.assertLessEqual(abs(icon['x'] + icon['width'] / 2 - box['x'] - box['width'] / 2), 1)
        group = menu.locator('.nav-group', has_text='장애 관리')
        head, links = group.locator('.nav-group-toggle'), group.locator('.nav-group-links')
        # mouse: the name with the links below it, gone when the mouse leaves
        expect(links).to_be_hidden()
        head.hover()
        expect(links.locator('.nav-rail-title')).to_have_text('장애 관리')
        expect(links.locator('.nav-rail-title')).to_be_visible()
        links.locator('a', has_text='장애 관리 목록').hover()
        self.page.wait_for_timeout(400)
        expect(links).to_be_visible()
        self.page.mouse.move(900, 600)
        expect(links).to_be_hidden()
        # keyboard: arrows between the icons, Enter opens, Esc comes back to the icon
        heads.first.focus()
        self.page.keyboard.press('ArrowDown'); self.page.keyboard.press('ArrowDown')
        expect(head).to_be_focused()
        self.page.keyboard.press('Enter')
        expect(links.locator('a').first).to_be_focused()
        self.assertEqual(head.get_attribute('aria-expanded'), 'true')
        self.page.keyboard.press('Escape')
        expect(links).to_be_hidden()
        expect(head).to_be_focused()
        # a click keeps it open; a link opens its screen, where the menu is still folded and the group marked
        head.click()
        with self.page.expect_navigation(url='**/work/incidents/open'): links.locator('a', has_text='장애 현황').click()
        self.assertEqual(round(menu.bounding_box()['width']), 52)
        expect(group.locator('a[aria-current=page]')).to_have_count(1)
        # the last group of a low window stays inside it
        self.page.set_viewport_size({'width': 1200, 'height': 480})
        last = menu.locator('nav .nav-group').last
        last.locator('.nav-group-toggle').click()
        box = last.locator('.nav-group-links').bounding_box()
        self.assertLessEqual(box['y'] + box['height'], 480)
        self.page.mouse.click(900, 300)
        expect(last.locator('.nav-group-links')).to_be_hidden()
        toggle.click()
        expect(links).to_be_visible()
        self.assertEqual(round(menu.bounding_box()['width']), 256)
        # narrow window: the menu of the top bar, never the icons
        toggle.click()
        self.page.set_viewport_size({'width': 390, 'height': 800})
        expect(toggle).to_be_hidden()
        self.page.locator('.shell-menu-toggle').click()
        expect(links.locator('a').first).to_be_visible()
        search = self.page.locator('.top-search input')
        self.assertLess(self.page.locator('.shell-title').bounding_box()['x'], self.page.locator('.account').bounding_box()['x'])
        self.assertLessEqual(search.bounding_box()['x'] + search.bounding_box()['width'], 390)
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.page.keyboard.press('Escape')
        self.page.set_viewport_size({'width': 1280, 'height': 720})
        # the console folds the same way
        self.login('orgadmin')
        self.page.goto(self.url('/console'))
        self.assertEqual(round(menu.bounding_box()['width']), 52)
        console = menu.locator('.nav-group', has_text='업무 구성')
        console.locator('.nav-group-toggle').hover()
        with self.page.expect_navigation(url='**/console/menus'): console.locator('a', has_text='메뉴 구성').click()
        self.assert_clean()

    def test_every_icon_of_the_folded_menu_opens_its_group(self):
        """Groups closed in the open menu ([모두 접기] or their heading) did not open beside their icon. Every icon of every menu,
        with mouse, click and keyboard, in the window sizes of a laptop."""
        menu, toggle = self.page.locator('#primary-navigation'), self.page.locator('.sidebar-toggle')
        heads = menu.locator('.nav-group-toggle')
        def opened(i, name):
            box = heads.nth(i).locator('xpath=..').locator('.nav-group-links')
            expect(box.locator('.nav-rail-title'), name).to_be_visible(); expect(box.locator('a').first, name).to_be_visible()
            place, window = box.bounding_box(), self.page.viewport_size
            self.assertGreaterEqual(place['y'], 48, name); self.assertLessEqual(place['y'] + place['height'], window['height'], name)
            expect(menu.locator('.nav-group-links:visible'), name).to_have_count(1)
            return box
        def every_icon(path):
            self.assertGreater(heads.count(), 1, path)
            for i in range(heads.count()):
                name = f"{path} {self.page.viewport_size['width']} {heads.nth(i).locator('.nav-group-title').text_content()}"
                heads.nth(i).hover(); box = opened(i, name)
                self.page.mouse.move(900, 500); expect(box, name).to_be_hidden()
                heads.nth(i).click(); opened(i, name); self.page.mouse.click(900, 500); expect(box, name).to_be_hidden()
                heads.nth(i).focus(); self.page.keyboard.press('Enter'); opened(i, name)
                expect(box.locator('a').first, name).to_be_focused()
                self.page.keyboard.press('Escape'); expect(box, name).to_be_hidden()
        for user, path in (('manager', '/systems/service'), ('manager', '/systems/asset'), ('manager', '/systems/resource'), ('orgadmin', '/console')):
            self.login(user)
            self.page.goto(self.url(path))
            self.page.locator('[data-nav-all=collapse]').click()
            toggle.click()
            every_icon(path)
            for width, height in ((1536, 730), (1366, 620), (1100, 560)):  # and on pages that start with the icons
                self.page.set_viewport_size({'width': width, 'height': height}); self.page.reload()
                every_icon(path)
            toggle.click()  # in the open menu the groups are still closed, except the one of this page, and open on their heading
            shown = menu.locator('.nav-group:has(a[aria-current=page])').count()
            expect(menu.locator('.nav-group-links:visible')).to_have_count(shown)
            heads.last.click()
            expect(menu.locator('.nav-group-links:visible')).to_have_count(shown + 1)
        self.assert_clean()

    def test_folded_side_menu_by_touch(self):
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        self.page.locator('.sidebar-toggle').click()
        state = self.context.storage_state()
        touch = self.browser.new_context(locale='ko-KR', has_touch=True, viewport={'width': 1024, 'height': 768}, storage_state=state)
        try:
            page = self.new_page(touch)
            page.goto(self.url('/catalog'))
            group = page.locator('.nav-group', has_text='장애 관리')
            group.locator('.nav-group-toggle').tap()
            page.wait_for_timeout(400)
            expect(group.locator('.nav-group-links')).to_be_visible()
            group.locator('.nav-group-toggle').tap()
            expect(group.locator('.nav-group-links')).to_be_hidden()
            group.locator('.nav-group-toggle').tap()
            with page.expect_navigation(url='**/work/incidents'): group.locator('a', has_text='장애 관리 목록').tap()
        finally: touch.close()
        self.assert_clean()

    def test_menu_icon_and_home_row_settings(self):
        self.login('orgadmin')
        self.page.goto(self.url('/console/menus'))
        self.page.locator('.menu-icon-button').nth(2).click()
        self.page.locator('#menu-icon-picker').get_by_role('button', name='보안', exact=True).click()
        expect(self.page.locator('#menu-icon-picker')).to_be_hidden()
        expect(self.page.locator('.menu-icon-button').nth(2)).to_be_focused()
        form = self.page.locator('form', has=self.page.locator('[data-menu-editor]'))
        form.locator('button[type=submit]').click()  # no reason yet: nothing is sent
        expect(form.locator('xpath=..').locator('h2').first).to_contain_text('기본 구성')
        form.locator('[data-field=reason]').fill('아이콘 바꾸기')
        with self.saving(): form.locator('button[type=submit]').click()
        expect(self.page.locator('.menu-icon-button').nth(2)).to_have_attribute('title', '아이콘: 보안')
        self.page.get_by_role('button', name='바꾸기', exact=True).click()
        home = self.page.locator('#menu-home-edit')
        home.get_by_label('보이기').check()
        home.locator('[data-field=reason]').fill('홈 줄 보이기')
        with self.saving(): home.get_by_role('button', name='저장').click()
        expect(self.page.locator('#menu-home-link h2').first).to_have_text('통합 홈 줄 · 보임')
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        from .menu_icons import ICONS
        self.assertEqual(self.page.locator('.nav-group', has_text='장애 관리').locator('.nav-icon path').get_attribute('d'), ICONS['security'][1])
        with self.page.expect_navigation(): self.page.locator('.sidebar .portal-link').click()
        self.assertEqual(self.page.url, self.url('/'))
        self.assert_clean()

    def test_menu_entries_and_groups_are_hidden_and_shown_again(self):  # ADR-119
        def save(reason):
            form = self.page.locator('form', has=self.page.locator('[data-menu-editor]'))
            form.locator('[data-field=reason]').fill(reason)
            with self.saving(): form.locator('button[type=submit]').click()
        def titles(): return [x.strip() for x in self.page.locator('.sidebar nav .nav-group-title').all_text_contents()]
        self.login('orgadmin')
        self.page.goto(self.url('/console/menus'))
        self.page.locator('button[aria-label="장애 현황 메뉴 숨기기"]').click()
        expect(self.page.locator('button[aria-label="장애 현황 메뉴 보이기"]')).to_be_focused()
        self.page.locator('button[aria-label="문제 관리 그룹 숨기기"]').click()
        self.page.locator('button[aria-label="지식 · FAQ 메뉴 숨기기"]').click()  # the only entry of its group
        save('쓰지 않는 메뉴 숨기기')
        section = self.page.locator('[data-menu-group="문제 관리"]')
        expect(section).to_have_class(re.compile('menu-hidden'))  # still here, greyed, with its entries
        expect(section.locator('.app-editor-section-head .badge')).to_have_text('숨김')
        expect(section.locator('tbody tr')).to_have_count(3)
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        shown = titles()
        self.assertIn('장애 관리', shown); self.assertNotIn('문제 관리', shown); self.assertNotIn('지식 관리', shown)
        group = self.page.locator('.sidebar .nav-group', has_text='장애 관리')
        expect(group.locator('a', has_text='장애 관리 목록')).to_have_count(1)
        expect(group.locator('a', has_text='장애 현황')).to_have_count(0)
        self.page.locator('.sidebar-toggle').click()  # folded: no icon for them either
        expect(self.page.locator('.sidebar nav .nav-group-toggle')).to_have_count(len(shown))
        group.locator('.nav-group-toggle').hover()
        expect(group.locator('a', has_text='장애 관리 목록')).to_be_visible()
        expect(group.locator('a', has_text='장애 현황')).to_have_count(0)
        self.page.locator('.sidebar-toggle').click()
        self.page.goto(self.url('/work/problems'))  # hidden, not forbidden
        expect(self.page.locator('main h1')).to_be_visible()
        self.login('orgadmin')
        self.page.goto(self.url('/console/menus'))
        for name in ('장애 현황 메뉴', '문제 관리 그룹', '지식 · FAQ 메뉴'): self.page.locator(f'button[aria-label="{name} 보이기"]').click()
        save('다시 보이기')
        expect(self.page.locator('.menu-hidden')).to_have_count(0)
        self.login('manager')
        self.page.goto(self.url('/catalog'))
        self.assertIn('문제 관리', titles()); self.assertIn('지식 관리', titles())
        expect(group.locator('a', has_text='장애 현황')).to_have_count(1)
        self.assert_clean()

    def test_delegation_is_set_from_the_profile(self):  # ADR-120
        """[대결 설정] and [내 계정 보안] in the dialog behind the own name; one delegate for everything, another for a process."""
        from desk.models import Delegation, Person, SystemProperty, Ticket
        from django.utils import timezone
        def shot(name):
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], f'delegation-{name}.png'))
        employee = Person.objects.get(user__username='employee')
        version = str(__import__('desk.models', fromlist=['CatalogVersion']).CatalogVersion.objects.filter(item__code='LAPTOP').latest('version').id)
        asked = services.execute(employee, 'req_create', {'catalog_version_id': version, 'values': {'reason': 'E2E 대결', 'device': '일반 업무용'}}, uuid.uuid4().hex, uuid.uuid4())[0]['id']
        self.login('manager')
        name, mark, profile, window = self.page.locator('.account-name'), self.page.locator('.away-badge'), self.page.locator('#self-profile-dialog'), self.page.locator('#delegation')
        expect(self.page.locator('.topbar a', has_text='내 계정 보안')).to_have_count(0)
        expect(mark).to_be_hidden()
        name.click()
        block = lambda title: profile.locator('.profile-block', has=self.page.locator('h3', has_text=title))
        place = lambda title: block(title).bounding_box()
        expect(profile.locator('h2')).to_have_text('사용자 정보')
        expect(block('대결')).to_contain_text('내 대결자없음')
        self.assertEqual(place('기본 정보')['y'], place('연락처')['y'])  # two columns
        self.assertGreater(place('연락처')['x'], place('기본 정보')['x'])
        shot('profile')
        profile.locator('a', has_text='대결 설정').click()
        expect(window).to_be_visible(); expect(profile).to_be_hidden()
        expect(window).to_contain_text('등록한 대결이 없습니다.')
        press = window.locator('button.primary')
        press.click()  # no end and no reason: the browser asks for them
        self.assertEqual(Delegation.objects.count(), 0)
        expect(window.locator('[data-field=ends_at]')).to_be_focused()
        window.locator('[data-field=ends_at]').fill((timezone.localtime() + timedelta(days=3)).strftime('%Y-%m-%dT%H:%M'))
        window.locator('[data-field=reason]').fill('휴가')
        press.click()
        expect(window.locator('form > .form-error').last).to_contain_text('대결자를 고르거나')
        self.problems.clear()  # the browser reports the refusal just asked for
        self.pick(window, 'delegate_id', 'agent')
        expect(window.locator('.delegation-processes .form-row')).to_be_hidden()  # folded until it is asked for
        window.locator('summary', has_text='프로세스별로 다르게 지정').click()
        box = window.locator('label', has_text='변경').locator('.lookup input')
        with self.page.expect_response(lambda x: '/api/v1/lookups' in x.url and 'q=orgadmin' in x.url): box.fill('orgadmin')
        window.locator('label', has_text='변경').locator('[role=option]').first.click()
        shot('window')
        with self.saving(): press.click()
        self.assertEqual(sorted(Delegation.objects.values_list('process', 'delegate__user__username')), [('', 'agent'), ('CHANGE', 'orgadmin')])
        expect(self.page.locator('.desk-toast')).to_contain_text('대결을 등록했습니다.')
        expect(mark).to_be_visible()
        shot('mark')
        mark.click()
        expect(window.locator('.delegation-list li')).to_have_count(2)
        window.locator('button[aria-label="변경 대결 종료"]').click()
        with self.saving(): self.page.locator('.confirm-dialog button.primary').click()
        self.assertEqual(Delegation.objects.filter(active=True).count(), 1)
        name.click()
        expect(profile).to_contain_text('내 대결자')
        with self.page.expect_navigation(): profile.locator('a', has_text='내 계정 보안').click()
        expect(self.page.locator('main h1')).to_have_text('내 계정 보안')
        # the delegate finds the approval of the manager and decides
        self.login('agent')
        self.page.goto(self.url('/tasks/approvals'))
        expect(self.page.locator(f'main a[href*="{asked}"]')).not_to_have_count(0)
        self.page.locator(f'main a[href*="{asked}"]').first.click()
        self.page.wait_for_load_state()
        self.act('APPROVE', reason='대신 확인')
        self.assertEqual(Ticket.objects.get(id=asked).status, 'APPROVED')
        expect(self.page.locator('main')).to_contain_text('[대결: 원 승인자')
        shot('decided')
        # the button on the lists: off until the company switches it on; it opens the window at its process
        self.page.goto(self.url('/work/incidents'))
        expect(self.page.locator('main a', has_text='부재 · 대결 설정')).to_have_count(0)
        self.login('orgadmin')
        self.set_policy('delegation', own='ON', list_button='SHOW')  # C-08, applied at once
        expect(self.page.locator('#policy-current')).to_contain_text('사용')
        shot('policy')
        self.login('agent')
        self.page.goto(self.url('/work/incidents'))
        self.page.locator('main a', has_text='부재 · 대결 설정').click()
        expect(window.locator('.delegation-processes .form-row')).to_be_visible()
        expect(window).to_contain_text('내가 대신하는 사람')
        window.locator('[data-dialog-close]').click()
        expect(window).to_have_count(0)
        # a phone: the first letter of the name opens the same dialog
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.login('manager')
        self.page.locator('.account .avatar').click()
        expect(block('연락처')).to_be_visible()
        self.assertEqual(place('기본 정보')['x'], place('연락처')['x'])  # one column
        self.assertTrue(profile.evaluate('e=>e.scrollWidth<=e.clientWidth'))
        profile.locator('a', has_text='대결 설정').click()
        expect(window).to_be_visible()
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        shot('phone')
        self.page.keyboard.press('Escape')
        expect(window).to_have_count(0)
        expect(mark).to_be_visible()
        shot('phone-top')
        self.assert_clean()

    def set_policy(self, key, **given):
        """[값 바꾸기] and [적용] of a policy that needs nobody else."""
        self.page.goto(self.url(f'/console/policies/{key}'))
        form = self.opened('#policy-draft')
        for name, value in given.items(): form.locator(f'[data-value={name}]').select_option(value)
        form.locator('[data-field=reason]').fill('E2E')
        with self.saving(): form.locator('button.primary').click()
        form = self.opened('#policy-submit')
        with self.saving(): form.locator('button.primary').click()
        expect(self.page.locator('#policy-history')).to_contain_text('E2E')

    def test_an_administrator_registers_a_delegation_and_the_notice(self):  # ADR-121
        """The tab 대결 of a person, the notice about processes a delegate cannot open, and what the person sees of it."""
        from desk.models import Delegation, Person
        from django.utils import timezone
        def shot(name):
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], f'delegation-{name}.png'))
        manager = Person.objects.get(user__username='manager')
        url = self.url(f'/console/users/{manager.id}?tab=delegation')
        self.login('agent')
        self.assertEqual(self.page.goto(url).status, 403)
        self.problems.clear()
        self.login('orgadmin')
        self.page.goto(self.url(f'/console/users/{manager.id}'))
        self.page.locator('main nav a, main [role=tab]', has_text='대결').first.click()
        expect(self.page.locator('main')).to_contain_text('등록한 대결이 없습니다.')
        self.page.locator('[data-dialog-open="user-delegation"]').click()
        window = self.page.locator('dialog#user-delegation'); notice = window.locator('[data-delegation-notice]')
        press = window.locator('button.primary')
        press.click()
        expect(window.locator('[data-field=ends_at]')).to_be_focused()  # the end and the reason are required
        self.assertEqual(Delegation.objects.count(), 0)
        expect(notice).to_be_hidden()
        self.pick(window, 'delegate_id', 'employee')
        expect(notice).to_contain_text('변경'); expect(notice).to_contain_text('볼 권한이 없어')
        shot('notice')
        window.locator('summary', has_text='프로세스별로 다르게 지정').click()
        def choose(process, who):
            box = window.locator('.delegation-processes label', has_text=process).first
            with self.page.expect_response(lambda x: '/api/v1/lookups' in x.url and f'q={who}' in x.url): box.locator('.lookup input').fill(who)
            box.locator('[role=option]').first.click()
        choose('변경', 'agent')
        expect(notice).not_to_contain_text(re.compile('변경(,| 화면)'))
        choose('장애', 'employee')  # named for that process, still without the right
        expect(window.locator('.delegation-processes label', has_text='장애').locator('.delegation-closed')).to_contain_text('장애 화면을 볼 권한이 없어')
        expect(window.locator('.delegation-processes .delegation-closed:visible')).to_have_count(1)
        shot('notice-process')
        window.locator('[data-field=ends_at]').fill((timezone.localtime() + timedelta(days=3)).strftime('%Y-%m-%dT%H:%M'))
        window.locator('[data-field=reason]').fill('갑작스러운 부재')
        with self.saving(): press.click()  # it informs and does not refuse
        self.assertEqual(Delegation.objects.filter(person=manager, created_by__user__username='orgadmin').count(), 3)
        expect(self.page.locator('.delegation-list li')).to_have_count(3)
        expect(self.page.locator('.delegation-list')).to_contain_text('등록한 사람')
        expect(self.page.locator(".delegation-list li").first).not_to_contain_text("변경,")
        expect(self.page.locator('.delegation-closed').first).to_contain_text('볼 권한 없음')
        shot('admin')
        self.page.locator('button[aria-label="장애 대결 종료"]').click()
        with self.saving(): self.page.locator('.confirm-dialog button.primary').click()
        expect(self.page.locator('.delegation-list li')).to_have_count(2)
        self.login('manager')
        self.page.goto(self.url('/notifications'))
        expect(self.page.locator('main')).to_contain_text('대결을 대신 등록했습니다')
        self.page.goto(self.url('/'))
        self.page.locator('.away-badge').click()
        expect(self.page.locator('#delegation')).to_contain_text('등록한 사람')
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        shot('own')
        self.assert_clean()

    def test_own_phone_numbers_are_changed_from_the_profile(self):
        """ADR-122: name > 전화번호 수정; a wrong number stays in the window; the company can switch it off; a manager sees both numbers."""
        from desk.models import SystemProperty, UserProfile
        def shot(name):
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], f'phones-{name}.png'))
        profile, window = self.page.locator('#self-profile-dialog'), self.page.locator('dialog[open]', has_text='전화번호 수정')
        self.login('employee')
        mine = UserProfile.objects.filter(person__user__username='employee')
        self.page.locator('.account [data-profile-open]').first.click()
        profile.locator('a', has_text='전화번호 수정').click()
        expect(profile).not_to_be_visible()
        window.locator('[name=mobile_phone]').fill('02-123-4567')
        window.locator('button[type=submit]').click()
        expect(window.locator('.form-error')).to_contain_text('유선 번호는 사무실 전화에')
        self.problems.clear()  # the browser reports the refusal just asked for
        window.locator('[name=mobile_phone]').fill('010-1234-5678')
        window.locator('[name=office_phone]').fill('02-123-4567 내선 12')
        shot('window')
        with self.saving(): window.locator('button[type=submit]').click()
        expect(window).to_have_count(0)
        self.assertEqual(list(mine.values_list('mobile_phone', 'office_phone')), [('010-1234-5678', '02-123-4567 내선 12')])
        self.page.locator('.account [data-profile-open]').first.click()
        expect(profile).to_contain_text('휴대전화'); expect(profile).to_contain_text('0***78')
        shot('profile')
        self.page.keyboard.press('Escape')
        self.login('orgadmin')
        self.page.goto(self.url(f'/console/users/{mine.get().person_id}?tab=history'))
        expect(self.page.locator('main')).to_contain_text('사용자 정보 변경: 휴대전화, 사무실 전화')
        self.page.goto(self.url(f'/console/users/{mine.get().person_id}?tab=profile&reveal=1'))
        edit = self.page.locator('dialog[open]')
        expect(edit.locator('[name=mobile_phone]')).to_have_value('010-1234-5678')
        edit.locator('[name=office_phone]').fill('02-999-0000')
        edit.locator('[name=reason]').fill('자리 이동')
        shot('manager')
        with self.saving(): edit.locator('button.primary').click()
        self.assertEqual(mine.get().office_phone, '02-999-0000')
        self.page.goto(self.url('/console/users'))
        self.page.locator('a[data-dialog-page=user-new]').click()
        new = self.page.locator('dialog[open]')
        for name, value in dict(username='phone-new', full_name='새 사람', mobile_phone='010-2222-3333', office_phone='1234', reason='입사').items(): new.locator(f'[name={name}]').fill(value)
        with self.saving(): new.locator('button.primary').click()
        self.assertEqual(UserProfile.objects.get(person__user__username='phone-new').mobile_phone, '010-2222-3333')
        self.page.goto(self.url('/console/properties'))
        self.page.locator('[data-property-edit="profile.own_contacts"]').click()
        self.page.locator('#property-edit [name=boolean]').select_option('false')
        self.page.locator('#property-edit [name=reason]').fill('인사 시스템 기준')
        with self.saving(): self.page.locator('#property-edit button[type=submit]').click()
        self.assertTrue(SystemProperty.objects.filter(key='profile.own_contacts').exists())
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.login('employee')
        self.page.locator('.account .avatar').click()
        expect(profile).to_contain_text('사무실 전화')
        expect(profile.locator('a', has_text='전화번호 수정')).not_to_be_visible()
        self.page.goto(self.url('/account/contacts'))
        expect(self.page.locator('dialog[open]')).to_contain_text('본인이 전화번호를 수정할 수 없습니다')
        expect(self.page.locator('dialog[open] input')).to_have_count(0)
        self.page.set_viewport_size({'width': 1280, 'height': 720})
        self.login('orgadmin')
        self.page.goto(self.url('/console/properties'))
        self.page.locator('[data-property-edit="profile.own_contacts"]').click()
        self.page.locator('#property-edit [name=boolean]').select_option('true')
        self.page.locator('#property-edit [name=reason]').fill('다시 허용')
        with self.saving(): self.page.locator('#property-edit button[type=submit]').click()
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.login('employee')
        self.page.locator('.account .avatar').click()
        profile.locator('a', has_text='전화번호 수정').click()
        expect(window.locator('[name=office_phone]')).to_have_value('02-999-0000')
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        window.locator('[data-dialog-close]').click()
        expect(window).to_have_count(0)
        self.assert_clean()

    def test_01_login_rejects_wrong_password_and_accepts_demo_account(self):
        self.page.goto(self.url('/login/'))
        self.page.fill('input[name=username]', 'employee')
        self.page.fill('input[name=password]', 'wrong-password')
        self.page.click('button[type=submit]')
        self.page.wait_for_load_state()
        self.assertIn('/login/', self.page.url)
        self.login('employee')
        expect(self.page.locator('body')).to_contain_text('Studio 데모 조직')
        self.assert_clean()

    def test_02_incident_lifecycle_across_four_roles(self):
        incident_id = self.create_incident()
        expect(self.page.locator('main')).to_contain_text('E2E 접속 장애')
        self.login('manager')
        mine = self.page.locator(f'main a[href*="{incident_id}"]')
        self.page.goto(self.url('/tasks/work'))
        expect(mine).not_to_have_count(0)  # nobody has taken it yet: it waits with the people who receive for its group
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        from desk.models import Membership
        member = Membership.objects.filter(person__user__username='agent', group__active=True).order_by('-group__triage').first()
        self.page.click('[data-dialog-open=stage-START]')  # [접수]: a manager appoints the person
        self.page.select_option('dialog[data-action=START] [name=assignee_id]', str(member.person_id))
        with self.saving(): self.page.click('dialog[data-action=START] button.primary')
        expect(self.page.locator('.page-heading .badge')).to_have_text('처리')
        self.page.goto(self.url('/tasks/work'))
        expect(mine).to_have_count(0)  # received and handed over: off the receiver's list, on the appointed person's
        self.login('agent')
        self.page.goto(self.url('/tasks/work'))
        expect(mine).not_to_have_count(0)
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        self.page.locator('dialog:has(.knowledge-query)').evaluate('dialog => dialog.showModal()')
        self.assert_search_bars_aligned()
        self.page.locator('dialog[open] [data-dialog-close]').first.click()
        self.transition('agent', incident_id, 'RESOLVE', resolution='네트워크 장비 재시작으로 복구했습니다.')
        expect(self.page.locator('.page-heading .badge')).to_have_text('종료')  # 처리완료 completes 종료 as well
        self.login('employee')
        self.page.goto(self.url(f'/portal/incidents/{incident_id}'))
        self.act('REOPEN', reason='같은 현상이 다시 발생합니다.')
        expect(self.page.locator('.page-heading .badge')).to_have_text('처리')
        self.assert_clean()

    def test_02b_groups_from_creation_to_deletion(self):
        """조직·권한 > 그룹 (ADR-069): add, member, receive to its queue, deactivate, delete with a handover."""
        from desk.models import Group, Ticket
        incident_id = self.create_incident()
        self.login('orgadmin')
        def confirm(dialog, **fields):
            for name, value in {'reason': 'E2E 시험', **fields}.items():
                field = self.page.locator(f'{dialog} [name={name}]')
                (field.select_option if name.endswith('_id') else field.fill)(value)
            with self.saving(): self.page.click(f'{dialog} button.primary')
        for name in ('E2E 서버팀', 'E2E 네트워크팀'):
            self.page.goto(self.url('/console/groups/new'))
            self.page.fill('#group-create [name=name]', name)
            self.page.select_option('#group-create [name=role_key]', 'AGENT')
            confirm('#group-create')
        self.page.click('[data-dialog-open=group-add]')
        self.page.locator('#group-add label', has_text='agent').first.locator('input').check()
        confirm('#group-add')
        expect(self.page.locator('main')).to_contain_text('담당자 1명')
        team, taker = Group.objects.get(name='E2E 네트워크팀'), Group.objects.get(name='E2E 서버팀')
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        self.page.click('[data-dialog-open=stage-START]')
        dialog = self.page.locator('dialog[data-action=START]')
        dialog.locator('[name=group_id]').select_option(str(team.id))
        expect(dialog.locator('[name=assignee_id] option:not([hidden])')).to_have_count(2)  # the queue, and its one member
        dialog.locator('[name=assignee_id]').select_option('')
        with self.saving(): dialog.locator('button.primary').click()
        self.assertEqual((Ticket.objects.get(id=incident_id).group_id, Ticket.objects.get(id=incident_id).assignee_id), (team.id, None))
        self.login('orgadmin')
        self.page.goto(self.url(f'/console/groups/{team.id}'))
        self.page.click('[data-dialog-open=group-active]')
        confirm('#group-active')
        expect(self.page.locator('main')).to_contain_text('비활성')
        self.page.click('[data-dialog-open=group-delete]')
        confirm('#group-delete', successor_id=str(taker.id))
        expect(self.page).to_have_url(self.url('/console/groups'))
        expect(self.page.locator('main')).not_to_contain_text('E2E 네트워크팀')
        self.assertEqual(Ticket.objects.get(id=incident_id).group_id, taker.id)
        self.assert_clean()

    def test_02c_role_assignment_with_search_and_password_dialog(self):
        """조직·권한 > 역할 (ADR-088): search and add, take back, bulk file; the identity check keeps what was typed (ADR-089, ADR-094)."""
        from desk.models import Person, RoleGrant
        self.login('orgadmin')
        held = lambda role: set(RoleGrant.objects.filter(role=role).values_list('person__user__username', flat=True))
        self.page.goto(self.url('/console/access?tab=roles&selected=LICENSE_MANAGER'))
        self.assert_search_bars_aligned()
        self.page.click('[data-dialog-open=role-give]')
        dialog = self.page.locator('#role-give')
        for name in ('employee', 'buyer'):  # the first choice stays while the search changes
            dialog.locator('[data-picker-query]').fill(name)
            expect(dialog.locator('[data-picker-results]')).to_contain_text(name)
            expect(dialog.locator('[data-picker-results] label')).to_have_count(1)
            dialog.locator('[data-picker-results] input').check()
        expect(dialog.locator('[data-picker-total]')).to_have_text('2')
        expect(dialog.locator('[data-give-count]')).to_have_text('2명이 이 역할을 받습니다.')
        dialog.locator('[name=reason]').fill('E2E 시험')
        # with the policy on, the dialog asks, refuses a wrong password and then sends the same request
        from desk.test_policies import in_force
        from desk.test_role_members import POLICY
        admin = Person.objects.get(user__username='orgadmin')
        in_force(admin.organization, admin, 'common.identity_check', **POLICY)
        dialog.locator('button.primary').click()
        again = self.page.locator('.reauth-dialog')
        expect(again).to_contain_text('확인한 뒤 10분 동안은 다시 묻지 않습니다')
        again.locator('[name=current_password]').fill('wrong')
        again.locator('button.primary').click()
        expect(again.locator('.form-error')).to_contain_text('현재 비밀번호')
        self.assertEqual(held('LICENSE_MANAGER') & {'employee', 'buyer'}, set())
        again.locator('[name=current_password]').fill(DEMO_PASSWORD)
        with self.saving(): again.locator('button.primary').click()
        self.assertLessEqual({'employee', 'buyer'}, held('LICENSE_MANAGER'))
        self.problems = [p for p in self.problems if '403' not in p and '422' not in p]  # the two refusals above
        row = self.page.locator('tr', has_text='employee')
        row.locator('.row-revoke').click()
        self.page.fill('#role-remove-people [name=reason]', 'E2E 시험')
        with self.saving(): self.page.click('#role-remove-people button.primary')
        self.assertNotIn('employee', held('LICENSE_MANAGER'))
        self.page.goto(self.url('/console/access?tab=bulk'))
        self.page.set_input_files('[data-bulk-file]', dict(name='roles.csv', mimeType='text/csv', buffer='로그인 ID,역할,구분\r\nemployee,라이선스 관리자,배정\r\nbuyer,LICENSE_MANAGER,회수\r\n'.encode('cp949')))
        expect(self.page.locator('[data-bulk-summary]')).to_contain_text('배정 1건 · 회수 1건')
        self.page.fill('[data-role-bulk] [name=reason]', 'E2E 시험')
        with self.saving(): self.page.click('[data-role-bulk] form button.primary')
        self.assertEqual(held('LICENSE_MANAGER') & {'employee', 'buyer'}, {'employee'})
        self.page.goto(self.url(f"/console/users/{Person.objects.get(user__username='employee').id}?tab=roles"))
        self.page.click('[data-dialog-open=person-add-roles]')
        self.page.fill('#person-add-roles [data-option-filter]', '재고')
        self.page.locator('#person-add-roles label:visible', has_text='재고 관리자').locator('input').check()
        self.page.fill('#person-add-roles [name=reason]', 'E2E 시험')
        with self.saving(): self.page.click('#person-add-roles button.primary')
        self.assertIn('employee', held('STOCK_MANAGER'))
        self.page.goto(self.url('/console/access?tab=roles&selected=LICENSE_MANAGER'))
        self.page.click('[data-dialog-open=role-copy]')
        self.page.select_option('#role-copy [data-field=target_key]', 'KNOWLEDGE_REVIEWER')
        expect(self.page.locator('[data-copy-result]')).to_contain_text('명에게 새로 배정합니다')
        self.page.fill('#role-copy [name=reason]', 'E2E 시험')
        with self.saving(): self.page.click('#role-copy button.primary')
        self.assertEqual(held('KNOWLEDGE_REVIEWER') & held('LICENSE_MANAGER'), held('LICENSE_MANAGER'))
        self.assert_clean()

    def test_incident_resources_link_and_unlink_on_the_table(self):
        incident_id = self.create_incident()
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        main = self.page.locator('main')
        expect(main).not_to_contain_text('추천 채택')  # recommendation panels are hidden by default
        table = self.page.locator('[data-section="관련 자산 · CI"]')
        for _ in range(2):  # an empty table first, then one that already has a row
            table.locator('.section-head [data-dialog-open]').click()
            dialog = self.page.locator('dialog[open]')
            options = dialog.locator('[name=resource] option')
            dialog.locator('[name=resource]').select_option(index=options.count() - 1 - table.locator('.row-remove').count())
            with self.saving():
                dialog.locator('button[type=submit]').click()
        expect(table.locator('.row-remove')).to_have_count(2)
        table.locator('.row-remove').first.click()
        self.page.locator('dialog[open] [data-dialog-close]').click()
        expect(table.locator('.row-remove')).to_have_count(2)
        table.locator('.row-remove').first.click()
        with self.saving():
            self.page.locator('dialog[open] button[type=submit]').click()
        expect(table.locator('.row-remove')).to_have_count(1)
        self.assert_clean()

    def test_codes_are_explained_proposed_and_checked_without_extra_lines(self):
        """Naming guide (ADR-091): example in the input, rule in the (?) box, proposal from the name, check on the label line."""
        self.login('orgadmin'); page = self.page
        page.goto(self.url('/console/approval-lines/new'))
        code, name, help_, note = (page.locator(x) for x in ('#process-create [name=code]', '#process-create [name=name]', '#process-create .code-guide-help', '#process-create .code-guide-note'))
        help_.wait_for()
        height = lambda: page.locator('#process-create').bounding_box()['height']
        before = height()
        self.assertEqual(code.get_attribute('placeholder'), '예: APR_SR_DEPT')
        self.assertEqual(code.bounding_box()['y'], name.bounding_box()['y'])  # the (?) does not push the input down
        text = code.evaluate("i=>{const r=document.createRange();r.selectNodeContents(i.closest('label').firstChild);const b=r.getBoundingClientRect();return b.top+b.height/2}")
        icon = help_.bounding_box()
        self.assertLess(abs(icon['y'] + icon['height'] / 2 - text), 3)  # the (?) stands on the middle of the label text
        bubble = page.locator('.code-guide-bubble')
        help_.hover(); bubble.wait_for(); self.assertIn('APR_업무_용도', bubble.inner_text())
        page.mouse.move(5, 5); bubble.wait_for(state='hidden')
        help_.click(); page.mouse.move(5, 5); self.assertTrue(bubble.is_visible())
        page.keyboard.press('Escape'); bubble.wait_for(state='hidden')
        name.fill('서비스 요청 부서장 결재선')
        expect(code).to_have_value('APR_SR_DEPT_HEAD')
        page.locator('.code-guide-note[data-state=ok]').wait_for()
        code.fill('sr_dept'); self.assertEqual(code.input_value(), 'SR_DEPT')
        page.locator('.code-guide-note[data-state=warn]').wait_for()
        name.fill('다른 이름'); page.wait_for_timeout(900)
        self.assertEqual(code.input_value(), 'SR_DEPT')  # what the person typed stays
        code.fill('1A'); page.locator('.code-guide-note[data-state=error]').wait_for()
        self.assertEqual(height(), before)
        self.assertEqual(self.problems, [])

    def test_a_saved_new_definition_opens_without_asking_to_leave(self):
        """What was just saved is not unsaved input: no browser question on the way to the new page, no button left waiting."""
        self.login('orgadmin'); page = self.page
        asked = []
        page.on('dialog', lambda d: (asked.append(d.type), d.dismiss()))  # the person stays, as in the reported case
        for path, code in (('approval-lines', 'APR_E2E_REQ'), ('workflows', 'WF_E2E_REQ'), ('screens', 'SCR_E2E_REQ')):
            with self.subTest(path):
                page.goto(self.url(f'/console/{path}/new'))
                page.locator('#process-create [name=code]').click(); page.keyboard.type(code)
                page.locator('#process-create [name=name]').click(); page.keyboard.type('요청결재')
                page.click('#process-create button[type=submit]')
                expect(page.locator('#process-editor, #screen-designer, [data-designer-quick]').first).to_be_attached()
                self.assertRegex(page.url, rf'/console/{path}/[0-9a-f-]{{36}}$')
                self.assertEqual(asked, [])
        # input that was not saved still asks
        page.goto(self.url('/console/approval-lines/new'))
        page.locator('#process-create [name=code]').click(); page.keyboard.type('APR_LEFT')
        page.evaluate("setTimeout(()=>location.assign('/console/'))"); page.wait_for_timeout(500)
        self.assertEqual(asked, ['beforeunload'])
        self.assertTrue(page.url.endswith('/console/approval-lines/new'))
        self.assert_clean()

    def test_naming_rule_is_edited_in_a_dialog(self):
        self.login('orgadmin')
        page, dialog = self.page, self.page.locator('#code-rule-edit')
        page.goto(self.url('/console/properties'))
        page.locator('#code-rules summary').click()
        page.locator('#code-rule-search').fill('결재선')
        row = page.locator('[data-code-rule]:visible')
        expect(row).to_have_count(1)
        row.locator('button').click()
        dialog.locator('[name=rest]').fill('SR_용도')  # fixed letters belong to the prefix
        dialog.locator('[name=reason]').fill('회사 표준')
        dialog.locator('[type=submit]').click()
        self.assertFalse(dialog.locator('[name=rest]').evaluate('i=>i.validity.valid'))
        dialog.locator('[name=rest]').fill('업무_용도')
        dialog.locator('[name=prefix]').fill('ap')
        dialog.locator('[name=prefix]').press('Tab')
        expect(dialog.locator('[name=example]')).to_have_value('AP_SR_DEPT')
        with self.saving(): dialog.locator('[type=submit]').click()
        expect(page.locator('#code-rules')).to_have_attribute('open', '')  # the list stays open
        page.locator('#code-rule-changed').check()
        expect(row).to_have_count(1); expect(row).to_contain_text('AP_'); expect(row).to_contain_text('조직 설정')
        row.locator('button').click()
        dialog.locator('[name=reason]').fill('되돌림')
        with self.saving(): dialog.locator('[data-reset]').click()
        expect(page.locator('[data-custom="1"]')).to_have_count(0)
        self.assertEqual(self.problems, [])

    def test_system_property_is_one_line_and_edited_in_a_dialog(self):
        self.login('orgadmin')
        page, dialog = self.page, self.page.locator('#property-edit')
        page.goto(self.url('/console/properties'))
        row = lambda key: page.locator(f'[data-property="{key}"]')
        row('package.approval_required').locator('.code-guide-help').wait_for()
        for line in page.locator('[data-property]').all(): self.assertLess(line.bounding_box()['height'], 64)
        row('package.approval_required').locator('.code-guide-help').hover()
        expect(page.locator('.code-guide-bubble')).to_contain_text('package.approval_required')
        for key, field, choose, shown in [('package.approval_required', 'boolean', lambda i: i.select_option('false'), '사용 안 함'), ('change.max_approvers', 'integer', lambda i: i.fill('3'), '3'),
                                          ('change.cab_group', 'text', lambda i: i.fill('CAB_IT'), 'CAB_IT')]:
            row(key).locator('button.secondary').click()
            choose(dialog.locator(f'[name={field}]'))
            dialog.locator('[name=reason]').fill('조직 기준')
            with self.saving(): dialog.locator('[type=submit]').click()
            expect(row(key).locator('td').nth(2)).to_have_text(shown); expect(row(key)).to_contain_text('조직 설정')
        row('change.max_approvers').locator('button.secondary').click()
        dialog.locator('[name=reason]').fill('되돌림')
        with self.saving(): dialog.locator('[data-reset]').click()
        expect(row('change.max_approvers').locator('td').nth(2)).to_have_text('5')
        self.assertEqual(self.problems, [])

    def test_settings_are_confirmed_before_the_first_record(self):
        self.login('orgadmin')
        page = self.page
        expect(page.locator('[data-launch-waiting]')).to_be_visible()  # the login leads to the home
        rows = page.locator('#launch-list [data-launch]')
        expect(page.locator('#launch-list [data-launch-group]')).to_have_text(['지금 정해야 하는 설정 (첫 건을 등록하면 바꿀 수 없음)', '나중에도 바꿀 수 있는 설정'])
        before, row, box, asked = rows.count(), page.locator('[data-launch=customers]'), page.locator('#launch-list'), page.locator('#launch-list [data-launch-form]')
        expect(box).to_be_visible(); expect(asked).to_be_hidden()  # opens by itself
        page.evaluate('window.stayed = true')
        row.locator('[data-launch-confirm]').click()
        expect(asked).to_contain_text('고객사 구분'); expect(asked).to_contain_text('운영 중에도 추가할 수 있습니다')
        asked.locator('[data-close]').click()
        expect(row.locator('.badge')).to_have_text('확정 필요')
        row.locator('[data-launch-confirm]').click(); asked.locator('[type=submit]').click()
        expect(asked).to_be_hidden(); expect(row.locator('.badge')).to_have_text('확정'); expect(row.locator('[data-launch-confirm]')).to_be_hidden(); expect(row.locator('[data-launch-reopen]')).to_be_visible()
        expect(rows).to_have_count(before)
        self.assertTrue(page.evaluate('window.stayed'))  # the page was not loaded again
        box.locator('[data-launch-later-button]').click(); expect(box).to_be_hidden()
        expect(page.locator('[data-launch-left]')).to_have_text(str(before - 1))
        self.assertEqual(page.url, self.url('/'))  # closing leaves the person on the home
        page.goto(self.url('/console')); expect(rows).to_have_count(before - 1); expect(box).to_be_hidden()  # once in a login
        page.locator('[data-launch-open]').click(); expect(box).to_be_visible(); page.keyboard.press('Escape'); expect(box).to_be_hidden()
        self.assertEqual(page.url, self.url('/console')); page.goto(self.url('/')); expect(box).to_be_hidden()
        page.locator('[data-launch-open]').click(); expect(box).to_be_visible()
        for key in ('number', 'sla', 'deadline'):  # to the setting and back to the list
            link = page.locator(f'[data-launch={key}] a')
            if not link.count(): continue  # this administrator may not change it
            link.click(); page.locator('[data-launch-return] a').click(); expect(box).to_be_visible(); self.assertEqual(page.url, self.url('/'))
        page.goto(self.url('/console/properties'))
        expect(page.locator('[data-property="number.digits"] [data-launch-badge]')).to_have_text('첫 건 이후 변경 불가')
        page.goto(self.url('/portal/incidents/new'))
        form = page.locator('main form[data-config-form]')
        for name, value in (('title', '첫 장애'), ('description', '메일이 나가지 않음')): form.locator(f'[name={name}]').fill(value)
        form.locator('[name=impact]').select_option(index=2); form.locator('[name=urgency]').select_option(index=1)
        send, asked = form.locator('button.primary'), page.locator('dialog.launch-dialog')
        send.click()
        expect(asked).to_contain_text('건 번호 형식'); expect(asked).not_to_contain_text('고객사 구분')
        asked.locator('button.secondary').click()
        expect(form.locator('.form-error')).to_contain_text('등록하지 않았습니다')
        expect(form.locator('[name=title]')).to_have_value('첫 장애')
        send.click()
        with self.saving(): asked.locator('button.primary').click()
        page.goto(self.url('/console/properties'))
        row = page.locator('[data-property="number.digits"]')
        expect(row.locator('[data-launch-badge]')).to_have_text('잠김'); expect(row.locator('[data-property-edit]')).to_be_disabled()
        for line in page.locator('[data-property]').all(): self.assertLess(line.bounding_box()['height'], 64)
        self.assertEqual([p for p in self.problems if 'status of 409' not in p], [])

    def test_side_tabs_stay_in_place_and_scroll_inside(self):
        incident_id = self.create_incident()
        self.login('manager')
        self.page.set_viewport_size({'width': 1440, 'height': 600})
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        choice = self.page.locator('[data-command=broadcast][data-choice]')
        expect(self.page.locator('#side-tab-broadcasts')).to_have_count(0)
        for n in range(4):
            choice.locator('input[value=Y]').check()
            choice.locator('[data-dialog-open]').click()
            dialog = self.page.locator('dialog[open]')
            dialog.locator('[name=message]').fill(f'{n + 1}차 전파\n' + '웹메일로 우회하십시오.\n' * 4)
            dialog.locator('[name=group_ids]').select_option(index=0)
            with self.saving():
                dialog.locator('button[type=submit]').click()
        self.page.locator('#side-tab-broadcasts').click()
        expect(self.page.locator('#side-panel-broadcasts')).to_contain_text('받은 사람')
        rail, body = self.page.locator('.side-tab-rail'), self.page.locator('#side-body')
        self.page.mouse.move(600, 300)
        self.page.evaluate('window.scrollTo(0, 380)')
        before = (rail.bounding_box(), body.bounding_box())
        self.page.evaluate('window.scrollTo(0, 460)')  # the page ends soon after: its blocks stand beside each other (ADR-096)
        self.assertEqual((rail.bounding_box(), body.bounding_box()), before)
        self.assertGreaterEqual(before[1]['y'], 48)  # below the fixed top bar
        self.assertLessEqual(before[1]['y'] + before[1]['height'], 600)
        self.assertTrue(body.evaluate('e => e.scrollHeight > e.clientHeight'))
        self.assert_clean()

    def test_03_comment_visibility_internal_vs_public(self):
        incident_id = self.create_incident('댓글 공개 범위 확인')
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        self.command('comment', selects={'visibility': {'value': 'INTERNAL'}}, fills={'body': '내부 메모: 요청자에게 보이면 안 됨'})
        self.command('comment', selects={'visibility': {'value': 'PUBLIC'}}, fills={'body': '공개 안내: 확인 중입니다'})
        self.login('employee')
        self.page.goto(self.url(f'/portal/incidents/{incident_id}'))
        main = self.page.locator('main')
        expect(main).to_contain_text('공개 안내: 확인 중입니다')
        expect(main).not_to_contain_text('내부 메모')
        self.assert_clean()

    def test_03b_every_record_takes_comments_and_shows_its_history(self):
        """댓글 and 처리 이력 stand on every kind of record, in one order; the button is pressed on each (ADR-111)."""
        from .models import Asset, ConfigurationItem, Group, Person, RoleGrant
        from .test_record_talk import every_record
        self.login('agent')
        who = {p.user.username: p for p in Person.objects.select_related('user')}
        for role in ('CHANGE_MANAGER', 'PROBLEM_MANAGER', 'RELEASE_MANAGER', 'PROCUREMENT_MANAGER', 'STANDARD_MANAGER'):
            RoleGrant.objects.get_or_create(organization=who['manager'].organization, person=who['manager'], role=role)
        group, ci = Group.objects.get(name='IT 서비스 데스크'), ConfigurationItem.objects.get(ci_no='CI-001')
        def made(path, data):
            answer = self.page.evaluate("""async ([path, data]) => { const r = await fetch(path, {method: 'POST', body: JSON.stringify(data), headers: {'Content-Type': 'application/json',
                'Idempotency-Key': crypto.randomUUID(), 'X-CSRFToken': document.cookie.match(/csrftoken=([^;]+)/)?.[1] || document.querySelector('[name=csrfmiddlewaretoken]').value}}); return r.json(); }""", [path, data])
            return answer['id']
        problem = made('/api/v1/problems', dict(title='댓글 시험 문제', description='반복 지연', group_id=str(group.id), impact=2, urgency=2))
        change = made('/api/v1/changes', dict(title='댓글 시험 변경', description='패치', group_id=str(group.id), ci_ids=[str(ci.id)], implementation_plan='적용', backout_plan='복구', test_plan='확인'))
        found = every_record(group.organization, who['manager'], who['employee'], group, Asset.objects.first(), ci, problem, change)
        from .itsm_flow import url
        labels = lambda: self.page.locator('.side-tab-rail [role=tab]').evaluate_all("tabs => tabs.map(t => t.textContent.trim())")
        self.login('manager')
        for key, ident in found.items():
            with self.subTest(key=key):
                self.page.goto(self.url(url(key, ident)))
                shown = [x.split('\n')[0].strip() for x in labels()]
                stages = key not in ('CONTRACT', 'PURCHASE_REQUISITION', 'PURCHASE_ORDER', 'FEEDBACK')
                self.assertEqual(shown[:3], ['처리 단계', '댓글', '처리 이력'] if stages else ['댓글', '처리 이력'], key)
                self.page.locator('#side-tab-comments').click()
                form = self.page.locator('[data-command=comment] form')
                expect(form.locator('[name=visibility]')).to_have_value('INTERNAL')
                form.locator('button:not([type=button])').click()  # nothing written: the form keeps the person there
                self.assertTrue(form.locator('[name=body]').evaluate('e => !e.checkValidity()'))
                self.command('comment', fills={'body': f'{key} 내부 메모'})
                self.command('comment', selects={'visibility': {'value': 'PUBLIC'}}, fills={'body': f'{key} 공개 안내'})
                panel = self.page.locator('#side-panel-comments')
                expect(panel).to_be_visible()  # saving leaves the tab open
                expect(panel).to_contain_text(f'{key} 내부 메모'); expect(panel).to_contain_text(f'{key} 공개 안내')
                self.shot(f'talk-{key.lower()}')
                self.page.locator('#side-tab-history').click()
                expect(self.page.locator('#side-panel-history')).to_be_visible()
                self.shot(f'history-{key.lower()}')
        from .models import Problem
        Problem.objects.filter(id=found['PROBLEM']).update(status='CANCELLED')
        self.page.goto(self.url(url('PROBLEM', found['PROBLEM'])))  # over: what was written stays, the form is gone
        self.page.locator('#side-tab-comments').click()
        expect(self.page.locator('#side-panel-comments')).to_contain_text('종료된 건에는 댓글을 쓸 수 없습니다.')
        expect(self.page.locator('#side-panel-comments')).to_contain_text('PROBLEM 내부 메모')
        expect(self.page.locator('[data-command=comment]')).to_have_count(0)
        self.shot('talk-closed')
        self.login('employee')  # sees and writes public comments only
        for key in ('KNOWLEDGE', 'FEEDBACK'):
            self.page.goto(self.url(url(key, found[key])))
            self.page.locator('#side-tab-comments').click()
            panel = self.page.locator('#side-panel-comments')
            expect(panel).to_contain_text(f'{key} 공개 안내'); expect(panel).not_to_contain_text('내부 메모')
            self.assertEqual(self.page.locator('[data-command=comment] [name=visibility] option').evaluate_all('o => o.map(x => x.value)'), ['PUBLIC'])
            self.command('comment', fills={'body': '읽는 사람의 댓글'})
            expect(panel).to_contain_text('읽는 사람의 댓글')
        self.page.goto(self.url(url('PROBLEM', problem)))
        expect(self.page.locator('#side-tab-comments')).to_have_count(0)
        self.assert_clean()

    def test_04_double_click_submit_creates_one_incident(self):
        from desk.models import Ticket
        self.login('employee')
        self.page.goto(self.url('/portal/incidents/new'))
        self.page.fill('[name=title]', '중복 제출 확인')
        self.page.fill('[name=description]', '버튼을 두 번 누릅니다.')
        self.page.select_option('[name=impact]', index=2); self.page.select_option('[name=urgency]', index=1)
        with self.saving():
            self.page.dblclick('main form button[type=submit], main form button:not([type])')
        self.assertEqual(Ticket.objects.filter(title='중복 제출 확인').count(), 1)
        self.assert_clean()

    def test_05_catalog_request_and_approval(self):
        self.login('employee')
        self.page.goto(self.url('/catalog'))
        with self.saving():
            self.page.click('main a[href^="/catalog/items/"]')
        form = self.page.locator('main form').filter(has=self.page.locator('[data-field], textarea, select')).first
        for field in form.locator('textarea').all():
            field.fill('신규 입사자 업무용 장비가 필요합니다.')
        for select in form.locator('select').all():
            select.select_option(index=1)
        with self.saving():
            form.locator('button[type=submit], button:not([type])').last.click()
        match = UUID_PATH.search(self.page.url)
        self.assertIsNotNone(match, self.page.url)
        self.login('manager')
        self.page.goto(self.url('/approvals'))
        expect(self.page.locator('main')).to_contain_text('업무용 노트북')
        with self.saving():
            self.page.click(f'main a[href*="{match.group(0)[1:]}"]')
        self.act('APPROVE', reason='업무상 필요 확인')  # stage button of the generated request screen (ADR-064)
        expect(self.page.locator('[data-dialog-open=stage-APPROVE]')).to_have_count(0)
        expect(self.page.locator('.page-heading .badge')).to_have_text('접수')
        # handler assigns, starts, then issues a stock asset from the request (target chosen in the dialog)
        import uuid
        from desk.models import Person, Ticket
        from desk import services as s
        manager = Person.objects.get(user__username='manager')
        ticket = Ticket.objects.get(id=match.group(0)[1:])
        self.assertEqual(ticket.status, 'APPROVED')
        ticket = Ticket.objects.get(id=ticket.id)
        s.execute(manager, 'req_assign', {'assignee_id': str(manager.id), 'expected_version': ticket.row_version}, uuid.uuid4().hex, uuid.uuid4(), ticket.id)
        ticket.refresh_from_db()
        s.execute(manager, 'req_action', {'action': 'START', 'reason': 'E2E', 'expected_version': ticket.row_version}, uuid.uuid4().hex, uuid.uuid4(), ticket.id)
        self.page.reload()
        self.command('issue', selects={'asset_id': {'index': 1}}, fills={'location': '본사 3층', 'reason': 'E2E 요청 지급'})
        expect(self.page.locator('[data-section="자산 지급·반납"]')).to_contain_text('지급')
        # completion, then the requester's survey closes the request (ADR-064)
        self.act('FULFILL', reason='지급 완료')
        expect(self.page.locator('.page-heading .badge')).to_have_text('요청자 확인')
        self.login('employee')
        self.page.goto(self.url(f'/portal/requests/{ticket.id}'))
        expect(self.page.locator('[data-dialog-open=stage-REOPEN]')).to_have_text('재처리 요청')
        self.act('CLOSE', satisfaction='5', comment='빠른 처리')
        expect(self.page.locator('.page-heading .badge')).to_have_text('종료')
        expect(self.page.locator('[data-section="만족도 조사"]')).to_contain_text('5점')
        self.assert_clean()

    def test_05b_a_service_is_published_from_the_console(self):
        self.login('manager')
        self.page.goto(self.url('/console/catalog'))
        form = self.opened('#catalog-publish-form')
        form.locator('[name=code]').fill('SVC_E2E')
        form.locator('[name=name]').fill('E2E 문의')
        form.locator('[name=description]').fill('일반 문의')
        form.locator('[name=fulfillment_group_id]').select_option(index=1)
        form.locator('[name=category]').select_option('INQUIRY')
        form.locator('[name=target_minutes]').fill('540')
        form.locator('#add-catalog-field').click()  # an item of the request form, as the person would add it
        form.locator('[data-field=label]').fill('문의 유형')
        form.locator('[data-field=type]').select_option('choice')
        form.locator('[data-field=options]').fill('사용법, 오류')
        form.locator('button[type=submit]').click()  # approval is asked for and nobody is chosen: say which value is missing
        expect(form.locator('.form-error')).to_have_text('지정 승인자를 선택하십시오.')
        form.locator('[name=approval_required]').uncheck()
        self.submit('#catalog-publish-form')
        row = self.page.locator('main table tr', has_text='SVC_E2E')
        expect(row).to_contain_text('v1')
        expect(self.page.locator('#catalog-fields fieldset')).to_have_count(0)  # the next service starts empty
        form = self.opened('#catalog-publish-form')  # the same code again is the next version, approved by a chosen person
        for name, value in (('code', 'svc_e2e'), ('name', 'E2E 문의'), ('description', '일반 문의와 오류')): form.locator(f'[name={name}]').fill(value)
        form.locator('[name=fulfillment_group_id]').select_option(index=1)
        self.pick(form, 'approver_id')
        self.submit('#catalog-publish-form')
        expect(row.filter(has_text='v2')).to_have_count(1)
        self.page.click('[data-new-version=SVC_E2E]')  # what is published now is filled in: only the change has to be typed
        expect(form.locator('[name=name]')).to_have_value('E2E 문의')
        expect(form.locator('[name=approver_id] option:checked')).to_have_count(1)
        form.locator('[name=description]').fill('일반 문의, 오류, 개선 제안')
        self.submit('#catalog-publish-form')
        expect(row.filter(has_text='v3')).to_have_count(1)
        self.problems = [p for p in self.problems if 'status of 422' not in p]  # the refusal above
        self.assert_clean()

    def test_05c_an_asset_manager_outside_the_group_issues_and_takes_back_from_the_request(self):
        """The buttons were shown and the lists in them were empty: only somebody of the handling group had pressed them."""
        import uuid
        from desk import services as s
        from desk.models import Asset, Group, Person, Ticket
        person = lambda name: Person.objects.get(user__username=name)
        run = lambda who, op, target=None, **data: s.execute(person(who), op, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]
        asset = Asset.objects.get(asset_no='PC-001')
        for action, name, command, status in (('ISSUE', '장비 지급', 'issue', 'IN_USE'), ('RETURN', '장비 반납', 'take_back', 'STOCK')):
            with self.subTest(action=action):
                item = run('manager', 'catalog_publish', code='E2E_' + action, name=name, description=name, fulfillment_group_id=str(Group.objects.get().id), approval_required=False, approver_id=None,
                           public_to_org=True, audience_group_ids=[], available=True, expected_version=0, fields=[], asset_action=action)
                made = run('employee', 'req_create', catalog_version_id=item['catalog_version_id'], values={})
                ticket = Ticket.objects.get(id=made['id'])
                run('manager', 'req_assign', ticket.id, assignee_id=str(person('manager').id), expected_version=ticket.row_version)
                ticket.refresh_from_db()
                run('manager', 'req_action', ticket.id, action='START', reason='E2E', expected_version=ticket.row_version)
                self.login('assetadmin')
                self.page.goto(self.url(f'/portal/requests/{ticket.id}'))
                self.command(command, selects={'asset_id': {'value': str(asset.id)}}, fills={'location': '본사 3층', 'reason': name})
                expect(self.page.locator('[data-section="자산 지급·반납"]')).to_contain_text('PC-001')
                asset.refresh_from_db()
                self.assertEqual(asset.status, status)
        self.assert_clean()

    def test_06_asset_registration(self):
        self.login('assetadmin')
        self.page.goto(self.url('/assets/new'))
        self.page.fill('[name=asset_no]', 'E2E-0001')
        self.page.fill('[name=name]', 'E2E 검증용 모니터')
        self.page.fill('[name=location]', '본사 IT 창고')
        self.page.fill('[name=reason]', '브라우저 E2E 등록')
        self.submit('main form')
        expect(self.page.locator('main')).to_contain_text('E2E 검증용 모니터')
        # generated detail screen (ADR-017): signature-option dialog runs the business command
        expect(self.page.locator('[data-generated-app=ASSET]')).to_have_count(1)
        dialog = self.opened('dialog[data-action=ISSUE] form')
        self.pick(dialog, 'person_id')
        dialog.locator('[name=location]').fill('본사 3층')
        dialog.locator('[name=reason]').fill('E2E 지급')
        self.submit('dialog[data-action=ISSUE] form')
        expect(self.page.locator('.page-heading .badge')).to_contain_text('사용')
        expect(self.page.locator('main')).to_contain_text('E2E 지급')
        self.opened('form[data-method=PUT]')
        self.page.fill('form[data-method=PUT] [name=model]', 'E2E-27')
        self.page.fill('form[data-method=PUT] [name=reason]', 'E2E 모델 입력')
        self.submit('form[data-method=PUT]')
        expect(self.page.locator('main')).to_contain_text('E2E-27')
        self.assert_clean()

    def test_06b_the_pages_of_a_list_are_turned(self):
        from . import list_view
        from .models import Asset, ConfigurationItem, Organization
        org = Organization.objects.get()
        for n in range(7): Asset.objects.create(organization=org, asset_no=f'PAGE-{n}', name=f'쪽 확인 {n}', location='본사')
        for n in range(3): ConfigurationItem.objects.create(organization=org, ci_no=f'PAGE-{n}', name=f'쪽 확인 {n}', type='SERVER')
        foot, first = self.page.locator('.list-pages'), self.page.locator('table.list-cards tbody tr').first

        def press(name, number, size, scope='.page-steps'):
            before = first.inner_text() if scope == '.page-steps' else ''
            with self.page.expect_navigation() as answer: foot.locator(scope).get_by_role('link', name=name, exact=True).click()
            self.assertEqual(answer.value.status, 200, self.page.url)
            expect(foot.locator('[aria-current=page]')).to_have_text(str(number))
            expect(foot.locator('.page-sizes strong')).to_have_text(f'{size}건')
            self.assertNotEqual(first.inner_text(), before)
        with patch.object(list_view, 'SIZES', (2, 3, 4)):
            self.login('assetadmin')
            for query in ('', '?q=PAGE', '?sort=asset_no', '?q=PAGE&sort=-asset_no'):  # without a condition the second page was refused
                self.page.goto(self.url('/assets' + query))
                press('2', 2, 2); press('다음', 3, 2); press('이전', 2, 2); press('1', 1, 2)
                press('3건', 1, 3, '.page-sizes'); press('2', 2, 3)
                press('4건', 1, 4, '.page-sizes'); press('다음', 2, 4); press('2건', 1, 2, '.page-sizes')
            # the CMDB screen keeps its search on the next page
            with patch('desk.services.page', lambda p, qs, params, *rest, turn=services.page: turn(p, qs, {'limit': 2, **params}, *rest)):
                self.page.goto(self.url('/work/cmdb?q=PAGE'))
                with self.page.expect_navigation(): self.page.locator('main a.next').first.click()
                expect(self.page.locator('main input[name=q]')).to_have_value('PAGE')
                expect(self.page.locator('main table').first).to_contain_text('PAGE-')
        self.assert_clean()

    def test_06c_every_list_does_the_basic_operations(self):
        """Pages, rows per page, search, conditions, sorting, Excel, a record and back, and several together, on every business list."""
        from . import list_view
        from .e2e_lists import OPERATIONS, fill, operations
        from .metadata_views import system_list
        from .models import CatalogVersion, Group, Organization, Person
        from config.urls import urlpatterns
        org = Organization.objects.get()
        fill(org, [Person.objects.get(user__username=x) for x in ('employee', 'agent')], Group.objects.get(), CatalogVersion.objects.first(), count=7)
        readers = {'employee': ['/portal/'], 'assetadmin': ['/assets', '/cis'], 'buyer': ['/contracts', '/procurement/'], 'agent': ['/approvals'], 'manager': ['/']}
        left = ['/' + str(x.pattern) for x in urlpatterns if getattr(x, 'callback', None) is system_list]
        wrong, done, not_checked = [], 0, []
        with patch.object(list_view, 'SIZES', (3, 6, 12)):
            for user, areas in readers.items():
                lists = [x for x in left if x.startswith(tuple(areas))]
                left = [x for x in left if x not in lists]
                self.login(user)
                for path in lists:
                    for name, said in operations(self.page, self.url(path), brief=True).items():
                        done += said == '정상'
                        if said.startswith('결함'): wrong.append(f'{user} {path} {name}: {said}')
                        elif said != '정상': not_checked.append(f'{path} {name}: {said}')
        self.assertEqual(wrong, [], '\n'.join(wrong))
        self.assertEqual(left, [])
        # what could not be tried is named here, so that a list without records does not pass unseen
        self.assertEqual([x for x in not_checked if '조건: 확인 못 함: 조건이 없음' not in x], [])
        self.assertGreater(done, 25 * (len(OPERATIONS) - 1))
        self.assert_clean()

    def test_07_regular_users_are_kept_out_of_console(self):
        for user in ['employee', 'agent']:
            self.login(user)
            response = self.page.goto(self.url('/console/objects'))
            self.assertEqual(response.status, 403, user)
        self.assert_clean()

    def test_08_no_code_attribute_appears_on_incident(self):
        incident_id = self.create_incident('확장 속성 확인')
        self.login('orgadmin')
        self.page.goto(self.url('/console/objects/INCIDENT'))
        form = self.opened('form[data-url$="/attribute"]')
        form.locator('[data-field=key]').fill('vendor_ticket')
        form.locator('[data-field=label]').fill('제조사 접수번호')
        form.locator('[data-field=type]').select_option('text')
        form.locator('[data-field=reason]').fill('E2E 확장 속성 추가')
        with self.saving():
            form.locator('button[type=submit]').click()
        expect(self.page.locator('main')).to_contain_text('vendor_ticket')
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        expect(self.page.locator('main')).to_contain_text('제조사 접수번호')
        self.assert_clean()

    def test_09_object_list_page_renders_configured_list(self):
        self.create_incident('목록 화면 확인')
        self.login('orgadmin')
        self.page.goto(self.url('/console/objects/INCIDENT'))
        form = self.opened('form[data-url$="/list"]')
        form.locator('[data-field=code]').fill('E2E_OPEN')
        form.locator('[data-field=name]').fill('E2E 열린 장애')
        form.locator('[data-json=columns]').fill('["number", "title", "status"]')
        form.locator('[data-field=reason]').fill('E2E 목록 추가')
        with self.saving():
            form.locator('button[type=submit]').click()
        self.login('manager')
        self.page.goto(self.url('/objects/INCIDENT/lists/E2E_OPEN'))
        expect(self.page.locator('main')).to_contain_text('목록 화면 확인')
        self.assert_search_bars_aligned()
        self.assert_clean()

    def test_10_every_demo_role_can_browse_its_menu_without_errors(self):
        for user in DEMO_USERS:
            context = self.browser.new_context(locale='ko-KR')
            page = self.new_page(context)
            self.login(user, page)
            seen, queue = set(), ['/']
            while queue and len(seen) < 40:
                path = queue.pop(0)
                if path in seen:
                    continue
                seen.add(path)
                response = page.goto(self.url(path))
                self.assertIsNotNone(response, path)
                self.assertLess(response.status, 500, f'{user} {path}')
                if response.status >= 400:
                    continue
                for href in page.eval_on_selector_all('a[href^="/"]', 'els => els.map(e => e.getAttribute("href"))'):
                    href = href.split('#')[0]
                    if href.startswith(('/logout', '/static', '/api', '/sso/')) or UUID_PATH.search(href):
                        continue
                    if href not in seen:
                        queue.append(href)
            self.assertGreater(len(seen), 3, user)
            context.close()
        self.assert_clean()

    def test_search_bars_share_one_bottom_line(self):
        """Controls on the same visual row of a search form end on the same pixel, on every search screen."""
        from desk.models import Person, RoleGrant
        operator = Person.objects.get(user__username='orgadmin')
        RoleGrant.objects.get_or_create(organization=operator.organization, person=operator, role='SERVICE_MANAGER')
        screens = {
            'agent': ['/catalog', '/documents', '/work/incidents', '/work/requests', '/work/problems', '/work/changes'],
            'manager': ['/work/cmdb'],
            'orgadmin': ['/console/users', '/console/privacy-access', '/console/workflows', '/console/screens',
                         '/console/slm', '/resources/changes', '/resources/deployments'],
        }
        for user, paths in screens.items():
            self.login(user)
            for width in (1440, 1024, 390):
                self.page.set_viewport_size({'width': width, 'height': 900})
                for path in paths:
                    with self.subTest(user=user, path=path, width=width):
                        self.assertEqual(self.page.goto(self.url(path)).status, 200)
                        self.assert_search_bars_aligned()
        self.assert_clean()

    def test_lists_and_records_fit_a_phone(self):
        """At 390 px a list is a stack of cards, a record is one column, and nothing scrolls sideways."""
        incident_id = self.create_incident('휴대전화 화면 확인')
        self.login('manager')
        self.page.set_viewport_size({'width': 390, 'height': 800})
        width = 'document.documentElement.scrollWidth - window.innerWidth'
        for path in ('/work/incidents', '/work/requests', '/work/problems', '/work/changes', '/work/releases', '/work/change-tasks', f'/work/incidents/{incident_id}', '/portal/incidents/new'):
            self.assertEqual(self.page.goto(self.url(path)).status, 200, path)
            self.assertLessEqual(self.page.evaluate(width), 0, path)
        self.page.goto(self.url('/work/incidents'))
        cell = self.page.locator('table.list-cards tbody tr').first.locator('td[data-label]').first
        self.assertEqual(cell.evaluate("e => getComputedStyle(e, '::before').content"), '"번호"')
        cell.locator('a').click()
        self.page.wait_for_load_state()
        self.assertLessEqual(self.page.evaluate(width), 0)
        self.assertGreater(self.page.locator('.record-facts dt').count(), 1)
        self.assert_clean()

    def test_customers_are_registered_and_chosen_at_the_top(self):
        """One customer shows no selector. After a second one is registered, a handler chooses between them."""
        self.create_incident('기본 고객사 장애')
        self.login('orgadmin')
        self.page.goto(self.url('/console/customers'))
        self.assertEqual(self.page.locator('.tenant-picker').count(), 0)
        form = self.opened('#customer-create form')
        for field, value in (('code', 'BETA'), ('name', '베타물산'), ('reason', '계열사 등록')): form.locator(f'[data-field={field}]').fill(value)
        with self.saving(): form.locator('button[type=submit]').click()
        beta = self.page.locator('[data-customer=BETA]')
        people = self.opened('[data-customer=BETA] form[data-url$="/people"]')
        self.pick(people, 'person_id', 'manager')
        people.locator('[data-field=reason]').fill('담당 지정')
        with self.saving(): people.locator('button[type=submit]').click()
        self.assertEqual(self.page.locator('.tenant-picker').count(), 0)  # the administrator handles the own customer only
        self.login('manager')
        self.page.goto(self.url('/work/incidents'))
        table = self.page.locator('table.list-cards')
        self.assertIn('고객사', table.locator('thead').inner_text())
        self.assertIn('기본 고객사 장애', table.inner_text())
        with self.saving(): self.page.locator('.tenant-picker select').select_option(label='베타물산')
        self.assertNotIn('기본 고객사 장애', self.page.locator('main').inner_text())
        with self.saving(): self.page.locator('.tenant-picker select').select_option(label='모든 고객사')
        self.assertIn('기본 고객사 장애', self.page.locator('main').inner_text())
        self.assert_clean()

    def test_an_edit_opens_over_the_screen_and_leaves_it_as_it_was(self):
        """ADR-093: the list keeps its search, place and address; Esc and 취소 ask first; focus goes back to the opener."""
        from desk.models import Tenant
        self.login('orgadmin')
        page = self.page
        page.goto(self.url('/console/customers'))
        opener, dialog = page.locator('[data-dialog-open=customer-create]'), page.locator('#customer-create')
        opener.click()
        page.keyboard.press('Escape')  # nothing typed: closes without a question
        expect(dialog).to_be_hidden(); expect(opener).to_be_focused()
        opener.click()
        dialog.locator('[data-field=code]').fill('GAMMA')
        page.keyboard.press('Escape')
        ask = page.locator('.confirm-dialog')
        expect(ask).to_contain_text('저장하지 않은 내용이 있습니다.')
        ask.get_by_role('button', name='계속 쓰기').click()
        expect(dialog.locator('[data-field=code]')).to_have_value('GAMMA')
        dialog.get_by_role('button', name='취소', exact=True).click()
        ask.get_by_role('button', name='버리고 나가기').click()
        expect(dialog).to_be_hidden()
        opener.click()
        for name, value in (('code', 'GAMMA'), ('name', '감마상사'), ('reason', '계열사 등록')): dialog.locator(f'[data-field={name}]').fill(value)
        page.evaluate("window.samePage=true")
        with self.saving(): dialog.locator('button[type=submit]').click()
        self.assertTrue(page.evaluate("window.samePage"))  # the page was not loaded again
        expect(dialog).to_be_hidden(); expect(page.locator('[data-customer=GAMMA]')).to_contain_text('감마상사')
        expect(page.locator('.desk-toast')).to_contain_text('등록했습니다')
        expect(page.locator('[data-dialog-open=customer-create]')).to_be_focused()
        self.assertTrue(Tenant.objects.filter(code='GAMMA').exists())
        page.set_viewport_size({'width': 390, 'height': 800})
        page.locator('[data-dialog-open=customer-create]').click()
        box = dialog.bounding_box()
        self.assertEqual((box['x'], box['y'], box['width'], box['height']), (0, 0, 390, 800))
        self.assert_clean()

    def test_11_change_request_submit_approve_schedule(self):
        """Generated change screens (ADR-017): register, submit, request approval, decide."""
        from datetime import timedelta
        from django.utils import timezone
        self.login('agent')
        self.page.goto(self.url('/work/changes/new'))
        form = self.page.locator('main form[data-config-form]').first
        form.locator('[data-field=title]').fill('E2E 방화벽 정책 변경')
        form.locator('[data-field=description]').fill('신규 서비스 포트 개방')
        self.pick(form, 'ci_ids')
        form.locator('[data-field=implementation_plan]').fill('정책 추가')
        form.locator('[data-field=backout_plan]').fill('정책 삭제')
        form.locator('[data-field=test_plan]').fill('포트 점검')
        for name in ('impact', 'likelihood'): form.locator(f'[data-field={name}]').select_option('2')
        with self.page.expect_navigation(url='**/work/changes/*-*'):
            form.locator('button.primary').click()
        change_url = self.page.url
        self.assertIsNotNone(UUID_PATH.search(change_url), change_url)
        self.act('SUBMIT')
        expect(self.page.locator('.page-heading .badge')).to_have_text('변경계획')
        self.login('manager')
        self.page.goto(change_url)
        self.page.click('[data-dialog-open=stage-REQUEST_APPROVAL]')
        approval = self.page.locator('dialog[data-action=REQUEST_APPROVAL] form')
        approval.locator('[data-field=approver_ids]').select_option(index=0)
        start = timezone.localtime() - timedelta(hours=1)
        approval.locator('[data-field=planned_start]').fill(start.strftime('%Y-%m-%dT%H:%M'))
        approval.locator('[data-field=planned_end]').fill((start + timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M'))
        with self.saving():
            approval.locator('button.primary').click()
        expect(self.page.locator('.page-heading .badge')).to_have_text('변경 승인')
        self.act('APPROVE')
        expect(self.page.locator('.page-heading .badge')).to_have_text('처리')
        self.page.goto(self.url('/work/changes'))
        expect(self.page.locator('main')).to_contain_text('E2E 방화벽 정책 변경')
        expect(self.page.locator('[data-section="변경 일정 (오늘부터 14일)"]')).to_contain_text('E2E 방화벽 정책 변경')
        # Problem and release screens are generated too: register both, then put the change into the release.
        self.page.goto(self.url('/work/problems/new'))
        form = self.page.locator('main form[data-config-form]').first
        form.locator('[data-field=title]').fill('E2E 반복 방화벽 장애')
        form.locator('[data-field=description]').fill('주 2회 차단')
        with self.page.expect_navigation(url='**/work/problems/*-*'):
            form.locator('button.primary').click()
        self.act('START')
        expect(self.page.locator('.page-heading .badge')).to_have_text('원인 분석')
        # a search field: keys, two choices, one taken back, and what was typed never becomes a value
        self.page.goto(self.url('/work/changes/new'))
        form = self.page.locator('main form[data-config-form]').first
        first, second = self.pick(form, 'ci_ids'), self.pick(form, 'ci_ids')
        expect(form.locator('.lookup-chip')).to_have_count(2)
        form.locator('.lookup-chip button').first.click()
        self.assertEqual(form.locator('[data-field=ci_ids]').evaluate('e=>[...e.selectedOptions].map(o=>o.value)'), [second])
        form.locator('.lookup input').fill('없는 구성항목')
        expect(form.locator('.lookup-count')).to_have_text('찾는 항목이 없습니다.')
        form.locator('.lookup input').press('Escape')
        expect(form.locator('.lookup-panel')).to_be_hidden()
        form.locator('.lookup input').press('ArrowDown')
        expect(form.locator('.lookup-option').first).to_be_visible()
        form.locator('.lookup input').press('ArrowDown'); form.locator('.lookup input').press('Enter')
        self.assertEqual(set(form.locator('[data-field=ci_ids]').evaluate('e=>[...e.selectedOptions].map(o=>o.value)')), {first, second})
        self.page.goto(self.url('/work/releases/new'))
        form = self.page.locator('main form[data-config-form]').first
        form.locator('[data-field=name]').fill('E2E 12월 릴리스')
        with self.page.expect_navigation(url='**/work/releases/*-*'):
            form.locator('button.primary').click()
        self.command('add_change', selects={'change_id': {'index': 1}})
        expect(self.page.locator('[data-section="포함 변경"]')).to_contain_text('E2E 방화벽 정책 변경')
        self.assert_clean()

    def test_11b_change_cab_review_is_a_yes_no_choice(self):
        """[계획완료] asks CAB 심의 여부 with two radios when the approval stage says so (ADR-070)."""
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from desk import stage_actions
        from desk.models import ChangeApproval, ChangeRequest, ConfigurationItem, Person, RoleGrant
        from desk.change_control import create_change
        import uuid
        approval = {**stage_actions.SETTINGS['CHANGE']['APPROVAL'], 'approval_line': 'RISK', 'cab_review': 'ASK', 'cab_reason': 'REQUIRED'}
        patch = mock.patch.dict(stage_actions.SETTINGS['CHANGE'], {'APPROVAL': approval})
        patch.start(); self.addCleanup(patch.stop)
        agent, second = (Person.objects.get(user__username=u) for u in ('agent', 'orgadmin'))
        RoleGrant.objects.get_or_create(organization=agent.organization, person=second, role='CHANGE_MANAGER')  # neither the requester nor the assignee
        made, _ = create_change(agent, dict(title='E2E CAB 심의 선택', description='확인', type='NORMAL', impact=2, likelihood=2, group_id=str(agent.membership_set.first().group_id),
                                            ci_ids=[str(ConfigurationItem.objects.filter(organization=agent.organization).first().id)],
                                            implementation_plan='작업', backout_plan='복구', test_plan='시험'), uuid.uuid4(), None)
        self.login('manager')
        self.page.goto(self.url(f"/work/changes/{made['id']}"))
        self.act('SUBMIT')
        # the title of a table stays on one line beside its buttons, and no button is cut off at a usual laptop width
        self.page.set_viewport_size({'width': 1360, 'height': 860})
        head = self.page.locator('[data-section="대상 구성항목"] .section-head')
        self.assertEqual(head.evaluate('''e=>{const r=e.getBoundingClientRect(),b=[...e.querySelectorAll('button')].filter(x=>!x.closest('dialog'));
            return[b.length>1,e.querySelector('h3').getBoundingClientRect().height<30,b.every(x=>x.getBoundingClientRect().right<=r.right+1)]}'''), [True, True, True])
        self.page.click('[data-dialog-open=stage-REQUEST_APPROVAL]')
        form = self.page.locator('dialog[data-action=REQUEST_APPROVAL] form')
        self.assertEqual(form.locator('[data-field=approver_ids]').count(), 0)
        expect(form.get_by_role('radio', name='예')).to_be_checked()
        expect(form.locator('[data-field=cab_skip_reason]')).to_be_hidden()
        form.get_by_text('아니오', exact=True).click()
        expect(form.get_by_role('radio', name='예')).not_to_be_checked()
        form.locator('[data-field=cab_skip_reason]').fill('영향 범위가 한 시스템입니다.')  # asked with this answer only
        self.shot('cab-review')
        start = timezone.localtime() + timedelta(days=9)
        form.locator('[data-field=planned_start]').fill(start.strftime('%Y-%m-%dT%H:%M'))
        form.locator('[data-field=planned_end]').fill((start + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M'))
        with self.saving():
            form.locator('button.primary').click()
        expect(self.page.locator('.page-heading .badge')).to_have_text('변경 승인')
        expect(self.page.locator('[data-section="위험 · 일정"]')).to_contain_text('CAB 심의')
        change = ChangeRequest.objects.get(id=made['id'])
        self.assertIs(change.cab_review, False)
        self.assertEqual(set(ChangeApproval.objects.filter(change=change).values_list('part', flat=True)), {'MANAGER'})
        self.assert_clean()

    def test_the_cab_deputy_decides_before_the_delegate(self):  # CHG-25, ADR-121
        """A member of the CAB is away: the vote waits for the registered deputy, and the delegate is not offered it."""
        from django.utils import timezone
        from desk.change_control import create_change
        from desk.models import CabMember, ChangeApproval, ChangeRequest, ConfigurationItem, Delegation, Person, RoleGrant
        agent, member, deputy, delegate = (Person.objects.get(user__username=u) for u in ('agent', 'manager', 'orgadmin', 'employee'))
        org = agent.organization
        for x in (deputy, delegate): RoleGrant.objects.get_or_create(organization=org, person=x, role='AGENT')
        made, _ = create_change(agent, dict(title='E2E CAB 대리자', description='확인', type='NORMAL', impact=2, likelihood=2, group_id=str(agent.membership_set.first().group_id),
                                            ci_ids=[str(ConfigurationItem.objects.filter(organization=org).first().id)], implementation_plan='작업', backout_plan='복구', test_plan='시험'), uuid.uuid4(), None)
        change = ChangeRequest.objects.get(id=made['id']); start = timezone.now() + timedelta(days=9)
        ChangeRequest.objects.filter(id=change.id).update(status='APPROVAL', planned_start=start, planned_end=start + timedelta(hours=2))
        ChangeApproval.objects.create(organization=org, change=change, approver=member, round=1, part='CAB')
        CabMember.objects.create(organization=org, person=member, deputy=deputy, updated_by=deputy)
        Delegation.objects.create(organization=org, person=member, delegate=delegate, starts_at=timezone.now() - timedelta(hours=1), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=member)
        url = self.url(f'/work/changes/{change.id}')
        self.login('employee')
        self.page.goto(url)
        expect(self.page.locator('main')).to_contain_text(f'CAB 대리자: {deputy.display_name}')
        expect(self.page.locator('[data-dialog-open=stage-APPROVE]')).to_have_count(0)
        self.page.goto(self.url('/tasks/approvals'))
        expect(self.page.locator(f'main a[href*="{change.id}"]')).to_have_count(0)
        self.login('orgadmin')
        self.page.goto(self.url('/tasks/approvals'))
        self.page.locator(f'main a[href*="{change.id}"]').first.click()
        self.page.wait_for_load_state()
        self.act('APPROVE', reason='대리 심의')
        expect(self.page.locator('main')).to_contain_text(f'(대결: {deputy.display_name})')
        self.shot('cab-deputy')
        row = ChangeApproval.objects.get(change=change)
        self.assertEqual((row.approver, row.decided_by, row.decision), (member, deputy, 'APPROVED'))
        self.assert_clean()

    def test_12_cmdb_impact_relation_and_baseline(self):
        self.login('manager')
        self.page.goto(self.url('/work/cmdb'))
        with self.saving():
            self.page.click('a.ticket-title:has-text("가상화 호스트")')
        impact = self.page.locator('section:has(h2:has-text("영향 분석"))')
        expect(impact).to_contain_text('메일 서버')
        expect(impact).to_contain_text('사내 메일 서비스')
        expect(impact).to_contain_text('사내 네트워크')  # dependency side
        form = self.opened('form[data-form=add-relation]')
        form.locator('[data-field=type]').select_option('USES')
        form.locator('[data-field=target_id]').select_option(label='CI-001 · 사내 네트워크')
        form.locator('[data-field=reason]').fill('E2E 관계')
        with self.saving():
            form.locator('button[type=submit]').click()
        expect(self.page.locator('section:has(h2:has-text("관계"))').first).to_contain_text('사용 → CI-001')
        self.page.goto(self.url('/cis' + UUID_PATH.search(self.page.url).group(0)))
        link = self.opened('#dialog-ci_asset form')  # the item stands on an asset, and the asset shows it
        self.pick(link, 'asset_id')
        link.locator('[data-field=reason]').fill('E2E 자산 연결')
        with self.saving(): link.locator('button.primary').click()
        asset = self.page.locator('[data-section="연결 자산 · 관계"] a[href^="/assets/"]').first
        ident = asset.get_attribute('href')
        with self.page.expect_navigation(): asset.click()
        self.assertTrue(self.page.url.endswith(ident))
        expect(self.page.locator('[data-section="연결된 구성항목"] table')).to_contain_text('이 자산')
        self.page.goto(self.url('/work/cmdb'))
        baseline = self.opened('form[data-url="/api/v1/cmdb/baselines"]')
        baseline.locator('[data-field=name]').fill('E2E 기준선')
        with self.saving():
            baseline.locator('button[type=submit]').click()
        with self.page.expect_navigation(): self.page.locator('main a', has_text='E2E 기준선').click()
        expect(self.page.locator('h1')).to_have_text('E2E 기준선')
        expect(self.page.locator('main')).to_contain_text('추가 0 · 제거 0 · 변경 0')
        self.assert_search_bars_aligned()
        self.assert_clean()

    def test_13_stock_count_and_contract_expiry(self):
        self.login('stockadmin')
        self.page.goto(self.url('/inventory/counts'))
        form = self.opened('form[data-url="/api/v1/inventory/counts"]')
        form.locator('[data-field=stockroom_id]').select_option(label='IT 중앙 창고')
        form.locator('[data-field=reason]').fill('E2E 정기 실사')
        with self.saving():
            form.locator('button[type=submit]').click()
        self.page.fill('input[aria-label="USB 케이블 실사 수량"]', '3')
        with self.saving():
            self.page.click('form[data-url$="/record"] button[type=submit]')
        expect(self.page.locator('main')).to_contain_text('차이 1건')
        action = self.opened('form[data-url$="/actions"]:has(input[value=POST])')
        action.locator('[data-field=reason]').fill('E2E 반영')
        with self.saving():
            action.locator('button[type=submit]').click()
        expect(self.page.locator('.page-heading .badge')).to_have_text('반영 완료')
        self.page.goto(self.url('/inventory/movements'))
        expect(self.page.locator('main')).to_contain_text('실사 조정 입고')
        self.login('buyer')
        self.page.goto(self.url('/contracts'))
        expect(self.page.locator('main')).to_contain_text('만료 임박')
        with self.saving():  # generated contract detail (ADR-017): renewal dialog
            self.page.click('a.ticket-title:has-text("데모 유지보수 계약")')
        from datetime import timedelta
        from django.utils import timezone
        renew = self.opened('[data-command=renew] form')
        renew.locator('[name=code]').fill('E2E-RENEW-1')
        renew.locator('[name=ends_on]').fill((timezone.localdate() + timedelta(days=400)).isoformat())
        renew.locator('[name=amount]').fill('1000000')
        renew.locator('[name=reason]').fill('E2E 갱신')
        self.submit('[data-command=renew] form')
        expect(self.page.locator('main')).to_contain_text('E2E-RENEW-1')
        self.page.goto(self.url('/procurement/costs'))
        expect(self.page.locator('main')).to_contain_text('데모 유지보수 계약')
        self.assert_clean()

    def test_14_license_position_and_report(self):
        self.login('assetadmin')
        self.page.goto(self.url('/work/licenses'))
        expect(self.page.locator('main')).to_contain_text('Demo Soft Server OS')
        expect(self.page.locator('main')).to_contain_text('부족')
        self.page.goto(self.url('/reports'))
        form = self.opened('form[data-url="/api/v1/reports"]')
        form.locator('[data-field=code]').fill('E2E_ASSETS')
        form.locator('[data-field=name]').fill('E2E 자산 현황')
        form.locator('[data-field=dataset]').select_option('ASSETS_BY_STATUS')
        self.pick(form, 'recipients', 'employee')
        form.locator('[data-field=reason]').fill('E2E 보고서')
        with self.saving():
            form.locator('button[type=submit]').click()
        with self.saving():
            self.page.click('text=E2E 자산 현황')
        with self.saving():
            self.page.click('form[data-url$="/run"] button[type=submit]')
        expect(self.page.locator('main')).to_contain_text('CSV 내려받기')
        self.assert_clean()

    def test_15_generated_application_create_and_edit(self):
        import uuid
        from .models import Person, EntityDefinition, EntitySchemaVersion
        admin = Person.objects.get(user__username='orgadmin')
        entity = EntityDefinition.objects.create(organization=admin.organization, code='E2E_VENDOR', name='E2E 공급사')
        EntitySchemaVersion.objects.create(organization=admin.organization, entity=entity, version=1, name='E2E 공급사',
            fields=[{'key': 'vendor', 'label': '공급사', 'type': 'text', 'required': True}, {'key': 'score', 'label': '점수', 'type': 'integer', 'required': False}],
            schema_digest='e2e', published_by=admin, reason='E2E', request_id=uuid.uuid4())
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps'))
        form = self.page.locator('form[data-url-template="/api/v1/metadata/apps/{id}"]')
        form.locator('[data-url-param]').fill('E2E_VENDOR_APP')
        form.locator('[data-field=object]').select_option('ENT_E2E_VENDOR')
        form.locator('[data-field=title]').fill('E2E 공급사 앱')
        form.locator('[data-field=reason]').fill('E2E 앱 생성')
        with self.saving():
            form.locator('button[type=submit]').click()
        expect(self.page.locator('main')).to_contain_text('/apps/E2E_VENDOR_APP')
        self.page.goto(self.url('/apps/E2E_VENDOR_APP/new'))
        self.page.fill('[data-value=vendor]', 'E2E 상사')
        self.page.fill('[data-value=score]', '4')
        with self.saving():
            self.page.click('button[type=submit]')
        expect(self.page.locator('[data-value=vendor]')).to_have_value('E2E 상사')
        self.page.fill('[data-value=score]', '8')
        with self.saving():
            self.page.click('button[type=submit]')
        expect(self.page.locator('[data-value=score]')).to_have_value('8')
        self.page.goto(self.url('/apps'))
        with self.saving():
            self.page.click('text=E2E 공급사 앱')
        expect(self.page.locator('main')).to_contain_text('E2E 상사')
        self.assert_search_bars_aligned()
        self.assert_clean()

    def test_16_generated_purchasing_request_order_and_serialized_receipt(self):
        """Generated purchasing screens (ADR-017): request, approve, draft order, release, receive devices."""
        self.login('manager')
        self.page.goto(self.url('/procurement/requisitions/new'))
        self.page.locator('[data-field=item_id]').select_option(label='NOTEBOOK · 재고 노트북')
        self.page.fill('[data-field=quantity]', '1')
        self.page.locator('[data-field=currency]').select_option('KRW')
        self.page.fill('[data-field=max_unit_price]', '1500000')
        self.page.locator('[data-field=approver_id]').select_option(label='구매담당')
        self.page.fill('[data-field=reason]', 'E2E 노트북 구매')
        with self.page.expect_navigation(url='**/procurement/requisitions/*-*'):
            self.page.click('main form[data-config-form] button.primary')
        expect(self.page.locator('main')).to_contain_text('E2E 노트북 구매')
        request_url = self.page.url.replace(self.live_server_url, '')
        self.login('buyer')
        self.page.goto(self.url(request_url))
        decide = self.opened('[data-command=decide] form')
        decide.locator('[data-field=decision]').select_option('APPROVE')
        with self.saving():
            decide.locator('button.primary').click()
        order = self.opened('[data-command=order] form')
        order.locator('[data-field=supplier_id]').select_option(index=1)
        order.locator('[data-field=unit_price]').fill('1400000')
        with self.page.expect_navigation(url='**/procurement/orders/**'):
            order.locator('button.primary').click()
        release = self.opened('dialog[data-action=RELEASE] form')
        release.locator('[data-field=reason]').fill('E2E 발주 확정')
        with self.saving():
            release.locator('button.primary').click()
        order_url = self.page.url.replace(self.live_server_url, '')
        self.login('stockadmin')
        self.page.goto(self.url(order_url))
        receive = self.opened('[data-command=receive] form')
        receive.locator('[data-field=stockroom_id]').select_option(label='IT 중앙 창고')
        receive.locator('[data-field=quantity]').fill('1')
        receive.locator('[data-field=reference]').fill('E2E-DELIVERY-1')
        receive.locator('[data-lines=serials]').fill('E2E-NB-1,E2E-SN-1')
        receive.locator('[data-field=reason]').fill('E2E 입고')
        with self.saving():
            receive.locator('button.primary').click()
        expect(self.page.locator('main')).to_contain_text('E2E-DELIVERY-1 · 1개')
        expect(self.page.locator('main')).to_contain_text('E2E-NB-1 →')
        self.assert_clean()

    def test_17_report_designer_bar_chart(self):
        self.create_incident('E2E 보고서 디자이너 장애')
        self.login('manager')
        self.page.goto(self.url('/reports'))
        form = self.page.locator('#report-designer')
        form.locator('[name=code]').fill('E2E_DESIGN')
        form.locator('[name=name]').fill('E2E 장애 상태 그래프')
        form.locator('[name=object]').select_option('INCIDENT')
        expect(form.locator('[name=group1] option[value=status]')).to_have_count(1)
        form.locator('[name=group1]').select_option('status')
        form.locator('[name=chart]').select_option('BAR')
        form.locator('[name=reason]').fill('E2E 디자이너')
        with self.page.expect_navigation(url='**/reports/*-*'):
            form.locator('button[type=submit]').click()
        with self.saving():
            self.page.click('form[data-url$="/run"] button[type=submit]')
        expect(self.page.locator('svg rect.chart-bar').first).to_be_visible()
        expect(self.page.locator('main')).to_contain_text('CSV 내려받기')
        self.assert_clean()

    def test_18_application_designer_visual_editor(self):
        """Visual Application Designer (R1, ADR-056): columns, dialogs, preview and history without JSON."""
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps/ASSET'))
        editor = self.page.locator('[data-app-editor]')
        columns = editor.locator('[data-columns] li')
        first, second = columns.nth(0).get_attribute('data-key'), columns.nth(1).get_attribute('data-key')
        columns.nth(1).locator('button', has_text='◀').click()
        expect(editor.locator('[data-columns] li').first).to_have_attribute('data-key', second)
        verify = editor.locator('details[data-dialog="actions.VERIFY"]')
        verify.locator('summary').click()
        verify.locator('[data-dialog-field=label]').fill('E2E 실물 확인')
        verify.locator('[data-dialog-field=label]').press('Tab')
        move = editor.locator('details[data-dialog="actions.MOVE"]')
        move.locator('summary').click()
        self.hide_button(move)
        expect(editor.locator('[data-preview] th').first).to_be_visible()
        self.page.fill('[data-field=reason]', 'E2E 시각 편집')
        with self.saving():
            self.page.click('form[data-url$="/apps/ASSET"] button.primary[type=submit]')
        saved = self.page.request.get(self.url('/api/v1/metadata/apps/ASSET')).json()
        self.assertEqual(saved['list_columns'][:2], [second, first])
        self.assertEqual(saved['dialogs']['actions'], {'VERIFY': {'label': 'E2E 실물 확인'}, 'MOVE': {'hidden': True}})
        expect(self.page.locator('[data-app-editor]')).to_contain_text('E2E 시각 편집')  # save history
        self.assert_clean()

    def hide_button(self, dialog):
        dialog.locator('[data-dialog-field=hidden]').click()
        self.page.click('.confirm-dialog button.primary')
        expect(dialog.locator('[data-dialog-field=hidden]')).to_be_checked()

    def test_18c_hiding_a_button_says_what_it_does(self):
        """The designer tells what hiding a button means before it does so, and why the edit button cannot be hidden."""
        incident = self.create_incident()
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps/INCIDENT'))
        entry = lambda name: self.page.locator(f'details[data-dialog="{name}"]')
        ask = self.page.locator('.confirm-dialog')
        start, hidden = entry('actions.START'), entry('actions.START').locator('[data-dialog-field=hidden]')
        start.locator('summary').click()
        hidden.click()  # a button that completes a stage
        expect(ask).to_contain_text('[접수] 버튼을 숨기시겠습니까?')
        expect(ask).to_contain_text("'접수' 단계를 끝내는 버튼입니다")
        expect(ask).to_contain_text('서버도 처리를 막습니다')
        self.shot('hide-stage-button')
        ask.locator('button.secondary').click()
        expect(hidden).not_to_be_checked()
        self.assertNotIn('hidden', self.page.locator('[data-json=dialogs]').input_value())
        hidden.click()
        self.page.keyboard.press('Escape')
        expect(hidden).not_to_be_checked()
        self.hide_button(start)
        expect(start.locator('summary')).to_contain_text('숨김 (단계를 끝내는 버튼)')
        expect(hidden).to_be_focused()
        hidden.click()  # shown again without a question
        expect(ask).to_have_count(0)
        expect(start.locator('summary')).not_to_contain_text('숨김')
        self.hide_button(start)
        wait = entry('actions.WAIT')  # does not complete a stage: only the note on what is blocked
        wait.locator('summary').click()
        wait.locator('[data-dialog-field=hidden]').click()
        expect(ask).to_contain_text('서버도 처리를 막습니다')
        expect(ask).not_to_contain_text('끝내는 버튼')
        ask.locator('button.secondary').click()
        wait.locator('.code-guide-help').click()
        expect(self.page.locator('#code-guide-bubble')).to_contain_text('[역할 관리]')
        self.page.fill('form[data-url$="/apps/INCIDENT"] [data-field=reason]', 'E2E 버튼 숨김')
        with self.saving():
            self.page.click('form[data-url$="/apps/INCIDENT"] button.primary[type=submit]')
        self.page.goto(self.url('/console/apps/KNOWLEDGE'))
        edit = entry('edit.edit')
        edit.locator('summary').click()
        expect(edit.locator('[data-dialog-field=hidden]')).to_be_disabled()
        edit.locator('.code-guide-help').click()
        expect(self.page.locator('#code-guide-bubble')).to_contain_text('수정 버튼에는 숨기기 설정이 없습니다')
        self.shot('edit-button-cannot-be-hidden')
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident}'))
        expect(self.page.locator('.stage-steps li').first).to_be_visible()
        start = self.page.locator('[data-dialog-open=stage-START]')
        expect(start).to_have_count(0)
        # a screen that was opened while the button was still shown: the server refuses and nothing changes
        from desk.models import Membership, MetaApp, Ticket
        apps = MetaApp.objects.filter(kind='SYSTEM', object__key='INCIDENT', organization=Ticket.objects.get(id=incident).organization)
        hiding = apps.get().dialogs
        self.assertTrue(hiding['actions']['START']['hidden'])
        apps.update(dialogs={})
        self.page.reload()
        start.click()
        member = Membership.objects.filter(person__user__username='agent', group__active=True).order_by('-group__triage').first()
        self.page.select_option('dialog[data-action=START] [name=assignee_id]', str(member.person_id))
        apps.update(dialogs=hiding)
        self.page.click('dialog[data-action=START] button.primary')
        expect(self.page.locator('dialog[data-action=START] .form-error')).to_contain_text('[접수] 버튼은 쓰지 않도록 설정되어 있어')
        self.shot('hidden-button-refused')
        self.assertEqual(Ticket.objects.get(id=incident).status, 'NEW')
        apps.update(dialogs={})
        self.page.click('dialog[data-action=START] button.primary')  # shown again: the same form goes through
        expect(self.page.locator('.page-heading .badge')).to_have_text('처리')
        self.problems = [p for p in self.problems if '403' not in p]  # the refusal above
        self.assert_clean()

    def test_18b_application_designer_many_sections(self):
        """The incident app ships more than ten sections: fold, find, reorder, add and save (ADR-068)."""
        self.login('orgadmin')
        self.page.goto(self.url('/console/apps/INCIDENT'))
        editor = self.page.locator('[data-app-editor]')
        cards = editor.locator('[data-section]')
        before = cards.count()
        self.assertGreater(before, 10)
        expect(editor.get_by_label('섹션 펼치기', exact=True)).to_have_count(before)  # many sections open folded
        moved = cards.nth(before - 1).get_by_label('섹션 제목').input_value()
        order = cards.nth(before - 1).get_by_label('섹션 순서')
        order.fill('2'); order.press('Tab')
        expect(cards.nth(1).get_by_label('섹션 제목')).to_have_value(moved)
        editor.get_by_label('섹션 찾기').fill(moved)
        expect(cards.nth(1)).to_be_visible()
        expect(editor.locator('[data-section]:visible')).not_to_have_count(before)
        editor.get_by_label('속성 섹션 추가').click()
        expect(cards).to_have_count(before + 1)
        added = cards.nth(before)
        added.get_by_label('섹션 제목').fill('E2E 추가 섹션')
        added.get_by_label('섹션에 속성 추가').first.select_option('number')
        added.locator('button', has_text='+ 추가').click()
        self.page.fill('[data-field=reason]', 'E2E 섹션 확장')
        with self.saving():
            self.page.click('form[data-url$="/apps/INCIDENT"] button.primary[type=submit]')
        saved = self.page.request.get(self.url('/api/v1/metadata/apps/INCIDENT')).json()['sections']
        self.assertEqual((len(saved), saved[1]['title'], saved[-1]), (before + 1, moved, {'title': 'E2E 추가 섹션', 'attributes': ['number']}))
        self.assert_clean()

    def test_19_start_center_visual_editor_and_service_area(self):
        """Start center visual editor and system-area dashboards (D1/D4, ADR-060): build a service dashboard without JSON."""
        self.login('orgadmin')
        self.page.goto(self.url('/console/start-centers'))
        self.page.fill('[data-field=code]', 'E2E_SERVICE')
        self.page.fill('[data-field=name]', 'E2E 서비스 현황')
        self.page.select_option('[data-field=area]', 'SERVICE')
        self.page.check('[data-field=active]')
        editor = self.page.locator('[data-start-center-editor]')
        editor.locator('button[aria-label="지표 묶음 추가"]').click()
        editor.locator('button[aria-label="지표 추가"]').click()
        editor.locator('[aria-label="이름"]').first.fill('E2E 승인 대기')
        editor.locator('[aria-label="지표 원천"]').select_option('metric:PENDING_APPROVALS')
        editor.locator('button[aria-label="업무 메뉴 추가"]').click()
        editor.locator('.start-center-editor-portlet').nth(2).get_by_label('메뉴 영역').select_option('SERVICE')
        editor.locator('.start-center-editor-portlet').nth(0).locator('button[aria-label="포틀릿 삭제"]').click()  # drop the default inbox
        editor.locator('.start-center-editor-portlet').nth(1).locator('button[aria-label="위로"]').first.click()  # menu before metrics
        editor.locator('button[aria-label="머리 버튼 추가"]').click()
        editor.locator('[aria-label="이름"]').first.fill('E2E 서비스 요청')
        editor.locator('[aria-label="내부 경로(/...)"]').first.fill('/catalog')
        with self.saving():
            self.page.click('form[data-url="/api/v1/start-centers"] button[type=submit]')
        saved = self.page.request.get(self.url('/api/v1/start-centers')).json()['items']
        center = next(x for x in saved if x['code'] == 'E2E_SERVICE')
        self.assertEqual((center['area'], [p['type'] for p in center['portlets']]), ('SERVICE', ['MENU', 'METRICS']))
        self.page.goto(self.url('/systems/service'))
        expect(self.page.locator('.start-center-metrics')).to_contain_text('E2E 승인 대기')
        expect(self.page.locator('.start-center-actions a.primary')).to_have_text('E2E 서비스 요청')
        expect(self.page.locator('.start-center-menu')).to_contain_text('서비스 카탈로그')
        self.page.goto(self.url('/systems/service?classic=1'))
        expect(self.page.locator('.start-center-metrics')).to_have_count(0)
        self.assert_clean()

    def test_home_block_is_hidden_and_shown_again_and_counts_match_the_menu(self):
        """[숨기기] keeps a block of the home in the editor (ADR-112); 내가 할 일 is the sum of the two menu entries."""
        self.login('orgadmin')
        systems = self.page.locator('.start-center-grid h2', has_text='업무 시스템')
        self.page.goto(self.url('/'))
        expect(self.page.locator('.todo-count')).to_be_visible()
        expect(systems).to_have_count(0)  # shipped hidden
        self.page.goto(self.url('/console/start-centers'))
        self.page.get_by_role('link', name='STD_HOME', exact=True).click()
        block = self.page.locator('.start-center-editor-portlet', has_text='업무 시스템').first
        for button, badge, shown in (('포틀릿 보이기', 0, 1), ('포틀릿 숨기기', 1, 0)):
            block.get_by_role('button', name=button).click()
            expect(block.locator('.badge')).to_have_count(badge)
            with self.saving():
                self.page.click('form[data-url^="/api/v1/start-centers/"] .form-footer button')
            expect(systems).to_have_count(shown)  # the preview below the form
            expect(block).to_be_visible()
            home = self.new_page(self.context)
            home.goto(self.url('/'))
            expect(home.locator('.start-center-grid h2', has_text='업무 시스템')).to_have_count(shown)
            home.close()
        # the manager approves and handles: the block, its two parts and the menu say the same
        self.login('manager')
        self.page.goto(self.url('/'))
        number = lambda text: int(re.search(r'(\d+)건', text).group(1))
        parts = [number(x) for x in self.page.locator('.todo-description a').all_inner_texts()]
        self.assertEqual((len(parts), number(self.page.locator('.todo-count').inner_text())), (2, sum(parts)))
        for path, count in zip(('/tasks/work', '/tasks/approvals'), parts):
            menu = re.search(r'\d+', self.page.locator(f'aside a[href="{path}"], nav a[href="{path}"]').first.inner_text())
            self.assertEqual(int(menu.group()) if menu else 0, count, path)
        self.assert_clean()

    def test_home_cards_per_row_are_chosen_in_the_editor(self):
        """"한 행의 카드 수" 1 to 8 of 지표 묶음 and 바로가기 카드 (ADR-116): saved, and that many stand in the first row."""
        self.login('orgadmin')
        self.page.set_viewport_size({'width': 1920, 'height': 1080})
        self.page.goto(self.url('/console/start-centers'))
        self.page.fill('[data-field=code]', 'E2E_ROW')
        self.page.fill('[data-field=name]', 'E2E 한 행의 카드 수')
        self.page.fill('[data-field=priority]', '1')
        self.page.check('[data-field=active]')
        links = [{'label': f'이동 {n}', 'path': '/notifications'} for n in range(9)]
        metrics = [{'label': f'지표 {n}', 'metric': 'UNREAD_NOTIFICATIONS'} for n in range(8)]
        self.page.click('.app-editor-advanced > summary')
        for name, value in (('roles', ['EVERYONE']), ('portlets', [{'type': 'METRICS', 'title': 'E2E 지표', 'items': metrics}, {'type': 'LINKS', 'title': 'E2E 카드', 'width': 'FULL', 'links': links}])):
            area = self.page.locator(f'[data-json={name}]')
            area.fill(json.dumps(value))
            area.dispatch_event('change')
        blocks = self.page.locator('.start-center-editor-portlet')
        expect(blocks.nth(1).get_by_label('한 행의 카드 수', exact=True)).to_have_count(0)  # a plain list has no cards
        blocks.nth(1).get_by_label('표시 방식').select_option('CARDS')
        with self.saving():
            self.page.click('form[data-url="/api/v1/start-centers"] button[type=submit]')
        first_row = """e => { const tops = [...e.children].map(x => Math.round(x.getBoundingClientRect().top)); return tops.filter(t => t === tops[0]).length; }"""
        grids = ('.start-center-metrics', '.start-center-cards')
        home = self.new_page(self.context)
        home.set_viewport_size({'width': 1920, 'height': 1080})
        home.goto(self.url('/'))
        self.assertEqual(home.locator(grids[0]).evaluate(first_row), 3)  # nothing chosen: as before
        for count in range(1, 9):
            for i in (0, 1):
                blocks.nth(i).get_by_label('한 행의 카드 수', exact=True).select_option(str(count))
            with self.saving():
                self.page.click('form[data-url^="/api/v1/start-centers/"] .form-footer button')
            expect(blocks.nth(0).get_by_label('한 행의 카드 수', exact=True)).to_have_value(str(count))
            home.reload()
            for grid in grids:
                self.assertEqual(home.locator(grid).evaluate(first_row), count, grid)
        # eight in a row never push the text out of a card: a narrower window takes fewer, a phone one
        fits = """e => [...e.children].every(x => x.scrollWidth <= x.clientWidth + 1) && document.documentElement.scrollWidth <= innerWidth"""
        for width, most in ((1440, 8), (1280, 8), (900, 8), (390, 1)):
            home.set_viewport_size({'width': width, 'height': 900})
            for grid in grids:
                self.assertTrue(home.locator(grid).evaluate(fits), (grid, width))
                self.assertLessEqual(home.locator(grid).evaluate(first_row), most, (grid, width))
        blocks.nth(0).get_by_label('한 행의 카드 수', exact=True).select_option('')
        with self.saving():
            self.page.click('form[data-url^="/api/v1/start-centers/"] .form-footer button')
        home.set_viewport_size({'width': 1920, 'height': 1080})
        home.reload()
        self.assertEqual(home.locator(grids[0]).evaluate(first_row), 3)
        home.close()
        self.assert_clean()

    def test_stage_name_and_button_are_set_in_the_workflow_designer(self):
        from uuid import uuid4
        from desk import process_engine
        from desk.models import Person, ProcessDefinition, RoleGrant
        manager, operator = (Person.objects.get(user__username=u) for u in ('manager', 'orgadmin'))
        RoleGrant.objects.get_or_create(organization=manager.organization, person=operator, role='DEVELOPER')
        incident_id = self.create_incident()
        self.login('orgadmin')
        self.page.goto(self.url('/console/workflows'))
        self.page.click('[data-stage-workflow=INCIDENT] button')
        with self.page.expect_navigation(url='**/console/workflows/*-*'):
            self.page.click('.confirm-dialog button.primary')
        self.page.locator('[data-node-picker] button', has_text='처리').first.click()
        node = self.page.locator('.selected-node')
        node.locator('[data-p=label]').fill('조치')
        expect(node.locator('[data-stage-setting=button]')).to_have_value('처리완료')
        node.locator('[data-stage-setting=button]').fill('조치 완료')
        node.locator('[data-stage-action=ASSIGN] .code-guide-help').click()  # turning a stage action off is not the same as hiding a button
        expect(self.page.locator('#code-guide-bubble')).to_contain_text('처리도 막힙니다')
        self.page.keyboard.press('Escape')
        self.page.locator('[data-node-picker] button', has_text='종료').first.click()
        self.page.locator('.selected-node [data-stage-setting=reopen_days]').fill('5')
        self.page.fill('[name=reason]', 'E2E 단계 명칭')
        with self.saving():
            self.page.click('#process-editor .configuration-savebar button')
        draft = ProcessDefinition.objects.get(code='ITSM_INCIDENT')
        self.assertEqual(draft.validation_errors, [])
        process_engine.publish_version(operator, draft, draft.draft, process_engine.digest(draft.draft), manager, 'E2E', uuid4())
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        expect(self.page.locator('.stage-steps li').nth(2)).to_contain_text('조치')
        self.act('START')
        expect(self.page.locator('[data-dialog-open=stage-RESOLVE]')).to_have_text('조치 완료')
        self.assert_clean()

    def test_20_workflow_stage_actions_and_change_work_orders(self):
        """Standard change workflow edited in the designer (ADR-063), then the Y/N question and work orders on a change."""
        from datetime import timedelta
        from uuid import uuid4
        from django.utils import timezone
        from desk import change_control, process_engine
        from desk.models import Membership, Person, ProcessDefinition, RoleGrant
        manager, operator = (Person.objects.get(user__username=u) for u in ('manager', 'orgadmin'))
        RoleGrant.objects.get_or_create(organization=manager.organization, person=operator, role='DEVELOPER')
        self.login('orgadmin')
        self.page.goto(self.url('/console/workflows'))
        self.page.click('[data-stage-workflow=CHANGE] button')
        with self.page.expect_navigation(url='**/console/workflows/*-*'):
            self.page.click('.confirm-dialog button.primary')
        self.page.locator('[data-node-picker] button', has_text='작업 중').first.click()
        rule = self.page.locator('.selected-node [data-stage-action=WORK_ORDER]')
        rule.get_by_label('다음 단계 전 필수').check()
        self.page.fill('[name=reason]', 'E2E 작업 중 단계는 작업 지시 필수')
        with self.saving():
            self.page.click('#process-editor .configuration-savebar button')
        self.page.locator('[data-node-picker] button', has_text='작업 중').first.click()
        expect(self.page.locator('.selected-node [data-stage-action=WORK_ORDER]').get_by_label('다음 단계 전 필수')).to_be_checked()
        draft = ProcessDefinition.objects.get(code='ITSM_CHANGE')
        self.assertEqual(draft.validation_errors, [])
        process_engine.publish_version(operator, draft, draft.draft, process_engine.digest(draft.draft), manager, 'E2E', uuid4())
        member = Membership.objects.filter(person__user__username='agent', group__active=True).select_related('person').first()
        out, _ = change_control.create_change(manager, {'title': 'E2E 작업 지시', 'description': '설명', 'group_id': str(member.group_id), 'assignee_id': str(member.person_id)}, uuid4(), None)
        change = change_control.ChangeRequest.objects.get(id=out['id'])
        change_control.move(manager, 'CHANGE', change, 'ASSESSMENT', uuid4())
        self.login('agent')
        self.page.goto(self.url(f'/work/changes/{change.id}'))
        choice = self.page.locator('[data-choice=WORK_ORDER]')
        expect(choice.locator('[data-dialog-open]')).to_be_hidden()
        choice.locator('input[value=Y]').check()
        choice.locator('[data-dialog-open]').click()
        self.page.locator('dialog[open] [data-dialog-close]').click()
        expect(self.page.locator('dialog[open]')).to_have_count(0)
        self.command('wo_create', selects={'group_id': {'value': str(member.group_id)}, },
                     fills={'title': 'DB 패치', 'instructions': '패치 후 재기동'}, picks={'assignee_ids': 'agent'})
        expect(self.page.locator('main')).to_contain_text('DB 패치')
        choice.locator('input[value=N]').click()
        expect(choice.locator('p.form-error')).to_contain_text('진행 중인 작업지시')
        expect(choice.locator('input[value=Y]')).to_be_checked()
        self.problems[:] = [x for x in self.problems if 'status of 409' not in x]  # the refusal just checked
        change = change_control.ChangeRequest.objects.get(id=change.id)
        change.planned_start = timezone.now()
        change.planned_end = change.planned_start + timedelta(hours=2)
        change_control.move(manager, 'CHANGE', change, 'IMPLEMENTING', uuid4())
        self.page.reload()
        expect(choice.locator('input[value=N]')).to_be_disabled()
        self.assert_clean()

    def test_21_workflow_that_moves_stages(self):
        """A problem workflow made from the stages of the process, extended, simulated and run (ADR-065)."""
        from uuid import uuid4
        from desk import process_engine, stages
        from desk.models import Membership, ObjectProcessBinding, Person, Problem, ProcessDefinition, ProcessRun, RoleGrant
        manager, operator, agent = (Person.objects.get(user__username=u) for u in ('manager', 'orgadmin', 'agent'))
        RoleGrant.objects.get_or_create(organization=manager.organization, person=operator, role='DEVELOPER')
        self.login('orgadmin')
        self.page.goto(self.url('/console/workflows/new'))
        self.page.select_option('#process-object', 'PROBLEM')
        self.page.fill('[name=code]', 'E2E_PROBLEM_FLOW')
        self.page.fill('[name=name]', 'E2E 문제 흐름')
        with self.saving():
            self.page.click('#process-create button[type=submit]')
        picker = self.page.locator('[data-node-picker] button')
        expect(picker).to_have_count(5)
        picker.nth(2).click()
        self.page.click('[data-process-add-parallel]')
        expect(picker).to_have_count(9)
        picker.nth(6).click()
        self.page.locator('.selected-node [data-p=label]').fill('로그 분석')
        # walk the edited flow without saving it
        self.page.click('[data-process-simulate]')
        dialog = self.page.locator('#process-simulator')
        for button in ('완료', '완료', '완료', '완료'):
            dialog.locator('[data-simulator-open] button', has_text=button).first.click()
        expect(dialog.locator('[data-simulator-log]')).to_contain_text('근본 원인')
        dialog.locator('[data-simulator-open] button').first.click()
        expect(dialog.locator('[data-simulator-open]')).to_contain_text('흐름이 끝났습니다')
        self.shot('workflow-simulator')
        dialog.locator('[data-simulator-close]').click()
        self.page.locator('[data-process-canvas]').scroll_into_view_if_needed()
        self.shot('workflow-designer')
        self.check_diagram(picker)
        self.page.fill('#process-editor [name=reason]', 'E2E 병렬 분석 추가')
        with self.saving():
            self.page.click('#process-editor .configuration-savebar button')
        draft = ProcessDefinition.objects.get(code='E2E_PROBLEM_FLOW')
        self.assertEqual(set(draft.draft['positions']), {n['key'] for n in draft.draft['nodes']})
        self.page.reload()  # the chosen places are kept, until the drawing is arranged again
        expect(self.page.locator('[data-diagram-auto]')).to_be_enabled()
        self.shot('workflow-designer-moved')
        self.page.click('[data-diagram-auto]')
        self.page.fill('#process-editor [name=reason]', 'E2E 자동 배치')
        with self.saving():
            self.page.click('#process-editor .configuration-savebar button')
        draft.refresh_from_db(); self.assertEqual(draft.draft['positions'], {})
        self.assertEqual(draft.validation_errors, [])
        version = process_engine.publish_version(operator, draft, draft.draft, process_engine.digest(draft.draft), manager, 'E2E', uuid4())
        ObjectProcessBinding.objects.create(organization=manager.organization, object_key='PROBLEM', version=version, auto_start=True, active=True, updated_by=operator, reason='E2E')
        from desk import change_control
        group = Membership.objects.filter(person=agent, group__active=True).first().group_id
        out, _ = change_control.create_problem(agent, dict(title='E2E 단계 흐름', description='설명', group_id=str(group)), uuid4(), None)
        run = ProcessRun.objects.get(object_key='PROBLEM', object_id=out['id'])
        self.login('agent')
        self.page.goto(self.url(f'/processes/{run.id}'))
        self.page.locator('[data-stage-input=assignee_id]').select_option(str(agent.id))
        self.shot('workflow-task')
        with self.saving():
            self.page.click('form[data-kind=flow-act] button.primary')
        self.assertEqual(Problem.objects.get(id=out['id']).status, 'ANALYSIS')
        # the parallel steps of the stage are finished on the record itself, which stays where it is
        self.page.goto(self.url(f"/work/problems/{out['id']}"))
        steps = self.page.locator('.open-steps li')
        expect(steps).to_have_count(1)
        steps.locator('[data-dialog-open]').click()
        with self.saving():
            steps.locator('dialog[open] button.primary').click()
        expect(steps).to_have_count(2)
        self.assertEqual(self.diagram(), {'시작': 'done', '접수': 'done', '원인 분석': 'done', '병렬 분기': 'done', '로그 분석': 'now', '병렬 업무 2': 'now', '병렬 합류': 'todo', '해결': 'todo', '종료': 'todo'})
        steps.filter(has_text='로그 분석').locator('[data-dialog-open]').click()
        self.shot('workflow-record')
        with self.saving():
            steps.filter(has_text='로그 분석').locator('dialog[open] button.primary').click()
        expect(steps).to_have_count(1)
        self.assertIn('/work/problems/', self.page.url)
        # an open problem goes back to the plain buttons and under the workflow again
        self.login('orgadmin')
        self.page.goto(self.url('/console/objects/PROBLEM'))
        self.opened('#workflow-switch')
        self.page.fill('#workflow-switch [name=reason]', 'E2E 해제')
        self.page.click('#workflow-switch [value=STOP]')
        expect(self.page.get_by_text('워크플로우로 진행 중 0건')).to_be_visible()
        self.assertEqual(ProcessRun.objects.get(id=run.id).status, 'CANCELLED')
        self.shot('workflow-switch')
        self.assert_clean()

    def test_22_change_workflow_with_its_own_approvers(self):
        """The first draft of the change workflow, an approval step without a separate approval line, and the record screen (ADR-065)."""
        from datetime import timedelta
        from uuid import uuid4
        from django.utils import timezone
        from desk import change_control, process_engine
        from desk.models import ChangeRequest, ConfigurationItem, Membership, ObjectProcessBinding, Person, ProcessDefinition, ProcessRun, RoleGrant
        manager, operator, agent = (Person.objects.get(user__username=u) for u in ('manager', 'orgadmin', 'agent'))
        RoleGrant.objects.get_or_create(organization=manager.organization, person=operator, role='DEVELOPER')
        self.login('orgadmin')
        self.page.goto(self.url('/console/workflows/new'))
        self.page.select_option('#process-object', 'CHANGE')
        self.page.fill('[name=code]', 'E2E_CHANGE_FLOW')
        self.page.fill('[name=name]', 'E2E 변경 흐름')
        with self.saving():
            self.page.click('#process-create button[type=submit]')
        self.page.locator('[data-node-picker] button', has_text='변경 승인').first.click()
        node = self.page.locator('.selected-node')
        expect(node.locator('[data-p=selectorKind]')).to_be_visible()
        expect(node.locator('[data-p=selectorIds] option:checked')).to_have_text('승인자')
        node.locator('[data-p=label]').fill('CAB 승인')
        node.locator('[data-p=timeout_minutes]').fill('1440')
        node.locator('[data-p=timeout]').select_option('step_2')  # a refusal goes back to the plan (ADR-070)
        self.page.locator('[data-process-canvas]').scroll_into_view_if_needed()
        self.shot('change-designer')
        self.page.fill('#process-editor [name=reason]', 'E2E')
        with self.saving():
            self.page.click('#process-editor .configuration-savebar button')
        draft = ProcessDefinition.objects.get(code='E2E_CHANGE_FLOW')
        self.assertEqual(draft.validation_errors, [])
        approval = next(n for n in draft.draft['nodes'] if n['label'] == 'CAB 승인')
        self.assertEqual((approval['type'], approval['selector']['ids'], 'version_id' in approval, approval['timeout_minutes'], approval['timeout']), ('APPROVAL', ['approver'], False, 1440, 'step_2'))
        version = process_engine.publish_version(operator, draft, draft.draft, process_engine.digest(draft.draft), manager, 'E2E', uuid4())
        ObjectProcessBinding.objects.create(organization=manager.organization, object_key='CHANGE', version=version, auto_start=True, active=True, updated_by=operator, reason='E2E')
        start, group = timezone.now() + timedelta(days=40), Membership.objects.filter(person=agent, group__active=True).first().group_id
        ci = ConfigurationItem.objects.filter(organization=manager.organization).first()
        out, _ = change_control.create_change(agent, dict(title='E2E 변경', description='설명', group_id=str(group), impact=1, likelihood=1, implementation_plan='작업', backout_plan='복구', test_plan='시험',
                                                          planned_start=start.isoformat(), planned_end=(start + timedelta(hours=1)).isoformat(), ci_ids=[str(ci.id)]), uuid4(), None)
        run = ProcessRun.objects.get(object_key='CHANGE', object_id=out['id'])
        self.login('agent')
        for picks in ({'assignee_id': str(agent.id)}, {'approver_ids': [str(manager.id)]}):
            self.page.goto(self.url(f'/processes/{run.id}'))
            for name, value in picks.items(): self.page.locator(f'[data-stage-input={name}]').select_option(value)
            self.shot('change-step-' + next(iter(picks)))
            with self.saving():
                self.page.click('form[data-kind=flow-act] button.primary')
        self.login('manager')
        self.page.goto(self.url(f"/work/changes/{out['id']}"))
        states = self.diagram('change-progress')
        self.assertEqual((states['변경계획'], states['승인 필요 여부'], states['CAB 승인'], states['처리']), ('done', 'done', 'now', 'todo'))
        step = self.page.locator('.open-steps li', has_text='CAB 승인')
        step.locator('[data-dialog-open]').click()
        self.shot('change-approval')
        with self.saving():
            step.locator('dialog[open] button.primary').click()
        self.assertEqual(ChangeRequest.objects.get(id=out['id']).status, 'SCHEDULED')
        self.assert_clean()

    def check_diagram(self, picker):
        """The cards of the designer: chosen, moved with the mouse and the keys, enlarged and arranged again (ADR-103)."""
        canvas, auto = self.page.locator('[data-process-canvas]'), self.page.locator('[data-diagram-auto]')
        card = canvas.locator('[data-node]', has_text='로그 분석')
        expect(canvas.locator('.fx-tab-text')).to_have_text(['접수', '원인 분석', '해결', '종료'])
        expect(auto).to_be_disabled()
        card.click()
        expect(self.page.locator('.selected-node [data-p=label]')).to_have_value('로그 분석')
        expect(card).to_have_class(re.compile('selected'))
        card.scroll_into_view_if_needed()
        box = card.bounding_box()
        self.page.mouse.move(box['x'] + 60, box['y'] + 20); self.page.mouse.down()
        self.page.mouse.move(box['x'] + 100, box['y'] + 60, steps=4); self.page.mouse.up()
        expect(auto).to_be_enabled()
        self.assertGreater(card.bounding_box()['x'], box['x'] + 20)
        auto.click(); expect(auto).to_be_disabled()
        card.focus(); before = card.get_attribute('transform'); self.page.keyboard.press('ArrowRight'); self.page.keyboard.press('ArrowRight')
        expect(card).to_be_focused()
        x = lambda value: float(re.match(r'translate\(([\d.]+)', value)[1])
        self.assertAlmostEqual(x(card.get_attribute('transform')), x(before) + 40, delta=1)
        size = self.page.locator('[data-zoom-value]')
        self.page.click('[data-zoom=out]'); self.page.click('[data-zoom=out]'); smaller = size.inner_text()
        self.page.click('[data-zoom=in]'); self.assertNotEqual(size.inner_text(), smaller)
        self.page.click('[data-zoom=fit]')

    def diagram(self, name='workflow-progress'):
        """States of the cards in the progress diagram of the record on the screen."""
        self.page.click('[data-dialog-open=workflow-diagram]')
        cards = self.page.locator('#workflow-diagram [data-node]')
        expect(cards.first).to_be_visible()
        self.shot(name)
        found = cards.evaluate_all("list => list.map(g => [g.querySelector('title').textContent.split('\\n')[0], ['done', 'now', 'todo', 'skip', 'stopped'].find(c => g.classList.contains(c))])")
        self.page.locator('#workflow-diagram [data-dialog-close]').click()
        expect(self.page.locator('#workflow-diagram')).to_be_hidden()
        return dict(found)

    def test_progress_diagram_of_a_record_without_a_workflow(self):
        incident_id = self.create_incident()
        self.login('manager')
        self.page.goto(self.url(f'/work/incidents/{incident_id}'))
        self.assertEqual(self.diagram('stages-progress'), {'등록': 'done', '접수': 'now', '처리': 'todo', '종료': 'todo'})
        self.act('START')
        self.assertEqual(self.diagram(), {'등록': 'done', '접수': 'done', '처리': 'now', '종료': 'todo'})  # after a press the record stays where it is
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.assertEqual(self.diagram('stages-progress-phone')['처리'], 'now')
        self.assert_clean()

    def test_a_cancelled_change_keeps_the_stages_it_finished(self):
        """접수 stays 완료 with its person after [변경 취소] in 변경계획 (K-8)."""
        from desk.models import ConfigurationItem, Person
        from desk.change_control import create_change
        import uuid
        agent = Person.objects.get(user__username='agent')
        made, _ = create_change(agent, dict(title='E2E 변경 취소', description='확인', type='NORMAL', impact=2, likelihood=2, group_id=str(agent.membership_set.first().group_id),
                                            ci_ids=[str(ConfigurationItem.objects.filter(organization=agent.organization).first().id)]), uuid.uuid4(), None)
        self.login('manager')
        self.page.goto(self.url(f"/work/changes/{made['id']}"))
        self.act('SUBMIT')
        self.act('CANCEL', reason='중복 등록')
        received = self.page.locator('.stage-steps li', has_text='접수').first
        expect(received).to_have_class(re.compile('stage-done')); expect(received).to_contain_text('완료 · ')
        states = self.diagram('change-cancelled')
        self.assertEqual((states['등록'], states['접수'], states['변경계획'], states['종료']), ('done', 'done', 'todo', 'stopped'))
        self.assert_clean()

    def shot(self, name):
        folder = os.environ.get('E2E_SHOTS')
        if folder: self.page.screenshot(path=os.path.join(folder, name + '.png'), full_page=False)

    def test_23_configuration_release_compare_approve_apply(self):
        """A package file is compared, approved by another person and applied from the console (ADR-067)."""
        import json
        from .models import Person, PriorityRule, RoleGrant
        from .packages import dumps, export
        operator = Person.objects.get(user__username='orgadmin')
        for person, role in ((operator, 'SERVICE_MANAGER'), (Person.objects.get(user__username='agent'), 'SOLUTION_OPERATOR')):
            RoleGrant.objects.get_or_create(organization=person.organization, person=person, role=role)
        manifest = json.loads(dumps(export(operator.organization)))
        manifest['components'].append(dict(kind='priority_matrix', key='INCIDENT', object_key='INCIDENT', data=dict(matrix=[[1, 1, 1], [2, 3, 4], [3, 4, 5]])))
        manifest['components'].append(dict(kind='property', key='report.max_rows', object_key='', data=dict(value='100')))
        self.login('orgadmin')
        self.page.goto(self.url('/console/packages'))
        form = self.opened('#release-create form')
        form.locator('[data-field=title]').fill('E2E 이관')
        form.locator('input[type=file]').set_input_files(dict(name='package.json', mimeType='application/json', buffer=json.dumps(manifest).encode()))
        expect(form.locator('textarea')).to_have_value(re.compile('priority_matrix'))
        with self.page.expect_navigation(url='**/console/packages/releases/*'):
            form.locator('button[type=submit]').click()
        address = self.page.url
        expect(self.page.locator('#release-compare > tbody > tr')).to_have_count(2)
        matrix = self.page.locator('tr[data-ref="priority_matrix:INCIDENT"]')
        matrix.locator('summary').click()
        expect(matrix.locator('details table')).to_contain_text('[[1, 1, 1], [2, 3, 4], [3, 4, 5]]')
        self.page.locator('tr[data-ref="property:report.max_rows"] input[type=checkbox]').check()
        self.page.fill('#release-submit [data-field=reason]', '우선순위 조정')
        self.submit('#release-submit')
        expect(self.page.locator('#release-status')).to_have_attribute('data-status', 'SUBMITTED')
        expect(self.page.locator('#release-decide-dialog')).to_have_count(0)  # the requester does not decide
        self.login('agent')
        self.page.goto(address)
        self.opened('#release-decide-dialog form')
        self.page.fill('#release-decide-dialog [data-field=reason]', '확인함')
        self.submit('#release-decide-dialog form')
        expect(self.page.locator('#release-apply-dialog')).to_have_count(0)  # the approver does not apply
        self.login('orgadmin')
        self.page.goto(address)
        self.opened('#release-apply-dialog form')
        self.page.fill('#release-apply-dialog [data-field=reason]', '정기 이관')
        self.submit('#release-apply-dialog form')
        expect(self.page.locator('#release-status')).to_have_attribute('data-status', 'APPLIED')
        self.assertEqual(PriorityRule.objects.get(organization=operator.organization, process='INCIDENT', impact=1, urgency=3).priority, 1)
        from .metadata import prop
        self.assertEqual(prop(operator.organization, 'report.max_rows'), 2000)  # left out
        self.assert_clean()

    def test_24_a_setting_waits_for_the_approval_of_another_person(self):
        from datetime import timedelta
        from django.utils import timezone
        from . import setting_changes
        from .models import Person, RoleGrant, SLAPolicy
        from .test_policies import in_force
        manager, approver = (Person.objects.get(user__username=name) for name in ('manager', 'agent'))
        RoleGrant.objects.create(organization=manager.organization, person=approver, role='POLICY_APPROVER')
        in_force(manager.organization, approver, 'settings.approval', use='ON')
        before = SLAPolicy.objects.count()
        self.login('manager')  # opens the console with the built-in role
        self.page.goto(self.url('/console/sla'))
        form = 'form[data-kind=sla-policy]'
        self.opened(form)
        self.page.fill(f'{form} [name=name]', 'E2E 목표')
        self.page.select_option(f'{form} [name=priority]', '2')
        self.page.select_option(f'{form} [name=calendar_id]', index=1)
        self.page.fill(f'{form} [name=response_minutes]', '45')
        self.page.click(f'{form} button.primary')
        check = self.page.locator('#setting-change-dialog')  # what changes is checked right here, over the same page
        address = check.get_attribute('data-dialog-fetched').replace(self.live_server_url, '')
        self.assertRegex(address, '/console/setting-changes/.+'); self.assertTrue(self.page.url.endswith('/console/sla'))
        self.assertEqual(SLAPolicy.objects.count(), before)
        expect(self.page.locator('#setting-lines')).to_contain_text('45')
        self.page.check('#setting-submit [data-field=confirmed]')
        self.page.fill('#setting-submit [data-field=starts_at]', (timezone.localtime() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'))
        self.submit('#setting-submit')
        expect(check).to_have_count(0)
        self.page.goto(self.url(address))
        expect(self.page.locator('#setting-change')).to_have_attribute('data-status', 'REVIEW')
        expect(self.page.locator('#setting-decide')).to_have_count(0)
        self.login('agent')
        self.page.goto(self.url('/console/setting-changes'))
        self.page.goto(self.url(address))
        self.submit('#setting-decide')
        expect(self.page.locator('#setting-change')).to_have_attribute('data-status', 'APPROVED')
        self.assertEqual((setting_changes.apply_due(), SLAPolicy.objects.count()), (0, before))
        self.assertEqual((setting_changes.apply_due(timezone.now() + timedelta(days=1, minutes=1)), SLAPolicy.objects.count()), (1, before + 1))
        self.login('manager')
        self.page.goto(self.url(address))
        expect(self.page.locator('#setting-change')).to_have_attribute('data-status', 'APPLIED')
        self.assert_clean()

    def test_28_the_environment_is_chosen_after_the_installation_and_changed_later(self):
        """ADR-102: asked at the first login, changed in the console, and 운영 환경 shown to system administrators only."""
        from .models import EnvironmentChoice
        def shot(name):
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], f'environment-{name}.png'))
        badge = self.page.locator('.environment-badge').first
        self.login('employee')
        expect(self.page.locator('#environment-ask')).to_have_count(0)
        self.login('orgadmin')
        ask = self.page.locator('#environment-ask')
        expect(ask).to_be_visible(); expect(self.page.locator('dialog[open]')).to_have_count(1)
        shot('first')
        self.page.keyboard.press('Escape'); self.page.reload()
        expect(ask).to_be_visible()  # asked again until it is chosen
        ask.get_by_text('검증 환경', exact=True).click()
        with self.page.expect_navigation(): ask.get_by_role('button', name='선택 저장').click()
        expect(ask).to_have_count(0); expect(self.page.locator('#launch-list')).to_be_visible()  # then the settings to confirm
        expect(badge).to_have_text('검증 환경')
        self.page.goto(self.url('/console')); self.page.get_by_role('link', name='운영 환경 선택').first.click()
        change = self.page.locator('#environment-change')
        self.page.get_by_role('button', name='환경 변경').click()
        shot('change')
        change.locator('[data-field=reason]').fill('오픈'); change.get_by_role('button', name='변경', exact=True).click()
        expect(change.locator('.form-error')).to_contain_text('지금도 검증 환경입니다')
        self.assertEqual([x for x in self.problems if '409' not in x], []); self.problems.clear()  # the refusal just seen
        change.locator('[data-field=reason]').fill(''); change.get_by_text('운영 환경', exact=True).click()
        change.get_by_role('button', name='변경', exact=True).click()
        expect(change).to_be_visible(); self.assertEqual(EnvironmentChoice.objects.count(), 1)  # the reason is missing
        change.locator('[data-field=reason]').fill('오픈')
        with self.saving(): change.get_by_role('button', name='변경', exact=True).click()
        expect(self.page.locator('[data-environment=production]')).to_contain_text('사용 중')
        expect(self.page.locator('#environment-history tbody tr').first).to_contain_text('오픈')
        self.page.goto(self.url('/console/environment')); shot('page')
        for path in ('/', '/console'):
            self.page.goto(self.url(path)); expect(badge).to_have_text('운영 환경')
        self.login('employee')
        expect(self.page.locator('.environment-badge')).to_have_count(0); shot('employee')
        self.assert_clean()

    def test_29_admin_works_in_every_process_through_roles_and_groups(self):
        """ADR-107: the first administrator is in every role and group: every menu opens, work that others registered is
        taken and approved with the buttons, and a group taken away on the screen stays away."""
        from datetime import timedelta
        from uuid import uuid4
        from django.utils import timezone
        from . import admin_access, change_control
        from .models import ChangeApproval, ChangeRequest, ConfigurationItem, Group, Membership, Person, Ticket
        incident = self.create_incident('admin이 처리할 장애')
        admin, agent = (Person.objects.get(user__username=u) for u in ('orgadmin', 'agent'))
        admin.user.username = 'admin'; admin.user.save()
        self.assertTrue(admin_access.enroll())
        self.login('admin')
        links = set()
        for start in ('/', '/systems/service', '/systems/asset', '/systems/resource', '/console'):
            self.page.goto(self.url(start))
            links |= set(self.page.eval_on_selector_all('.sidebar nav a[href^="/"]', 'e=>e.map(x=>x.getAttribute("href").split("#")[0])'))
        self.assertGreater(len(links), 60)
        closed = [path for path in sorted(links) if self.page.goto(self.url(path)).status != 200]
        self.assertEqual(closed, [])

        self.page.goto(self.url('/work/incidents'))
        expect(self.page.locator('#main')).to_contain_text('admin이 처리할 장애')
        self.page.goto(self.url(f'/work/incidents/{incident}'))
        self.act('START')
        self.assertEqual(Ticket.objects.get(id=incident).assignee_id, admin.id)
        self.act('RESOLVE', resolution='다시 시작해 복구했습니다.')
        self.assertIn(Ticket.objects.get(id=incident).status, ('RESOLVED', 'CLOSED'))

        start, group = timezone.now() + timedelta(days=40), Membership.objects.filter(person=agent, group__active=True).first().group_id
        ci = ConfigurationItem.objects.filter(organization=admin.organization).first()
        out, _ = change_control.create_change(agent, dict(title='admin이 승인할 변경', description='설명', group_id=str(group), assignee_id=str(agent.id), impact=1, likelihood=1, implementation_plan='작업', backout_plan='복구', test_plan='시험',
                                                          planned_start=start.isoformat(), planned_end=(start + timedelta(hours=1)).isoformat(), ci_ids=[str(ci.id)]), uuid4(), None)
        for action in ('SUBMIT', 'REQUEST_APPROVAL'):
            c = ChangeRequest.objects.get(id=out['id'])
            data = {'approver_ids': [str(admin.id)]} if action == 'REQUEST_APPROVAL' else {}
            change_control.change_action(agent, {'action': action, 'expected_version': c.row_version, **data}, uuid4(), c.id)
        self.page.goto(self.url(f"/work/changes/{out['id']}"))
        self.act('APPROVE')
        self.assertEqual(ChangeRequest.objects.get(id=out['id']).status, 'SCHEDULED')
        self.assertTrue(ChangeApproval.objects.filter(change_id=out['id'], approver=admin, decision='APPROVED').exists())

        self.page.goto(self.url(f'/console/access?tab=groups&selected={group}'))
        row = self.page.locator('tr', has_text='자동 배정')
        self.shot('admin-group')
        row.get_by_role('button', name=f'{admin.display_name} 빼기').click()
        dialog = self.page.locator('dialog[open]')
        dialog.locator('[name=reason],[data-field=reason]').fill('운영 전 정리')
        with self.saving(): dialog.locator('button.primary').click()
        self.assertFalse(Membership.objects.filter(person=admin, group_id=group).exists())
        self.assertEqual(admin_access.enroll(), [])
        self.assert_clean()

    def test_27_the_test_administrator_goes_on_as_another_account(self):
        """ADR-100: chosen in the top bar of any screen, pressed, on to the next account and back; nobody else has it."""
        from django.contrib.auth import get_user_model
        from .models import Person, RoleGrant
        organization = Person.objects.get(user__username='employee').organization
        user = get_user_model().objects.create_user(username='admin', password=DEMO_PASSWORD)
        tester = Person.objects.create(user=user, organization=organization, display_name='조직 관리자')
        RoleGrant.objects.create(organization=organization, person=tester, role='ORG_ADMIN')
        self.login('orgadmin')
        self.page.goto(self.url('/'))
        expect(self.page.locator('#account-switch')).to_have_count(0)
        self.login('admin')
        self.page.goto(self.url('/'))
        launch = self.page.locator('dialog[open]')
        if launch.count(): self.page.keyboard.press('Escape')
        bar = self.page.locator('#account-switch')
        self.assert_account_switch_fits('home')
        self.page.goto(self.url('/console/users'))  # every screen has it, the console too
        self.assert_account_switch_fits('console')
        for username in ('agent', 'employee', 'manager'):
            if username == 'manager':  # more than 20 accounts: the same list as a search box
                for n in range(20): Person.objects.create(user=get_user_model().objects.create_user(username=f'more{n}'), organization=organization, display_name=f'추가 {n}')
                self.page.goto(self.url('/'))
                expect(bar.locator('.lookup')).to_be_visible()
                self.assert_account_switch_fits('search')
            self.choose_account(username)
            expect(bar.locator('p[role=status]')).to_contain_text(f'지금 계정: {username}')
            if username == 'agent':
                self.assert_account_switch_fits('switched')
                self.page.goto(self.url('/portal/incidents/new'))
        if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], 'account-switch.png'))
        with self.page.expect_navigation(): bar.get_by_role('button', name='admin으로 돌아가기').click()
        expect(bar.locator('p[role=status]')).to_have_text('지금 계정: admin')
        self.page.goto(self.url('/console'))
        expect(self.page.locator('main')).to_be_visible()
        self.assert_clean()

    def assert_account_switch_fits(self, name):
        """In the top bar while there is room, on top of the page below that; nothing overlaps and one line keeps one middle."""
        for width in (1920, 1600, 1440, 1280, 1024, 390):
            self.resize(width, 800)
            seen = self.page.evaluate('''() => {
                const at = e => e.getBoundingClientRect(), box = document.getElementById('account-switch'), top = !!box.closest('.topbar');
                const parts = [...box.querySelectorAll('select:not(.lookup-value),.lookup input,button.primary,button.secondary')].filter(e => e.offsetWidth);
                const start = Math.max(...[...document.querySelectorAll('.header-start > *')].map(e => at(e).right)), end = at(document.querySelector('.account')).left;
                return {top, over: document.documentElement.scrollWidth > innerWidth, apart: !top || (at(box).left >= start && at(box).right <= end),
                    gaps: [at(box).left - start, end - at(box).right], middles: parts.map(e => Math.round(at(e).top + at(e).height / 2)), size: parts.map(e => getComputedStyle(e).fontSize)};
            }''')
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], f'switch-{name}-{width}.png')); print(name, width, seen)
            self.assertTrue(seen['apart'] and not seen['over'], (name, width, seen))
            if width >= 1280: self.assertTrue(seen['top'], (name, width, seen))
            if width == 390: self.assertFalse(seen['top'], (name, width, seen))
            if seen['top']: self.assertEqual(len(set(seen['middles'])), 1, (name, width, seen)); self.assertEqual(set(seen['size']), {'13px'})
        self.resize(1280, 720)

    def resize(self, width, height):
        """Returns when the page has the size and has been drawn with it: scripts move things in the frame after the resize."""
        self.page.set_viewport_size({'width': width, 'height': height})
        self.page.evaluate('''width => new Promise(done => {
            const look = () => innerWidth === width ? requestAnimationFrame(() => requestAnimationFrame(done)) : requestAnimationFrame(look); look();
        })''', width)

    def choose_account(self, username):
        """The list is a plain one, or a search box when there are more than 20 accounts."""
        bar = self.page.locator('#account-switch')
        box = bar.locator('.lookup input')
        if box.count():
            before = box.bounding_box(); box.fill(username)
            expect(bar.locator('[role=option]').first).to_be_visible()
            self.assertEqual(box.bounding_box(), before)  # the list hangs under the box and pushes nothing
            if os.environ.get('E2E_SHOTS'): self.page.screenshot(path=os.path.join(os.environ['E2E_SHOTS'], 'switch-open.png'))
            bar.locator('[role=option]', has_text=f'{username} ·').first.click()
        else:
            bar.locator('select').select_option(label=next(x for x in bar.locator('option').all_text_contents() if x.startswith(f'{username} ·')))
        with self.page.expect_navigation(): bar.get_by_role('button', name='계정 전환').click()

    def press(self, selector, text=None):
        """A button that asks first: press it, check what the question says, and confirm."""
        self.page.locator(f'{selector} button[type=submit]').first.click()
        box = self.page.locator('.confirm-dialog')
        if text: expect(box).to_contain_text(text)
        with self.saving(): box.locator('button.primary, button.danger').last.click()

    def test_25_a_standard_exception_from_the_refusal_to_the_return(self):
        """Every button of 표준 예외 is pressed (C-49~C-53, ADR-101)."""
        from datetime import timedelta
        from django.utils import timezone
        from . import policies
        from .models import Person, RoleGrant, StandardException
        from .test_standard_exceptions import lines_of
        people = {name: Person.objects.get(user__username=name) for name in ('orgadmin', 'manager', 'agent', 'buyer', 'employee')}
        for name, role in (('manager', 'STANDARD_MANAGER'), ('agent', 'POLICY_APPROVER'), ('buyer', 'SERVICE_OWNER')): RoleGrant.objects.create(organization=people[name].organization, person=people[name], role=role)
        lines_of(people['orgadmin'].organization, people['orgadmin'], people['agent'])
        today = timezone.localdate()

        self.login('orgadmin')
        self.page.goto(self.url('/console/policies/approval.deadline'))
        form = '#policy-change-dialog form' if self.page.locator('#policy-change-dialog').count() else 'form[data-url$="/policies/approval.deadline"]'
        self.opened(form)
        self.page.fill(f'{form} [data-value=days]', '30')
        self.page.fill(f'{form} [data-field=reason]', '고객 결재 주기')
        self.page.locator(f'{form} button.primary').last.click()
        error = self.page.locator(f'{form} .form-error')
        expect(error).to_contain_text('표준 예외')
        error.locator('a').click()
        self.page.wait_for_url('**/standard-exceptions?**')
        form = '#exception-create form'
        expect(self.page.locator(f'{form} [data-value=days]')).to_have_value('30')  # what was typed on the policy screen came along
        for name in ('applied_text', 'reason', 'alternatives', 'risk', 'scope'): self.page.fill(f'{form} [data-field={name}]', f'시험 {name}')
        self.page.fill(f'{form} [data-field=expires_on]', (today + timedelta(days=900)).isoformat())
        self.page.click(f'{form} button.primary')
        expect(self.page.locator(f'{form} .form-error')).to_contain_text('6개월')
        self.page.fill(f'{form} [data-field=expires_on]', (today + timedelta(days=90)).isoformat())
        self.page.click(f'{form} button.primary')
        self.page.wait_for_url(re.compile(r'/console/standard-exceptions/[0-9a-f-]{36}$'))
        address = self.page.url
        row = StandardException.objects.get()
        status = self.page.locator('#exception-status')

        self.opened('#exception-edit form')
        self.page.fill('#exception-edit [data-field=scope]', '변경 승인(1등급)')
        self.submit('#exception-edit form')
        expect(self.page.locator('#exception-facts')).to_contain_text('변경 승인(1등급)')
        self.opened('#exception-document form')
        for name, text in (('name', '설정 정의서'), ('place', '4.3 결재 기한'), ('address', 'https://docs.example.com/1')): self.page.fill(f'#exception-document [data-field={name}]', text)
        self.submit('#exception-document form')
        expect(self.page.locator('#exception-documents')).to_contain_text('4.3 결재 기한')
        self.press('#exception-submit', row.number)
        expect(status).to_have_attribute('data-status', 'REVIEW')
        self.opened('#exception-withdraw form')
        self.page.fill('#exception-withdraw [data-field=reason]', '문서 보완')
        self.submit('#exception-withdraw form')
        expect(status).to_have_attribute('data-status', 'DRAFT')
        self.press('#exception-submit')
        expect(self.page.locator('#exception-decide')).to_have_count(0)  # the applicant does not decide

        self.login('manager')
        self.page.goto(self.url('/notifications'))
        expect(self.page.locator('.notification-row', has_text='[표준 예외 회수]')).to_contain_text('문서 보완')  # N-87
        self.page.goto(address)
        self.press('#exception-documents form[data-url$="/documents/check"]', '설정 정의서')
        for name in ('manager', 'agent', 'buyer'):
            self.login(name)
            self.page.goto(self.url('/tasks/approvals'))
            self.page.locator('tr', has_text=row.number).locator('a.ticket-title').click()
            self.page.wait_for_url('**/standard-exceptions/**')
            self.opened('#exception-decide form')
            if name == 'manager':
                self.page.select_option('#exception-decide [data-field=decision]', 'REJECT')
                self.page.click('#exception-decide button.primary')
                expect(self.page.locator('#exception-decide .form-error')).to_contain_text('사유')
                self.page.select_option('#exception-decide [data-field=decision]', 'APPROVE')
            self.submit('#exception-decide form')
        expect(status).to_have_attribute('data-status', 'APPROVED')

        self.login('orgadmin')
        self.page.goto(address)
        self.press('#exception-apply', '30')
        self.assertEqual(policies.value(row.organization, 'approval.deadline', 'days'), 30)
        self.page.locator('#exception-documents [data-dialog-open^=exception-document-edit]').click()
        dialog = self.page.locator('dialog[open]')
        dialog.locator('[data-field=version]').fill('v1.2')
        with self.saving(): dialog.locator('button.primary').last.click()
        self.opened('#exception-complete form')
        self.page.fill('#exception-complete [data-field=test_result]', '기한 30영업일 확인')
        self.submit('#exception-complete form')
        expect(status).to_have_attribute('data-status', 'APPLIED')
        self.page.goto(self.url('/console/policies/approval.deadline'))
        expect(self.page.locator('#policy-exception')).to_contain_text(row.number)

        self.page.goto(address)
        self.opened('#exception-extend form')
        self.page.fill('#exception-extend [data-field=expires_on]', (today + timedelta(days=150)).isoformat())
        for name in ('reason', 'keep_reason'): self.page.fill(f'#exception-extend [data-field={name}]', '결재 주기가 그대로')
        self.submit('#exception-extend form')
        expect(status).to_have_attribute('data-status', 'EXTENDING')
        self.login('manager')
        self.page.goto(address)
        self.opened('#exception-decide form')
        self.page.select_option('#exception-decide [data-field=decision]', 'REJECT')
        self.page.fill('#exception-decide [data-field=reason]', '표준으로 복귀')
        self.submit('#exception-decide form')
        self.login('orgadmin')
        self.page.goto(address)
        self.opened('#exception-close form')
        self.page.fill('#exception-close [data-field=note]', '표준값으로 복귀')
        self.page.fill('#exception-close [data-field=document_version]', '설정 정의서 v1.3')
        self.submit('#exception-close form')
        expect(status).to_have_attribute('data-status', 'CLOSED')
        self.assertEqual(policies.value(row.organization, 'approval.deadline', 'days'), 2)  # the standard: 0 may no longer be chosen

        self.page.goto(self.url('/console/standard-exceptions'))  # nothing open is left; the search brings it back
        self.page.select_option('#exception-filter [name=stage]', 'all')
        self.page.fill('#exception-filter [name=q]', row.number)
        with self.page.expect_navigation(): self.page.click('#exception-filter button')
        expect(self.page.locator(f'tr[data-exception="{row.number}"]')).to_be_visible()
        with self.page.expect_download() as got: self.page.get_by_text('대장 내려받기').click()
        self.assertTrue(got.value.suggested_filename.endswith('.csv'))
        self.page.get_by_role('tab', name='표준과 다른 곳').click()
        expect(self.page.locator('#difference-none')).to_be_visible()
        self.problems = [x for x in self.problems if 'status of 4' not in x]  # the refusals this test asks for
        self.assert_clean()

    def test_26_leaving_the_standard_and_the_urgent_way(self):
        """A code of the standard is renamed on the screen: refused with the way to an exception; an urgent one is used first (C-50, C-53)."""
        from datetime import timedelta
        from django.utils import timezone
        from . import policies, standard_process
        from .models import ChangeRequest, CommonCodeGroup, Group, InstalledPackage, Person, RoleGrant, StandardException
        from .test_policies import in_force
        admin, manager = (Person.objects.get(user__username=name) for name in ('orgadmin', 'manager'))
        organization = admin.organization
        for person, role in ((manager, 'STANDARD_MANAGER'), (admin, 'AGENT')): RoleGrant.objects.create(organization=organization, person=person, role=role)
        group = CommonCodeGroup.objects.create(organization=organization, code='STD_FIX_KIND', name='임시·영구 구분')
        for n, (code, label) in enumerate((('TEMPORARY', '임시'), ('PERMANENT', '영구'))): group.items.create(organization=organization, code=code, label=label, sort_order=n * 10)
        InstalledPackage.objects.create(organization=organization, code=standard_process.CODE, version=standard_process.VERSION, installed_by=admin, baseline=[c for c in standard_process.components() if c['key'] == 'STD_FIX_KIND'])
        in_force(organization, admin, 'exception.check', when=['SAVE'], targets=['CODE'])
        self.login('orgadmin')
        self.page.goto(self.url(f'/console/codes/{group.id}'))
        form = 'form[data-kind=code-items]'
        self.opened(form)
        self.page.locator(f'{form} [data-code-item] [data-code=label]').first.fill('잠정')
        self.page.fill(f'{form} [name=reason]', '용어 통일')
        self.page.locator(f'{form} button[type=submit]').last.click()
        error = self.page.locator(f'{form} .form-error')
        expect(error).to_contain_text('표준 예외')
        error.locator('a').click()
        self.page.wait_for_url('**/standard-exceptions?**')
        expect(self.page.locator('#exception-create [data-field=covers]')).to_have_value('CODE:STD_FIX_KIND:TEMPORARY:LABEL')
        self.assertEqual(group.items.get(code='TEMPORARY').label, '임시')
        self.page.goto(self.url('/console/standard-exceptions?tab=differences'))
        expect(self.page.locator('#difference-list')).to_be_visible()
        expect(self.page.locator('#difference-list')).not_to_contain_text('임시·영구 구분')

        change = ChangeRequest.objects.create(organization=organization, number='CHG-E2E', title='긴급 복구', description='x', type='EMERGENCY', status='ASSESSMENT', requested_by=admin, group=Group.objects.first())
        self.page.goto(self.url('/console/standard-exceptions?new=1&policy=approval.deadline'))
        form = '#exception-create form'
        self.page.fill(f'{form} [data-value=days]', '30')
        for name in ('applied_text', 'reason', 'alternatives', 'risk', 'scope'): self.page.fill(f'{form} [data-field={name}]', f'시험 {name}')
        self.page.fill(f'{form} [data-field=expires_on]', (timezone.localdate() + timedelta(days=20)).isoformat())
        self.page.check(f'{form} [data-field=urgent]')
        self.page.fill(f'{form} [data-field=change]', change.number)
        self.page.click(f'{form} button.primary')
        self.page.wait_for_url(re.compile(r'/console/standard-exceptions/[0-9a-f-]{36}$'))
        self.press('#exception-first', '승인받기 전에')
        self.assertEqual(policies.value(organization, 'approval.deadline', 'days'), 30)
        self.assertIsNotNone(StandardException.objects.get().first_applied_at)
        self.problems = [x for x in self.problems if 'status of 4' not in x]
        self.assert_clean()

    def test_29_switching_off_needs_an_exception(self):
        """0 and 사용 안 함 are refused on the policy screen, and the form of an exception opens with them (C-30, C-31, CHG-24)."""
        self.login('orgadmin'); page = self.page
        for key, good, field, off in (('approval.deadline', dict(days='2', cab_days='3', remind_days='1', return_late='ON'), 'remind_days', '0'),
                                      ('record.hold', dict(max_days='10', ask_days='3', ask_times='3'), 'max_days', '0'),
                                      ('change.emergency', dict(use='ON', percent='10'), 'use', 'OFF')):
            with self.subTest(key):
                page.goto(self.url(f'/console/policies/{key}'))
                form = self.opened('#policy-draft')
                def put(name, value):
                    box = form.locator(f'[data-value={name}]')
                    box.select_option(value) if box.evaluate('e=>e.tagName') == 'SELECT' else box.fill(value)
                for name, value in {**good, field: off}.items(): put(name, value)
                form.locator('[data-field=reason]').fill('쓰지 않음')
                form.locator('button.primary').click()
                expect(form.locator('.form-error')).to_contain_text('표준 예외 신청')
                self.shot(f'refused-{key}')
                form.locator('.form-error a').click()
                page.wait_for_url('**/standard-exceptions?**')
                expect(page.locator(f'#exception-values [data-value={field}]')).to_have_value(off)
                page.goto(self.url(f'/console/policies/{key}'))
                form = self.opened('#policy-draft')
                for name, value in good.items(): put(name, value)
                form.locator('[data-field=reason]').fill('표준값')
                with self.saving(): form.locator('button.primary').click()
                expect(page.locator('#policy-waiting')).to_be_visible()  # the values of the standard are taken
        self.problems = [x for x in self.problems if 'status of 4' not in x]
        self.assert_clean()

    def test_33_an_incident_becomes_a_request_only_through_a_receiver(self):
        """ADR-110: the button is there for 접수 담당 alone, also while a problem made from the incident goes on."""
        from uuid import uuid4
        from . import itsm_flow
        from .models import CatalogItem, CatalogVersion, Membership, Person, ProcessLink, RoleGrant, Ticket, TransferRoute
        agent, manager = (Person.objects.get(user__username=u) for u in ('agent', 'manager'))
        group = Membership.objects.get(person=agent).group
        for to, stages in (('SERVICE_REQUEST', ['NEW', 'ASSIGNED']), ('PROBLEM', ['ASSIGNED'])):
            TransferRoute.objects.create(organization=agent.organization, source_key='INCIDENT', target_key=to, active=True, from_statuses=stages, updated_by=manager)
        CatalogVersion.objects.create(organization=agent.organization, item=CatalogItem.objects.create(organization=agent.organization, code='PWD'), version=1, name='비밀번호 초기화', description='초기화',
                                      fulfillment_group=group, approval_required=False, public_to_org=True, available=True)
        Membership.objects.filter(person__in=(agent, manager)).update(manager=True)
        ident = self.create_incident('비밀번호를 잊었습니다')
        t = Ticket.objects.get(id=ident)
        def step(what, person, **data):
            t.refresh_from_db()
            getattr(itsm_flow, what)(person, 'INCIDENT', dict(data, expected_version=t.row_version, reason='확인'), uuid4(), t.id)
        step('assign', manager, group_id=str(group.id), assignee_id=str(agent.id))
        step('transfer', agent, to='PROBLEM', group_id=str(group.id))
        link = self.page.locator(f'a[href="/catalog?from_incident={ident}"]')
        self.login('agent')
        self.page.goto(self.url(f'/work/incidents/{ident}'))
        expect(self.page.locator('#main')).to_contain_text('비밀번호를 잊었습니다')
        expect(link).to_have_count(0)  # the assignee and group manager, without the role
        RoleGrant.objects.create(organization=agent.organization, person=agent, role='INTAKE')
        self.login('agent')  # a new role ends the session
        self.page.goto(self.url(f'/work/incidents/{ident}'))
        link.click()
        self.page.locator('a.catalog-card', has_text='비밀번호 초기화').click()
        self.page.wait_for_selector('form[data-kind=request-create]')
        self.page.locator('form[data-kind=request-create] button.primary').click()  # without a reason nothing is sent
        t.refresh_from_db()
        self.assertEqual(t.status, 'ASSIGNED')
        self.page.fill('#convert-reason', '장애가 아니라 초기화 요청')
        before = self.page.url
        self.page.locator('form[data-kind=request-create] button.primary').click()
        self.page.wait_for_url(lambda u: u != before)
        t.refresh_from_db()
        self.assertEqual(t.status, 'TRANSFERRED')
        made = Ticket.objects.get(id=ProcessLink.objects.get(source_id=t.id, target_key='SERVICE_REQUEST').target_id)
        self.assertIsNone(ProcessLink.objects.get(source_id=t.id, target_key='PROBLEM').finished_at)
        self.page.goto(self.url(f'/work/incidents/{ident}'))
        expect(self.page.locator('#main')).to_contain_text(made.number)
        self.page.goto(self.url('/work/requests'))
        expect(self.page.locator('#main')).to_contain_text(made.number)
        self.assert_clean()

    def test_34_transfers_follow_the_roles_of_the_standard(self):
        """ADR-110: with the roles of the package a group manager who is not the assignee has no 문제 이관; the assignee makes the problem and finds it."""
        from uuid import uuid4
        from unittest.mock import patch
        from . import itsm_flow, stage_actions
        from .models import Membership, Person, ProcessLink, Problem, Ticket, TransferRoute
        agent, manager = (Person.objects.get(user__username=u) for u in ('agent', 'manager'))
        group = Membership.objects.get(person=agent).group
        Membership.objects.get_or_create(organization=agent.organization, person=manager, group=group)
        Membership.objects.filter(person=manager).update(manager=True)
        TransferRoute.objects.create(organization=agent.organization, source_key='INCIDENT', target_key='PROBLEM', active=True, from_statuses=['ASSIGNED'], updated_by=manager)
        ident = self.create_incident('메일이 반복해서 멈춥니다')
        t = Ticket.objects.get(id=ident)
        itsm_flow.assign(manager, 'INCIDENT', dict(group_id=str(group.id), assignee_id=str(agent.id), expected_version=t.row_version, reason='확인'), uuid4(), t.id)
        real = stage_actions.rule
        def standard(key, obj, action):
            found = real(key, obj, action)
            return dict(found, roles=['ASSIGNEE']) if found and action == 'PROBLEM' else found
        address, page = self.url(f'/work/incidents/{ident}'), self.page
        with patch.object(stage_actions, 'rule', standard):
            self.login('manager'); page.goto(address)
            expect(page.locator('#main')).to_contain_text('메일이 반복해서 멈춥니다')
            expect(page.locator('[data-choice=PROBLEM]')).to_have_count(0)
            self.login('agent'); page.goto(address)
            choice = page.locator('[data-choice=PROBLEM]')
            expect(choice).to_contain_text('문제 이관 여부')
            choice.locator('input[value=Y]').check()
            choice.locator('[data-dialog-open]').click()
            form = page.locator('dialog[open] form')
            form.locator('button.primary').click()  # without a reason nothing is sent
            self.assertFalse(ProcessLink.objects.filter(source_id=t.id).exists())
            form.locator('[data-field=reason]').fill('반복되어 원인을 찾아야 함')
            form.locator('[data-field=group_id]').select_option(str(group.id))
            with self.saving(): form.locator('button.primary').click()
            made = Problem.objects.get(id=ProcessLink.objects.get(source_id=t.id, target_key='PROBLEM').target_id)
            page.goto(address); expect(page.locator('#main')).to_contain_text(made.number)
            page.goto(self.url('/work/problems')); expect(page.locator('#main')).to_contain_text(made.number)
        self.assert_clean()

    def install_standard(self):
        """The package of the standard process, reviewed by one person and installed by another."""
        import json
        from uuid import uuid4
        from . import standard_packages, standard_process
        from .models import Person, RoleGrant
        one, two = (Person.objects.get(user__username=u) for u in ('manager', 'orgadmin'))
        for person in (one, two):
            for role in ('SOLUTION_OPERATOR', 'SERVICE_MANAGER', 'ORG_ADMIN'): RoleGrant.objects.get_or_create(organization=person.organization, person=person, role=role)
        def post(person, op, **more):
            self.client.force_login(person.user)
            r = self.client.post(f'/api/v1/metadata/standard-packages/{op}', data=json.dumps(dict(code=standard_process.CODE, reason='표준 적용', **more)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid4().hex)
            self.assertIn(r.status_code, (200, 201), r.content.decode()[:300]); return r.json()
        post(one, 'review')
        out = post(two, 'install', expected_version=0)
        self.assertTrue(out['applied'], [x for x in out['results'] if x['status'] == 'FAILED'])

    def attach(self, scope, name, text='시험'):
        scope.locator('[data-attach-files]').set_input_files([dict(name=name, mimeType='text/plain', buffer=text.encode())])

    def test_36_each_stage_takes_what_the_standard_says(self):
        """ADR-115: files at registration and until the end, a change without plan at registration, the place of an asset at 입고 확인, the owner of an item."""
        from .models import Asset, ChangeRequest, CIRelation, ConfigurationItem, Group, Membership, Person, RoleGrant, Ticket
        page, service = self.page, None
        self.install_standard()
        manager, agent = (Person.objects.get(user__username=u) for u in ('manager', 'agent'))
        org = manager.organization
        service = ConfigurationItem.objects.create(organization=org, ci_no='SVC-E2E', name='E2E 메일 서비스', type='SERVICE', portal_visible=True)
        team = Membership.objects.filter(person=agent).first().group
        for role in ('CONFIGURATION_MANAGER', 'CHANGE_MANAGER'): RoleGrant.objects.get_or_create(organization=org, person=manager, role=role)

        # 1. an incident is registered with a file; the requester adds another one, and nobody after 종료
        self.login('employee'); page.goto(self.url('/portal/incidents/new'))
        form = page.locator('main form[data-config-form]').first
        form.locator('[name=title]').fill('E2E 첨부 장애'); form.locator('[name=description]').fill('화면 사진을 붙입니다.')
        form.locator('[data-value=service]').select_option(index=1)
        form.locator('[data-value=occurred_at]').fill('2026-12-30 03:10')  # a date and time that the package asks for
        self.attach(form, 'screen.txt'); self.attach(form, 'wrong.txt')
        form.locator('[data-attach-result] li', has_text='wrong.txt').get_by_role('button', name='빼기').click()
        with page.expect_navigation(url='**/portal/incidents/*-*'): form.locator('button.primary').click()
        address = page.url
        expect(page.locator('#main')).to_contain_text('screen.txt'); expect(page.locator('#main')).not_to_contain_text('wrong.txt')
        with page.expect_response(lambda r: '/documents/attach' in r.url): self.attach(page.locator('[data-attach]'), 'more.txt')
        expect(page.locator('#main')).to_contain_text('more.txt')
        t = Ticket.objects.get(title='E2E 첨부 장애')
        expect(page.locator('#main')).to_contain_text('2026-12-30 03:10')
        Ticket.objects.filter(id=t.id).update(status='IN_PROGRESS', assignee=agent, group=team)
        self.login('agent'); page.goto(self.url(f'/work/incidents/{t.id}'))
        done = self.opened('dialog:has([data-value=work_started_at]) form')
        done.locator('[data-value=work_started_at]').fill('2026-12-30 03:20')
        done.locator('[data-value=work_started_at]').press('Tab')
        self.assertTrue(done.locator('[data-value=work_started_at]').evaluate('el => el.checkValidity()'))
        self.shot('36-1-date-and-time-in-a-dialog')
        self.login('employee')
        Ticket.objects.filter(id=t.id).update(status='CLOSED')
        page.goto(address)
        expect(page.locator('#main')).to_contain_text('screen.txt'); expect(page.locator('[data-attach]')).to_have_count(0)
        self.shot('36-1-file-of-a-closed-incident')

        # 2. a change: neither group nor plan nor grade at registration, all of it in 변경계획
        self.login('agent'); page.goto(self.url('/work/changes/new'))
        form = page.locator('main form[data-config-form]').first
        for name in ('group_id', 'impact', 'likelihood', 'implementation_plan', 'planned_start'): expect(form.locator(f'[data-field={name}]')).to_have_count(0)
        form.locator('button.primary').click()  # nothing filled in: the browser keeps it
        self.assertFalse(ChangeRequest.objects.filter(title__startswith='E2E').exists())
        form.locator('[data-field=title]').fill('E2E 메일 서버 증설'); form.locator('[data-field=description]').fill('사용자 증가')
        form.locator('[data-value=service]').select_option(index=1); form.locator('[data-value=desired_date]').fill('2031-01-10')
        self.attach(form, 'a.exe')  # refused after the registration: the record is there and its link opens without a question
        # the list of a search box is still open when the button below it is pressed: one press is enough
        box = form.locator('.lookup:has(+ select[multiple])').last
        box.locator('input[type=search]').click(); box.locator('.lookup-list > *').first.click()
        expect(box.locator('.lookup-chip')).to_have_count(1); expect(box.locator('.lookup-panel')).to_be_visible()
        self.shot('36-2-change-registration')
        button = form.locator('button.primary'); button.scroll_into_view_if_needed(); at = button.bounding_box()
        page.mouse.move(at['x'] + at['width'] / 2, at['y'] + at['height'] / 2); page.mouse.down(); page.wait_for_timeout(80); page.mouse.up()
        expect(form.locator('.form-error')).to_contain_text('올리지 못한 파일이 있습니다. a.exe')
        with page.expect_navigation(url='**/work/changes/*-*'): form.get_by_role('link', name='등록한 건 열기').click()
        self.problems = [x for x in self.problems if 'status of 422' not in x]  # the refused file
        address, c = page.url, ChangeRequest.objects.get(title='E2E 메일 서버 증설')
        self.assertTrue(c.group.triage)
        page.goto(self.url('/work/changes')); expect(page.locator('#main')).to_contain_text(c.number)
        self.login('manager'); page.goto(address)
        expect(page.locator('#main')).to_contain_text('변경계획에서 정합니다.')
        self.opened('dialog[data-action=SUBMIT] form')
        form = page.locator('dialog[data-action=SUBMIT] form')
        form.locator('[name=type]').select_option('NORMAL'); form.locator('[name=group_id]').select_option(str(team.id)); form.locator('[name=assignee_id]').select_option(str(agent.id))
        with self.saving(): form.locator('button.primary').click()
        expect(page.locator('.page-heading .badge')).to_have_text('변경계획')
        self.login('agent'); page.goto(address)
        edit = self.opened('form[data-method=PUT], dialog[data-edit] form, form[data-url$="/update"]')
        edit.locator('[data-field=impact]').select_option('2'); edit.locator('[data-field=likelihood]').select_option('2')
        edit.locator('[data-field=implementation_plan]').fill('서버 추가'); edit.locator('[data-field=backout_plan]').fill('서버 제외')
        self.shot('36-3-change-plan')
        with self.saving(): edit.locator('button.primary, button[type=submit]').first.click()
        c.refresh_from_db(); self.assertEqual((c.impact, c.implementation_plan), (2, '서버 추가'))
        expect(page.locator('#main')).not_to_contain_text('변경계획에서 정합니다.')

        # 3. an asset: the model is needed, the place comes with 입고 확인, the note of the stock in its own stage
        self.login('assetadmin'); page.goto(self.url('/assets/new'))
        form = page.locator('main form').first
        expect(form.locator('[name=location]')).to_have_count(0)
        form.locator('[name=asset_no]').fill('E2E-36'); form.locator('[name=name]').fill('E2E 노트북'); form.locator('[name=reason]').fill('구입')
        form.locator('[data-value=asset_type]').select_option('LAPTOP')
        form.locator('button.primary').click()
        self.assertFalse(Asset.objects.filter(asset_no='E2E-36').exists())
        form.locator('[name=model]').fill('gram 16')
        with page.expect_navigation(url='**/assets/*-*'): form.locator('button.primary').click()
        self.act('VERIFY', location='IT 창고', reason='실물 확인')
        expect(page.locator('.page-heading .badge')).to_contain_text('재고'); expect(page.locator('#main')).to_contain_text('IT 창고')
        expect(page.locator('#main')).to_contain_text('상태 메모')
        expect(page.locator('#main')).not_to_contain_text('폐기 방법')
        self.shot('36-4-asset-in-stock')
        edit = self.opened('form[data-method=PUT], dialog[data-edit] form')
        for name in ('model', 'manufacturer', 'serial_number'): self.assertFalse(edit.locator(f'[data-field={name}]').is_editable(), name)  # as it was received
        edit.locator('[data-field=name]').fill('E2E 노트북 2'); edit.locator('[data-field=reason]').fill('이름 정정')
        with self.saving(): edit.locator('button.primary, button[type=submit]').first.click()
        expect(page.locator('h1')).to_have_text('E2E 노트북 2')
        self.act('RETIRE', reason='고장')
        expect(page.locator('#main')).to_contain_text('폐기 방법')

        # who registers a problem sees the knowledge that fits, and can move a problem under observation
        from django.utils import timezone
        from .models import KnowledgeArticle, Problem
        KnowledgeArticle.objects.create(organization=org, number='KB-E2E', title='메일 큐 정지 조치', symptom='s', resolution='r', status='PUBLISHED', published_at=timezone.now(), created_by=agent, edited_by=agent)
        self.login('agent'); page.goto(self.url('/work/problems/new'))
        form = page.locator('main form[data-config-form]').first
        form.locator('[name=title]').type('메일 큐 정지'); form.locator('[name=description]').fill('매주 멈춤'); form.locator('[data-value=service]').select_option(index=1)
        expect(page.locator('[data-registration-hints]')).to_contain_text('메일 큐 정지 조치')
        self.shot('36-6-problem-hints')
        with page.expect_navigation(url='**/work/problems/*-*'): form.locator('button.primary').click()
        pr = Problem.objects.get(title='메일 큐 정지')
        Problem.objects.filter(id=pr.id).update(status='RESOLVED', group=team, assignee=agent)
        page.reload()
        for label in ('담당자 이관', '지식 검색'): expect(page.locator('.record-actions').get_by_role('button', name=label, exact=True)).to_be_visible()
        expect(page.locator('#main')).to_contain_text('변경 이관 여부')
        form = self.opened('form[data-url$="/assign"]')
        form.locator('select').first.select_option(index=1); form.locator('textarea').first.fill('휴가')
        self.shot('36-7-problem-moved')
        with self.saving(): form.locator('button.primary').click()
        pr.refresh_from_db(); self.assertEqual(pr.status, 'RESOLVED'); self.assertNotEqual((pr.group_id, pr.assignee_id), (team.id, agent.id))

        # 4. an item: the owner is needed, the service that uses it is connected, the fields follow the type
        self.login('manager'); page.goto(self.url('/work/cmdb'))
        form = self.opened('form[data-url="/api/v1/cmdb/cis"]')
        form.locator('[data-field=ci_no]').fill('CI-E2E'); form.locator('[data-field=name]').fill('E2E 메일 WAS'); form.locator('[data-field=type]').fill('SERVER'); form.locator('[data-field=reason]').fill('신규')
        form.locator('button.primary').click()
        self.assertFalse(ConfigurationItem.objects.filter(ci_no='CI-E2E').exists())
        form.locator('[data-field=owner_group_id]').select_option(str(team.id)); form.locator('[data-field=service_id]').select_option(str(service.id)); form.locator('[data-value=location]').fill('전산실 A열')
        self.shot('36-5-item-registration')
        with self.saving(): form.locator('button.primary').click()
        item = ConfigurationItem.objects.get(ci_no='CI-E2E')
        self.assertEqual((item.owner_group_id, item.attributes), (team.id, {'location': '전산실 A열'}))
        self.assertTrue(CIRelation.objects.filter(source=service, target=item).exists())
        page.goto(self.url('/cis')); expect(page.locator('#main')).to_contain_text('CI-E2E')
        self.assert_clean()

    def test_35_a_security_incident_under_way_goes_on_in_the_security_group(self):
        """INC-19: sent from 처리 the stage stays, nobody receives it again; the security group takes it over and it leaves the sight of the sender."""
        from datetime import timedelta
        from uuid import uuid4
        from django.utils import timezone
        from . import itsm_flow
        from .models import Group, Membership, Person, Ticket
        from .test_policies import in_force
        agent, manager = (Person.objects.get(user__username=u) for u in ('agent', 'manager'))
        group = Membership.objects.filter(person=agent).first().group
        vault = Group.objects.create(organization=agent.organization, name='보안팀', code='VAULT', security=True)
        Membership.objects.create(organization=agent.organization, group=vault, person=manager)
        in_force(agent.organization, manager, 'incident.security', timezone.now() - timedelta(days=30), use='ON')
        ident = self.create_incident('계정이 도용된 것 같습니다')
        t, page, address = Ticket.objects.get(id=ident), self.page, self.url(f'/work/incidents/{ident}')
        itsm_flow.assign(manager, 'INCIDENT', dict(group_id=str(group.id), assignee_id=str(agent.id), expected_version=t.row_version, reason='확인'), uuid4(), t.id)
        self.transition('agent', ident, 'START')
        t.refresh_from_db(); self.assertEqual(t.status, 'IN_PROGRESS')
        self.login('agent'); page.goto(address)
        expect(page.locator('#main')).to_contain_text('문제 이관')
        page.locator('main [data-dialog-open=dialog-itsm_security]').first.click()
        form = page.locator('dialog[open] form')
        expect(page.locator('dialog[open]')).to_contain_text('처리 단계이면 단계는 그대로이고 보안 그룹이 [내가 담당하기]로 이어서 처리합니다')
        form.locator('button.primary').click()  # without a reason nothing is sent
        t.refresh_from_db(); self.assertEqual(t.group_id, group.id)
        form.locator('[data-field=reason]').fill('도용 의심')
        with page.expect_navigation(): form.locator('button.primary').click()
        t.refresh_from_db(); self.assertEqual((t.group_id, t.assignee_id, t.status), (vault.id, None, 'IN_PROGRESS'))
        page.goto(self.url('/work/incidents')); expect(page.locator('#main')).not_to_contain_text('계정이 도용된 것 같습니다')
        self.login('manager'); page.goto(address)
        take = page.get_by_role('button', name='내가 담당하기').first
        take.click()
        with self.saving(): page.locator('dialog[open] button.primary').click()
        t.refresh_from_db(); self.assertEqual((t.assignee_id, t.status), (manager.id, 'IN_PROGRESS'))
        page.goto(address)  # the content stays with the group: no question whose answer the server would refuse
        expect(page.get_by_role('button', name='처리완료').first).to_be_visible()
        for name in ('문제 이관', '변경 이관'): expect(page.locator('#main')).not_to_contain_text(name)
        page.goto(self.url('/work/incidents')); expect(page.locator('#main')).to_contain_text(t.number)

    def test_30_the_progress_diagram_of_a_change_sent_back_and_its_switch(self):
        """U-15: 완료, 진행 중 and 예정 as words, who and when as in the history; an operator switches it off."""
        from django.utils import timezone
        from datetime import timedelta
        from .models import ChangeHistory, ConfigurationItem, Person
        from .change_control import create_change
        from .templatetags.desk_tags import local_time
        import uuid
        agent = Person.objects.get(user__username='agent')
        made, _ = create_change(agent, dict(title='E2E 반려된 변경', description='확인', type='NORMAL', impact=2, likelihood=2, group_id=str(agent.membership_set.first().group_id), implementation_plan='추가', backout_plan='삭제', test_plan='점검',
                                            ci_ids=[str(ConfigurationItem.objects.filter(organization=agent.organization).first().id)]), uuid.uuid4(), None)
        address, page = self.url(f"/work/changes/{made['id']}"), self.page
        self.login('agent'); page.goto(address); self.act('SUBMIT')
        self.login('manager'); page.goto(address)
        page.click('[data-dialog-open=stage-REQUEST_APPROVAL]')
        form = page.locator('dialog[data-action=REQUEST_APPROVAL] form')
        people = form.locator('[data-field=approver_ids]')
        people.select_option(people.evaluate("e=>[...e.options].find(o=>o.value&&!o.disabled).value"))
        start = timezone.localtime() + timedelta(hours=1)
        form.locator('[data-field=planned_start]').fill(start.strftime('%Y-%m-%dT%H:%M')); form.locator('[data-field=planned_end]').fill((start + timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M'))
        with self.saving(): form.locator('button.primary').click()
        self.act('REJECT', reason='시험 계획 보완')
        self.assertEqual({k: v for k, v in self.diagram('change-returned').items() if k in ('등록', '접수', '변경계획', '처리', '종료')}, {'등록': 'done', '접수': 'done', '변경계획': 'now', '처리': 'todo', '종료': 'todo'})
        page.click('[data-dialog-open=workflow-diagram]')
        card = lambda name: page.locator('#workflow-diagram [data-node]', has=page.locator('.fx-name', has_text=re.compile(f'^{name}$')))
        received = ChangeHistory.objects.get(object_id=made['id'], from_status='DRAFT', to_status='ASSESSMENT')
        for name, words in (('등록', ['완료']), ('접수', ['완료', received.actor.display_name, local_time(received.created_at)]), ('변경계획', ['진행 중', '반려됨']), ('처리', ['예정']), ('종료', ['예정'])):
            for word in words: expect(card(name)).to_contain_text(word)
        self.login('orgadmin')
        page.goto(self.url('/console/policies/screen.progress'))
        form = self.opened('#policy-draft')
        form.locator('[data-value=use]').select_option('OFF'); form.locator('[data-field=reason]').fill('단계 막대만 사용')
        with self.saving(): form.locator('button.primary').click()
        self.submit('#policy-submit')
        self.login('manager'); page.goto(address)
        expect(page.locator('.stage-steps')).to_be_visible(); expect(page.locator('[data-dialog-open=workflow-diagram]')).to_have_count(0)
        self.assert_clean()

    def test_32_a_started_change_is_not_cancelled_and_a_role_says_what_it_takes_over(self):
        """ADR-109: [변경 취소] goes with the first work order; giving the role of a duty warns, and the others lose its buttons."""
        from datetime import timedelta
        from uuid import uuid4
        from django.utils import timezone
        from desk import change_control
        from desk.models import ChangeWorkOrder, Membership, Person, Problem, RoleGrant
        manager = Person.objects.get(user__username='manager')
        member = Membership.objects.filter(person__user__username='agent', group__active=True).select_related('person').first()
        start = timezone.now() + timedelta(days=30)
        out, _ = change_control.create_change(manager, dict(title='E2E 시작한 변경', description='설명', group_id=str(member.group_id), assignee_id=str(member.person_id), planned_start=start.isoformat(),
                                                            planned_end=(start + timedelta(hours=2)).isoformat()), uuid4(), None)
        change = change_control.ChangeRequest.objects.get(id=out['id'])
        change_control.move(manager, 'CHANGE', change, 'SCHEDULED', uuid4())
        work = ChangeWorkOrder.objects.create(organization=manager.organization, change=change, number='WO-E2E-32', title='정책 추가', group=member.group, status='OPEN', created_by=manager)
        self.login('manager')
        cancel = self.page.locator('dialog[data-action=CANCEL]')
        self.page.goto(self.url(f'/work/changes/{change.id}'))
        expect(cancel).to_have_count(1)
        self.login('agent')
        self.page.goto(self.url(f'/work/change-tasks/{work.id}'))
        self.act('START')
        work.refresh_from_db(); change.refresh_from_db()
        self.assertEqual((work.status, change.status), ('IN_PROGRESS', 'SCHEDULED'))  # before the planned time
        self.login('manager')
        self.page.goto(self.url(f'/work/changes/{change.id}'))
        expect(self.page.locator('main')).to_contain_text('E2E 시작한 변경')
        expect(cancel).to_have_count(0)
        self.shot('change-work-begun')

        problem = Problem.objects.create(organization=manager.organization, number='PRB-E2E-32', title='E2E 반복 장애', description='설명', created_by=manager, group=member.group, status='NEW')
        def problem_buttons():
            self.login('manager')
            self.page.goto(self.url(f'/work/problems/{problem.id}'))
            expect(self.page.locator('main')).to_contain_text('E2E 반복 장애')
            return self.page.locator('dialog[data-action=CANCEL]').count()  # the group may receive it as well; this one is the duty's
        self.assertEqual(problem_buttons(), 1)
        for line in self.page.locator('ol.timeline>li.muted:only-child').all():  # "없음" is not a first entry
            self.assertEqual(line.evaluate('e => getComputedStyle(e).listStyleType'), 'none')
        self.assertGreater(self.page.locator('ol.timeline>li.muted:only-child').count(), 0)
        self.shot('problem-empty-lists')
        self.login('orgadmin')
        role = self.url('/console/access?tab=roles&selected=PROBLEM_MANAGER')
        self.page.goto(role)
        notice = self.page.locator('[data-duty-notice]')
        expect(notice).to_contain_text('다음 관리자가 대신합니다')
        expect(notice).to_contain_text(manager.display_name)
        self.page.goto(self.url(f"/console/users/{Person.objects.get(user__username='employee').id}?tab=roles"))
        self.page.click('[data-dialog-open=person-add-roles]')
        self.page.fill('#person-add-roles [data-option-filter]', '문제')
        expect(self.page.locator('#person-add-roles label:visible', has_text='문제 관리자')).to_contain_text('대신하는 관리자는 이 업무를 할 수 없습니다')
        self.page.locator('#person-add-roles [data-dialog-close]').click()

        def give(username):
            self.page.goto(role)
            self.page.click('[data-dialog-open=role-give]')
            dialog = self.page.locator('#role-give')
            dialog.locator('[data-picker-query]').fill(username)
            expect(dialog.locator('[data-picker-results] label')).to_have_count(1)
            expect(dialog.locator('[data-picker-results]')).to_contain_text(username)
            dialog.locator('[data-picker-results] input').check()
            dialog.locator('button.primary').click()  # without a reason nothing is sent
            expect(dialog).to_be_visible()
            self.assertFalse(RoleGrant.objects.filter(person__user__username=username, role='PROBLEM_MANAGER').exists())
            dialog.locator('[name=reason]').fill('E2E 시험')
            with self.saving(): dialog.locator('button.primary').click()
        give('agent')
        self.assertTrue(RoleGrant.objects.filter(person=member.person, role='PROBLEM_MANAGER').exists())
        self.page.goto(role)
        expect(notice).to_contain_text('역할이 없어 할 수 없는 관리자')
        self.shot('role-duty-taken')
        self.assertEqual(problem_buttons(), 0)
        self.login('orgadmin')
        give('manager')
        self.assertEqual(problem_buttons(), 1)
        self.act('CANCEL', reason='중복 등록')
        problem.refresh_from_db()
        self.assertEqual(problem.status, 'CANCELLED')
        self.assert_clean()

    def test_31_knowledge_has_the_same_names_everywhere(self):
        """KB-01, KB-02: the kinds and audiences on the knowledge screen and in the conditions of an approval line (D-42)."""
        kinds, audiences = ['사용 방법', '자주 묻는 질문', '작업 안내', '알려진 오류'], ['담당자용', '지정 그룹', '전체']
        self.login('orgadmin'); page = self.page
        page.goto(self.url('/console/approval-lines/new'))
        page.locator('#process-create [name=code]').click(); page.keyboard.type('APR_E2E_KB')
        page.locator('#process-create [name=name]').click(); page.keyboard.type('지식결재')
        page.click('#process-create button[type=submit]')
        use = page.locator('#approval-line-use')
        use.locator('[data-line=point]').select_option('KNOWLEDGE:REVIEW')
        self.assertEqual(use.locator('[data-line-when=kind] option').all_inner_texts(), kinds)
        self.assertEqual(use.locator('[data-line-when=audience] option').all_inner_texts(), audiences)
        use.scroll_into_view_if_needed(); self.shot('approval-line-knowledge')
        self.problems.clear()
        self.login('manager')
        page.goto(self.url('/knowledge/new'))
        form = page.locator('main form[data-config-form]').first
        self.assertEqual(form.locator('[data-field=kind] option').all_inner_texts(), kinds)
        self.assertEqual(form.locator('[data-field=audience] option').all_inner_texts(), audiences)
        self.shot('knowledge-new')
        form.locator('[data-field=kind]').select_option('GUIDE'); form.locator('[data-field=title]').fill('E2E 작업 안내'); form.locator('[data-field=resolution]').fill('순서대로 합니다')
        with page.expect_navigation(url='**/knowledge/*-*'): form.locator('button.primary').click()
        expect(page.locator('main')).to_contain_text('작업 안내 · '); expect(page.locator('main')).to_contain_text('담당자용')
        page.goto(self.url('/knowledge?kind=GUIDE'))
        expect(page.locator('main table')).to_contain_text('E2E 작업 안내')
        self.assert_clean()

    def test_32_buttons_of_a_record_stand_in_one_row(self):
        """ADR-108: knowledge has its buttons where the other processes have them; 공개 범위 is part of 지식 수정."""
        def buttons(): return self.page.eval_on_selector_all('.record-actions button', "a=>a.filter(b=>!b.closest('dialog')).map(b=>[b.textContent.trim(),b.classList.contains('primary')])")
        def left(): return self.page.eval_on_selector_all('.stage-flow button', "a=>a.filter(b=>!b.closest('dialog,[data-choices],.section-head,summary,td')&&b.offsetParent).map(b=>b.textContent.trim())")
        self.login('manager'); page = self.page
        page.goto(self.url('/knowledge/new'))
        form = page.locator('main form[data-config-form]').first
        form.locator('[data-field=kind]').select_option('FAQ'); form.locator('[data-field=title]').fill('E2E 버튼 배치'); form.locator('[data-field=resolution]').fill('답변')
        with page.expect_navigation(url='**/knowledge/*-*'): form.locator('button.primary').click()
        shown = buttons()
        self.assertEqual([shown[0][1], shown[-2:], sum(b[1] for b in shown)], [True, [['지식 수정', False], ['폐기', False]], 1])
        self.assertEqual(left(), [])
        self.shot('knowledge-buttons')
        # the audience with its groups is saved with the rest of the article
        edit = self.opened('#record-edit form')
        self.assertEqual(edit.locator('[data-field=audience]').input_value(), 'INTERNAL')
        expect(edit.locator('[data-field=group_ids]')).to_be_hidden()
        edit.locator('[data-field=audience]').select_option('GROUP')
        edit.locator('button.primary').click()
        expect(edit.locator('.form-error')).to_contain_text('작업그룹')  # refused without a group, and the dialog stays
        self.assertEqual([x for x in self.problems if 'status of 422' not in x], []); self.problems.clear()
        edit.locator('[data-field=group_ids]').evaluate("e=>{e.options[0].selected=true;e.dispatchEvent(new Event('change',{bubbles:true}))}")
        edit.locator('[data-field=title]').fill('E2E 버튼 배치 수정')
        with self.saving(): edit.locator('button.primary').click()
        expect(page.locator('h1')).to_have_text(re.compile('E2E 버튼 배치 수정')); expect(page.locator('.page-heading')).to_contain_text('지정 그룹')
        self.assertTrue(self.opened('#record-edit form').locator('[data-field=group_ids]').evaluate('e=>e.selectedOptions.length===1'))
        page.locator('#record-edit [data-dialog-close]').click()
        other = self.new_page(self.browser.new_context(locale='ko-KR')); address = page.url
        self.login('employee', other)
        self.assertEqual(other.goto(address).status, 404); other.context.close()  # a draft is not for a requester
        self.assertEqual([x for x in self.problems if 'status of 404' not in x], []); self.problems.clear()
        # 폐기: the reason is asked for, and the button that cannot be undone is red
        retire = self.opened('dialog[data-action=RETIRE] form')
        send = retire.locator('button[type=submit]')
        self.assertEqual(send.evaluate('e=>getComputedStyle(e).backgroundColor'), 'rgb(218, 30, 40)')
        send.click(); expect(page.locator('dialog[data-action=RETIRE]')).to_be_visible()
        retire.locator('[name=reason]').fill('E2E 폐기')
        with self.saving(): send.click()
        expect(page.locator('.page-heading .badge').first).to_have_text('폐기')
        self.assertEqual(buttons(), [])
        # the same row on the other processes
        for user, path, link in (('assetadmin', '/assets', 'a.ticket-title'), ('manager', '/cis', 'a.ticket-title'), ('buyer', '/contracts', 'a.ticket-title')):
            self.login(user); page.goto(self.url(path)); page.locator(link).first.click(); page.wait_for_selector('.record-actions')
            shown = buttons(); self.assertTrue(shown, path); self.assertLessEqual(sum(b[1] for b in shown), 1, (path, shown)); self.assertEqual(left(), [], path)
        self.assert_clean()

    def test_27_every_save_button_sends_what_the_server_takes(self):
        """The screen and the server have to agree on every form: catalog publishing failed for weeks because only the
        server had tests. Every form of every menu is filled in and its button pressed; the request is answered by the
        real view inside a transaction that is rolled back, so one press does not change what the next one meets. A value
        may be refused; a field the server does not know, a crash or a button that does nothing may not."""
        import json
        from django.db import transaction
        from unittest.mock import patch
        from django.core.handlers.base import BaseHandler
        wrong, pressed, answers, seen, kinds = [], 0, [], set(), set()

        real = BaseHandler.get_response

        def answer(handler, request):  # on the server's own thread, as for a person
            if request.method in ('GET', 'HEAD') or not request.path.startswith('/api/v1/'): return real(handler, request)
            with transaction.atomic():
                reply = real(handler, request)
                transaction.set_rollback(True)
            answers.append((reply.status_code, reply.content))
            return reply

        patched = patch.object(BaseHandler, 'get_response', answer)
        patched.start(); self.addCleanup(patched.stop)
        for user in ('manager', 'orgadmin', 'assetadmin', 'buyer', 'stockadmin', 'agent'):
            self.login(user)
            self.page.goto(self.url('/console'))
            links = {'/console'}
            for start in ('/', '/console'):
                self.page.goto(self.url(start))
                links |= {x.split('#')[0] for x in self.page.eval_on_selector_all('a[href^="/"]', 'e=>e.map(x=>x.getAttribute("href"))')}
            plain = lambda x: not x.startswith(('/logout', '/static', '/api', '/sso/')) and 'format=' not in x and '/download' not in x
            queue = sorted(x for x in links if plain(x) and '?' not in x and not UUID_PATH.search(x))
            for path in queue:  # grows: one page of every kind that a menu leads to (a record, a tab, a new entry)
                reply = self.page.goto(self.url(path))
                if reply.status >= 400: continue
                if path in links:
                    for x in self.page.eval_on_selector_all('#main a[href^="/"]', 'e=>e.map(x=>x.getAttribute("href").split("#")[0])'):
                        kind = re.sub(r'=[^&]*', '=', re.sub(r'(?<=/)([0-9a-f-]{36}|[A-Z][A-Z0-9_]+)(?=[/?]|$)', '*', x)) if 'tab=' not in x else re.sub(r'[0-9a-f-]{36}', '*', x)
                        if plain(x) and x not in links and (user, kind) not in kinds: kinds.add((user, kind)); queue.append(x)
                forms = self.page.eval_on_selector_all('#main form', """f=>f.map((x,i)=>({i,box:x.closest('dialog')?.id||'',get:x.method==='get'&&!x.matches('.api-form,[data-config-form]')&&!x.dataset.url,
                    name:[x.id,x.dataset.kind,x.dataset.url||x.dataset.urlTemplate].join('|').replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g,'*').replace(/\\/[A-Z][A-Z0-9_]+(?=\\/|$)/g,'/*')}))""")
                for item in forms:
                    if item['get'] or item['name'] in seen: continue
                    page = self.new_page(self.context)  # the last press may still be on its way to another page
                    page.goto(self.url(path))
                    page.evaluate("document.querySelectorAll('#main details').forEach(d=>d.open=true)")
                    form = page.locator('#main form').nth(item['i'])
                    if item['box'] and not page.locator(f'dialog#{item["box"]}[open]').count():
                        openers = [x for x in page.locator(f'[data-dialog-open="{item["box"]}"]').all() if x.is_visible()]
                        if not openers: page.close(); continue
                        openers[0].click()
                    button = form.locator('button.primary:visible, button[type=submit]:visible, button:not([type]):visible').last
                    if not button.count() or button.is_disabled(): page.close(); continue
                    seen.add(item['name'])
                    form.evaluate(FILL_FORM)
                    answers.clear()
                    button.click()
                    said = ''
                    for _ in range(25):
                        confirm = page.locator('dialog.confirm-dialog[open] button.primary')
                        if confirm.count(): confirm.first.click()
                        try: said = said or page.locator('html').evaluate(SAID, timeout=2000)
                        except PlaywrightError: said = 'went to another page'
                        if answers or said: break
                        page.wait_for_timeout(80)
                    pressed += 1
                    ended = page.url; page.close()
                    where = f'{user} {path} {item["name"]}'
                    if not answers:
                        if not said and ended.endswith(path): wrong.append(f'{where}: nothing happened')
                        continue
                    status, body = answers[-1]
                    try: code = (json.loads(body).get('error') or {}).get('code')
                    except (ValueError, AttributeError): code = None
                    if status >= 500 or status == 404 and not code or code in ('INVALID_SCHEMA', 'INVALID_JSON'): wrong.append(f'{where}: {status} {body.decode()[:200]}')
        self.assertEqual(wrong, [], '\n'.join(wrong))
        self.assertGreater(pressed, 80)  # the forms are found at all
        self.assertEqual([p for p in self.problems if 'the server responded' not in p], [])
