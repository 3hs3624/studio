"""What the condition editor of a designed list offers: the attributes of an object with their values and labels (ADR-118)."""

TEXTS = ('text', 'choice', 'code')


def fields(person, key):
    """[{key, label, type, options}] in the order of the object; `options` where a value is picked, not typed."""
    from . import objects
    from .app_runtime import SCREENS, screen, status_labels
    known, out = {}, []
    if key in SCREENS:
        sc = screen(key)
        for f in sc.get('filters') or ([sc['filter']] if sc.get('filter') else []):
            if 'field' not in f: continue
            label = f.get('labels') or (lambda v: v)
            known[f['param']] = [(v, str(label(v) or v)) for v in (f['values'](person) if callable(f['values']) else f['values'])]
        if key == 'CHANGE':
            from .templatetags.desk_tags import change_label
            known['risk'] = [(v, change_label(v)) for v in ('HIGH', 'MEDIUM', 'LOW')]  # its filter has 미정 too, which no record holds
    if (names := status_labels(person.organization, key)): known['status'] = list(names.items())
    for f in objects.fields(person.organization, key):
        options = known.get(f['key']) if f['type'] in TEXTS else None
        if options is None and f['type'] in TEXTS and not f.get('base'):
            found = objects.domain_options(f, person.organization, person)
            options = [(o['code'], str(o['label'])) for o in found] if found else [(v, v) for v in f.get('options') or []]
        out.append(dict(key=f['key'], label=f['label'], type=f['type'], options=[dict(value=str(v), label=n) for v, n in options or []]))
    return out


def starting_columns(organization, key, natural):
    """A new list opens with columns that say which record a row is."""
    from .objects import fields as object_fields
    has = [f['key'] for f in object_fields(organization, key)]
    return [k for k in dict.fromkeys([natural, 'title', 'name', 'status', 'assignee', 'created_at']) if k in has] or has[:1]
