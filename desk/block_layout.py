"""How the blocks of a record screen share its width (ADR-096).

A record shows its sections as blocks, grouped by stage. The Application Designer stores in MetaApp.layout how many columns a
record has, whether short groups stand beside each other and how many columns an entry form has; a section may carry its own
`width` in columns. Without a setting the width comes from what the block shows: a short block takes one column, a long text
or a table of more than three columns the whole width. Nothing here decides what a reader may see.
"""
from . import services as s

DEFAULT = dict(columns=2, side=True, form_columns=2)  # the starting values of the standard: a record and an entry form in two columns
MOST = 3
LONG_TEXT = 160  # characters: from here a text takes the whole width
TRACKS = 6  # an entry form is laid on six tracks, so that two and three inputs share one grid


def of(app):
    return {**DEFAULT, **(app.layout or {})}


def validate(raw, key=None, organization=None):
    """Only what differs from the default is stored. `board` is the arrangement of the count board of the object (count_board)."""
    if not isinstance(raw, dict) or set(raw) - {*DEFAULT, 'board'}: s.fail('INVALID_APP', '화면 배치 형식을 확인하십시오.')
    for name in ('columns', 'form_columns'):
        if name in raw and (type(raw[name]) is not int or not 1 <= raw[name] <= MOST): s.fail('INVALID_APP', f'단 수는 1~{MOST} 사이로 고르십시오.')
    if 'side' in raw and type(raw['side']) is not bool: s.fail('INVALID_APP', '묶음을 나란히 놓을지 확인하십시오.')
    from .count_board import validate as valid_board
    board = valid_board(key, raw.get('board'), organization)
    return {**{k: v for k, v in raw.items() if k in DEFAULT and v != DEFAULT[k]}, **({'board': board} if board else {})}


def section_width(section):
    """The width an operator gave a section: {} when the screen decides."""
    if section.get('width') is None: return {}
    if type(section['width']) is not int or not 1 <= section['width'] <= MOST: s.fail('INVALID_APP', f'섹션 너비는 1~{MOST}단 사이로 고르십시오.')
    return dict(width=section['width'])


# ---- blocks of a record ----

def _text_width(values):
    return MOST if max((len(str(v)) + 60 * str(v).count('\n') for v in values if v is not None), default=0) >= LONG_TEXT else 1


def natural(item):
    """The columns a block needs for what it shows."""
    if item['type'] != 'section': return 1
    section = item['section']
    pairs, related = section.get('pairs'), section.get('related') or {}
    if related.get('kind') == 'pairs': pairs = related.get('pairs')
    if pairs: return max(_text_width(v for _, v in pairs), 2 if len(pairs) > 8 else 1)
    if related.get('kind') != 'table' or not related.get('rows'): return 1
    columns = len(related.get('columns') or []) + bool(related.get('row_command'))
    return 1 if columns <= 3 else MOST


def pack(widths, columns, fixed=()):
    """Rows of `columns`: the last block of a row takes the room that is left, unless its width was set."""
    out, used = [min(w, columns) for w in widths], 0
    for i, w in enumerate(out):
        if used and used + w > columns:
            if i - 1 not in fixed: out[i - 1] += columns - used
            used = 0
        used += w
    if out and len(out) - 1 not in fixed: out[-1] += columns - used
    return out


def _filled(items, columns):
    """Blocks in reading order, except that a later one that fits may fill the rest of a row."""
    rest, out = list(items), []
    while rest:
        room = columns
        while room and (nxt := next((x for x in rest if min(x['natural'], columns) <= room), None)):
            rest.remove(nxt); out.append(nxt); room -= min(nxt['natural'], columns)
    return out


def place(groups, layout):
    """Gives each stage group and each of its blocks a width on a wide (`wide`) and on a medium screen (`medium`)."""
    most = layout['columns']
    for g in groups:
        for item in g['items']:
            item['set'] = (item.get('section') or {}).get('width')
            item['natural'] = item['set'] or natural(item)
        g['items'] = _filled(g['items'], most)
        g['needs'] = min(most, sum(min(i['natural'], most) for i in g['items'])) if layout['side'] else most
    for size, columns in (('wide', most), ('medium', min(most, 2))):
        for g, width in zip(groups, pack([g['needs'] for g in groups], columns)):
            g[size] = width
            fixed = {n for n, i in enumerate(g['items']) if i['set']}
            for item, span in zip(g['items'], pack([i['natural'] for i in g['items']], width, fixed)): item[size] = span
    return groups


# ---- entry forms ----

LONG = ('textarea', 'lines', 'json')


def required_first(fields, stage):
    """The attributes of the registration stage join an entry form. What must be filled in stands right behind the required
    inputs of the form, so that it is seen without scrolling (G-75); the rest follows at the end."""
    at = max((i + 1 for i, f in enumerate(fields) if f.get('required')), default=0)
    return [*fields[:at], *(f for f in stage if f.get('required')), *fields[at:], *(f for f in stage if not f.get('required'))]


def form(fields, columns):
    """The inputs of an entry form with a `span` of the six tracks: short inputs share a row, the title fills its row, and long
    texts that follow each other stand side by side."""
    if columns == 1: return [dict(f, span=TRACKS) for f in fields]
    short, out, used, i = TRACKS // columns, [], 0, 0
    while i < len(fields):
        f = fields[i]
        if f.get('type') in LONG:
            run = 1
            while i + run < len(fields) and fields[i + run].get('type') in LONG and 'lines' not in (f['type'], fields[i + run]['type']): run += 1
            per_row = columns if run % columns == 0 else 2 if run % 2 == 0 else 0
            spans = [TRACKS // per_row] * run if per_row else [TRACKS] + [TRACKS // columns if (run - 1) % columns == 0 else 3] * (run - 1)
            out += [dict(x, span=n) for x, n in zip(fields[i:i + run], spans)]
            i, used = i + run, 0
            continue
        left = TRACKS - used
        span = (left if left > short else TRACKS) if f['key'] == 'title' else TRACKS if f.get('type') == 'radio' else short
        if span > left: used = 0
        out.append(dict(f, span=span)); used = (used + span) % TRACKS; i += 1
    return out
