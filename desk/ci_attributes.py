"""CI base items and per-type attributes (ADR-023).

Definitions with ci_type '' apply to every CI (base items: install date, location, license); others apply
to one CI type. Values stay in ConfigurationItem.attributes, so discovery, baselines, compare and planned
CI changes keep working unchanged; manual create/update validate the defined keys' data types and require
required items. Discovered values are not blocked (sources own their attributes).
"""
import datetime
import re

from django.db.models import Q

from . import services as s
from .models import CiTypeAttribute

TYPES = {'TEXT': '문자', 'NUMBER': '숫자', 'DATE': '날짜', 'BOOLEAN': '예/아니오'}
BASE = [('install_date', '설치일자', 'DATE', 10), ('location', '위치', 'TEXT', 20), ('license', '라이선스', 'TEXT', 30)]
FIELDS = ['ci_type', 'key', 'label', 'data_type', 'required', 'order', 'active']


def ensure(org):
    if CiTypeAttribute.objects.filter(organization=org).exists(): return
    CiTypeAttribute.objects.bulk_create([CiTypeAttribute(organization=org, ci_type='', key=k, label=l, data_type=t, order=o) for k, l, t, o in BASE])


def definitions(org, ci_type, active=True):
    ensure(org)
    qs = CiTypeAttribute.objects.filter(organization=org).filter(Q(ci_type='') | Q(ci_type=ci_type or ''))
    if active: qs = qs.filter(active=True)
    return list(qs.order_by('ci_type', 'order', 'key'))


def data(d):
    return dict(id=str(d.id), ci_type=d.ci_type, scope='공통(기본항목)' if not d.ci_type else d.ci_type, key=d.key, label=d.label,
                data_type=d.data_type, data_type_label=TYPES[d.data_type], required=d.required, order=d.order, active=d.active, version=d.row_version)


def check(org, ci_type, values, creating, current=None):
    """Validate manual attribute values of a CI of ``ci_type``; ``current`` is the stored attributes on update."""
    defs = {d.key: d for d in definitions(org, ci_type)}
    for key, value in values.items():
        d = defs.get(key)
        if not d or value is None or value == '': continue
        ok = {'TEXT': isinstance(value, str), 'BOOLEAN': type(value) is bool,
              'NUMBER': isinstance(value, (int, float)) and type(value) is not bool}.get(d.data_type)
        if d.data_type == 'DATE':
            ok = isinstance(value, str) and bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', value))
            if ok:
                try: datetime.date.fromisoformat(value)
                except ValueError: ok = False
        if not ok: s.fail('INVALID_ATTRIBUTES', f'{d.label}({key})은(는) {TYPES[d.data_type]} 형식이어야 합니다.')
    merged = {**(current or {}), **values}
    missing = [d.label for d in defs.values() if d.required and merged.get(d.key) in (None, '')]
    if missing and (creating or any(k in values for k in defs)):
        s.fail('REQUIRED_ATTRIBUTES', '필수 구성 속성을 입력하십시오: ' + ', '.join(missing))


def section(ci):
    """Rows for the CI screen: defined items first (with blanks), in definition order."""
    defs = definitions(ci.organization, ci.type)
    rows = [(d.label + (' *' if d.required else ''), ci.attributes.get(d.key)) for d in defs]
    shown = {d.key for d in defs}
    return rows + [(label, ci.attributes[k]) for k, label in (('location', '위치'), ('description', '설명')) if k not in shown and ci.attributes.get(k)]


def _fields(p, d, payload, creating):
    if creating:
        d.ci_type = s.text(payload, 'ci_type', 80, False) if payload.get('ci_type') else ''
        d.key = s.text(payload, 'key', 80)
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', d.key) or d.key in ('name', 'type', 'serial_number'):
            s.fail('INVALID_KEY', '속성 키는 영문 소문자로 시작하는 소문자·숫자·_ 입니다.')
        if CiTypeAttribute.objects.filter(organization=p.organization, ci_type=d.ci_type, key=d.key).exists():
            s.fail('DUPLICATE_KEY', '같은 유형에 같은 속성 키가 있습니다.', 409)
        if d.ci_type and CiTypeAttribute.objects.filter(organization=p.organization, ci_type='', key=d.key).exists():
            s.fail('DUPLICATE_KEY', '공통 기본항목과 같은 키는 쓸 수 없습니다.', 409)
        if not d.ci_type and CiTypeAttribute.objects.filter(organization=p.organization, key=d.key).exclude(ci_type='').exists():
            s.fail('DUPLICATE_KEY', '유형별 속성에서 이미 쓰는 키는 공통 기본항목으로 만들 수 없습니다.', 409)
    if 'label' in payload: d.label = s.text(payload, 'label', 200)
    if 'data_type' in payload:
        if payload['data_type'] not in TYPES: s.fail('INVALID_TYPE', '자료형은 TEXT, NUMBER, DATE, BOOLEAN 중 하나입니다.')
        d.data_type = payload['data_type']
    for key in ('required', 'active'):
        if key in payload:
            if type(payload[key]) is not bool: s.fail('INVALID_FLAG', f'{key}는 boolean이어야 합니다.')
            setattr(d, key, payload[key])
    if 'order' in payload:
        if type(payload['order']) is not int or not 0 <= payload['order'] <= 999: s.fail('INVALID_ORDER', '순서는 0~999입니다.')
        d.order = payload['order']


def create(p, payload, request_id, target):
    s.check_fields(payload, FIELDS, ['key', 'label', 'data_type'])
    ensure(p.organization)
    d = CiTypeAttribute(organization=p.organization, updated_by=p)
    _fields(p, d, payload, True)
    d.save()
    s.record(p, d, 'CI_TYPE_ATTRIBUTE_CREATED', request_id, after=data(d))
    return data(d), 201


def update(p, payload, request_id, target):
    s.check_fields(payload, [*FIELDS[2:], 'expected_version'], ['expected_version'])
    d = CiTypeAttribute.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
    if not d: s.fail('NOT_FOUND', '구성 속성 정의를 찾을 수 없습니다.', 404)
    s.version(d, payload)
    before = data(d)
    _fields(p, d, payload, False)
    d.updated_by = p
    s.bump(d); d.save()
    s.record(p, d, 'CI_TYPE_ATTRIBUTE_UPDATED', request_id, before=before, after=data(d))
    return data(d), 200
