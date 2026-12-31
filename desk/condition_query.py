"""Translate validated condition expressions into database filters (roadmap phase C).

``conditions.evaluate`` is the reference semantics. ``translate`` returns ``(q, exact)``:

- ``exact=True``: ``queryset.filter(q)`` selects exactly the objects for which ``evaluate`` is true,
  so lists can count, sort and page in the database instead of scanning recent rows in Python.
- ``exact=False``: ``q`` is a safe *pre-filter* (a superset); callers must still run ``evaluate`` on
  the remaining rows. ``Q()`` means "no narrowing possible".

Only cases whose database meaning matches ``evaluate`` are translated exactly:
- base attributes listed in the object's ``columns`` map: text (eq/ne/in/not_in/empty/not_empty/
  contains/starts_with), integer (eq/ne/gt/gte/lt/lte/in/not_in/between/empty/not_empty), person ids;
- extension attributes: text-like and boolean eq/ne(/in/not_in)/empty/not_empty through the JSON value, and
  integer/number/decimal comparisons through the numeric search index;
- the day conditions (days_ago, last_days, next_days) of date and date-time attributes;
- all / any / not / ref combinations of exact parts.
Everything else (relationship attributes, field-to-field comparisons, date-time comparisons, text
search on extension values) is inexact and falls back to Python evaluation.

contains/starts_with use case-insensitive LIKE; for non-ASCII letters with case (e.g. accented Latin)
SQLite folds only ASCII, which can differ from Python casefold. Korean text has no case.
"""
import math
from decimal import Decimal, InvalidOperation

from django.db.models import Exists, OuterRef, Q

from .conditions import DAY_OPS, day_bounds

TEXT_TYPES = {'text', 'textarea', 'email', 'phone', 'url', 'uuid', 'person'}
INT_TYPES = {'integer'}
NUMERIC_EXT = {'integer', 'number', 'decimal'}
NONE = Q(pk__in=[])  # matches nothing
DAY_TYPES = {'date', 'datetime'}


def _within(path, low, high):
    return Q(**({f'{path}__gte': low} if low is not None else {}), **{f'{path}__lte': high})


def _ext_rows(organization, key, outer='pk'):
    from .models import ObjectExtension
    return ObjectExtension.objects.filter(organization=organization, object_key=key, object_id=OuterRef(outer))


def _ext_value(organization, key, attribute, lookup, value):
    return Exists(_ext_rows(organization, key).filter(**{f'values__{attribute}{lookup}': value}))


def _ext_has(organization, key, attribute):
    """The object has a non-empty stored value for the attribute."""
    rows = _ext_rows(organization, key).filter(**{f'values__has_key': attribute}).exclude(**{f'values__{attribute}': None}).exclude(**{f'values__{attribute}': ''})
    return Exists(rows)


def _index_number(organization, key, attribute, lookup, value):
    from .models import ObjectAttributeIndex
    return Exists(ObjectAttributeIndex.objects.filter(organization=organization, object_key=key, key=attribute, object_id=OuterRef('pk'),
                                                      number_value__isnull=False, **{f'number_value{lookup}': value}))


def _decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _uuid(value):
    import uuid
    try: return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError: return None


def _base_leaf(path, ftype, op, value):
    if ftype == 'person':  # foreign-key id column; Python value is the id string or None
        if op in ('empty', 'not_empty'): return Q(**{f'{path}__isnull': op == 'empty'}), True
        if op in ('eq', 'ne'):
            ident = _uuid(value)
            hit = Q(**{path: ident}) if ident and str(ident) == value else NONE
            return (hit if op == 'eq' else ~hit | Q(**{f'{path}__isnull': True})), True
        if op in ('in', 'not_in'):
            items = [_uuid(v) for v in value if _uuid(v) and str(_uuid(v)) == v]
            hit = Q(**{f'{path}__in': items}) if items else NONE
            return (hit if op == 'in' else ~hit | Q(**{f'{path}__isnull': True})), True
        return Q(), False
    if ftype in TEXT_TYPES:
        if op == 'eq': return Q(**{path: value}) if isinstance(value, str) else NONE, True
        if op == 'ne': return (~Q(**{path: value}) | Q(**{f'{path}__isnull': True})) if isinstance(value, str) else Q(), True
        if op == 'in':
            items = [v for v in value if isinstance(v, str)]
            return (Q(**{f'{path}__in': items}) if items else NONE), True
        if op == 'not_in':
            items = [v for v in value if isinstance(v, str)]
            return (~Q(**{f'{path}__in': items}) | Q(**{f'{path}__isnull': True})) if items else Q(), True
        if op == 'empty': return Q(**{f'{path}__isnull': True}) | Q(**{path: ''}), True
        if op == 'not_empty': return Q(**{f'{path}__isnull': False}) & ~Q(**{path: ''}), True
        if op in ('contains', 'starts_with'):
            # evaluate() compares casefold() strings. Database case-insensitive LIKE folds differently
            # (e.g. 'ß' vs 'SS', non-ASCII on SQLite), so only caseless values (digits, Hangul, symbols)
            # are pushed down, case-sensitively and exactly; anything else is evaluated in Python.
            if isinstance(value, str) and value == value.casefold() == value.upper():
                return Q(**{f'{path}__{"contains" if op == "contains" else "startswith"}': value}), True
            return Q(), False
        return Q(), False
    if ftype in DAY_TYPES and op in DAY_OPS: return _within(path, *day_bounds(op, value, ftype == 'date')), True
    if ftype in INT_TYPES:
        present = Q(**{f'{path}__isnull': False})
        ints = lambda items: [v for v in items if type(v) is int]
        if op in ('eq', 'gt', 'gte', 'lt', 'lte'):
            if type(value) is not int: return NONE, True
            return Q(**({path: value} if op == 'eq' else {f'{path}__{op}': value})), True
        if op == 'ne': return (present & ~Q(**{path: value})) if type(value) is int else present, True
        if op == 'in': return (Q(**{f'{path}__in': ints(value)}) if ints(value) else NONE), True
        if op == 'not_in': return present & ~Q(**{f'{path}__in': ints(value)}), True
        if op == 'between':
            low, high = value
            if not (isinstance(low, (int, float)) and isinstance(high, (int, float))) or isinstance(low, bool) or isinstance(high, bool): return NONE, True
            return Q(**{f'{path}__gte': low, f'{path}__lte': high}), True
        if op == 'empty': return Q(**{f'{path}__isnull': True}), True
        if op == 'not_empty': return present, True
    return Q(), False


SQL_OPS = {'eq': '=', 'gt': '>', 'gte': '>=', 'lt': '<', 'lte': '<='}


def _column_ids(organization, table, where, params, direct=False):
    from django.db.models import BooleanField
    from django.db.models.expressions import RawSQL
    from .physical import _id
    if direct:
        # The column lives on the queried table itself: a plain predicate lets the planner use the
        # (organization_id, column) index without an id IN (subquery) step. COALESCE keeps the
        # predicate two-valued so NOT(...) matches exactly the rows the subquery form would.
        return Q(RawSQL(f'COALESCE(({where}), FALSE)', params, output_field=BooleanField()))  # nosec B611
    return Q(pk__in=RawSQL(f'SELECT id FROM {table} WHERE organization_id = %s AND {where}', [_id(organization.id), *params]))  # nosec B608,B611


def _physical_leaf(organization, physical, ftype, op, value, base_table=None):
    """Exact filters on an applied physical column (ADR-011); None when this leaf is not handled."""
    from .physical import qn
    table, col, _ = physical
    direct = table == base_table
    table, col = qn(table), qn(col)
    if direct: col = f'{table}.{col}'

    def ids(where, params): return _column_ids(organization, table, where, params, direct)
    if ftype in NUMERIC_EXT:
        # Same value rules as the JSON index path: validated numbers or decimal strings ("1.25"); integers
        # compare exactly, so an integer attribute takes only int values except as between bounds.
        def number(v): return None if isinstance(v, bool) else _decimal(v)
        def param(n): return float(n) if ftype == 'number' else n
        if op in SQL_OPS:
            if ftype == 'integer' and type(value) is not int: return NONE, True
            n = number(value)
            if n is None: return NONE, True
            return ids(f'{col} {SQL_OPS[op]} %s', [int(n) if ftype == 'integer' else param(n)]), True
        if op == 'between':
            if not isinstance(value, list) or len(value) != 2: return NONE, True
            low, high = number(value[0]), number(value[1])
            if low is None or high is None: return NONE, True
            if ftype == 'integer': low, high = math.ceil(low), math.floor(high)
            else: low, high = param(low), param(high)
            return ids(f'{col} >= %s AND {col} <= %s', [low, high]), True
        if op in ('empty', 'not_empty'):
            has = ids(f'{col} IS NOT NULL', [])
            return (~has if op == 'empty' else has), True
        return None
    if ftype in TEXT_TYPES:
        if op in ('eq', 'ne'):
            if not isinstance(value, str): return (NONE if op == 'eq' else Q()), True
            q = ids(f'{col} = %s', [value])
            return (q if op == 'eq' else ~q), True
        if op in ('in', 'not_in'):
            items = [v for v in value if isinstance(v, str)]
            if not items: return (NONE if op == 'in' else Q()), True
            q = ids(f"{col} IN ({', '.join(['%s'] * len(items))})", items)
            return (q if op == 'in' else ~q), True
        if op in ('empty', 'not_empty'):
            has = ids(f"{col} IS NOT NULL AND {col} <> ''", [])
            return (~has if op == 'empty' else has), True
    return None


def _ext_leaf(organization, key, attribute, ftype, op, value):
    from .physical import column
    physical = column(organization, key, attribute)
    if physical:
        from .objects import is_custom, spec
        base = None if is_custom(key) else getattr(spec(key).get('model'), '_meta', None)
        handled = _physical_leaf(organization, physical, ftype, op, value, base.db_table if base else None)
        if handled is not None: return handled
    from .objects import is_custom
    if ftype in DAY_TYPES and op in DAY_OPS and not is_custom(key):
        from .models import ObjectAttributeIndex
        low, high = day_bounds(op, value, ftype == 'date')
        if ftype == 'date': column_, low, high = 'text_value', low and low.isoformat(), high.isoformat()  # one fixed form, so text order is date order
        else: column_ = 'date_value'
        return Q(Exists(ObjectAttributeIndex.objects.filter(_within(column_, low, high), organization=organization, object_key=key, key=attribute, object_id=OuterRef('pk')))), True
    if is_custom(key): return Q(), False  # values live on the record: Python re-check (exact once the table is applied)
    if ftype in NUMERIC_EXT and op in ('gt', 'gte', 'lt', 'lte', 'between', 'eq'):
        if ftype == 'integer' and op != 'between' and type(value) is not int: return NONE, True
        # The index keeps 10 fractional digits, so a stored value may be rounded by up to half a unit of
        # 1e-10. Integers compare exactly; other numbers use bounds widened by one unit (a safe superset)
        # and are re-checked in Python.
        exact = ftype == 'integer'
        eps = Decimal(0) if exact else Decimal('1e-10')
        if op == 'between':
            low, high = (_decimal(v) for v in value)
            if low is None or high is None: return NONE, True
            return Q(_index_number(organization, key, attribute, '__gte', low - eps)) & Q(_index_number(organization, key, attribute, '__lte', high + eps)), exact
        number = _decimal(value)
        if number is None: return NONE, True
        if exact:
            return Q(_index_number(organization, key, attribute, '' if op == 'eq' else f'__{op}', number)), True
        if op == 'eq':
            return Q(_index_number(organization, key, attribute, '__gte', number - eps)) & Q(_index_number(organization, key, attribute, '__lte', number + eps)), False
        if op in ('gt', 'gte'): return Q(_index_number(organization, key, attribute, '__gte', number - eps)), False
        return Q(_index_number(organization, key, attribute, '__lte', number + eps)), False
    if ftype == 'boolean' and op in ('eq', 'ne'):
        if not isinstance(value, bool): return (NONE if op == 'eq' else Q()), True
        q = Q(_ext_value(organization, key, attribute, '', value))
        return (q if op == 'eq' else ~q), True
    if ftype == 'boolean' and op in ('empty', 'not_empty'):
        has = Q(Exists(_ext_rows(organization, key).filter(values__has_key=attribute).exclude(**{f'values__{attribute}': None})))
        return (~has if op == 'empty' else has), True
    if ftype in TEXT_TYPES:
        if op == 'eq': return (Q(_ext_value(organization, key, attribute, '', value)) if isinstance(value, str) else NONE), True
        if op == 'ne': return (~Q(_ext_value(organization, key, attribute, '', value)) if isinstance(value, str) else Q()), True
        if op == 'in':
            items = [v for v in value if isinstance(v, str)]
            return (Q(_ext_value(organization, key, attribute, '__in', items)) if items else NONE), True
        if op == 'not_in':
            items = [v for v in value if isinstance(v, str)]
            return (~Q(_ext_value(organization, key, attribute, '__in', items)) if items else Q()), True
        if op == 'empty': return ~Q(_ext_has(organization, key, attribute)), True
        if op == 'not_empty': return Q(_ext_has(organization, key, attribute)), True
    return Q(), False


def translate(organization, key, expr, fields):
    """(Q, exact) for a validated expression over object `key`; `fields` is the readable field list."""
    from .objects import spec
    if expr is None: return Q(), True
    if 'all' in expr:
        parts = [translate(organization, key, item, fields) for item in expr['all']]
        q = Q()
        for part, _ in parts: q &= part
        return q, all(exact for _, exact in parts)
    if 'any' in expr:
        parts = [translate(organization, key, item, fields) for item in expr['any']]
        if not all(exact for _, exact in parts): return Q(), False
        q = NONE
        for part, _ in parts: q |= part
        return q, True
    if 'not' in expr:
        part, exact = translate(organization, key, expr['not'], fields)
        return (~part, True) if exact else (Q(), False)
    if 'ref' in expr: return translate(organization, key, expr['snapshot'], fields)
    if 'value_field' in expr: return Q(), False
    if 'value_context' in expr: return NONE, True  # not bound to a person: matches nothing, like evaluate()
    field = next((f for f in fields if f['key'] == expr['field']), None)
    if field is None or '.' in expr['field']: return Q(), False
    op, value = expr['op'], expr.get('value')
    if field.get('base'):
        path = spec(key).get('columns', {}).get(expr['field'])
        if not path: return Q(), False
        return _base_leaf(path, field['type'], op, value)
    return _ext_leaf(organization, key, expr['field'], field['type'], op, value)


def sort_column(key, sort_key, fields, descending, organization=None):
    """An ORDER BY expression matching run_list's Python sort, or None when only Python can sort it."""
    from django.db.models import F
    from .objects import spec
    field = next((f for f in fields if f['key'] == sort_key), None)
    path = spec(key).get('columns', {}).get(sort_key)
    if field and not field.get('base') and organization is not None and field['type'] in ('integer', 'decimal', 'date'):
        from django.db.models.expressions import RawSQL
        from .physical import column, qn
        physical = column(organization, key, sort_key)
        if physical:
            expr = RawSQL(f'{qn(physical[0])}.{qn(physical[1])}', [])  # nosec B611
            return expr.desc(nulls_first=True) if descending else expr.asc(nulls_last=True)
    if not field or not field.get('base') or not path or field['type'] not in ('integer', 'datetime', 'date'): return None
    # Python sorts missing values last ascending and first descending (tuple (1, '') with reverse).
    return F(path).desc(nulls_first=True) if descending else F(path).asc(nulls_last=True)
