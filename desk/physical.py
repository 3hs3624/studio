"""Apply Configuration Changes: real DDL for catalog attributes and custom objects (ADR-011 decision 6, engine P1).

Maximo turns Database Configuration changes into database changes when an administrator applies them.
Studio does the same:

- An EXTENSION attribute of a SYSTEM object becomes a nullable column ``x_<key>`` on the object's table.
- A CUSTOM object (published entity) becomes a table ``x_ent_<code>`` with one column per field.
- A searchable attribute gets an ``(organization_id, column)`` index.

Pending work is everything in the catalog that has no physical column yet, including columns that a later
SQLite table rebuild dropped (detected by introspection). Applying runs in one transaction, records the
executed statements in ConfigApplyRun and back-fills existing values from the JSON stores.

Write-through: ObjectExtension and EntityRecord stay the validated, versioned record (optimistic locking,
audit, recovery source); every write also updates the physical column, and list conditions and sorting
use the physical column once it is applied (condition_query). Columns are never dropped: a deactivated
attribute keeps its column (Maximo deletes only after an explicit backup; Studio keeps it for audit).
"""
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.db import connection, models, transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from . import services as s
from .models import (MetaObject, MetaAttribute, MetaCatalogState, ConfigApplyRun, ObjectExtension, EntityRecord, EntityDefinition)

PREFIX = 'x_'


def _field(type_, options=None):
    options = options or {}
    if type_ == 'integer': return models.BigIntegerField(null=True)
    if type_ == 'number': return models.FloatField(null=True)
    if type_ == 'decimal': return models.DecimalField(null=True, max_digits=options.get('precision', 18), decimal_places=options.get('scale', 2))
    if type_ == 'boolean': return models.BooleanField(null=True)
    if type_ == 'date': return models.DateField(null=True)
    if type_ == 'datetime': return models.DateTimeField(null=True)
    return models.TextField(null=True)  # text-like, person, uuid, time, month, year, json (serialised)


def _sql_type(type_, options=None):
    return _field(type_, options).db_type(connection)


def qn(name): return connection.ops.quote_name(name)


def column_name(key): return PREFIX + key


def entity_table(code): return (PREFIX + 'ent_' + code.lower())[:63]


def _columns(table):
    with connection.cursor() as cursor:
        try:
            return {c.name for c in connection.introspection.get_table_description(cursor, table)}
        except Exception:
            return set()


def _tables():
    return set(connection.introspection.table_names())


def convert(type_, value):
    """Python value for the physical column from a validated JSON value (None when empty or unconvertible)."""
    if value is None or value == '': return None
    if isinstance(value, (list, dict)): return json.dumps(value, ensure_ascii=False, sort_keys=True)
    try:
        if type_ == 'integer': return int(value)
        if type_ == 'number': return float(value)
        if type_ == 'decimal': return Decimal(str(value))
        if type_ == 'boolean': return bool(value) if isinstance(value, bool) else None
        if type_ == 'date': return value if isinstance(value, date) else parse_date(str(value))
        if type_ == 'datetime':
            moment = value if isinstance(value, datetime) else parse_datetime(str(value))
            if moment and timezone.is_naive(moment): moment = timezone.make_aware(moment)
            return moment
        if type_ == 'json': return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError, InvalidOperation):
        return None
    return str(value)


def _prep(attribute, value):
    field = _field(attribute.type, attribute.options)
    return field.get_db_prep_value(convert(attribute.type, value), connection, prepared=False)


def _id(value): return models.UUIDField().get_db_prep_value(value, connection, prepared=False)


# ---- reads used by the runtime ----

def applied_attributes(organization, key):
    return list(MetaAttribute.objects.filter(organization=organization, object__key=key, persistence__in=['EXTENSION', 'ENTITY'],
                                             applied=True, active=True).select_related('object'))


def column(organization, key, attribute_key):
    """(table, column, type) of an applied attribute, else None."""
    row = MetaAttribute.objects.filter(organization=organization, object__key=key, key=attribute_key, applied=True, active=True,
                                       persistence__in=['EXTENSION', 'ENTITY']).select_related('object').first()
    if not row or not row.object.table: return None
    return row.object.table, row.column, row.type


def write_object(organization, key, obj_id, values, rows=None):
    """Write-through of an object's extension values to its applied columns."""
    write_objects(organization, key, [(obj_id, values)], rows)


def write_objects(organization, key, items, rows=None):
    """Batch form: items are (object id, values) pairs."""
    rows = [a for a in (rows if rows is not None else applied_attributes(organization, key)) if a.object.table and a.column]
    if not rows or not items: return
    table = rows[0].object.table
    sets = ', '.join(f'{qn(a.column)} = %s' for a in rows)
    org_id = _id(organization.id)
    params = [[_prep(a, (values or {}).get(a.key)) for a in rows] + [_id(obj_id), org_id] for obj_id, values in items]
    with connection.cursor() as cursor:
        cursor.executemany(f'UPDATE {qn(table)} SET {sets} WHERE id = %s AND organization_id = %s', params)  # nosec B608


def write_entity(record):
    """Write-through of a new entity record to the custom object's table."""
    obj = MetaObject.objects.filter(organization_id=record.organization_id, kind='CUSTOM', source=str(record.entity_id)).first()
    if not obj or not obj.table: return
    write_entities(obj, [record])


def write_entities(obj, records, rows=None):
    """Batch insert of entity records into the custom object's table."""
    rows = rows if rows is not None else list(obj.attributes.filter(applied=True, active=True))
    if not records: return
    names = ['id', 'organization_id', 'created_at', 'created_by_id'] + [a.column for a in rows]
    params = [[_id(r.id), _id(r.organization_id), models.DateTimeField().get_db_prep_value(r.created_at, connection), _id(r.created_by_id)]
              + [_prep(a, r.values.get(a.key)) for a in rows] for r in records]
    with connection.cursor() as cursor:
        cursor.executemany(f"INSERT INTO {qn(obj.table)} ({', '.join(qn(n) for n in names)}) VALUES ({', '.join(['%s'] * len(names))})", params)  # nosec B608


def update_entity(record):
    """Write-through of an edited entity record."""
    obj = MetaObject.objects.filter(organization_id=record.organization_id, kind='CUSTOM', source=str(record.entity_id)).first()
    if not obj or not obj.table: return
    rows = [a for a in obj.attributes.filter(applied=True, active=True)]
    if not rows: return
    sets = ', '.join(f'{qn(a.column)} = %s' for a in rows)
    params = [_prep(a, record.values.get(a.key)) for a in rows] + [_id(record.id), _id(record.organization_id)]
    with connection.cursor() as cursor:
        cursor.execute(f'UPDATE {qn(obj.table)} SET {sets} WHERE id = %s AND organization_id = %s', params)  # nosec B608


# ---- pending work and apply ----

def pending(organization):
    """Catalog definitions that have no physical column or table yet."""
    from .metadata import ensure
    ensure(organization)
    tables = _tables()
    work = []
    cache = {}
    for obj in MetaObject.objects.filter(organization=organization, active=True):
        if obj.kind == 'CUSTOM':
            table = obj.table or entity_table(obj.key[4:])
            if table not in tables or not obj.table:
                # A table another organization created for the same entity code is attached, not re-created
                # (rows are separated by organization_id).
                work.append(dict(kind='table', object=obj.key, table=table, create=table not in tables)); continue
        else:
            table = obj.table
        if not table: continue
        existing = cache.setdefault(table, _columns(table))
        persistence = 'ENTITY' if obj.kind == 'CUSTOM' else 'EXTENSION'
        for attr in obj.attributes.filter(persistence=persistence, active=True):
            if not attr.applied or column_name(attr.key) not in existing:
                work.append(dict(kind='column', object=obj.key, table=table, attribute=attr.key, column=column_name(attr.key), type=attr.type,
                                 options=attr.options))
    return work


def _conflict(attr, table):
    """Any other applied attribute (another organization, or another object sharing the table such as INCIDENT and
    SERVICE_REQUEST on desk_ticket) that already owns the column with a different type or decimal shape."""
    for other in MetaAttribute.objects.filter(object__table=table, key=attr.key, applied=True).exclude(id=attr.id):
        if other.type != attr.type or (attr.type == 'decimal' and _shape(other) != _shape(attr)):
            s.fail('COLUMN_CONFLICT', f'{table}.{column_name(attr.key)} 컬럼이 다른 자료형({other.type} {_shape(other) or ""})으로 이미 쓰이고 있습니다. '
                                      '다른 속성 키를 사용하십시오.', 409)


def _shape(attr):
    return (attr.options.get('precision', 18), attr.options.get('scale', 2)) if attr.type == 'decimal' else ()


def _index(table, col, statements):
    name = 'x_' + hashlib.sha1(f'{table}.{col}'.encode(), usedforsecurity=False).hexdigest()[:20]
    sql = f'CREATE INDEX IF NOT EXISTS {qn(name)} ON {qn(table)} ({qn("organization_id")}, {qn(col)})'
    with connection.cursor() as cursor: cursor.execute(sql)
    statements.append(sql)


def _backfill_object(organization, obj):
    rows, count, chunk = applied_attributes(organization, obj.key), 0, []
    for row in ObjectExtension.objects.filter(organization=organization, object_key=obj.key).only('object_id', 'values').iterator(chunk_size=2000):
        chunk.append((row.object_id, row.values)); count += 1
        if len(chunk) == 2000: write_objects(organization, obj.key, chunk, rows); chunk = []
    write_objects(organization, obj.key, chunk, rows)
    return count


def _create_entity_table(obj, table, statements):
    uuid_type = models.UUIDField().db_type(connection)
    sql = (f'CREATE TABLE {qn(table)} ({qn("id")} {uuid_type} NOT NULL PRIMARY KEY, {qn("organization_id")} {uuid_type} NOT NULL, '
           f'{qn("created_at")} {models.DateTimeField().db_type(connection)} NOT NULL, {qn("created_by_id")} {uuid_type} NOT NULL)')
    with connection.cursor() as cursor: cursor.execute(sql)
    statements.append(sql)
    _index(table, 'created_at', statements)


def apply(actor, data, request_id):
    s.check_fields(data, ['reason'], ['reason'])
    reason = s.text(data, 'reason', 500)
    org = actor.organization
    work = pending(org)
    statements, counts = [], dict(columns=0, tables=0, indexes=0, backfilled=0)
    if not work:
        run = ConfigApplyRun.objects.create(organization=org, actor=actor, status='NOTHING', reason=reason, finished_at=timezone.now())
        return dict(id=str(run.id), status=run.status, counts=counts, statements=[]), 200
    MetaCatalogState.objects.select_for_update().filter(organization=org).first()  # one apply per organization at a time
    if connection.vendor == 'postgresql':  # ALTER TABLE is refused while deferred constraint triggers are pending
        with connection.cursor() as cursor: cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    touched = {}
    for item in [w for w in work if w['kind'] == 'table']:
        obj = MetaObject.objects.get(organization=org, key=item['object'])
        if item['create'] and item['table'] not in _tables():
            _create_entity_table(obj, item['table'], statements); counts['tables'] += 1
        obj.table = item['table']; obj.row_version += 1; obj.save(update_fields=['table', 'row_version', 'updated_at'])
        for attr in obj.attributes.filter(persistence='ENTITY', active=True):
            attr.applied = False; attr.save(update_fields=['applied', 'updated_at'])
    work = [w for w in pending(org) if w['kind'] == 'column']
    for item in work:
        obj = MetaObject.objects.get(organization=org, key=item['object'])
        attr = obj.attributes.get(key=item['attribute'])
        _conflict(attr, obj.table)
        col = column_name(attr.key)
        if col not in _columns(obj.table):
            sql = f'ALTER TABLE {qn(obj.table)} ADD COLUMN {qn(col)} {_sql_type(attr.type, attr.options)} NULL'
            with connection.cursor() as cursor: cursor.execute(sql)
            statements.append(sql); counts['columns'] += 1
        if attr.searchable or obj.kind == 'CUSTOM':
            _index(obj.table, col, statements); counts['indexes'] += 1
        attr.column, attr.applied = col, True; attr.row_version += 1
        attr.save(update_fields=['column', 'applied', 'row_version', 'updated_at'])
        touched[obj.key] = obj
    for obj in touched.values():
        if obj.kind == 'SYSTEM': counts['backfilled'] += _backfill_object(org, obj)
    for obj in MetaObject.objects.filter(organization=org, kind='CUSTOM', key__in=[w['object'] for w in work] + [k for k in touched]).distinct():
        if not obj.table: continue
        with connection.cursor() as cursor: cursor.execute(f'DELETE FROM {qn(obj.table)} WHERE organization_id = %s', [_id(org.id)])  # nosec B608
        entity = EntityDefinition.objects.filter(organization=org, id=obj.source).first()
        rows, chunk = list(obj.attributes.filter(applied=True, active=True)), []
        for record in EntityRecord.objects.filter(organization=org, entity=entity).iterator(chunk_size=2000):
            chunk.append(record); counts['backfilled'] += 1
            if len(chunk) == 2000: write_entities(obj, chunk, rows); chunk = []
        write_entities(obj, chunk, rows)
    run = ConfigApplyRun.objects.create(organization=org, actor=actor, status='APPLIED', statements=statements, counts=counts, reason=reason, finished_at=timezone.now())
    s.record(actor, run, 'CONFIGURATION_APPLIED', request_id, after=dict(counts=counts, statements=len(statements), reason=reason))
    return dict(id=str(run.id), status=run.status, counts=counts, statements=statements), 200


def runs(organization, limit=10):
    return list(ConfigApplyRun.objects.filter(organization=organization).select_related('actor').order_by('-created_at')[:limit])
