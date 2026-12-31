"""Editing happens in a dialog over the screen the person is looking at (ADR-093, docs/modal-guidelines.md).

A form that stands in the page itself has to be named here with its reason. When this test fails for a new form: put the form in
{% dialog %}, or, if it is one of the cases of section 2 of the guideline, add it below."""
import re
from pathlib import Path

from django.conf import settings
from django.template import Context, Template
from django.test import SimpleTestCase

TEMPLATES = Path(settings.BASE_DIR) / 'desk' / 'templates' / 'desk'
TOKEN = re.compile(r'\{%\s*(entry_dialog|enddialog|endentry_dialog|dialog)\b|<(/?)(dialog|form)\b((?:[^>{]|\{%.*?%\}|\{\{.*?\}\}|\{)*)>', re.S)

EDITOR, RECORD, INPLACE, ACCOUNT, PERSON = ('넓은 작업 공간이 필요한 편집 화면', '업무 건을 등록하거나 처리하는 화면', '표나 격자 자체를 고치는 화면',
                                            '로그인·계정 화면', '설정 확인 절차: 이 화면이 모달로 열린다')
IN_PAGE = {
    'app-designer': EDITOR, 'process-create': EDITOR, 'process-manage': EDITOR, 'start-centers': EDITOR, 'reports': EDITOR, 'menu-layout': EDITOR,
    'entities': EDITOR, 'integrations': EDITOR,
    'app-record': RECORD, 'catalog-detail': RECORD, 'system-new': RECORD, 'process-inbox': RECORD, 'asset-import': RECORD, 'package-release': RECORD,
    'access-role-bulk': RECORD, 'report-detail': RECORD, 'record-command-form': '댓글 탭과 모달이 함께 쓰는 조각',
    'codes': INPLACE, 'decision-table-detail': INPLACE, 'itsm-rules': INPLACE, 'organization-access': INPLACE, 'plugins': INPLACE,
    'publish-channel-detail': INPLACE, 'roles': INPLACE, 'security-policies': INPLACE, 'stock-count-detail': INPLACE, 'notifications': INPLACE,
    'account-switch': ACCOUNT, 'account-security': ACCOUNT, 'activate-account': ACCOUNT, 'mfa-login': ACCOUNT, 'login': ACCOUNT, 'base': ACCOUNT, 'users': '사용자 등록 화면',
    'setting-change': PERSON, 'environment-form': '최초 선택 창과 변경 창이 함께 쓰는 조각', 'delegation-form': '대결 설정 창과 사용자 관리의 등록 창이 함께 쓰는 조각', 'launch-confirm': '확인 목록과 전체 보기가 모달 안에서 함께 쓰는 조각',
}


def in_page(source):
    """The forms of a template that change something and stand outside a dialog without asking first."""
    depth, found = 0, []
    for m in TOKEN.finditer(source):
        if m[1]: depth += -1 if m[1].startswith('end') else 1
        elif m[3] == 'dialog': depth += -1 if m[2] else 1
        elif not m[2] and not depth and not re.search(r'data-confirm=|method="get"|role="search"|search-bar|class="filter"', m[4], re.I): found.append(m[4].strip()[:120])
    return found


class ModalGuidelineTests(SimpleTestCase):
    def test_a_form_in_the_page_has_a_reason(self):
        found = {}
        for path in sorted(TEMPLATES.glob('*.html')):
            forms = [f for f in in_page(path.read_text()) if 'search' not in f]
            if forms: found[path.stem] = forms
        self.assertEqual({k: v for k, v in found.items() if k not in IN_PAGE}, {}, 'docs/modal-guidelines.md: put the form in {% dialog %}')

    def test_a_dialog_has_a_title_and_its_buttons_in_order(self):
        html = Template('{% load dialogs %}{% dialog "x-edit" "수정" title="공지 수정" key=7 %}<form><div class="form-footer">'
                        '<button class="primary">저장</button></div></form>{% enddialog %}').render(Context())
        self.assertIn('data-dialog-open="x-edit-7"', html); self.assertIn('<dialog class="record-dialog" id="x-edit-7" aria-labelledby="x-edit-7-title"', html)
        self.assertIn('공지 수정</h2>', html)
        self.assertLess(html.index('>취소<'), html.index('>저장<'))
        self.assertIn('>닫기<', Template('{% load dialogs %}{% dialog "x" "보기" %}<p>읽기</p>{% enddialog %}').render(Context()))

    def test_an_entry_dialog_registers_or_saves(self):
        source = Template('{% load dialogs %}{% entry_dialog "x" entry "A" "조건식" "/x" %}<form><div class="form-footer"><button>저장</button></div></form>{% endentry_dialog %}')
        new, edit = source.render(Context(dict(entry=None))), source.render(Context(dict(entry=dict(id=1))))
        self.assertIn('조건식 등록</button>', new); self.assertIn('<button>등록</button>', new); self.assertNotIn('data-dialog-auto', new)
        self.assertIn('조건식 수정 · A', edit); self.assertIn('<button>저장</button>', edit); self.assertIn('data-dialog-auto', edit)

    def test_dialog_buttons_say_what_they_do(self):
        """G-57: a dialog's own button is named after the action, never '확인'."""
        for path in sorted(TEMPLATES.glob('*.html')):
            for m in re.finditer(r'\{% (entry_dialog|dialog) .*?%\}(.*?)\{% end\1 %\}', path.read_text(), re.S):
                self.assertNotRegex(m[2], r'<button[^>]*>확인</button>', path.name)
