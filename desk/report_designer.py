"""Report designer (ADR-031): operators build their own report from any catalog object without code.

A designed report is a ReportDefinition with dataset DESIGNER. Its params name
- object: a system or published custom object (objects.spec)
- group_by: one or two base attributes; date/time attributes are grouped by DAY, WEEK or MONTH (field@MONTH)
- measure: COUNT, or SUM/AVG/MIN/MAX of a numeric base attribute (measure_field)
- condition: optional saved condition (ConditionDefinition code) that must translate exactly to a database filter
- days: only records created in the last N days (0 = all), sort, limit and chart (TABLE, BAR, LINE)

Security rules (same as the fixed datasets, ADR-010)
- Rows come from the owner's scoped object query plus ROW restrictions, so a report never counts more
  than the owner could list on the object's screen.
- The object needs its read capability (OBJECT_CAPS). Attributes that may be hidden from a person
  (business rule or HIDDEN restriction) cannot be grouped, measured or filtered on for that person; owners
  and every recipient are checked when saving, and again whenever a report runs or results are read.
- Params are validated again at every run, so a changed condition or a lost capability fails the run.
"""
import re
from datetime import timedelta

from django.db.models import Avg, Count, F, Max, Min, Sum
from django.db.models.functions import TruncDate, TruncMonth, TruncWeek
from django.utils import timezone

from . import services as s

OBJECT_CAPS = {'INCIDENT': 'service.work', 'SERVICE_REQUEST': 'service.work', 'PROBLEM': 'service.work', 'CHANGE': 'service.work',
               'RELEASE': 'service.work', 'WORK_ORDER': 'service.work', 'KNOWLEDGE': 'service.work', 'FEEDBACK': 'service.work',
               'SLA_CONTRACT': 'service.manage', 'ASSET': 'asset.read', 'CI': 'resource.read',
               'PURCHASE_REQUISITION': 'procurement.manage', 'PURCHASE_ORDER': 'procurement.manage', 'CONTRACT': 'procurement.manage'}
FUNCS = {'COUNT': ('건수', Count), 'SUM': ('합계', Sum), 'AVG': ('평균', Avg), 'MIN': ('최솟값', Min), 'MAX': ('최댓값', Max)}
BUCKETS = {'DAY': ('일', TruncDate), 'WEEK': ('주', TruncWeek), 'MONTH': ('월', TruncMonth)}
CHARTS = {'TABLE': '표', 'BAR': '막대 그래프', 'LINE': '선 그래프'}
SORTS = {'VALUE_DESC': '값 큰 순', 'GROUP': '그룹 순'}
GROUP_TYPES = {'text', 'integer', 'person', 'date', 'datetime'}
DATE_TYPES = {'date', 'datetime'}
NUMERIC = {'integer', 'decimal'}
KEY = re.compile(r'[a-z][a-z0-9_]{0,39}')
PARAM_KEYS = ['object', 'group_by', 'measure', 'measure_field', 'condition', 'days', 'sort', 'limit', 'chart']


def _cap_ok(p, cap):
    from .reports import EQUIVALENT
    return s.has_permission(p, cap) or any(s.has_permission(p, c) for c in EQUIVALENT.get(cap, ()))


def object_cap(key):
    from .objects import is_custom
    return 'entity.read' if is_custom(key) else OBJECT_CAPS.get(key)


def objects_for(p):
    from .objects import catalogue
    return [o for o in catalogue(p.organization) if object_cap(o['key']) and _cap_ok(p, object_cap(o['key']))]


def can_design(p):
    return bool(objects_for(p))


def fields_for(p, key):
    """Base attributes this person may group, measure or filter on: those with a database column that are
    never hidden from them."""
    from .objects import fields, spec
    from .object_security import hidden_candidates
    columns, hidden = spec(key).get('columns', {}), hidden_candidates(p, key)
    out = []
    for f in fields(p.organization, key):
        if not f.get('base') or f['key'] not in columns or f['key'] in hidden: continue
        out.append(dict(key=f['key'], label=f['label'], type=f['type'], group=f['type'] in GROUP_TYPES, measure=f['type'] in NUMERIC))
    return out


def conditions_for(p, key):
    from .models import ConditionDefinition
    return [dict(code=c.code, name=c.name) for c in ConditionDefinition.objects.filter(organization=p.organization, active=True, object_key__in=[key, '']).order_by('code')]


def _condition_fields(expr):
    if not isinstance(expr, dict): return set()
    if 'all' in expr or 'any' in expr: return set().union(*[_condition_fields(x) for x in expr.get('all', expr.get('any', []))])
    if 'not' in expr: return _condition_fields(expr['not'])
    if 'ref' in expr: return _condition_fields(expr.get('snapshot'))
    return {expr.get('field'), expr.get('value_field')} - {None}


def _int(raw, name, low, high, default):
    value = raw.get(name, default)
    if type(value) is not int or not low <= value <= high: s.fail('INVALID_PARAMS', f'{name}은(는) {low}~{high} 사이 정수입니다.')
    return value


def validate(p, raw):
    """Normalized params for reader/owner `p`, or BusinessError. Called on save (owner and recipients),
    at every run (owner) and when results are read."""
    if not isinstance(raw, dict): s.fail('INVALID_PARAMS', '보고서 조건은 객체입니다.')
    if set(raw) - set(PARAM_KEYS): s.fail('INVALID_PARAMS', '지원하지 않는 보고서 조건입니다.')
    from .objects import spec, fields
    key = raw.get('object')
    if not isinstance(key, str): s.fail('INVALID_PARAMS', '업무 객체를 선택하십시오.')
    spec(key, p.organization)
    cap = object_cap(key)
    if not cap or not _cap_ok(p, cap): s.fail('FORBIDDEN', '이 업무 객체의 보고서를 만들거나 볼 권한이 없습니다.', 403)
    allowed = {f['key']: f for f in fields_for(p, key)}
    group_by = raw.get('group_by')
    if not isinstance(group_by, list) or not 1 <= len(group_by) <= 2: s.fail('INVALID_PARAMS', '그룹 기준은 1~2개입니다.')
    groups = []
    for item in group_by:
        if not isinstance(item, str): s.fail('INVALID_PARAMS', '그룹 기준을 확인하십시오.')
        name, _, bucket = item.partition('@')
        f = allowed.get(name)
        if not f or not f['group']: s.fail('INVALID_FIELD', f'그룹 기준으로 쓸 수 없는 항목입니다: {name}')
        if (f['type'] in DATE_TYPES) != bool(bucket) or (bucket and bucket not in BUCKETS):
            s.fail('INVALID_PARAMS', '날짜 항목은 DAY·WEEK·MONTH 단위를 붙이고(예: created_at@MONTH), 다른 항목에는 붙이지 않습니다.')
        groups.append(item)
    if len(set(groups)) != len(groups): s.fail('INVALID_PARAMS', '같은 그룹 기준을 두 번 쓸 수 없습니다.')
    measure = raw.get('measure', 'COUNT')
    if measure not in FUNCS: s.fail('INVALID_PARAMS', '집계는 COUNT, SUM, AVG, MIN, MAX입니다.')
    measure_field = raw.get('measure_field') or ''
    if measure == 'COUNT':
        measure_field = ''
    elif not (allowed.get(measure_field) or {}).get('measure'):
        s.fail('INVALID_FIELD', '합계·평균·최솟값·최댓값은 숫자 항목을 고릅니다.')
    condition = raw.get('condition') or ''
    if condition:
        from .conditions import validate as validate_condition
        from .condition_query import translate
        from .models import ConditionDefinition
        if not isinstance(condition, str) or not ConditionDefinition.objects.filter(organization=p.organization, code=condition, active=True, object_key__in=[key, '']).exists():
            s.fail('INVALID_CONDITION', '이 업무 객체에 쓸 수 있는 조건식을 고르십시오.')
        available = fields(p.organization, key)
        expr = validate_condition({'ref': condition}, available, p, p.organization)
        if _condition_fields(expr) - set(allowed): s.fail('INVALID_CONDITION', '조건식이 보고서에 쓸 수 없는 항목을 사용합니다.')
        if not translate(p.organization, key, expr, available)[1]: s.fail('INVALID_CONDITION', '데이터베이스 조건으로 바꿀 수 없는 조건식입니다.')
    sort = raw.get('sort', 'VALUE_DESC')
    if sort not in SORTS: s.fail('INVALID_PARAMS', '정렬은 VALUE_DESC 또는 GROUP입니다.')
    chart = raw.get('chart', 'TABLE')
    if chart not in CHARTS: s.fail('INVALID_PARAMS', '표시 형식은 TABLE, BAR, LINE입니다.')
    return dict(object=key, group_by=groups, measure=measure, measure_field=measure_field, condition=condition,
                days=_int(raw, 'days', 0, 730, 90), sort=sort, limit=_int(raw, 'limit', 1, 2000, 50), chart=chart)


def can_read(p, params):
    if params is None: return can_design(p)
    try:
        validate(p, params)
        return True
    except s.BusinessError:
        return False


def build(owner, params):
    """(columns, rows) for a validated params dict, computed with the owner's scoped query."""
    params = validate(owner, params)
    from .objects import spec, fields
    from .object_security import row_filter
    from .condition_query import translate
    key = params['object']
    item = spec(key, owner.organization)
    columns = item['columns']
    labels = {f['key']: f for f in fields_for(owner, key)}
    scoped = row_filter(owner, key, item['query'](owner))
    qs = item['model'].objects.filter(pk__in=scoped.values('pk'))  # one row per object whatever joins the scoped query used
    if params['days'] and 'created_at' in columns:
        qs = qs.filter(**{columns['created_at'] + '__gte': timezone.now() - timedelta(days=params['days'])})
    if params['condition']:
        from .conditions import validate as validate_condition
        available = fields(owner.organization, key)
        q, exact = translate(owner.organization, key, validate_condition({'ref': params['condition']}, available, owner, owner.organization), available)
        if not exact: s.fail('INVALID_CONDITION', '데이터베이스 조건으로 바꿀 수 없는 조건식입니다.')
        qs = qs.filter(q)
    names, heads, kinds = [], [], []
    annotations = {}
    for i, g in enumerate(params['group_by']):
        field, _, bucket = g.partition('@')
        name = f'g{i}'
        path = columns[field]
        if bucket:
            if labels[field]['type'] == 'datetime':  # local calendar buckets; tzinfo is only valid on datetime columns
                annotations[name] = BUCKETS[bucket][1](path, tzinfo=timezone.get_current_timezone())
            else:
                annotations[name] = F(path) if bucket == 'DAY' else BUCKETS[bucket][1](path)
            heads.append(f"{labels[field]['label']}({BUCKETS[bucket][0]})")
        else:
            annotations[name] = F(path)
            heads.append(labels[field]['label'])
        names.append(name); kinds.append(labels[field]['type'])
    label, func = FUNCS[params['measure']]
    value = func('pk', distinct=True) if params['measure'] == 'COUNT' else func(columns[params['measure_field']])
    heads.append(label if params['measure'] == 'COUNT' else f"{labels[params['measure_field']]['label']} {label}")
    rows = qs.order_by().annotate(**annotations).values(*names).annotate(v=value)
    rows = rows.order_by(*(['-v'] if params['sort'] == 'VALUE_DESC' else []), *names)[:params['limit']]
    rows = [[r[n] for n in names] + [r['v']] for r in rows]
    people = {}
    person_cols = [i for i, k in enumerate(kinds) if k == 'person']
    if person_cols:
        from .models import Person
        ids = {r[i] for r in rows for i in person_cols if r[i]}
        people = {x.id: x.display_name for x in Person.objects.filter(organization=owner.organization, id__in=ids)}
    out = []
    for r in rows:
        cells = []
        for i, v in enumerate(r):
            if i in person_cols: v = people.get(v, '—') if v else '—'
            elif v is None: v = '—' if i < len(names) else None
            elif hasattr(v, 'isoformat'): v = v.isoformat()[:10]
            elif not isinstance(v, (int, float, str)): v = round(float(v), 2)
            elif isinstance(v, float): v = round(v, 2)
            cells.append(v)
        out.append(cells)
    return heads, out


def describe(params):
    """One-line Korean summary of a designed report for list and detail pages."""
    from .objects import spec
    try:
        label = spec(params['object'])['label']
    except (s.BusinessError, KeyError, TypeError):
        return '보고서 디자이너'
    measure = FUNCS.get(params.get('measure'), ('?',))[0]
    return f"{label} · {', '.join(params.get('group_by', []))} 기준 {measure}{' (' + params['measure_field'] + ')' if params.get('measure_field') else ''}"


def chart(params, run):
    """SVG geometry for BAR/LINE charts (no inline styles, CSP style-src 'self')."""
    if not params or params.get('chart') not in ('BAR', 'LINE') or not run or run.get('status') != 'OK' or not run['rows']: return None
    points = [(' / '.join(str(v) for v in row[:-1]), row[-1] if isinstance(row[-1], (int, float)) else 0) for row in run['rows'][:50]]
    top = max((abs(v) for _, v in points), default=0) or 1
    if params['chart'] == 'BAR':
        bars = [dict(label=l, value=v, y=i * 26, width=round(max(v, 0) / top * 420, 1), ty=i * 26 + 15) for i, (l, v) in enumerate(points)]
        return dict(kind='BAR', bars=bars, height=len(bars) * 26 + 4)
    width = 640
    step = width / max(len(points) - 1, 1)
    coords = [(round(i * step, 1), round(200 - max(v, 0) / top * 190, 1)) for i, (_, v) in enumerate(points)]
    return dict(kind='LINE', polyline=' '.join(f'{x},{y}' for x, y in coords), dots=[dict(x=x, y=y, label=l, value=v) for (x, y), (l, v) in zip(coords, points)],
                first=points[0][0], last=points[-1][0], top=top)
