"""Initial data load for a new installation (L4, ADR-050): one workbook, the product's own business commands.

A customer's first build needs departments, people, work groups, role assignments, suppliers, contracts, assets
and configuration items. Operators fill the template workbook (`template()`); `run()` reads it, and loads each
row through the same command a person would use on screen (`services.execute`), so validation, permissions,
numbering, audit records and hooks are identical. The operator account named on the command line is the actor.

- Rows whose business key already exists are SKIPPED, never changed, so a file can be loaded again after fixing
  errors. Group members and role assignments are added to what exists; nothing is removed.
- `apply=False` (the default of the command) runs everything inside one transaction and rolls it back: the
  report shows exactly what would be created and which rows fail, including rows that depend on earlier rows.
- Sheets load in dependency order; a department may name a parent that appears later in the sheet.
"""
import uuid
from datetime import date

from django.db import transaction
from django.utils import timezone

from . import services as s
from .models import (Asset, ConfigurationItem, Contract, CustomRoleGrant, Department, Group, Membership, Organization,
                     Person, RoleDefinition, RoleGrant, ScopedRoleGrant, Supplier)

MAX_ROWS = 20000
# sheet code -> (Korean title, [(column, required, description)])
SHEETS = {
    'DEPARTMENTS': ('부서', [('code', True, '부서 코드(영문 대문자·숫자·밑줄)'), ('name', True, '부서명'),
                             ('parent_code', False, '상위 부서 코드'), ('description', False, '설명')]),
    'PEOPLE': ('사용자', [('username', True, '로그인 ID'), ('full_name', True, '이름'), ('email', False, '이메일'),
                         ('mobile_phone', False, '휴대전화(문자 알림을 받는 번호)'), ('office_phone', False, '사무실 전화'),
                         ('employee_id', False, '사번'), ('department_code', False, '소속 부서 코드')]),
    'GROUPS': ('작업그룹', [('code', True, '그룹 코드(영문 대문자·숫자·밑줄)'), ('name', True, '그룹명'), ('description', False, '설명')]),
    'GROUP_MEMBERS': ('그룹 구성원', [('group_code', True, '그룹 코드'), ('username', True, '로그인 ID')]),
    'ROLE_ASSIGNMENTS': ('역할 배정', [('role', True, '기본 역할 키(AGENT 등) 또는 사용자 정의 역할 코드'), ('username', True, '로그인 ID')]),
    'SUPPLIERS': ('공급업체', [('code', True, '공급업체 코드'), ('name', True, '공급업체명'), ('contact', False, '연락처')]),
    'CONTRACTS': ('계약', [('code', True, '계약 코드'), ('name', True, '계약명'), ('supplier_code', True, '공급업체 코드'),
                          ('starts_on', True, '시작일 YYYY-MM-DD(텍스트)'), ('ends_on', True, '종료일 YYYY-MM-DD(텍스트)'),
                          ('currency', False, '통화(기본 KRW)'), ('amount', True, '금액'), ('notes', False, '비고')]),
    'ASSETS': ('자산', [('asset_no', True, '자산 번호'), ('name', True, '자산명'), ('model', False, '모델'),
                       ('manufacturer', False, '제조사'), ('serial_number', False, '일련번호'), ('location', False, '위치(입고 확인을 쓰지 않으면 필수)'),
                       ('portal_visible', False, '포털 공개 Y/N(기본 N)')]),
    'CIS': ('구성항목', [('ci_no', True, 'CI 번호'), ('name', True, 'CI 이름'), ('type', True, 'CI 유형'), ('owner_group', False, '담당 그룹 이름'),
                        ('status', False, '상태(기본 ACTIVE)'), ('serial_number', False, '일련번호'),
                        ('asset_no', False, '연결 자산 번호'), ('portal_visible', False, '포털 공개 Y/N(기본 N)')]),
    'CI_RELATIONS': ('CI 관계', [('source_ci_no', True, '원본 CI 번호'), ('target_ci_no', True, '대상 CI 번호'),
                                ('type', True, '관계 유형(DEPENDS_ON 등)')]),
}
ORDER = list(SHEETS)
OLDER = {'PEOPLE': {'phone'}}  # columns of files made before, still read (phone_numbers.sort)


class Report:
    def __init__(self):
        self.counts = {code: {'created': 0, 'skipped': 0, 'failed': 0} for code in ORDER}
        self.errors = []

    def ok(self, sheet, created=True):
        self.counts[sheet]['created' if created else 'skipped'] += 1

    def fail(self, sheet, row, code, message):
        self.counts[sheet]['failed'] += 1
        if len(self.errors) < 1000: self.errors.append({'sheet': sheet, 'row': row, 'code': code, 'message': message})


def template():
    """The workbook operators fill: a guide sheet plus one sheet per data kind with the header row."""
    from .xlsx import workbook
    guide = [['시트', '설명', '열', '필수', '설명']]
    for code, (title, columns) in SHEETS.items():
        for i, (column, required, text) in enumerate(columns):
            guide.append([code if i == 0 else '', title if i == 0 else '', column, '필수' if required else '', text])
    guide += [[], ['규칙'], ['1행은 열 이름입니다. 열 순서는 바꿔도 됩니다. 빈 행은 건너뜁니다.'],
              ['이미 있는 코드·로그인 ID·자산 번호·CI 번호는 건너뛰고 바꾸지 않습니다. 오류를 고친 뒤 같은 파일을 다시 적재할 수 있습니다.'],
              ['날짜는 텍스트 YYYY-MM-DD로 입력하십시오. 사용자는 비밀번호 없이 만들어지며 초대 또는 SSO로 로그인합니다.']]
    sheets = [('안내', guide)] + [(code, [[c for c, _, _ in columns]]) for code, (_, columns) in SHEETS.items()]
    return workbook(sheets)


def parse(sheets):
    """{sheet name: rows} -> {code: [(row number, {column: value})]}; unknown sheets and columns are errors."""
    out, errors = {code: [] for code in ORDER}, []
    total = 0
    for name, rows in sheets.items():
        if name == '안내' or not rows: continue
        code = name.strip().upper()
        if code not in SHEETS:
            errors.append({'sheet': name, 'row': 0, 'code': 'UNKNOWN_SHEET', 'message': '알 수 없는 시트입니다.'}); continue
        header = [h.strip().lower() for h in rows[0]]
        known = {c for c, _, _ in SHEETS[code][1]} | OLDER.get(code, set())
        unknown = [h for h in header if h and h not in known]
        missing = [c for c, required, _ in SHEETS[code][1] if required and c not in header]
        if unknown or missing:
            errors.append({'sheet': code, 'row': 1, 'code': 'INVALID_HEADER',
                           'message': '열 이름을 확인하십시오. ' + (f'모르는 열: {", ".join(unknown)} ' if unknown else '') + (f'필수 열 없음: {", ".join(missing)}' if missing else '')})
            continue
        for number, row in enumerate(rows[1:], 2):
            values = {header[i]: str(v).strip() for i, v in enumerate(row) if i < len(header) and header[i]}
            if not any(values.values()): continue
            total += 1
            if total > MAX_ROWS:
                errors.append({'sheet': code, 'row': number, 'code': 'TOO_MANY_ROWS', 'message': f'한 번에 {MAX_ROWS:,}행까지 적재합니다.'})
                return out, errors
            out[code].append((number, values))
    return out, errors


def read_file(name, data):
    """Workbook (.xlsx) or one CSV file whose name is the sheet code (e.g. ASSETS.csv)."""
    import csv, io, os
    if name.lower().endswith('.csv'):
        text = data.decode('utf-8-sig')
        return {os.path.splitext(os.path.basename(name))[0]: [row for row in csv.reader(io.StringIO(text))]}
    from .xlsx import read
    return read(data)


class Loader:
    def __init__(self, actor, report, batch):
        self.actor, self.report, self.batch = actor, report, batch
        self.request_id = str(uuid.uuid4())
        self.reason = f'초기 구축 적재 {batch}'

    def call(self, op, data, target=None):
        self.actor._recent_auth = timezone.now().timestamp()  # operator at the server console (command line)
        body, status = s.execute(self.actor, op, data, f'initial-load:{uuid.uuid4().hex}', self.request_id, target)
        return body

    def org_version(self):
        return Organization.objects.get(pk=self.actor.organization_id).access_version

    def row(self, sheet, number, fn):
        try:
            with transaction.atomic():
                created = fn()
            self.report.ok(sheet, created)
        except s.BusinessError as exc:
            self.report.fail(sheet, number, exc.code, exc.message)

    @staticmethod
    def need(values, *keys):
        for key in keys:
            if not values.get(key): s.fail('REQUIRED', f'{key} 값이 필요합니다.')

    @staticmethod
    def flag(value):
        text = (value or '').strip().upper()
        if text in ('', 'N', 'NO', 'FALSE', '0', '아니오'): return False
        if text in ('Y', 'YES', 'TRUE', '1', '예'): return True
        s.fail('INVALID_FLAG', 'Y 또는 N으로 입력하십시오.')

    # ---- sheets ----
    def departments(self, rows):
        org = self.actor.organization
        pending = list(rows)
        while pending:
            progressed, later = False, []
            for number, v in pending:
                parent = v.get('parent_code', '').upper()
                if parent and not Department.objects.filter(organization=org, code=parent).exists() and any(r[1].get('code', '').upper() == parent for r in pending if r[0] != number):
                    later.append((number, v)); continue
                progressed = True
                self.row('DEPARTMENTS', number, lambda v=v: self.department(v))
            if not progressed:
                for number, v in later: self.report.fail('DEPARTMENTS', number, 'DEPARTMENT_CYCLE', '상위 부서가 서로를 가리킵니다.')
                break
            pending = later

    def department(self, v):
        self.need(v, 'code', 'name')
        org = self.actor.organization
        if Department.objects.filter(organization=org, code=v['code'].upper()).exists(): return False
        parent = None
        if v.get('parent_code'):
            parent = Department.objects.filter(organization=org, code=v['parent_code'].upper()).first()
            if not parent: s.fail('NOT_FOUND', f'상위 부서 {v["parent_code"]}가 없습니다.')
        self.call('manage_org_department', {'code': v['code'], 'name': v['name'], 'description': v.get('description', ''),
                                            'parent_id': str(parent.id) if parent else None, 'active': True,
                                            'expected_version': self.org_version(), 'reason': self.reason})
        return True

    def person(self, v):
        self.need(v, 'username', 'full_name')
        from django.contrib.auth import get_user_model
        if get_user_model().objects.filter(username=v['username']).exists():
            if not Person.objects.filter(organization=self.actor.organization, user__username=v['username']).exists():
                s.fail('USER_EXISTS', '다른 조직에서 쓰는 로그인 ID입니다.', 409)
            return False
        data = {'username': v['username'], 'full_name': v['full_name'], 'invite': True, 'reason': self.reason}
        for key in ('email', 'mobile_phone', 'office_phone', 'phone', 'employee_id'):
            if v.get(key): data[key] = v[key]
        if v.get('department_code'):
            dep = Department.objects.filter(organization=self.actor.organization, code=v['department_code'].upper()).first()
            if not dep: s.fail('NOT_FOUND', f'부서 {v["department_code"]}가 없습니다.')
            data['department_id'] = str(dep.id)
        self.call('manage_user_create', data)
        return True

    def group(self, v):
        self.need(v, 'code', 'name')
        if Group.objects.filter(organization=self.actor.organization, code=v['code'].upper(), deleted_at__isnull=True).exists(): return False
        self.call('manage_group_save', {'code': v['code'], 'name': v['name'], 'description': v.get('description', ''), 'active': True,
                                        'expected_version': 0, 'reason': self.reason})
        return True

    def _people(self, rows, sheet, key_column):
        """Group rows by key; return {key: (numbers, persons)} with per-row errors for unknown people."""
        grouped = {}
        for number, v in rows:
            try:
                self.need(v, key_column, 'username')
                p = Person.objects.filter(organization=self.actor.organization, user__username=v['username']).first()
                if not p: s.fail('NOT_FOUND', f'사용자 {v["username"]}가 없습니다.')
                grouped.setdefault(v[key_column].strip(), []).append((number, p))
            except s.BusinessError as exc:
                self.report.fail(sheet, number, exc.code, exc.message)
        return grouped

    def members(self, rows):
        org = self.actor.organization
        for code, entries in self._people(rows, 'GROUP_MEMBERS', 'group_code').items():
            def apply(code=code, entries=entries):
                g = Group.objects.filter(organization=org, code=code.upper(), deleted_at__isnull=True).first()
                if not g: s.fail('NOT_FOUND', f'그룹 {code}가 없습니다.')
                current = set(Membership.objects.filter(group=g).values_list('person_id', flat=True))
                wanted = current | {p.id for _, p in entries}
                if wanted == current: return False
                from .models import GroupDepartment
                deps = list(GroupDepartment.objects.filter(group=g))
                self.call('manage_org_group-targets', {'person_ids': [str(i) for i in wanted], 'department_ids': [str(d.department_id) for d in deps],
                                                       'include_children': any(d.include_children for d in deps),
                                                       'expected_version': self.org_version(), 'reason': self.reason}, str(g.id))
                return True
            self._group_rows('GROUP_MEMBERS', entries, apply)

    def roles(self, rows):
        from .permissions import BUILTIN
        org = self.actor.organization
        for key, entries in self._people(rows, 'ROLE_ASSIGNMENTS', 'role').items():
            def apply(key=key, entries=entries):
                if key.upper() in BUILTIN:
                    target, custom = key.upper(), None
                    current = set(RoleGrant.objects.filter(organization=org, role=target).values_list('person_id', flat=True))
                else:
                    custom = RoleDefinition.objects.filter(organization=org, code=key.upper(), active=True).first()
                    if not custom: s.fail('NOT_FOUND', f'역할 {key}가 없습니다.')
                    target = str(custom.id)
                    current = set(CustomRoleGrant.objects.filter(role=custom, active=True).values_list('person_id', flat=True))
                wanted = current | {p.id for _, p in entries}
                if wanted == current: return False
                missing = [str(i) for i in wanted - current]
                for start in range(0, len(missing), 500):
                    self.call('manage_org_role-members', {'add_ids': missing[start:start + 500], 'expected_version': self.org_version(), 'reason': self.reason}, target)
                return True
            self._group_rows('ROLE_ASSIGNMENTS', entries, apply)

    def _group_rows(self, sheet, entries, apply):
        try:
            with transaction.atomic():
                created = apply()
            for _ in entries: self.report.ok(sheet, created)
        except s.BusinessError as exc:
            for number, _ in entries: self.report.fail(sheet, number, exc.code, exc.message)

    def supplier(self, v):
        self.need(v, 'code', 'name')
        if Supplier.objects.filter(organization=self.actor.organization, code=v['code']).exists(): return False
        self.call('buy_supplier', {'code': v['code'], 'name': v['name'], 'contact': v.get('contact', '')})
        return True

    def contract(self, v):
        self.need(v, 'code', 'name', 'supplier_code', 'starts_on', 'ends_on', 'amount')
        org = self.actor.organization
        if Contract.objects.filter(organization=org, code=v['code']).exists(): return False
        supplier = Supplier.objects.filter(organization=org, code=v['supplier_code']).first()
        if not supplier: s.fail('NOT_FOUND', f'공급업체 {v["supplier_code"]}가 없습니다.')
        for key in ('starts_on', 'ends_on'):
            try: date.fromisoformat(v[key][:10])
            except ValueError: s.fail('INVALID_DATE', f'{key}는 YYYY-MM-DD 텍스트로 입력하십시오.')
        self.call('buy_contract', {'code': v['code'], 'name': v['name'], 'supplier_id': str(supplier.id), 'starts_on': v['starts_on'][:10],
                                   'ends_on': v['ends_on'][:10], 'currency': (v.get('currency') or 'KRW').upper(), 'amount': v['amount'],
                                   'notes': v.get('notes', '')})
        return True

    def asset(self, v):
        self.need(v, 'asset_no', 'name')
        if Asset.objects.filter(organization=self.actor.organization, asset_no=v['asset_no']).exclude(status='CANCELLED').exists(): return False
        self.call('asset_create', {'asset_no': v['asset_no'], 'name': v['name'], 'model': v.get('model', ''), 'manufacturer': v.get('manufacturer', ''),
                                   'serial_number': v.get('serial_number', ''), 'location': v.get('location', ''),
                                   'portal_visible': self.flag(v.get('portal_visible')), 'reason': self.reason})
        return True

    def ci(self, v):
        self.need(v, 'ci_no', 'name', 'type')
        org = self.actor.organization
        if ConfigurationItem.objects.filter(organization=org, ci_no=v['ci_no']).exists(): return False
        data = {'ci_no': v['ci_no'], 'name': v['name'], 'type': v['type'], 'status': (v.get('status') or 'ACTIVE').upper(),
                'serial_number': v.get('serial_number', ''), 'portal_visible': self.flag(v.get('portal_visible')), 'reason': self.reason}
        if v.get('asset_no'):
            asset = Asset.objects.filter(organization=org, asset_no=v['asset_no']).exclude(status='CANCELLED').first()
            if not asset: s.fail('NOT_FOUND', f'자산 {v["asset_no"]}가 없습니다.')
            data['asset_id'] = str(asset.id)
        if v.get('owner_group'):
            group = Group.objects.filter(organization=org, name=v['owner_group'], active=True).first()
            if not group: s.fail('NOT_FOUND', f'작업그룹 {v["owner_group"]}이(가) 없습니다.')
            data['owner_group_id'] = str(group.id)
        self.call('cmdb_ci_create', data)
        return True

    def relation(self, v):
        self.need(v, 'source_ci_no', 'target_ci_no', 'type')
        from .models import CIRelation
        org = self.actor.organization
        cis = {c.ci_no: c for c in ConfigurationItem.objects.filter(organization=org, ci_no__in=[v['source_ci_no'], v['target_ci_no']])}
        for key in ('source_ci_no', 'target_ci_no'):
            if v[key] not in cis: s.fail('NOT_FOUND', f'CI {v[key]}가 없습니다.')
        source, target = cis[v['source_ci_no']], cis[v['target_ci_no']]
        if CIRelation.objects.filter(source=source, target=target, type=v['type'].upper()).exists(): return False
        self.call('cmdb_relation', {'action': 'ADD', 'source_id': str(source.id), 'target_id': str(target.id), 'type': v['type'].upper(), 'reason': self.reason})
        return True


def run(actor, sheets, apply=False, batch=None):
    """Load parsed sheets as `actor`. Returns the report dict; with apply=False nothing is kept."""
    report = Report()
    parsed, errors = parse(sheets)
    report.errors += errors
    loader = Loader(actor, report, batch or timezone.localtime().strftime('%Y%m%d-%H%M%S'))
    simple = {'PEOPLE': loader.person, 'GROUPS': loader.group, 'SUPPLIERS': loader.supplier, 'CONTRACTS': loader.contract,
              'ASSETS': loader.asset, 'CIS': loader.ci, 'CI_RELATIONS': loader.relation}
    with transaction.atomic():
        for code in ORDER:
            rows = parsed[code]
            if not rows: continue
            if code == 'DEPARTMENTS': loader.departments(rows)
            elif code == 'GROUP_MEMBERS': loader.members(rows)
            elif code == 'ROLE_ASSIGNMENTS': loader.roles(rows)
            else:
                for number, values in rows: loader.row(code, number, lambda v=values, fn=simple[code]: fn(v))
        if not apply: transaction.set_rollback(True)
    return {'batch': loader.batch, 'applied': apply, 'counts': report.counts, 'errors': report.errors,
            'rows': sum(len(r) for r in parsed.values())}


def markdown(result):
    title = '초기 구축 적재 결과' if result['applied'] else '초기 구축 적재 검증(반영 안 함)'
    lines = [f'# {title}', '', f'- 배치: {result["batch"]} · 행 {result["rows"]}개 · 오류 {len(result["errors"])}건', '',
             '| 시트 | 생성 | 건너뜀(기존) | 실패 |', '|---|---|---|---|']
    for code in ORDER:
        c = result['counts'][code]
        if any(c.values()): lines.append(f'| {code} ({SHEETS[code][0]}) | {c["created"]} | {c["skipped"]} | {c["failed"]} |')
    if result['errors']:
        lines += ['', '| 시트 | 행 | 코드 | 내용 |', '|---|---|---|---|']
        lines += [f'| {e["sheet"]} | {e["row"]} | {e["code"]} | {e["message"]} |' for e in result['errors']]
    return '\n'.join(lines) + '\n'
