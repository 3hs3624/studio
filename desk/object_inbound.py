"""Inbound data for fixed business objects: CSV file import and integration API messages.

Inbound data only updates extension attributes of objects that already exist, matched by the
object's business key (incident number, asset number, contract code ...). Every row goes through
the same checks as a person editing the detail panel: object visibility, data restrictions, the
object's write permission, the EDIT_ATTRIBUTES signature option and attribute validation.
"""
import csv
import io
import uuid
from django.db import transaction
from . import services as s

MAX_ROWS = 1000
MAX_ERRORS = 200


def _find(actor, key, code):
    from .objects import spec, queryset, visible
    natural = spec(key).get('natural')
    query = queryset(actor.organization, key)
    try: obj = query.filter(**{natural: code}).first() if natural else query.filter(id=uuid.UUID(str(code))).first()
    except (ValueError, TypeError): obj = None
    if not obj: return None
    return visible(actor, key, obj.id)


def apply_records(actor, key, records, dry_run=False):
    """records: [(row label, business key, {attribute: value})]. Each row commits or fails on its own."""
    from .objects import can_write, writable_keys, store, extension
    from .object_security import require_signature
    counts = dict(updated=0, unchanged=0, not_found=0, failed=0)
    errors = []
    for label, code, updates in records:
        try:
            with transaction.atomic():
                try: obj = _find(actor, key, code)
                except s.BusinessError: obj = None
                if not obj:
                    counts['not_found'] += 1
                    if len(errors) < MAX_ERRORS: errors.append(dict(row=label, code='NOT_FOUND', message=f'{code}: 대상 객체를 찾을 수 없습니다.'))
                    continue
                if not can_write(actor, key, obj): s.fail('FORBIDDEN', '이 업무 객체를 변경할 권한이 없습니다.', 403)
                require_signature(actor, key, 'EDIT_ATTRIBUTES', obj)
                blocked = set(updates) - writable_keys(actor, key, obj)
                if blocked: s.fail('READ_ONLY_FIELD', '입력할 수 없는 항목: ' + ', '.join(sorted(blocked)), 403)
                row = extension(actor.organization, key, obj.id)
                before = dict(row.values) if row else {}
                saved = store(actor, key, obj, updates, source='IMPORT')
                if saved.values == before: counts['unchanged'] += 1
                else: counts['updated'] += 1
                if dry_run: transaction.set_rollback(True)
        except s.BusinessError as exc:
            counts['failed'] += 1
            if len(errors) < MAX_ERRORS: errors.append(dict(row=label, code=exc.code, message=exc.message))
    return counts, errors


def parse_csv(text, match_column, mapping, definitions):
    if not isinstance(text, str) or not text.strip() or len(text) > 1_000_000: s.fail('INVALID_FILE', 'CSV 내용은 1MB 이내여야 합니다.')
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    header = reader.fieldnames or []
    if match_column not in header: s.fail('INVALID_FILE', f'업무 키 열({match_column})이 CSV 머리글에 없습니다.')
    missing = [c for c in mapping if c not in header]
    if missing: s.fail('INVALID_FILE', 'CSV 머리글에 없는 열: ' + ', '.join(missing))
    records = []
    for number, row in enumerate(reader, start=2):
        if len(records) >= MAX_ROWS: s.fail('TOO_MANY_ROWS', f'한 번에 {MAX_ROWS}행까지 가져올 수 있습니다.')
        code = (row.get(match_column) or '').strip()
        if not code: continue
        updates = {}
        for column, attribute in mapping.items():
            raw = row.get(column)
            if raw is None: continue
            raw = raw.strip()
            updates[attribute] = None if raw == '' else _typed(definitions[attribute], raw)
        records.append((number, code, updates))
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
    s.check_fields(data, ['csv', 'match_column', 'mapping', 'dry_run', 'reason'], ['csv', 'match_column', 'mapping', 'reason'])
    definitions = {a.key: attribute_field(a) for a in attributes(actor.organization, key)}
    mapping = data['mapping']
    if not isinstance(mapping, dict) or not 1 <= len(mapping) <= 50 or any(not isinstance(c, str) or v not in definitions for c, v in mapping.items()) or len(set(mapping.values())) != len(mapping):
        s.fail('INVALID_MAPPING', 'CSV 열을 이 객체의 사용 중인 확장 속성에 하나씩 연결하십시오.')
    match_column = data['match_column']
    if not isinstance(match_column, str) or not match_column: s.fail('INVALID_MAPPING', '업무 키 열을 지정하십시오.')
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_MAPPING', '검증만 실행 여부를 확인하십시오.')
    reason = s.text(data, 'reason', 500)
    records = parse_csv(data['csv'], match_column, mapping, definitions)
    counts, errors = apply_records(actor, key, records, dry_run)
    counts['rows'] = len(records)
    log = ObjectImport.objects.create(organization=actor.organization, object_key=key, source='CSV', actor=actor, dry_run=dry_run, counts=counts, errors=errors)
    s.record(actor, log, 'OBJECT_IMPORT_DRY_RUN' if dry_run else 'OBJECT_IMPORTED', request_id,
             after=dict(object_key=key, counts=counts, match=spec(key).get('natural') or 'id', reason=reason))
    return {'id': str(log.id), 'dry_run': dry_run, 'counts': counts, 'errors': errors}, 200


def validate_api_target(actor, raw, settings):
    """Integration (webhook) settings that send records to an object instead of a custom entity."""
    from .objects import spec, attributes
    key = raw['object_key']; spec(key)
    if raw.get('entity_id'): s.fail('INVALID_DATA_TARGET', '엔티티와 업무 객체 중 하나만 대상으로 지정하십시오.')
    names = {a.key for a in attributes(actor.organization, key)}
    if not settings['record_mapping'] or set(settings['record_mapping']) - names: s.fail('INVALID_DATA_TARGET', '항목 매핑은 대상 객체의 사용 중인 확장 속성이어야 합니다.')
    if not raw.get('external_key_path'): s.fail('EXTERNAL_KEY_REQUIRED', '대상 객체의 업무 키 경로가 필요합니다.')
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
    for index, item in enumerate(rows):
        code = path(item, settings['external_key_path'])
        if code is MISSING or not isinstance(code, (str, int)): raise MappingError('EXTERNAL_KEY_REQUIRED')
        records.append((index, str(code), apply(item, settings['record_mapping'])))
    counts, errors = apply_records(actor, settings['object_key'], records)
    ObjectImport.objects.create(organization=job.organization, object_key=settings['object_key'], source='API', actor=actor, counts=counts, errors=errors)
    return counts
