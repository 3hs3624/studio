"""The count board of a 현황 screen: which rows and cards it shows, in what order, and what its folded line says (ADR-117).

The product offers the rows and cards of each process; an operator arranges them in the Application Designer. MetaApp.layout keeps
the arrangement under `board`: {"folded": false, "rows": [{"key", "hidden", "cards": [{"key", "hidden"}]}], "line": [card, ...]}.
The row `made` holds lists of the list designer (`made.<CODE>`): only the ones named there show (ADR-118).
Only what differs from the product is stored. A row or a card that an update adds stands behind the arranged ones. Every number counts
the list's own query for the reader, and a card opens exactly the records it counts.
"""
from . import services as s

TOTAL = 'total'
MAX_LINE = 6
MADE = '직접 만든 항목'  # lists of the list designer the operator put on the board (ADR-118)
# object -> row -> title
ROWS = {
    'SERVICE_REQUEST': dict(stage='단계별', mark='표시', priority='우선순위별', sla='SLA', todo='조치 대상', made=MADE),
    'INCIDENT': dict(stage='단계별', mark='표시', priority='우선순위별', sla='SLA', todo='조치 대상', made=MADE),
    'PROBLEM': dict(stage='단계별', mark='표시', priority='우선순위별', target='목표일', todo='조치 대상', made=MADE),
    'CHANGE': dict(stage='단계별', mark='표시', type='유형별', risk='위험도별(등급)', todo='조치 대상', made=MADE),
    'WORK_ORDER': dict(stage='단계별', todo='조치 대상', made=MADE),
    'ASSET': dict(overview='자산 수', stage='단계별', type='유형별', warranty='보증', made=MADE),
}
TOTALS = {'ASSET': '보유 자산'}
LINE = {
    'SERVICE_REQUEST': [TOTAL, 'sla.OVER', 'assignee.NONE'], 'INCIDENT': [TOTAL, 'sla.OVER', 'assignee.NONE'],
    'PROBLEM': [TOTAL, 'target.OVER', 'assignee.NONE'], 'CHANGE': [TOTAL, 'schedule.LATE', 'assignee.NONE'],
    'WORK_ORDER': [TOTAL, 'schedule.LATE', 'assignee.NONE'], 'ASSET': [TOTAL, 'warranty.SOON', 'warranty.OVER'],
}
OPEN_ROWS = {('ASSET', 'type')}  # its cards are the codes of the organization, so the row is arranged as a whole


def made_keys(organization, key):
    from .models import ObjectList
    return [f'made.{code}' for code in ObjectList.objects.filter(organization=organization, object_key=key).order_by('name', 'code').values_list('code', flat=True)]


def card_keys(key):
    """row -> keys of the cards the product can show there; `made` holds what the organization made."""
    from . import process_status as ps
    from .service_desk import STAGES
    if key == 'ASSET': return dict(overview=['mine.ALL', 'mine.IN_USE', 'mine.ME'], stage=[f'status.{st}' for st in ps.KEPT], type=[], warranty=['warranty.SOON', 'warranty.OVER'], made=[])
    out = dict(stage=[f'status.{v}' for v in ('OPEN', 'IN_PROGRESS')] if key == 'WORK_ORDER' else [f'stage.{code}' for code, _, _ in STAGES[key]], todo=ps.TODO[key], made=[])
    if key != 'WORK_ORDER': out['mark'] = [f'mark.{v}' for v in ps.marks(key)]
    if key in ps.PRIORITY: out['priority'] = [f'priority.{v}' for v in ps.priorities(key)]
    if key in ps.SLA: out['sla'] = [f'sla.{v}' for v in ps.SLA_LABELS]
    if key == 'PROBLEM': out['target'] = [f'target.{v}' for v in ps.TARGET_LABELS]
    if key == 'CHANGE': out.update(type=[f'type.{v}' for v in ps.TYPE_ORDER], risk=[f'risk.{v}' for v in ps.RISK_ORDER])
    return {row: out[row] for row in ROWS[key]}


# ---- the arrangement ----

def _items(raw, allowed, extra=()):
    """[{"key", "hidden"}] over known keys, each once."""
    if not isinstance(raw, list): s.fail('INVALID_APP', '건수 현황의 줄과 카드는 목록으로 지정하십시오.')
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {'key', 'hidden', *extra} or item.get('key') not in allowed or item['key'] in seen or type(item.get('hidden', False)) is not bool:
            s.fail('INVALID_APP', '건수 현황의 줄과 카드는 제품에 있는 것을 한 번씩만 지정하십시오.')
        seen.add(item['key'])
    return [dict(key=i['key'], **({'hidden': True} if i.get('hidden') else {})) for i in raw]


def _plain(items, product):
    return [i['key'] for i in items] == list(product)[:len(items)] and not any(len(i) > 1 for i in items)


def validate(key, raw, organization=None):
    """The stored form: {} when it says what the product shows anyway."""
    if raw in (None, {}): return {}
    if key not in ROWS: s.fail('INVALID_APP', '건수 현황이 있는 앱에만 지정합니다.')
    if not isinstance(raw, dict) or set(raw) - {'folded', 'rows', 'line'}: s.fail('INVALID_APP', '건수 현황 형식을 확인하십시오.')
    offered, out = card_keys(key), {}
    made = made_keys(organization, key) if organization else []
    if type(raw.get('folded', True)) is not bool: s.fail('INVALID_APP', '건수 현황을 접을지 확인하십시오.')
    if raw.get('folded', True) is False: out['folded'] = False
    if 'rows' in raw:
        rows = _items(raw['rows'], offered, ('cards',))
        for row, given in zip(rows, raw['rows']):
            if 'cards' not in given: continue
            if (key, row['key']) in OPEN_ROWS: s.fail('INVALID_APP', f'{ROWS[key][row["key"]]} 줄은 줄 전체만 보이거나 숨깁니다.')
            if row['key'] == 'made':  # only what was put there
                cards = [c for c in _items(given['cards'], made) if not c.get('hidden')]
                if cards: row['cards'] = cards
                continue
            cards = _items(given['cards'], offered[row['key']])
            if not _plain(cards, offered[row['key']]): row['cards'] = cards
        if any('cards' in r for r in rows) or not _plain(rows, offered): out['rows'] = rows
    if 'line' in raw:
        line, known = raw['line'], {TOTAL, *made, *(c for cards in offered.values() for c in cards)}
        if not isinstance(line, list) or len(line) > MAX_LINE or any(not isinstance(c, str) or c not in known for c in line) or len(set(line)) != len(line):
            s.fail('INVALID_APP', f'접었을 때의 한 줄 요약은 건수를 {MAX_LINE}개까지 한 번씩만 고르십시오.')
        if line != LINE[key]: out['line'] = line
    return out


def _arranged(product, saved):
    """[(item, hidden)]: the saved order first, then what the product has beside it."""
    by, given = {i['key']: i for i in product}, [x for x in saved or [] if isinstance(x, dict)]
    known = [x for x in given if x.get('key') in by]
    named = {x['key'] for x in known}
    return [(by[x['key']], bool(x.get('hidden')), x) for x in known] + [(i, bool(i.get('chosen_only')), {}) for i in product if i['key'] not in named]


def _shown(card, total=False):
    number = card['number']()
    return dict(label=card['label'], value=number, url=card['url'], state=card['state'] if number else 'OK')


def build(key, groups, total, saved):
    """The board of a reader: the visible rows as METRICS blocks and the folded line. `groups` is what the reader may count."""
    saved = saved if isinstance(saved, dict) else {}
    cards, rows, done = {c['key']: c for g in groups for c in g['cards']}, [], {}

    def shown(card):
        if card['key'] not in done: done[card['key']] = _shown(card)
        return done[card['key']]
    for group, hidden, given in _arranged(groups, saved.get('rows')):
        if hidden: continue
        metrics = [shown(card) for card, off, _ in _arranged(group['cards'], given.get('cards')) if not off and not (card.get('only_found') and not shown(card)['value'])]
        if metrics: rows.append(dict(type='METRICS', title=group['title'], width='FULL', metrics=metrics))
    line = []
    for code in saved.get('line', LINE[key]):
        if code == TOTAL: line.append(dict(label=TOTALS.get(key, '진행 중'), value=total(), state='OK'))
        elif code in cards: line.append(shown(cards[code]))
    return dict(key=key, folded=saved.get('folded', True) is not False, rows=rows, line=line)


def editor(person, key):
    """What the Application Designer arranges, with the numbers of the person who edits."""
    if key not in ROWS: return None
    from . import process_status as ps
    groups, total = ps.asset_groups(person) if key == 'ASSET' else ps.open_groups(person, key)
    rows = [dict(key=g['key'], title=g['title'], whole=(key, g['key']) in OPEN_ROWS, cards=[dict(key=c['key'], **({'hidden': True} if c.get('chosen_only') else {}), **_shown(c)) for c in g['cards']]) for g in groups]
    return dict(rows=rows, line=LINE[key], max_line=MAX_LINE, total=dict(key=TOTAL, label=TOTALS.get(key, '진행 중'), value=total()))


def asset_board(person):
    from .app_runtime import app_for
    from .process_status import asset_groups
    groups, total = asset_groups(person)
    return build('ASSET', groups, total, (app_for(person, 'ASSET').layout or {}).get('board'))
