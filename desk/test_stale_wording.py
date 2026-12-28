"""Product text must not promise features that come later, or leave placeholder notes on the screen.

Such a notice stays behind when the feature arrives: the console home kept announcing workflow settings that were
already in its menu. Planned work belongs in docs/roadmap.md, not on a screen.

The patterns look for promises, not for the word "예정" itself, because a planned date is ordinary business data
("작업 시작 예정", "반납 예정일"). A legitimate sentence that still matches goes in ALLOWED with its reason.
"""
import ast
import re
from pathlib import Path

from django.test import SimpleTestCase

APP = Path(__file__).resolve().parent
STALE = re.compile(
    r'예정입니다|예정이며|[할될]\s*예정|준비\s*중|추후|향후|차후|순차적'
    r'|후속\s*(?:구성|기능|어댑터|버전|개발|단계|릴리스)|(?:개발|구현)\s*중|미구현|미개발'
    r'|아직\s*(?:연결|연계|전환|구현|개발|지원|제공)|다음\s*(?:버전|릴리스)'
    r'|\b(?:TODO|FIXME|TBD)\b|(?i:coming soon|under construction|not implemented|lorem ipsum)')
ALLOWED = {
    ('check_integrations.py', 'protocol adapter not implemented'),  # skip reason of an operator command, not a screen
}
COMMENTS = re.compile(r'\{#.*?#\}|\{% comment %\}.*?\{% endcomment %\}|<!--.*?-->|/\*.*?\*/|(?m:(?:^|(?<=\s))//.*$)', re.S)


def python_strings(source):
    """String literals of a module without docstrings; comments are not part of the syntax tree."""
    tree = ast.parse(source)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def product_texts():
    for path in sorted((APP / 'templates').rglob('*.html')) + sorted((APP / 'static').rglob('*.js')):
        yield path, [COMMENTS.sub('', path.read_text(encoding='utf-8'))]
    for path in sorted((APP / 'package_library').glob('*.json')):
        yield path, [path.read_text(encoding='utf-8')]
    for path in sorted(APP.rglob('*.py')):
        if not path.name.startswith('test') and 'migrations' not in path.parts:
            yield path, python_strings(path.read_text(encoding='utf-8'))


class StaleWordingTests(SimpleTestCase):
    def test_product_text_promises_no_later_feature(self):
        found, files = [], 0
        for path, texts in product_texts():
            files += 1
            for text in texts:
                if (path.name, text) in ALLOWED: continue
                found += [f'{path.relative_to(APP)}: {text[max(0, m.start() - 40):m.end() + 40]!r}' for m in STALE.finditer(text)]
        self.assertGreater(files, 200)
        self.assertEqual(found, [], '\n'.join(found))

    def test_patterns_tell_a_promise_from_a_planned_date(self):
        for text in ('이 콘솔에 순차적으로 연결할 예정입니다.', '실제 배포 실행은 아직 연결되지 않았습니다.', 'SAML은 후속 어댑터로 추가합니다.',
                     '추후 제공합니다.', '준비 중입니다.', 'TODO: 문구', 'Coming soon'):
            self.assertRegex(text, STALE)
        for text in ('작업 시작 예정', '반납 예정일', '예정된 변경이 없습니다.', '아직 댓글이 없습니다.', '후속 계약', '임시 해결책', 'todo-count'):
            self.assertNotRegex(text, STALE)
