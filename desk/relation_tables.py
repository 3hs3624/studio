"""Related tables defined by relationships only (engine R5, ADR-058).

A section of a generated SYSTEM screen may show the records of an object relationship (ObjectRelationship,
Maximo's relationship) instead of a code-provided related table:

    {"title": "연결 구성항목", "relationship": "cis", "columns": ["ci_no", "name", "status"],
     "condition": {...optional condition on the related object...}}

Rows are the related records that the reader may see through the related object's business query (row
restrictions included); each value passes the related object's data restrictions (hidden attributes are
shown as withheld); the optional condition narrows the rows like a Maximo relationship where clause.
"""
from . import services as s

MAX_COLUMNS = 8
MAX_ROWS = 20


def relationship_options(organization, key):
    """Relationships of the object usable as related tables, with the target's fields (designer)."""
    from .object_lists import relationships, _to_many
    from .objects import fields
    result = []
    for rel in relationships(organization, key):
        try: target_fields = fields(organization, rel.target_key)
        except s.BusinessError: continue
        result.append(dict(key=rel.key, name=rel.name, target=rel.target_key, many=bool(_to_many(rel)),
                           fields=[dict(key=f['key'], label=f['label']) for f in target_fields]))
    return result


def validate(actor, key, section, used):
    """Normalize one relationship section of an application layout."""
    from .object_lists import relationships
    from .objects import fields
    from .object_security import _condition
    if set(section) - {'title', 'relationship', 'columns', 'condition'}: s.fail('INVALID_APP', '관계 표 섹션은 title, relationship, columns, condition으로 구성합니다.')
    rel = next((r for r in relationships(actor.organization, key) if r.key == section.get('relationship')), None)
    if rel is None or rel.key in used: s.fail('INVALID_APP', '관계 표는 이 객체의 사용 중인 관계를 한 번씩만 배치합니다.')
    names = {f['key'] for f in fields(actor.organization, rel.target_key)}
    columns = section.get('columns')
    if (not isinstance(columns, list) or not 1 <= len(columns) <= MAX_COLUMNS or len(set(columns)) != len(columns)
            or any(c not in names for c in columns)):
        s.fail('INVALID_APP', f'관계 표 컬럼은 대상 객체({rel.target_key})의 속성 1~{MAX_COLUMNS}개입니다.')
    result = dict(title=section['title'].strip(), relationship=rel.key, columns=columns)
    condition = _condition(actor, rel.target_key, section.get('condition'))
    if condition: result['condition'] = condition
    return result


def table(person, key, obj, section):
    """The related table for one reader, or None when the relationship is gone (designer warns)."""
    from .object_lists import relationships, _related, _to_many
    from .objects import spec, values, hidden_keys, fields
    from .conditions import evaluate, bind
    from .app_runtime import display
    rel = next((r for r in relationships(person.organization, key) if r.key == section['relationship']), None)
    if rel is None: return None
    target = rel.target_key
    item = spec(target)
    related = _related(person.organization, rel, obj)
    if _to_many(rel):
        rows = list(related.filter(id__in=item['query'](person).values('id')).order_by('-created_at')[:MAX_ROWS * 5]) if related is not None else []
    else:
        rows = []
        if related is not None:
            try:
                item['get'](person, related.id); rows = [related]
            except s.BusinessError:
                rows = []
    meta = {f['key']: f for f in fields(person.organization, target)}
    condition = bind(section['condition'], person) if section.get('condition') else None
    out = []
    for row in rows:
        data = values(person.organization, target, row)
        if condition and not evaluate(condition, data, list(meta.values())): continue
        hidden = hidden_keys(person, target, row)
        cells = []
        for column in section['columns']:
            if column in hidden: cells.append('(비공개)'); continue
            value = display(data.get(column), meta.get(column, {}).get('type', 'text'))
            cells.append('—' if value in (None, '') else value)
        url = item['url'](row) if item.get('url') else None
        out.append([dict(text=cells[0], url=url)] + cells[1:] if url else cells)
        if len(out) >= MAX_ROWS: break
    return dict(kind='table', columns=[meta[c]['label'] if c in meta else c for c in section['columns']], rows=out,
                empty='조회할 수 있는 관련 레코드가 없습니다.', note=f'최근 {MAX_ROWS}건까지 표시합니다.' if len(out) >= MAX_ROWS else None)
