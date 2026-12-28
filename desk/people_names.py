"""How a person is written (ADR-095): the name with the department, so two people of one name are told apart. An account that
is no longer used keeps its name and says so. A login ID is shown in the user administration only."""


def written(name, department='', active=True):
    return name + (f' ({department})' if department and active else ' (사용 안 함)' if not active else '')


def full(person):
    return written(person.display_name, person.department.name if person.department_id else '', person.active)


def _person(value): return isinstance(value, dict) and set(value) == {'id', 'display_name'}


def named(rows):
    """Serialized records with every person in them written in full; one query however many there are."""
    ids = {v['id'] for data in rows for v in data.values() if _person(v)}
    if not ids: return rows
    from .models import Person
    found = {str(i): (dept, active) for i, dept, active in Person._base_manager.filter(id__in=ids).values_list('id', 'department__name', 'active')}
    return [{k: dict(v, display_name=written(v['display_name'], *found.get(v['id'], ('', True)))) if _person(v) else v for k, v in data.items()} for data in rows]
