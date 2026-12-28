"""개인정보 가리기 (C-36, ADR-078): telephone numbers and mail addresses written in a record of a process are shown in full
only to the people who work on it.

The policy `privacy.contacts` names what is hidden and from whom. The serializers of the records pass their result
through `shown`, so screens, lists, files, notices and the API hide the same things. Nothing is changed in the data. A
form that sends a hidden contact back unchanged gets the original again (`restore`), so an edit never destroys it.
"""
import re
from functools import wraps

# The id of a record comes first: some digits of an id look like a telephone number, and a changed id opens nothing.
ID = r'(?<![0-9A-Za-z])(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{32,64})(?![0-9A-Za-z])'
PHONE = re.compile(ID + r'|(?<![\d-])(\+82[- .]?\d{1,2}|0\d{1,2})([- .]?)(\d{3,4})([- .]?)(\d{4})(?![\d-])')
MAIL = re.compile(r'(?<![\w.+-])([\w.+-])([\w.+-]*)@([\w-]+(?:\.[\w-]+)+)')
HIDDEN = re.compile(r'\*{3,4}')


def _models():
    from .models import ChangeRequest, Problem, Release, Ticket
    return {'TICKET': Ticket, 'PROBLEM': Problem, 'CHANGE': ChangeRequest, 'RELEASE': Release}


def _phone(found):
    if found.group(1) is None: return found.group(0)  # an id
    a, gap, middle, second, last = found.groups()
    if not gap and not second and len(a + middle + last) < 10: return found.group(0)  # some other number
    return f'{a}{gap}****{second}{last}'


def text(value, mask):
    if mask in ('MAIL', 'BOTH') and '@' in value: value = MAIL.sub(lambda f: f'{f.group(1)}***@{f.group(3)}', value)
    return PHONE.sub(_phone, value) if mask in ('PHONE', 'BOTH') else value


def _walk(value, change):
    if isinstance(value, str): return change(value)
    if isinstance(value, dict): return {k: _walk(v, change) for k, v in value.items()}
    if isinstance(value, (list, tuple)): return [_walk(v, change) for v in value]
    return value


def key_of(obj):
    key = next((key for key, model in _models().items() if isinstance(obj, model)), None)
    return obj.type if key == 'TICKET' else key


def mask_for(person, obj):
    """What of this record is hidden from this reader: NONE, PHONE, MAIL or BOTH."""
    from .policies import values
    if key_of(obj) is None: return 'NONE'
    given = values(obj, 'privacy.contacts')
    return 'NONE' if given['mask'] == 'NONE' or sees(person, obj, given['viewers']) else given['mask']


def sees(person, obj, viewers='HANDLER'):
    """The person who registered it, the assignee, 접수 담당 and the managers of the group; without a group the process manager."""
    from .itsm_flow import acts_for
    from .permissions import allowed
    if person.id in (getattr(obj, 'requested_by_id', None), getattr(obj, 'created_by_id', None)): return True
    if acts_for(person, getattr(obj, 'assignee_id', None) or getattr(obj, 'owner_id', None)): return True
    group = getattr(obj, 'group_id', None)
    if not group:
        from .duties import may
        key = key_of(obj)
        return may(person, key) if key in ('PROBLEM', 'CHANGE', 'RELEASE') else allowed(person, 'service.manage')
    mine = _groups(person)
    return group in mine and (viewers == 'GROUP' or mine[group] or allowed(person, 'service.receive'))


def _groups(person):
    """group -> is the person its manager; read once per person."""
    from .models import Membership
    if not hasattr(person, '_contact_groups'): person._contact_groups = dict(Membership.objects.filter(person=person).values_list('group_id', 'manager'))
    return person._contact_groups


def shown(person, obj, data):
    """The data of a record, or one text of it, as this reader may see it."""
    mask = mask_for(person, obj)
    return data if mask == 'NONE' else _walk(data, lambda value: text(value, mask))


def in_run(person, run, data):
    """What a workflow run shows of itself (title, values of its screens): it hides what its record hides (ADR-083)."""
    obj = record_of(run)
    return shown(person, obj, data) if obj else data


def record_of(run):
    """The record a run works on; a subprocess works on the record of the run that started it. None: a run of its own."""
    if run.root_run_id: run = run.root_run
    if run.ticket_id: return run.ticket
    model = {'INCIDENT': 'TICKET', 'SERVICE_REQUEST': 'TICKET'}.get(run.object_key, run.object_key)
    return _models()[model].objects.filter(organization_id=run.organization_id, id=run.object_id).first() if run.object_id and model in _models() else None


def hides_contacts(serializer):
    """For a serializer (person, record, detail) of a record."""
    @wraps(serializer)
    def wrapped(person, obj, *args, **kwargs): return shown(person, obj, serializer(person, obj, *args, **kwargs))
    return wrapped


def in_report(organization, rows):
    """A stored report is read by people who work on none of its records."""
    from .policies import value
    mask = value(organization, 'privacy.contacts', 'mask')
    return rows if mask == 'NONE' else _walk(rows, lambda x: text(x, mask))


# ---------------------------------------------------------------- the way back

def _record(person, target):
    raw = str(target or '')
    if ':' in raw: raw = raw.split(':', 1)[1]
    from .services import BusinessError, identifier
    try: ident = identifier(raw)
    except BusinessError: return None
    for model in _models().values():
        found = model.objects.filter(organization=person.organization, id=ident).first()
        if found: return found
    from .models import ProcessRun
    return ProcessRun.objects.filter(organization=person.organization, id=ident).first()


def _texts(obj):
    """Every text of the record a form can show: its own fields and its extension values."""
    from .models import ObjectExtension
    own = [obj, *([obj.incident] if getattr(obj, 'type', '') == 'INCIDENT' and hasattr(obj, 'incident') else [])]
    for row in own: yield from (v for f in row._meta.fields if isinstance(v := getattr(row, f.attname), str))
    for values in ObjectExtension.objects.filter(object_id=obj.id).values_list('values', flat=True): yield from (v for v in values.values() if isinstance(v, str))
    if hasattr(obj, 'service_request'): yield from (v for v in obj.service_request.values.values() if isinstance(v, str))


def restore(person, target, data):
    """The payload of a command with the hidden contacts of the record put back."""
    found = []
    _walk(data, lambda value: found.append(value) or value)
    if not any(HIDDEN.search(value) for value in found): return data
    obj = _record(person, target)
    written = []  # what a workflow run holds beside its record
    if obj is not None and key_of(obj) is None:
        _walk(obj.data, lambda value: written.append(value) or value)
        obj = record_of(obj)
    mask = mask_for(person, obj) if obj else 'NONE'
    if mask == 'NONE': return data
    originals = {text(value, mask): value for value in (*_texts(obj), *written) if text(value, mask) != value}
    pieces = {text(m.group(0), mask): m.group(0) for value in originals.values() for rule in (PHONE, MAIL) for m in rule.finditer(value)}

    def back(value):
        if value in originals: return originals[value]
        for hidden, original in pieces.items():
            if hidden != original: value = value.replace(hidden, original)
        return value
    return _walk(data, back)
