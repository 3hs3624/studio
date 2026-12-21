"""Safe formulas for calculated attributes, validation rules, defaults and conditional required (engine R6, ADR-061).

Maximo lets administrators attach automation scripts to attributes. Studio does not run uploaded code; instead an
attribute may carry small expressions in a restricted language, parsed with ``ast`` and evaluated by this module only:

    {"formula": "ROUND(cost * qty, 0)"}                       calculated attribute (read-only on screens)
    {"default_formula": "ADD_DAYS(TODAY(), 7)"}               value when the record is created
    {"validation": {"expression": "value <= budget", "message": "예산을 넘을 수 없습니다."}}
    {"required_when": "impact == 1 or severity == 'CRITICAL'"} conditional required

Allowed: literals (numbers, text, True/False/None), attribute names of the object (``value`` in a validation means
the attribute's own value), ``+ - * / %`` on numbers (``+`` also joins two texts), comparisons including
``in``/``not in`` a literal list, ``and``/``or``/``not``, ``x if c else y`` and the functions in ``FUNCTIONS``.
Everything else (attribute access, indexing, ``**``, lambdas, comprehensions, keywords, other names) is refused when
the attribute is saved. Expressions are at most 1000 characters, 200 syntax nodes and 20 levels deep, texts at most
4000 characters and numbers at most 10^18, so evaluation is bounded without a timer. Numbers are evaluated as
Decimal. Operations on a missing value give a missing value (None); a runtime error (e.g. division by zero) also
gives None.
"""
import ast
import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from . import services as s

MAX_LENGTH = 1000
MAX_NODES = 200
MAX_DEPTH = 20
MAX_TEXT = 4000
MAX_NUMBER = Decimal(10) ** 18
MAX_LIST = 50
KEYS = ('formula', 'default_formula', 'validation', 'required_when')


class FormulaError(Exception):
    pass


def _number(value):
    if isinstance(value, bool) or value is None: raise FormulaError('숫자가 아닙니다.')
    if isinstance(value, Decimal): result = value
    elif isinstance(value, int): result = Decimal(value)
    elif isinstance(value, float): result = Decimal(repr(value))
    elif isinstance(value, str):
        try: result = Decimal(value.strip())
        except InvalidOperation: raise FormulaError('숫자가 아닙니다.')
    else: raise FormulaError('숫자가 아닙니다.')
    if not result.is_finite() or abs(result) > MAX_NUMBER: raise FormulaError('숫자 범위를 넘었습니다.')
    return result


def _text(value):
    if value is None: return ''
    if isinstance(value, bool): return 'true' if value else 'false'
    if isinstance(value, Decimal): return format(value.normalize(), 'f') if value == value.to_integral() else format(value, 'f')
    return str(value)


def _bounded(value):
    if isinstance(value, str) and len(value) > MAX_TEXT: raise FormulaError('텍스트가 너무 깁니다.')
    if isinstance(value, Decimal) and abs(value) > MAX_NUMBER: raise FormulaError('숫자 범위를 넘었습니다.')
    return value


def _date(value):
    if value in (None, ''): return None
    if isinstance(value, datetime.date): return value if not isinstance(value, datetime.datetime) else value.date()
    try: return datetime.date.fromisoformat(str(value)[:10])
    except ValueError: raise FormulaError('날짜가 아닙니다.')


def _round(x, digits=0):
    if x is None: return None
    places = int(_number(digits))
    if not 0 <= places <= 10: raise FormulaError('소수 자리는 0~10입니다.')
    return _number(x).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _today():
    from django.utils import timezone
    return timezone.localdate().isoformat()


def _add_days(day, n):
    d = _date(day)
    if d is None or n is None: return None
    days = int(_number(n))
    if abs(days) > 36500: raise FormulaError('일수 범위를 넘었습니다.')
    return (d + datetime.timedelta(days=days)).isoformat()


def _days_between(a, b):
    first, second = _date(a), _date(b)
    if first is None or second is None: return None
    return Decimal((second - first).days)


def _blank(x): return x is None or (isinstance(x, str) and not x.strip())


def _nums(args):
    return [_number(a) for a in args if a is not None]


FUNCTIONS = {
    # name: (min args, max args, function)
    'ROUND': (1, 2, _round),
    'ABS': (1, 1, lambda x: None if x is None else abs(_number(x))),
    'MIN': (1, 20, lambda *a: min(_nums(a)) if _nums(a) else None),
    'MAX': (1, 20, lambda *a: max(_nums(a)) if _nums(a) else None),
    'NUMBER': (1, 1, lambda x: None if _blank(x) else _number(x)),
    'TEXT': (1, 1, lambda x: _text(x)),
    'LEN': (1, 1, lambda x: Decimal(len(_text(x)))),
    'UPPER': (1, 1, lambda x: None if x is None else _text(x).upper()),
    'LOWER': (1, 1, lambda x: None if x is None else _text(x).lower()),
    'TRIM': (1, 1, lambda x: None if x is None else _text(x).strip()),
    'CONCAT': (1, 20, lambda *a: ''.join(_text(x) for x in a)),
    'COALESCE': (1, 20, lambda *a: next((x for x in a if not _blank(x)), None)),
    'ISBLANK': (1, 1, _blank),
    'CONTAINS': (2, 2, lambda x, y: None if x is None or y is None else _text(y).casefold() in _text(x).casefold()),
    'STARTS_WITH': (2, 2, lambda x, y: None if x is None or y is None else _text(x).casefold().startswith(_text(y).casefold())),
    'TODAY': (0, 0, _today),
    'ADD_DAYS': (2, 2, _add_days),
    'DAYS_BETWEEN': (2, 2, _days_between),
}

_BIN = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod)
_CMP = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)


def parse(expression, names):
    """Validate `expression` against the allowed language and attribute `names`; return the parsed tree."""
    if not isinstance(expression, str) or not expression.strip() or len(expression) > MAX_LENGTH:
        raise FormulaError(f'수식은 1~{MAX_LENGTH}자입니다.')
    try: tree = ast.parse(expression.strip(), mode='eval')
    except SyntaxError: raise FormulaError('수식 문법을 확인하십시오.')
    count = [0]

    def check(node, depth):
        count[0] += 1
        if count[0] > MAX_NODES or depth > MAX_DEPTH: raise FormulaError(f'수식이 너무 깁니다(요소 {MAX_NODES}개, 깊이 {MAX_DEPTH}단계 이내).')
        if isinstance(node, ast.Expression): return check(node.body, depth + 1)
        if isinstance(node, ast.Constant):
            if not (node.value is None or isinstance(node.value, (bool, int, float, str))): raise FormulaError('지원하지 않는 값입니다.')
            if isinstance(node.value, str) and len(node.value) > 500: raise FormulaError('텍스트 값은 500자 이내입니다.')
            return
        if isinstance(node, ast.Name):
            if names is not None and node.id not in names: raise FormulaError(f"'{node.id}'은(는) 이 객체의 속성이 아닙니다.")
            return
        if isinstance(node, ast.BinOp) and isinstance(node.op, _BIN): check(node.left, depth + 1); return check(node.right, depth + 1)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)): return check(node.operand, depth + 1)
        if isinstance(node, ast.BoolOp): [check(v, depth + 1) for v in node.values]; return
        if isinstance(node, ast.IfExp): check(node.test, depth + 1); check(node.body, depth + 1); return check(node.orelse, depth + 1)
        if isinstance(node, ast.Compare):
            if any(not isinstance(op, _CMP) for op in node.ops): raise FormulaError('지원하지 않는 비교입니다.')
            check(node.left, depth + 1)
            for op, right in zip(node.ops, node.comparators):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.List, ast.Tuple)):
                    if len(right.elts) > MAX_LIST or any(not isinstance(e, ast.Constant) for e in right.elts):
                        raise FormulaError(f'in 목록은 값 {MAX_LIST}개 이내의 상수입니다.')
                    [check(e, depth + 2) for e in right.elts]
                else: check(right, depth + 1)
            return
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS or node.keywords:
                raise FormulaError('허용된 함수만 쓸 수 있습니다: ' + ', '.join(sorted(FUNCTIONS)))
            low, high, _ = FUNCTIONS[node.func.id]
            if not low <= len(node.args) <= high or any(isinstance(a, ast.Starred) for a in node.args):
                raise FormulaError(f'{node.func.id} 함수의 인수 개수를 확인하십시오.')
            [check(a, depth + 1) for a in node.args]; return
        raise FormulaError('지원하지 않는 수식 요소입니다(속성 접근·첨자·거듭제곱·람다 등은 쓸 수 없습니다).')

    check(tree, 0)
    return tree


def _value(raw):
    if isinstance(raw, bool) or raw is None or isinstance(raw, str): return raw
    if isinstance(raw, (int, float, Decimal)): return _number(raw)
    return _text(raw)


def _eval(node, data):
    if isinstance(node, ast.Expression): return _eval(node.body, data)
    if isinstance(node, ast.Constant): return _value(node.value)
    if isinstance(node, ast.Name): return _value(data.get(node.id))
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result = True
            for v in node.values:
                result = _eval(v, data)
                if not result: return result
            return result
        result = False
        for v in node.values:
            result = _eval(v, data)
            if result: return result
        return result
    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, data)
        if isinstance(node.op, ast.Not): return not operand
        if operand is None: return None
        return -_number(operand) if isinstance(node.op, ast.USub) else _number(operand)
    if isinstance(node, ast.IfExp): return _eval(node.body, data) if _eval(node.test, data) else _eval(node.orelse, data)
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, data), _eval(node.right, data)
        if left is None or right is None: return None
        if isinstance(node.op, ast.Add) and isinstance(left, str) and isinstance(right, str): return _bounded(left + right)
        a, b = _number(left), _number(right)
        if isinstance(node.op, ast.Add): return _bounded(a + b)
        if isinstance(node.op, ast.Sub): return _bounded(a - b)
        if isinstance(node.op, ast.Mult): return _bounded(a * b)
        if b == 0: raise FormulaError('0으로 나눌 수 없습니다.')
        return _bounded(a / b if isinstance(node.op, ast.Div) else a % b)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, data)
        for op, right_node in zip(node.ops, node.comparators):
            if isinstance(op, (ast.In, ast.NotIn)):
                items = [_value(e.value) for e in right_node.elts] if isinstance(right_node, (ast.List, ast.Tuple)) else _eval(right_node, data)
                if isinstance(items, str): found = left is not None and _text(left) in items
                elif isinstance(items, list): found = any(_equal(left, i) for i in items)
                else: return None
                ok = found if isinstance(op, ast.In) else not found
            else:
                right = _eval(right_node, data)
                if isinstance(op, ast.Eq): ok = _equal(left, right)
                elif isinstance(op, ast.NotEq): ok = not _equal(left, right)
                else:
                    if left is None or right is None: return None
                    a, b = _order(left, right)
                    ok = {ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b}[type(op)]
                left = right
            if not ok: return False
        return True
    if isinstance(node, ast.Call):
        _, _, fn = FUNCTIONS[node.func.id]
        return _bounded(_value(fn(*[_eval(a, data) for a in node.args])))
    raise FormulaError('지원하지 않는 수식 요소입니다.')


def _equal(a, b):
    if a is None or b is None: return a is b
    if isinstance(a, bool) or isinstance(b, bool): return a is b
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        try: return _number(a) == _number(b)
        except FormulaError: return False
    return a == b


def _order(a, b):
    if isinstance(a, Decimal) or isinstance(b, Decimal): return _number(a), _number(b)
    if isinstance(a, str) and isinstance(b, str): return a, b
    raise FormulaError('비교할 수 없는 값입니다.')


def evaluate(expression, data, names=None):
    """Value of a validated expression, or None when a value is missing or the evaluation fails."""
    try:
        tree = parse(expression, names)
        with localcontext() as ctx:
            ctx.prec = 34
            return _eval(tree, data)
    except (FormulaError, InvalidOperation, ArithmeticError, ValueError, TypeError):
        return None


# ---- attribute options ----

def validate_options(options, names, own_key):
    """Normalize the formula options of an attribute; `names` are the object's attribute keys."""
    result = {}
    def checked(expression, extra=()):
        try: parse(expression, (set(names) - {own_key}) | set(extra))
        except FormulaError as exc: s.fail('INVALID_FORMULA', str(exc))
        return expression.strip()
    if 'formula' in options:
        if any(k in options for k in ('default', 'default_function', 'default_formula', 'required_when')):
            s.fail('INVALID_FORMULA', '계산 속성에는 기본값·조건부 필수를 함께 둘 수 없습니다.')
        result['formula'] = checked(options['formula'])
    if 'default_formula' in options:
        if 'default' in options or 'default_function' in options: s.fail('INVALID_FORMULA', '기본값·자동 기본값·기본값 수식은 하나만 설정하십시오.')
        result['default_formula'] = checked(options['default_formula'])
    if 'required_when' in options: result['required_when'] = checked(options['required_when'])
    if 'validation' in options:
        rule = options['validation']
        if not isinstance(rule, dict) or set(rule) - {'expression', 'message'} or 'expression' not in rule: s.fail('INVALID_FORMULA', '검증 규칙은 {"expression", "message"}입니다.')
        message = rule.get('message', '')
        if not isinstance(message, str) or len(message.strip()) > 200: s.fail('INVALID_FORMULA', '검증 메시지는 200자 이내입니다.')
        result['validation'] = dict(expression=checked(rule['expression'], {'value'}), message=message.strip())
    return result


def coerce(field, value):
    """Fit a formula result to the attribute type (None stays None)."""
    from .data_types import scalar
    if value is None or (isinstance(value, str) and value == '' and field['type'] != 'text'): return None
    kind = field['type']
    try:
        if kind == 'integer':
            number = _number(value)
            if number != number.to_integral(): raise FormulaError('정수가 아닙니다.')
            value = int(number)
        elif kind == 'number': value = float(_number(value))
        elif kind == 'decimal': value = format(_round(value, field.get('scale', 2)), 'f')
        elif kind == 'boolean':
            if not isinstance(value, bool): raise FormulaError('예/아니오가 아닙니다.')
        elif kind in ('date', 'datetime', 'text', 'textarea', 'email', 'phone', 'url', 'choice'): value = _text(value)
        else: raise FormulaError('이 자료형에는 수식을 쓸 수 없습니다.')
    except FormulaError as exc:
        s.fail('FORMULA_RESULT', f"{field.get('label', field['key'])}: 수식 결과가 속성 형식과 맞지 않습니다({exc}).")
    return scalar(dict(field, required=False), value)


def apply(definitions, merged, provided, context, creating, check_required=True):
    """Run formula options over `merged` (the stored values after this change, mutated in place).

    definitions: {key: field}; provided: keys set by this request; context: other values of the record (base
    attributes). Order: default formulas on creation, calculated attributes (definition order; any input to them is
    replaced), conditional required, validation rules."""
    if not any(any(k in f for k in KEYS) for f in definitions.values()): return
    calculated = [k for k, f in definitions.items() if f.get('formula')]  # input to these is overwritten below
    data = lambda: dict(context, **merged)
    if creating:
        for key, field in definitions.items():
            if field.get('default_formula') and merged.get(key) in (None, '') and key not in provided:
                value = coerce(field, evaluate(field['default_formula'], data(), None))
                if value is not None: merged[key] = value
    for key in calculated:
        value = coerce(definitions[key], evaluate(definitions[key]['formula'], data(), None))
        if value is None: merged.pop(key, None)
        else: merged[key] = value
    if check_required:
        missing = [f['label'] for k, f in definitions.items() if f.get('required_when') and merged.get(k) in (None, '')
                   and evaluate(f['required_when'], data(), None)]
        if missing: s.fail('REQUIRED_FIELD', ', '.join(missing) + ' 항목을 입력하십시오.')
    for key, field in definitions.items():
        rule = field.get('validation')
        if not rule or merged.get(key) in (None, ''): continue
        if not evaluate(rule['expression'], dict(data(), value=merged[key]), None):
            s.fail('VALIDATION_RULE', f"{field['label']}: {rule.get('message') or '검증 규칙을 만족하지 않습니다.'}")
