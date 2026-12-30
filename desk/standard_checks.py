"""Where the settings stand differently from the installed standard process (흐름·결재선·화면·코드의 자동 비교, C-53, ADR-101).

The installed baseline of the standard package says what the standard is. What the operator adds, orders or chooses among
the offered values is an adjustment and never reported. A deviation is something of the standard that is gone, switched off
or called differently:

  FLOW:<process>:…     the standard workflow is not in use, a step or a completion button has another name, an action is no
                       longer offered in a stage, a principle that the designer can still open is not kept
  LINE:<definition>    an approval line that came with the package is gone or has fewer steps, or a step needs fewer people
  SCREEN:<process>:…   an input is gone or no longer required in its stage, a column is missing from the list
  CODE:<group>:…       a code group or a code is gone, switched off or renamed, a code rule is empty or no longer kept

`exception.check` decides when and what is looked at. While saving and while importing, only what the command itself made
different is refused: what already stood differently stays, and is shown on [표준과 다른 곳] until it is put right or an
exception is approved. Nothing is compared where the standard package is not installed.
"""
from contextlib import contextmanager
from urllib.parse import urlencode

from . import services as s, tenancy

TARGETS = {'FLOW': '흐름과 버튼', 'LINE': '결재선', 'SCREEN': '화면·양식', 'CODE': '코드'}
# commands that can take something of the standard away
WRITES = {'flow_publish', 'flow_retire', 'flow_save', 'flow_standard', 'meta_app', 'obj_attribute', 'code_group', 'code_items', 'meta_property'}
GONE = '없음'


def _baseline(organization):
    from .models import InstalledPackage
    from .standard_process import CODE
    row = InstalledPackage.objects.filter(organization=organization, code=CODE).first()
    return row.baseline if row else None


def _nodes(graph): return {n['key']: n for n in graph.get('nodes', [])}


def _flow(organization, key, name, wanted, out):
    """One standard workflow: its steps, buttons, actions, and the required inputs of each step (SCREEN)."""
    from .stage_actions import LABELS, _published
    version = _published(organization, key)
    if not version:
        out(f'FLOW:{key}:OFF', ['C-01'], f'{name}을(를) 쓰지 않습니다.'); return
    now = _nodes(version.graph)
    fields = _labels(organization, key)
    for step in wanted['nodes']:
        if step['type'] == 'END': continue
        have = now.get(step['key'])
        if not have:
            out(f"FLOW:{key}:{step['key']}", ['C-01'], f"{name}: [{step['label']}] 단계가 없습니다."); continue
        if step['type'] == 'STAGE' and have.get('label') != step['label']:
            out(f"FLOW:{key}:{step['key']}:LABEL", ['U-13'], f"{name}: 단계 이름이 [{step['label']}]에서 [{have.get('label')}](으)로 다릅니다.")
        button = (step.get('settings') or {}).get('button')
        if button and (have.get('settings') or {}).get('button') != button:
            out(f"FLOW:{key}:{step['key']}:BUTTON", ['U-08'], f"{name} · {step['label']}: 완료 버튼 이름이 [{button}]에서 [{(have.get('settings') or {}).get('button') or GONE}](으)로 다릅니다.")
        for action in step.get('stage_actions') or {}:
            if action not in (have.get('stage_actions') or {}):
                out(f"FLOW:{key}:{step['key']}:{action}", ['U-07'], f"{name} · {step['label']}: [{LABELS.get(action, action)}] 버튼이 없습니다.")
        for field, rule in (step.get('fields') or {}).items():
            if rule == 'REQUIRED' and (have.get('fields') or {}).get(field) != 'REQUIRED':
                out(f"SCREEN:{key}:{step['key']}:{field}", ['U-09'], f"{name} · {step['label']}: {fields.get(field, field)}이(가) 필수 입력이 아닙니다.")


def _labels(organization, key):
    from .models import ObjectAttribute
    return dict(ObjectAttribute.objects.filter(organization=organization, object_key=key).values_list('key', 'label'))


def _line(organization, code, name, wanted, out):
    from .models import ProcessDefinition, ProcessRetirement
    row = ProcessDefinition.objects.filter(organization=organization, code=code, kind='APPROVAL', active=True, published__isnull=False).select_related('published').first()
    if not row or ProcessRetirement.objects.filter(version=row.published).exists():
        out(f'LINE:{code}', ['C-11'], f'결재선 [{name}]을(를) 쓰지 않습니다.'); return
    before, now, use, was = wanted['stages'], {x['key']: x for x in row.published.graph['stages']}, row.published.graph.get('use') or {}, wanted.get('use') or {}
    gone = [x['label'] for x in before if x['key'] not in now]
    other = [x['label'] for x in before if x['key'] in now and (now[x['key']]['selector'].get('kind'), now[x['key']]['selector'].get('ids')) != (x['selector'].get('kind'), x['selector'].get('ids'))]
    if gone: out(f'LINE:{code}:STEPS', ['C-11'], f"결재선 [{name}]에 결재 단계 [{', '.join(gone)}]이(가) 없습니다.")
    if other: out(f'LINE:{code}:PEOPLE', ['C-11'], f"결재선 [{name}]의 결재 단계 [{', '.join(other)}]의 승인자가 다릅니다.")
    if (use.get('object'), use.get('status'), use.get('when')) != (was.get('object'), was.get('status'), was.get('when')): out(f'LINE:{code}:USE', ['C-11'], f'결재선 [{name}]을(를) 적용하는 업무나 조건이 다릅니다.')


def _column(app, name):
    from .app_runtime import screen_fields
    from .objects import fields
    return screen_fields(app.object.key)[0].get(name) or {f['key']: f['label'] for f in fields(app.organization, app.object.key)}.get(name, name)


def _differences(organization, targets):
    """[{id, target, standards, text}] in the order of the standard package."""
    from .metadata import prop
    from .models import CommonCodeGroup, MetaApp, ObjectAttribute
    baseline, found = _baseline(organization), {}
    if baseline is None: return []
    def out(ident, standards, text): found.setdefault(ident, dict(id=ident, target=ident.partition(':')[0], standards=standards, text=text))
    for item in baseline:
        kind, key, data = item['kind'], item['key'], item['data']
        if kind == 'process' and data['kind'] == 'WORKFLOW' and {'FLOW', 'SCREEN'} & targets: _flow(organization, data['graph']['object_key'], data['name'], data['graph'], out)
        elif kind == 'process' and data['kind'] == 'APPROVAL' and 'LINE' in targets: _line(organization, key, data['name'], data['graph'], out)
        elif kind == 'attribute' and 'SCREEN' in targets:
            if not ObjectAttribute.objects.filter(organization=organization, object_key=item['object_key'], key=data['key'], active=True).exists():
                out(f"SCREEN:{item['object_key']}:{data['key']}", ['U-09'], f"{_title(organization, item['object_key'])}: 입력 항목 [{data['label']}]이(가) 없거나 사용 안 함입니다.")
        elif kind == 'app' and 'SCREEN' in targets:
            app = MetaApp.objects.filter(organization=organization, code=key).select_related('object').first()
            if not app: continue
            from .app_runtime import columns_of, screen
            shown = columns_of(app, screen(app.object.key))
            for column in data.get('list_columns') or []:
                if column not in shown: out(f'SCREEN:{key}:LIST:{column}', ['U-02'], f"{data['title']} 목록에 [{_column(app, column)}] 열이 없습니다.")
        elif kind == 'code_group' and 'CODE' in targets:
            group = CommonCodeGroup.objects.filter(organization=organization, code=key, active=True).first()
            if not group: out(f'CODE:{key}', ['유형과 코드'], f"코드 그룹 [{data['name']}]이(가) 없거나 사용 안 함입니다."); continue
            have = {i.code: i for i in group.items.all()}
            for i in data['items']:
                row = have.get(i['code'])
                if not row or not row.active: out(f"CODE:{key}:{i['code']}", ['유형과 코드'], f"{data['name']}: [{i['label']}]이(가) 없거나 사용 안 함입니다.")
                elif row.label != i['label']: out(f"CODE:{key}:{i['code']}:LABEL", ['유형과 코드'], f"{data['name']}: 이름이 [{i['label']}]에서 [{row.label}](으)로 다릅니다.")
        elif kind == 'property' and key.startswith('code_rule.') and 'CODE' in targets:
            now = prop(organization, key)
            if key == 'code_rule.enforce': wrong = data['value'] == 'true' and not now
            else: wrong = not now
            if wrong: out(f'CODE:{key}', ['C-45'], '코드 규칙을 지키게 하는 설정이 꺼져 있습니다.' if key == 'code_rule.enforce' else f"코드 규칙({key.partition('.')[2]})이 비어 있습니다.")
    if 'FLOW' in targets:
        from .policy_rules import FIXED
        for d in FIXED:
            if d.get('kept') and not d['kept'](organization): out(f"FLOW:PRINCIPLE:{d['no']}", [d['no']], f"고정 원칙 [{d['label']}]을(를) 지키지 않는 워크플로우 설정입니다.")
    return [x for x in found.values() if x['target'] in targets]


def _title(organization, key):
    from .models import MetaObject
    return MetaObject.objects.filter(organization=organization, key=key).values_list('label', flat=True).first() or key


@tenancy.everything()  # settings of the process are common to every customer
def differences(organization, targets=TARGETS): return _differences(organization, set(targets))


def _wanted(organization): return set(_policy(organization, 'targets')) & set(TARGETS)


def _policy(organization, name):
    from .policies import value
    return value(organization, 'exception.check', name) or []


def present(organization, covers):
    """The deviations with these ids that are there now."""
    return [x for x in differences(organization, {c.partition(':')[0] for c in covers} & set(TARGETS)) if x['id'] in set(covers)]


def uncovered(organization):
    from .standard_exceptions import covering, usable
    known = covering(organization)
    return [x for x in differences(organization, _wanted(organization) or TARGETS) if x['id'] not in known or not usable(known[x['id']])]


def _allowed(item):
    from .standard_exceptions import NEVER
    return not any(x in NEVER for x in item['standards'])


def ask_url(items):
    """The form of a new exception that already says what differs."""
    return '/console/standard-exceptions?' + urlencode([('new', '1'), ('standards', ', '.join(dict.fromkeys(n for x in items for n in x['standards']))), ('text', '\n'.join(x['text'] for x in items)[:1500]), *(('covers', x['id']) for x in items[:50])])


def listing(organization):
    """Everything that differs now, with its exception: the tab 표준과 다른 곳."""
    from .standard_exceptions import covering, overdue
    if _baseline(organization) is None: return dict(installed=False, rows=[])
    known = covering(organization)
    rows = []
    for x in differences(organization):
        found = known.get(x['id'])
        rows.append(dict(x, target_label=TARGETS[x['target']], allowed=_allowed(x), url=ask_url([x]), exception=dict(id=str(found.id), number=found.number, overdue=overdue(found)) if found else None))
    return dict(installed=True, rows=rows)


def _refuse(organization, fresh):
    from .standard_exceptions import covering, refuse_expired, usable
    known = covering(organization)
    open_ = [x for x in fresh if x['id'] not in known or not usable(known[x['id']])]
    if not open_: return
    if all(x['id'] in known for x in open_): refuse_expired(known[open_[0]['id']])
    allowed = [x for x in open_ if _allowed(x)]
    never = [x for x in open_ if not _allowed(x)]
    numbers = ', '.join(dict.fromkeys(n for x in open_ for n in x['standards']))
    text = ' '.join(x['text'] for x in open_[:5]) + (f' 외 {len(open_) - 5}건.' if len(open_) > 5 else '')
    how = f"예외로도 벗어날 수 없는 항목입니다({', '.join(dict.fromkeys(n for x in never for n in x['standards']))})." if never else '표준 예외를 신청해 승인받은 뒤 저장하십시오.'
    details = dict(standards=numbers.split(', '), exception_allowed=not never, deviations=[x['id'] for x in open_[:50]])
    if not never: details['exception_url'] = ask_url(allowed)
    s.fail('EXCEPTION_REQUIRED', f'표준({numbers})에서 벗어나 저장하지 않았습니다. {text} {how}', 409, details)


def differences_now(organization, when):
    """The ids that differ before a change, or None where nothing has to be compared."""
    targets = _wanted(organization) if when in _policy(organization, 'when') else set()
    if not targets or _baseline(organization) is None: return None
    return {x['id'] for x in differences(organization, targets)}


def refuse_new(organization, when, before):
    from .access_cache import clear
    clear()
    fresh = [x for x in differences(organization, _wanted(organization)) if x['id'] not in before]
    if fresh: _refuse(organization, fresh)


@contextmanager
def watch(organization, when, operation):
    """Refuses what the command inside makes different from the standard. Runs inside the transaction of the command."""
    before = differences_now(organization, when) if operation in WRITES else None
    yield
    if before is not None: refuse_new(organization, when, before)
