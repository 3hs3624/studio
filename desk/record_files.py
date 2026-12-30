"""Files on a record (C-19, ADR-115): in which stages they are added, by whom, and who may open them.

- The stages are a setting of the workflow (`files` of a stage node, stage_actions.SETTINGS), so an operator changes them in the
  designer. Whatever the workflow says, a record that was stopped takes no file, and a work order takes files until it is done.
- Whoever sees a record opens its files. The person who registered it and the people who work on it add files.
- A file added on a record needs no folder of the document box: it lies in a folder of the product that the box does not show. A
  document of the box that somebody linked keeps the rights of its own folder.
- The form that registers a record sends its files right after the record is made (`registering`), when the record may already wait for an
  approval: the registrant may do that for a few minutes, in a process whose 등록 takes files.
"""
from datetime import timedelta

from django.utils import timezone

from . import services as s

REGISTERING = timedelta(minutes=10)
FOLDER = '건 첨부'


def _stages(source, key):
    from .stage_actions import SPEC, profile
    return profile(source, key).get('files', {}) if key in SPEC else {}


def at_registration(organization, key):
    """Does the form that registers a record of this process take files?"""
    given = _stages(organization, key)
    return given.get('REGISTER', given.get('DRAFT') if key == 'KNOWLEDGE' else 'OFF') == 'ON'


def why_not(key, obj, registering=False):
    """Why the record takes no file now, or None."""
    from .record_comments import closed
    from .service_desk import STOPPED
    status = getattr(obj, 'status', None)
    if key == 'WORK_ORDER': return '끝난 작업지시에는 파일을 올릴 수 없습니다.' if closed(key, obj) else None
    given = _stages(obj, key)
    if not given: return None
    if registering and timezone.now() - obj.created_at < REGISTERING and given.get('REGISTER') == 'ON': return None
    if status in STOPPED: return '종료된 건에는 파일을 올릴 수 없습니다.'
    if given.get('REGISTER' if status == 'RETURNED' else status, 'OFF') == 'ON': return None
    return '종료된 건에는 파일을 올릴 수 없습니다.' if closed(key, obj) else '이 단계에서는 파일을 올리지 않습니다.'


def registrant(p, obj): return p.id in (getattr(obj, 'requested_by_id', None), getattr(obj, 'created_by_id', None))


def may_add(p, obj):
    from .documents import staff
    return staff(p) or registrant(p, obj)


def check(p, key, obj, registering=False):
    if not may_add(p, obj): s.fail('FORBIDDEN', '파일은 등록한 사람과 담당자가 올립니다.', 403)
    why = why_not(key, obj, registering and registrant(p, obj))
    if why: s.fail('FILES_CLOSED', why, 409)


def folder(p):
    """The folder of the files added on records: made once, never shown in the document box."""
    from .models import DocumentFolder
    found = DocumentFolder.objects.filter(organization=p.organization, system=True).first()
    if found: return found
    from .models import Organization
    Organization.objects.select_for_update().get(id=p.organization_id)  # two first files at once make one folder
    found = DocumentFolder.objects.filter(organization=p.organization, system=True).first()
    if found: return found
    name, n = FOLDER, 1
    while DocumentFolder.objects.filter(organization=p.organization, name=name).exists(): name, n = f'{FOLDER} {n + 1}', n + 1
    return DocumentFolder.objects.create(organization=p.organization, name=name, system=True, updated_by=p)


def records(p, d):
    """(kind, record) of every record the file is on and this person sees."""
    from .documents import _target
    out = []
    for link in d.links.all():
        try: out.append((link.kind, _target(p, link.kind, link.object_id)))
        except s.BusinessError: continue
    return out


def readable(p, d): return bool(records(p, d))


def changeable(p, d):
    """A new version, the title, or taking the file down: who added it or works on the record, while the record takes files."""
    from .documents import staff
    if not (staff(p) or d.created_by_id == p.id): return False
    return any(why_not(kind, obj) is None for kind, obj in records(p, d))
