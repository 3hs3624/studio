"""Inbound data for fixed business objects: CSV file import and integration API messages.

Inbound data updates extension attributes of objects that already exist, matched by the object's
business key (incident number, asset number, contract code ...). Every row goes through the same
checks as a person editing the detail panel: object visibility, data restrictions, the object's
write permission, the EDIT_ATTRIBUTES signature option and attribute validation.

When the batch carries a create mapping, rows whose object does not exist are created through the
object's own business command (``s.execute``) with the importer's rights, so numbering, required
fields, permissions, signature options, audit and SLA/workflow hooks are the same as on screen.
Objects whose business key the system generates (incident, problem, change numbers) are created for
rows whose key is empty; a non-empty key that is not found stays NOT_FOUND. An asset is created with
the row's key as its asset number.
"""
import csv
import io
import uuid
from django.db import transaction
from . import services as s

MAX_ROWS = 1000
MAX_ERRORS = 200


# Base inputs an inbound row may give to each object's create command, with their JSON type.
CREATORS = {
    'INCIDENT': dict(operation='create', key_field=None,
                     fields=dict(title='text', description='text', impact='integer', urgency='integer')),
    'ASSET': dict(operation='asset_create', key_field='asset_no', reason=True, defaults=dict(portal_visible=False, model=''),
                  fields=dict(name='text', model='text', location='text', manufacturer='text', serial_number='text', portal_visible='boolean'),
                  blank=('model', 'location', 'manufacturer', 'serial_number')),
    'PROBLEM': dict(operation='prb_create', key_field=None,
                    fields=dict(title='text', description='text', priority='integer', group_id='text')),
    'CHANGE': dict(operation='chg_create', key_field=None,
                   fields=dict(title='text', description='text', type='text', impact='integer', likelihood='integer',
                               group_id='text', planned_start='text', planned_end='text')),
}


def creator(key, fields):
    """Validate the base fields of a create mapping for ``key``; returns the creator definition."""
    definition = CREATORS.get(key)
    if not definition: s.fail('CREATE_UNSUPPORTED', '이 업무 객체는 인바운드로 생성할 수 없습니다(장애·자산·문제·변경만 지원).')
    unknown = set(fields) - set(definition['fields'])
    if unknown: s.fail('INVALID_MAPPING', '생성 입력으로 쓸 수 없는 항목: ' + ', '.join(sorted(unknown)))
    return definition


def _create(actor, key, code, base, idempotency, request_id, reason):
    from .objects import visible
    definition = CREATORS[key]
    payload = dict(definition.get('defaults', {}))
    payload.update({k: v for k, v in base.items() if v is not None})
    # Optional text inputs the command requires as keys: a blank CSV cell becomes '' rather than missing.
    payload.update({k: '' for k in definition.get('blank', ()) if k in base and base[k] is None})
    if definition['key_field']: payload[definition['key_field']] = code
    elif code: return None
    if definition.get('reason'): payload['reason'] = reason
    result, _ = s.execute(actor, definition['operation'], payload, idempotency, request_id)
    return visible(actor, key, s.identifier(result['id']))


def _find(actor, key, code):
    from .objects import spec, queryset, visible
    natural = spec(key).get('natural')
    query = queryset(actor.organization, key)
    try: obj = query.filter(**{natural: code}).first() if natural else query.filter(id=uuid.UUID(str(code))).first()
    except (ValueError, TypeError): obj = None
    if not obj: return None
    return visible(actor, key, obj.id)


def apply_records(actor, key, records, dry_run=False, create=None, batch='', request_id='', reason=''):
    """records: [(row label, business key, {attribute: value}, {create field: value})].

    Each row commits or fails on its own. ``create`` (a creator definition) enables creating rows
    whose object does not exist; ``batch`` makes the create command idempotent per batch and row.
    """
    from .objects import can_write, writable_keys, store, extension
    from .object_security import require_signature
    counts = dict(updated=0, unchanged=0, created=0, not_found=0, failed=0)
    errors = []
    for label, code, updates, base in records:
        try:
            with transaction.atomic():
                obj = None
                if code:
                    try: obj = _find(actor, key, code)
                    except s.BusinessError: obj = None
                made = False
                if not obj and create is not None:
                    obj = _create(actor, key, code, base or {}, f'inbound:{batch}:{label}', request_id, reason)
                    made = obj is not None
                if not obj:
                    counts['not_found'] += 1
                    if len(errors) < MAX_ERRORS: errors.append(dict(row=label, code='NOT_FOUND', message=f'{code or "(빈 업무 키)"}: 대상 객체를 찾을 수 없습니다.'))
                    continue
                if updates:
                    if not can_write(actor, key, obj): s.fail('FORBIDDEN', '이 업무 객체를 변경할 권한이 없습니다.', 403)
                    require_signature(actor, key, 'EDIT_ATTRIBUTES', obj)
                    blocked = set(updates) - writable_keys(actor, key, obj)
                    if blocked: s.fail('READ_ONLY_FIELD', '입력할 수 없는 항목: ' + ', '.join(sorted(blocked)), 403)
                row = extension(actor.organization, key, obj.id)
                before = dict(row.values) if row else {}
                saved = store(actor, key, obj, updates, source='IMPORT') if updates else row
                if made: counts['created'] += 1
                elif (saved.values if saved else {}) == before: counts['unchanged'] += 1
                else: counts['updated'] += 1
                if dry_run: transaction.set_rollback(True)
        except s.BusinessError as exc:
            counts['failed'] += 1
            if len(errors) < MAX_ERRORS: errors.append(dict(row=label, code=exc.code, message=exc.message))
    return counts, errors


def parse_csv(text, match_column, mapping, definitions, create_mapping=None, create=None, max_rows=MAX_ROWS):
    if not isinstance(text, str) or not text.strip() or len(text) > 1_000_000: s.fail('INVALID_FILE', 'CSV 내용은 1MB 이내여야 합니다.')
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    header = reader.fieldnames or []
    if match_column not in header: s.fail('INVALID_FILE', f'업무 키 열({match_column})이 CSV 머리글에 없습니다.')
    create_mapping = create_mapping or {}
    missing = [c for c in [*mapping, *create_mapping] if c not in header]
    if missing: s.fail('INVALID_FILE', 'CSV 머리글에 없는 열: ' + ', '.join(missing))
    records = []
    for number, row in enumerate(reader, start=2):
        if len(records) >= max_rows: s.fail('TOO_MANY_ROWS', f'한 번에 {max_rows}행까지 가져올 수 있습니다.')
        code = (row.get(match_column) or '').strip()
        if not code and not (create and not create['key_field']): continue
        if not code and not any((row.get(c) or '').strip() for c in [*mapping, *create_mapping]): continue
        base = {}
        for column, field in create_mapping.items():
            raw = (row.get(column) or '').strip()
            base[field] = None if raw == '' else _typed(dict(type=create['fields'][field]), raw)
        updates = {}
        for column, attribute in mapping.items():
            raw = row.get(column)
            if raw is None: continue
            raw = raw.strip()
            updates[attribute] = None if raw == '' else _typed(definitions[attribute], raw)
        records.append((number, code, updates, base))
    return records


def _typed(field, raw):
    """CSV cells are text; convert to the attribute's JSON type so the shared validator applies."""
    kind = field['type']
    if kind == 'boolean': return raw.lower() in ('true', 'y', 'yes', '1', '예')
    if kind == 'integer':
        try: return int(raw)
        except ValueError: return raw
    if kind == 'number':
        try: return float(raw)
        except ValueError: return raw
    return raw


def import_csv(actor, key, data, request_id):
    from .objects import attributes, attribute_field, spec
    from .models import ObjectImport
    s.check_fields(data, ['csv', 'match_column', 'mapping', 'create', 'dry_run', 'reason'], ['csv', 'match_column', 'mapping', 'reason'])
    definitions = {a.key: attribute_field(a) for a in attributes(actor.organization, key)}
    mapping = data['mapping']
    create_mapping = data.get('create')
    create = None
    if create_mapping not in (None, {}):
        if not isinstance(create_mapping, dict) or not 1 <= len(create_mapping) <= 20 or any(not isinstance(c, str) or not isinstance(v, str) for c, v in create_mapping.items()) or len(set(create_mapping.values())) != len(create_mapping):
            s.fail('INVALID_MAPPING', '생성 입력은 CSV 열을 생성 항목에 하나씩 연결하십시오.')
        create = creator(key, create_mapping.values())
    if not isinstance(mapping, dict) or not (0 if create else 1) <= len(mapping) <= 50 or any(not isinstance(c, str) or v not in definitions for c, v in mapping.items()) or len(set(mapping.values())) != len(mapping):
        s.fail('INVALID_MAPPING', 'CSV 열을 이 객체의 사용 중인 확장 속성에 하나씩 연결하십시오.')
    match_column = data['match_column']
    if not isinstance(match_column, str) or not match_column: s.fail('INVALID_MAPPING', '업무 키 열을 지정하십시오.')
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_MAPPING', '검증만 실행 여부를 확인하십시오.')
    reason = s.text(data, 'reason', 500)
    from .metadata import prop
    records = parse_csv(data['csv'], match_column, mapping, definitions, create_mapping, create, prop(actor.organization, 'import.max_rows'))
    counts, errors = apply_records(actor, key, records, dry_run, create=create, batch=request_id, request_id=request_id, reason=reason)
    counts['rows'] = len(records)
    log = ObjectImport.objects.create(organization=actor.organization, object_key=key, source='CSV', actor=actor, dry_run=dry_run, counts=counts, errors=errors)
    s.record(actor, log, 'OBJECT_IMPORT_DRY_RUN' if dry_run else 'OBJECT_IMPORTED', request_id,
             after=dict(object_key=key, counts=counts, match=spec(key).get('natural') or 'id', create=sorted((create_mapping or {}).values()), reason=reason))
    return {'id': str(log.id), 'dry_run': dry_run, 'counts': counts, 'errors': errors}, 200


def validate_api_target(actor, raw, settings):
    """Integration (webhook) settings that send records to an object instead of a custom entity."""
    from .objects import spec, attributes
    key = raw['object_key']; spec(key)
    if raw.get('entity_id'): s.fail('INVALID_DATA_TARGET', '엔티티와 업무 객체 중 하나만 대상으로 지정하십시오.')
    names = {a.key for a in attributes(actor.organization, key)}
    create = settings.get('create_mapping') or {}
    if create:
        from .integrations.mapping import rules_validate, MappingError
        try: rules_validate(create)
        except MappingError as exc: s.fail(str(exc), '생성 매핑 규칙을 확인하십시오.')
        definition = creator(key, create)
        if definition['key_field'] and not raw.get('external_key_path'): s.fail('EXTERNAL_KEY_REQUIRED', '대상 객체의 업무 키 경로가 필요합니다.')
    elif not raw.get('external_key_path'): s.fail('EXTERNAL_KEY_REQUIRED', '대상 객체의 업무 키 경로가 필요합니다.')
    if (not settings['record_mapping'] and not create) or set(settings['record_mapping']) - names: s.fail('INVALID_DATA_TARGET', '항목 매핑은 대상 객체의 사용 중인 확장 속성이어야 합니다.')
    settings['object_key'] = key
    return settings


def api_sink(job, data, settings, actor):
    """Integration sink for object targets; counts go to the job's MAPPED event."""
    from .integrations.mapping import path, apply, MISSING, MappingError
    from .models import ObjectImport
    rows = path(data, settings.get('items_path', ''))
    if rows is MISSING: raise MappingError('MISSING_ITEMS')
    if not isinstance(rows, list): rows = [rows]
    if len(rows) > 500: raise MappingError('ITEM_LIMIT')
    records = []
    create = CREATORS[settings['object_key']] if settings.get('create_mapping') else None
    for index, item in enumerate(rows):
        code = path(item, settings['external_key_path']) if settings.get('external_key_path') else MISSING
        if code is MISSING or code in (None, ''):
            if not (create and not create['key_field']): raise MappingError('EXTERNAL_KEY_REQUIRED')
            code = ''
        if not isinstance(code, (str, int)): raise MappingError('EXTERNAL_KEY_REQUIRED')
        base = apply(item, settings['create_mapping']) if create else {}
        records.append((index, str(code), apply(item, settings['record_mapping']), base))
    counts, errors = apply_records(actor, settings['object_key'], records, create=create, batch=f'job:{job.id}', request_id=uuid.uuid4(), reason='인바운드 연계 생성')
    ObjectImport.objects.create(organization=job.organization, object_key=settings['object_key'], source='API', actor=actor, counts=counts, errors=errors)
    return counts
