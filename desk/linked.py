"""A record linked to another one, as a person may see it (G-55, ADR-095): number, title and stage with a way to open it.
A record this person cannot open shows neither its number nor its title."""
from . import services as s

HIDDEN = '볼 수 없는 건'


def shown(person, key, ident):
    """dict(text, url) of the linked record; url is empty when the person cannot open it."""
    from .documents import _target, _url
    from .process_lists import stage_name
    try: obj = _target(person, key, ident)
    except s.BusinessError: return dict(text=HIDDEN, url='')
    return dict(text=f'{obj.number} {obj.title} ({stage_name(key, obj)})', url=_url(key, obj))


def link(person, key, ident):
    """The same for a timeline entry; None when there is nothing to open."""
    found = shown(person, key, ident)
    return dict(url=found['url'], label=found['text']) if found['url'] else None


def entry(person, key, ident, title):
    """A line of 관련 기록: what the other record is to this one, and the record."""
    found = link(person, key, ident)
    return dict(title=title, link=found, text='' if found else HIDDEN)
