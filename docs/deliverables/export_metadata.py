"""Export model/code metadata only; never read business records or secrets.

The JSON is the source of the table and code definition workbooks (docs/deliverables/README.md).
Korean table, field and code names come from data_glossary.py; a missing name stops the export.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from django.apps import apps
from django.db.backends.postgresql.base import DatabaseWrapper
from django.db.models import NOT_PROVIDED

import data_glossary as glossary
from desk.dashboard_tasks import SCOPES
from desk.data_access import SCOPES as DATA_SCOPES
from desk.data_types import SCREEN_TYPES, TYPE_META
from desk.integrations.service import AUTH, PROTOCOLS
from desk.menu_access import MENUS
from desk.metadata import PACKAGES, PROPERTIES
from desk.object_security import KINDS as RESTRICTIONS
from desk.objects import OBJECTS
from desk.permissions import BUILTIN, PERMISSIONS
from desk.process_engine import KINDS
from desk.work_groups import MODES as ASSIGN_MODES, MODE_HELP
from desk.scheduler import JOBS
from desk.stage_actions import LABELS as ACTIONS, SPEC
from desk.statemachine import TRANSITIONS
from desk.templatetags import desk_tags as tags
from desk.timeliness import BASES

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output')
parser.add_argument('--commit', required=True, help='Verified source commit, not an inferred local HEAD')
parser.add_argument('--as-of', required=True, help='Documentation baseline date (YYYY-MM-DD)')
args = parser.parse_args()
if not re.fullmatch(r'[0-9a-f]{40}', args.commit): parser.error('--commit must be a full commit SHA')
if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', args.as_of): parser.error('--as-of must be YYYY-MM-DD')

# PostgreSQL type names without a connection: production runs on PostgreSQL 19.
postgres = DatabaseWrapper(dict(ENGINE='django.db.backends.postgresql', NAME='', USER='', PASSWORD='', HOST='', PORT='', OPTIONS={},
                                TIME_ZONE=None, CONN_MAX_AGE=0, CONN_HEALTH_CHECKS=False, AUTOCOMMIT=True, ATOMIC_REQUESTS=False), 'export')
NODES = dict(START='시작', TASK='업무 태스크', APPROVAL='결재', CONDITION='조건', PARALLEL='병렬 분기', JOIN='합류', WAIT='시간 대기', SUBPROCESS='하위 프로세스',
             TRANSFER='타 프로세스 이관', ACTION='데이터 동작', API='게시 API 호출', STAGE='업무 단계(표준 워크플로우)', END='종료')


# Labels the screens already use for a stored value win over the glossary.
SCREEN_LABELS = {'RoleGrant.role': tags.role_label, 'Ticket.status': tags.state_label, 'Problem.status': tags.change_label, 'ChangeRequest.status': tags.change_label,
                 'ChangeRequest.type': tags.change_label, 'ChangeRequest.risk': tags.change_label, 'ChangeRequest.outcome': tags.change_label, 'Release.status': tags.change_label,
                 'ChangeWorkOrder.status': tags.change_label, 'Asset.status': tags.asset_label, 'AssetHistory.kind': tags.asset_label, 'ConfigurationItem.status': tags.cmdb_label,
                 'CIRelation.type': tags.cmdb_label, 'ReconciliationConflict.kind': tags.cmdb_label, 'PurchaseRequisition.status': tags.purchase_label,
                 'PurchaseOrder.status': tags.purchase_label, 'StockItem.tracking': tags.tracking_label, 'StockMovement.kind': tags.movement_label,
                 'StockCount.status': tags.count_label}


def names(model): return glossary.table(model._meta.app_label, model.__name__)


def condition_text(condition):
    """The check condition as readable text: field, operator and values."""
    ops = {'in': '다음 중 하나', 'gt': '>', 'gte': '>=', 'lt': '<', 'lte': '<=', 'isnull': '비어 있음', 'range': '범위'}
    def leaf(part):
        if not isinstance(part, tuple): return visit(part)
        path, _, op = part[0].rpartition('__')
        if op not in ops: path, op = part[0], ''
        value = part[1]
        if op == 'isnull': return f"{path} {'비어 있음' if value else '값 있음'}"
        value = ', '.join(map(str, value)) if isinstance(value, (list, tuple)) else ("빈 문자열" if value == '' else re.sub(r'^F\((.*)\)$', r'\1', str(value)))
        return f"{path} {ops.get(op, '=')} {f'[{value}]' if op == 'in' else value}"
    def visit(q):
        if not hasattr(q, 'children'): return str(q)
        parts = [leaf(c) for c in q.children]
        if len(parts) > 1: parts = [f'({p})' if ' 그리고 ' in p or ' 또는 ' in p else p for p in parts]
        text = (' 또는 ' if q.connector == 'OR' else ' 그리고 ').join(parts)
        return f'아님({text})' if q.negated else text
    return visit(condition)


tables, fields, constraints = [], [], []
models = [m for app in ('desk', 'auth', 'contenttypes', 'sessions') for m in apps.get_app_config(app).get_models(include_auto_created=True)]
order = {area: i for i, (area, _) in enumerate(glossary.AREAS)}
models.sort(key=lambda m: (order[names(m)[0]], m._meta.app_label != 'desk', m._meta.db_table))
for model in models:
    meta = model._meta
    area, korean = names(model)
    tables.append([area, meta.db_table, korean, model.__name__, meta.pk.column, len(meta.local_fields), len(meta.constraints) + len(meta.indexes)])
    for f in meta.local_fields:
        if f.default is NOT_PROVIDED: default = '현재 일시' if getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False) else ''
        elif callable(f.default): default = {'uuid4': 'UUID 생성', 'dict': '{}', 'list': '[]', 'now': '현재 일시'}.get(f.default.__name__, f.default.__name__)
        else: default = "''" if f.default == '' else str(f.default)
        related = f.remote_field.model if f.is_relation else None
        key = ' '.join(k for k, on in (('PK', f.primary_key), ('FK', f.is_relation), ('UK', f.unique and not f.primary_key)) if on)
        deletion = {'PROTECT': '삭제 금지', 'CASCADE': '함께 삭제', 'SET_NULL': 'NULL로 변경', 'DO_NOTHING': '처리 안 함'}.get(
            getattr(f.remote_field.on_delete, '__name__', '') if related else '', '')
        fields.append([meta.db_table, korean, f.column, glossary.field(model.__name__, f.name), f.db_type(postgres), key, 'N' if not f.null else 'Y', default,
                       related._meta.db_table if related else '', deletion, 'Y' if f.db_index or f.unique else '', f.name])
    for c in meta.constraints:
        kind = {'UniqueConstraint': '고유', 'CheckConstraint': '값 검사'}[c.__class__.__name__]
        condition = getattr(c, 'condition', None)
        text = ', '.join(getattr(c, 'fields', ()) or ()) + (' ' + ', '.join(map(str, c.expressions)) if getattr(c, 'expressions', ()) else '')
        constraints.append([meta.db_table, korean, kind, c.name, text.strip(), condition_text(condition) if condition is not None else ''])
    for i in meta.indexes: constraints.append([meta.db_table, korean, '인덱스', i.name, ', '.join(i.fields), condition_text(i.condition) if i.condition is not None else ''])

codes, seen = [], set()
def add(*row):
    if row[:4] not in seen: seen.add(row[:4]); codes.append(list(row))
for m in apps.get_app_config('desk').get_models():
    values = {}
    for f in m._meta.fields:
        for value, _label in f.flatchoices: values.setdefault((f.name, str(value)), []).append('선택 항목')
    def visit(q, name):
        for part in getattr(q, 'children', []):
            if isinstance(part, tuple):
                if part[0].endswith('__in') and isinstance(part[1], (list, tuple)):
                    for value in part[1]:
                        rows = values.setdefault((part[0][:-4], str(value)), [])
                        if name not in rows: rows.append(name)
            else: visit(part, name)
    for c in m._meta.constraints: visit(getattr(c, 'condition', None), c.name)
    for (field, value), sources in values.items():
        shown = SCREEN_LABELS.get(f'{m.__name__}.{field}')
        label = shown(value) if shown and shown(value) != value else glossary.code(f'{m.__name__}.{field}', value)
        add('DB 저장 값', f'{names(m)[1]} · {glossary.field(m.__name__, field.split("__")[-1])}', f'{m._meta.db_table}.{field}', value, label, ', '.join(sources), 'desk/models.py')
for key, item in TRANSITIONS.items():
    for action, (sources, target, label) in item.items(): add('상태 전이', OBJECTS[key]['label'], key, action, label, f"{', '.join(sources)} → {target}", 'desk/statemachine.py')
for key, actions in SPEC.items():
    for action in actions: add('단계별 액션', OBJECTS[key]['label'], key, action, ACTIONS[action], '', 'desk/stage_actions.py')
for key, label in ASSIGN_MODES.items(): add('단계별 액션', '접수 배정 방식', 'MODES', key, label, MODE_HELP[key], 'desk/work_groups.py')
for key, item in OBJECTS.items(): add('업무 객체', '시스템 객체', 'OBJECTS', key, item['label'], item['model'].__name__, 'desk/objects.py')
for key, label in PACKAGES.items(): add('업무 객체', '업무 패키지', 'PACKAGES', key, label, '', 'desk/metadata.py')
for key, (label, scope) in PERMISSIONS.items(): add('권한', '기능 권한', 'PERMISSIONS', key, label, f'범위: {scope}', 'desk/permissions.py')
for key, perms in BUILTIN.items(): add('권한', '기본 역할', 'BUILTIN', key, '모든 사용자' if key == 'EVERYONE' else tags.role_label(key), ', '.join(sorted(perms)), 'desk/permissions.py')
for key, label in DATA_SCOPES.items(): add('권한', '데이터 범위', 'SCOPES', key, label, '', 'desk/data_access.py')
for key, label in RESTRICTIONS.items(): add('권한', '데이터 제한', 'KINDS', key, label, '', 'desk/object_security.py')
for key, (label, pages, apis, cap) in MENUS.items(): add('메뉴', '메뉴 코드', 'MENUS', key, label, ', '.join(pages) + (f' (필요 권한: {cap})' if cap else ''), 'desk/menu_access.py')
for key in sorted(KINDS): add('플랫폼 코드', '워크플로우 노드', 'KINDS', key, NODES[key], '', 'desk/process_engine.py')
for group, name, values, source in (('적기처리 기한 기준', 'BASES', BASES, 'desk/timeliness.py'), ('연계 프로토콜', 'PROTOCOLS', PROTOCOLS, 'desk/integrations/service.py'),
                                    ('연계 인증', 'AUTH', AUTH, 'desk/integrations/service.py')):
    for key, label in sorted(values.items()): add('플랫폼 코드', group, name, key, label, '', source)
for key, (label, _run, seconds) in JOBS.items(): add('플랫폼 코드', '예약 작업', 'JOBS', key, label, f'기본 주기 {seconds}초', 'desk/scheduler.py')
for key, (label, icon, category) in TYPE_META.items():
    add('플랫폼 코드', '논리 필드 유형', 'TYPE_META', key, label, category + ' · ' + ('엔티티와 화면' if key in SCREEN_TYPES else '엔티티 전용'), 'desk/data_types.py')
for key, label in SCOPES: add('플랫폼 코드', '할 일 조회 범위', 'todo_scope', key, label, '', 'desk/dashboard_tasks.py')
for key, item in PROPERTIES.items(): add('플랫폼 코드', '시스템 속성', 'PROPERTIES', key, item['label'], f"기본값 {item['default']}", 'desk/metadata.py')
for group, name, values, source in (
        ('화면 그룹 표시', 'layout.mode', {'sections': '그룹 나열', 'tabs': '탭'}, 'desk/screen_layout.py'),
        ('태스크 화면 모드', 'field_modes', {'EDIT': '입력 허용', 'READ': '조회 전용', 'HIDDEN': '숨김'}, 'desk/process_engine.py'),
        ('자동 기본값', 'default_function', {'CURRENT_TIMESTAMP': '시간대 포함 현재 일시', 'CURRENT_DATE': '현재 날짜', 'UUID': 'UUID 생성', 'CURRENT_USER': '등록한 사용자'}, 'desk/data_types.py')):
    for key, label in values.items(): add('플랫폼 코드', group, name, key, label, '', source)

last = sorted(p.stem for p in (ROOT / 'desk/migrations').glob('[0-9]*.py'))[-1]
contracts = [
    ['desk_processversion.graph', 'fields[]', 'key, label, type, required, readonly 등', '화면마다 최대 30개. 자료형을 검증한다', 'desk/process_engine.py'],
    ['desk_processversion.graph', 'fields[].max_length', '정수 1~65535', '문자, 긴 문자, 이메일, 전화번호, URL에만 쓴다', 'desk/data_types.py'],
    ['desk_processversion.graph', 'fields[].precision, scale', '정밀도 1~38, 소수 0~18(정밀도 이하)', '고정소수만 쓴다. 기본 18, 2. 값은 문자열로 보존한다', 'desk/data_types.py'],
    ['desk_processversion.graph', 'fields[].default, default_function', '값 또는 CURRENT_TIMESTAMP, CURRENT_DATE, UUID, CURRENT_USER', '둘을 함께 쓸 수 없다. 새로 등록할 때만 적용한다', 'desk/data_types.py'],
    ['desk_processversion.graph', 'fields[].visible_when, readonly_when, required_when', '조건식', '조건에 따라 표시, 조회 전용, 필수를 바꾼다', 'desk/process_engine.py'],
    ['desk_processversion.graph', 'layout.mode', 'sections, tabs', '그룹 나열 또는 탭. layout이 없는 예전 화면도 지원한다', 'desk/screen_layout.py'],
    ['desk_processversion.graph', 'layout.groups[]', 'key, label, fields[]', '1~20개. 모든 필드는 정확히 한 그룹에 들어간다', 'desk/screen_layout.py'],
    ['desk_processversion.graph', 'layout.groups[].fields[]', 'key, span, height', '너비 1~화면 열 수(최대 3), 높이 1~5(48px 단위)', 'desk/screen_layout.py'],
    ['desk_processversion.graph', 'nodes[].type', ', '.join(sorted(KINDS)), '한 정의의 노드는 2~100개', 'desk/process_engine.py'],
    ['desk_processversion.graph', 'nodes[].group_modes, group_roles', '그룹별 모드와 조회·입력 역할', '그룹 제한은 필드 설정으로 풀 수 없다. 서버가 숨김과 변경을 막는다', 'desk/process_engine.py'],
    ['desk_processversion.graph', 'nodes[].field_modes, field_roles', '필드별 HIDDEN, READ, EDIT와 역할', '화면 조회 전용, 업무 할당과 함께 제한을 합친다', 'desk/process_engine.py'],
    ['desk_processversion.graph', 'object_key, staged, nodes[].stage', '업무 객체와 단계 코드', '단계 연결 워크플로우. 단계가 바뀔 때 업무 명령을 호출한다(ADR-065)', 'desk/stages.py'],
    ['desk_entityschemaversion.fields', '[]', f'논리 유형 {len(TYPE_META)}개, 관계, 메타데이터', '게시한 스키마는 바뀌지 않는다. 구성 적용을 하면 x_ent_<코드> 테이블이 생긴다', 'desk/data_types.py, desk/physical.py'],
    ['desk_objectextension.values', '{속성 키: 값}', '확장 속성 정의에 맞는 값', '구성 적용 뒤에는 업무 테이블의 x_<키> 열에도 함께 쓴다(ADR-011)', 'desk/objects.py, desk/physical.py'],
    ['desk_metadomain.definition', 'NUMERIC, TABLE 정의', '숫자 범위 최대 10개, 참조 객체와 값 복사 최대 10개', '속성 값을 저장할 때 검증한다(ADR-059)', 'desk/domains.py'],
    ['desk_conditiondefinition.expression', 'all, any, not, field, op, value', '비교 연산 13종, 다른 조건식 참조(ref)', '깊이 6, 요소 100개까지. 코드는 실행하지 않는다', 'desk/conditions.py'],
    ['desk_decisiontable.rows', 'label, active, when, then', '위에서부터 처음 맞는 행', '최대 200행. 용도마다 결과 형식이 다르다(ADR-036)', 'desk/decision_tables.py'],
    ['desk_escalation.definition', 'condition, points[]', '실행 지점 1~10개', '지점마다 액션 최대 10개와 템플릿 1개', 'desk/automation.py'],
    ['desk_metaapp.list_columns, sections', '속성 키 목록, 섹션과 관련 표', '목록 열 12개, 섹션 50개', '볼 수 없는 값은 배치해도 표시하지 않는다(ADR-068)', 'desk/applications.py'],
    ['desk_metaapp.layout, sections[].width', 'columns, side, form_columns, width', '단 수 1~3, 처음 값 2. 섹션 너비 1~3', '기본값과 다른 것만 저장한다. 비어 있으면 제품의 기본 배치다(ADR-096)', 'desk/block_layout.py'],
    ['desk_metaapp.dialogs', '대화상자별 이름, 순서, 도움말, 필수, 숨김', '제품이 정한 필수 입력은 뺄 수 없다', '제공값과 다른 설정만 저장한다(ADR-055)', 'desk/app_dialogs.py'],
    ['desk_startcenter.portlets', 'INBOX, RESULT_SET, KPI, METRICS, LINKS, NOTICE, MENU, REPORT, SLA_LIVE', '최대 12개. 폭 1/3, 1/2, 전체', '저장과 조회 때 권한을 확인한다(ADR-040, 060)', 'desk/start_centers.py'],
    ['desk_menulayout.groups', '그룹과 메뉴 순서', '영역마다 그룹 20개, 그룹마다 메뉴 30개', '비어 있으면 제품 기본 배치를 쓴다(ADR-062)', 'desk/menu_layout.py'],
    ['desk_packagerelease.manifest', '구성 요소 목록', '5,000개, 8MB까지', '승인한 내용과 대상 환경의 해시가 같을 때만 적용한다(ADR-067)', 'desk/package_releases.py'],
    ['조회 주소(저장하지 않음)', 'todo_scope', 'all, department, mine', '기본은 mine. 부서는 담당자의 현재 부서이며 하위 부서를 빼고, 권한을 넓히지 않는다', 'desk/dashboard_tasks.py'],
]
info = dict(as_of=args.as_of, commit=args.commit, migration=last)
Path(args.output).write_text(json.dumps(dict(info=info, tables=tables, fields=fields, constraints=constraints, contracts=contracts, codes=codes),
                                        ensure_ascii=False, indent=1), encoding='utf-8')
print(f'Exported {len(tables)} tables; {len(fields)} fields; {len(constraints)} constraints and indexes; {len(codes)} codes; last migration {last}')
