"""Registering many assets from one workbook (policy `asset.import`, ADR-076).

Each row goes through the same command as the registration screen, so numbering, the rules and the fields of the 등록 stage
are the same. The preview runs every row and rolls all of it back. Registering keeps the good rows; a row with an error is
listed with its reason, and the corrected file can be sent again, because a number that is registered is left alone.
"""
import uuid

from django.db import transaction

from . import policies, services as s
from .models import Asset

MAX_ROWS = 500
MAX_BYTES = 2 * 1024 * 1024
SHEET = '자산'
BASE = [('asset_no', '자산번호', True), ('name', '자산 이름', True), ('location', '보관 위치', True), ('manufacturer', '제조사', False),
        ('model', '모델', False), ('serial_number', '일련번호', False), ('portal_visible', '공개(예/아니오)', False)]
LIMITS = {'asset_no': 80}


def base(organization):
    """The columns with what this organization asks for at registration (AST-01, AST-02)."""
    from .resource_rules import checked, model_needed
    need = {'location': not checked(organization), 'model': model_needed(organization)}
    return [(key, label, need.get(key, asked)) for key, label, asked in BASE]


def allowed(p):
    from .assets import require_manager
    require_manager(p)
    if not policies.on(p.organization, 'asset.import'): s.fail('POLICY_OFF', '엑셀 일괄 등록을 사용하지 않는 조직입니다.', 403)


def more_fields(p):
    """The fields the 등록 stage asks for."""
    from .stage_fields import inputs
    return inputs(p, 'ASSET', 'REGISTER')


def template(p):
    from .xlsx import workbook
    asked = more_fields(p)
    heads = [label for _, label, _ in BASE] + [f['label'] for f in asked]
    guide = [['열', '필수', '설명']] + [[label, '필수' if need else '', '예 또는 아니오. 비우면 공개하지 않습니다.' if key == 'portal_visible' else ''] for key, label, need in base(p.organization)]
    for f in asked:
        choices = ', '.join(c['label'] for c in f.get('choices') or [])
        guide.append([f['label'], '필수' if f['required'] else '', '다음 가운데 하나: ' + choices if choices else 'YYYY-MM-DD 텍스트' if f['type'] == 'date' else ''])
    return workbook([(SHEET, [heads]), ('안내', guide + [[], [f'한 번에 {MAX_ROWS}행까지 등록합니다. 이미 있는 자산번호는 건너뜁니다.']])])


def read(p, data):
    """[(row number, {column label: text})] of the first sheet."""
    from . import xlsx
    if len(data) > MAX_BYTES: s.fail('FILE_TOO_LARGE', '파일은 2MB까지 올릴 수 있습니다.')
    try: sheets = xlsx.read(data)
    except xlsx.ReadError as exc: s.fail('INVALID_FILE', f'엑셀 파일을 읽을 수 없습니다. {exc}')
    rows = sheets.get(SHEET) or next(iter(sheets.values()), [])
    if not rows: s.fail('INVALID_FILE', '파일에 내용이 없습니다.')
    heads = [str(h).strip() for h in rows[0]]
    known = [label for _, label, _ in BASE] + [f['label'] for f in more_fields(p)]
    unknown, missing = [h for h in heads if h and h not in known], [label for _, label, need in base(p.organization) if need and label not in heads]
    if unknown: s.fail('INVALID_HEADER', '양식에 없는 열입니다: ' + ', '.join(unknown))
    if missing: s.fail('INVALID_HEADER', '필수 열이 없습니다: ' + ', '.join(missing))
    out = [(n, {heads[i]: str(v).strip() for i, v in enumerate(row) if i < len(heads) and heads[i]}) for n, row in enumerate(rows[1:], 2) if any(str(v).strip() for v in row)]
    if not out: s.fail('INVALID_FILE', '등록할 행이 없습니다.')
    if len(out) > MAX_ROWS: s.fail('TOO_MANY_ROWS', f'한 번에 {MAX_ROWS}행까지 등록합니다.')
    return out


def _flag(text):
    if text in ('', '아니오', 'N', 'n', 'FALSE', '0'): return False
    if text in ('예', 'Y', 'y', 'TRUE', '1'): return True
    s.fail('INVALID_FLAG', '공개는 예 또는 아니오로 적으십시오.')


def _payload(row, asked, reason, columns):
    data = {key: row.get(label, '') for key, label, _ in BASE}
    for key, label, need in columns:
        if need and not data[key]: s.fail('REQUIRED_FIELD', label + ' 항목을 입력하십시오.')
    fields = {}
    for f in asked:
        value = row.get(f['label'], '')
        if not value: continue
        if f.get('choices'):
            code = next((c['code'] for c in f['choices'] if value in (c['label'], c['code'])), None)
            if code is None: s.fail('INVALID_VALUES', f"{f['label']}: \"{value}\"은(는) 고를 수 없는 값입니다.")
            value = code
        fields[f['key']] = value
    return dict(data, portal_visible=_flag(data['portal_visible']), reason=reason, **({'fields': fields} if fields else {}))


def run(p, rows, apply, reason='엑셀 일괄 등록'):
    """[{row, asset_no, name, state: NEW | SKIP | ERROR, message}]; without `apply` nothing is kept."""
    allowed(p)
    asked, columns, out = more_fields(p), base(p.organization), []
    with transaction.atomic():
        for n, row in rows:
            line = dict(row=n, asset_no=row.get('자산번호', ''), name=row.get('자산 이름', ''), state='NEW', message='')
            out.append(line)
            if Asset.objects.filter(organization=p.organization, asset_no=line['asset_no']).exclude(status='CANCELLED').exists():
                line.update(state='SKIP', message='이미 등록된 자산번호')
                continue
            try:
                with transaction.atomic(): s.execute(p, 'asset_create', _payload(row, asked, reason, columns), f'asset-import:{uuid.uuid4().hex}', str(uuid.uuid4()), None)
            except s.BusinessError as exc: line.update(state='ERROR', message=exc.message)
        if not apply: transaction.set_rollback(True)
    return out
