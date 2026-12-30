"""Web document box (웹 문서함) and document viewer (ADR-029).

- Folders: service managers create them. A folder with a work group is visible only to that group's members
  (and service managers); a portal folder may also be read by every employee (manuals, notices).
- Documents: staff who can see a folder register documents and upload versions. Every upload is a new,
  append-only version (file name, detected type, size, SHA-256); the latest becomes current. Archiving hides a
  document from lists without deleting anything.
- Viewer: PDF, PNG/JPEG/GIF/WebP and UTF-8 text are shown in the browser; text is rendered escaped inside the
  page, images and PDFs are served inline under a sandbox CSP. Anything else (Office files, archives, HTML,
  SVG) is download-only as application/octet-stream. The type is detected from the bytes, never taken from the
  client.
- Links: a document can be linked to the records and CIs the person can see; the linked object's screen lists
  the documents the viewer may read.
- Files added on a record (record_files.py, ADR-115) are documents too, in a folder the box does not show: whoever
  sees the record reads them.
"""
import hashlib
import re

from django.db import transaction
from django.db.models import Q

from . import numbers, record_files, services as s, tenancy
from .models import DOCUMENT_LINK_KINDS, Document, DocumentFolder, DocumentLink, DocumentVersion, Group

# never stored, whatever the policy says: programs and scripts Windows, macOS and Linux start by a click
PROGRAMS = {'exe', 'dll', 'com', 'scr', 'pif', 'msi', 'msp', 'bat', 'cmd', 'ps1', 'psm1', 'vbs', 'vbe', 'js', 'jse', 'wsf', 'wsh', 'hta', 'jar', 'cpl', 'reg', 'lnk', 'sh', 'bash', 'app', 'apk', 'deb', 'rpm', 'dmg', 'pkg', 'run', 'elf'}
MAGIC = (b'MZ', b'\x7fELF', b'\xca\xfe\xba\xbe', b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa', b'#!')
DOCUMENTS = {'pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'tif', 'tiff', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'hwp', 'hwpx', 'odt', 'ods', 'odp', 'rtf', 'msg', 'zip', '7z', 'gz', 'tar', 'tgz'}
TEXT_EXT = {'txt', 'log', 'csv', 'md', 'json', 'xml', 'yaml', 'yml', 'eml', 'conf', 'ini', 'sql'}
OFFICE = {'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
          'hwp': 'application/x-hwp', 'hwpx': 'application/hwp+zip', 'zip': 'application/zip'}
INLINE = {'application/pdf', 'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'text/plain'}
KIND_LABELS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청', 'PROBLEM': '문제', 'CHANGE': '변경', 'CI': '구성항목', 'RELEASE': '릴리스', 'SLA_EVALUATION': '월 평가', 'WORK_ORDER': '작업지시', 'KNOWLEDGE': '지식'}
STATUS_LABELS = {'ACTIVE': '사용', 'ARCHIVED': '보관'}


# ---- access ---------------------------------------------------------------------------------------------

def staff(p):
    from .change_control import staff as cc_staff
    return cc_staff(p)


def folder_manager(p): return s.manager(p)


def folders(p, write=False):
    qs = DocumentFolder.objects.filter(organization=p.organization, active=True, system=False)
    if folder_manager(p): return qs
    if staff(p):
        from .access_graph import group_ids
        visible = Q(group__isnull=True) | Q(group_id__in=group_ids(p))
        return qs.filter(visible | Q(portal=True)) if not write else qs.filter(visible)
    return qs.none() if write else qs.filter(portal=True)


def document_query(p, write=False):
    return Document.objects.filter(organization=p.organization, folder__in=folders(p, write)).select_related('folder', 'current', 'created_by').defer('current__content')


def get_document(p, ident, write=False, lock=False):
    qs = document_query(p, write)
    if lock: qs = qs.select_for_update(of=('self',))
    d = qs.filter(id=s.identifier(ident)).first()
    if not d:
        added = _added(p, ident, lock)
        if added and (not write or record_files.changeable(p, added)): return added
        if added: s.fail('FORBIDDEN', '파일은 올린 사람과 담당자가 파일을 올릴 수 있는 단계에서만 바꿉니다.', 403)
        if write and document_query(p).filter(id=s.identifier(ident)).exists(): s.fail('FORBIDDEN', '이 문서를 수정할 권한이 없습니다.', 403)
        s.fail('NOT_FOUND', '문서를 찾을 수 없습니다.', 404)
    return d


def _added(p, ident, lock=False):
    """A file somebody added on a record this person sees."""
    qs = Document.objects.filter(organization=p.organization, folder__system=True).select_related('folder', 'current', 'created_by').defer('current__content')
    if lock: qs = qs.select_for_update(of=('self',))
    d = qs.filter(id=s.identifier(ident)).first()
    return d if d and record_files.readable(p, d) else None


def can_write(p, d): return record_files.changeable(p, d) if d.folder.system else folders(p, True).filter(id=d.folder_id).exists()


# ---- data -----------------------------------------------------------------------------------------------

def viewable(content_type): return content_type in INLINE


def version_data(v):
    return dict(id=str(v.id), number=v.number, filename=v.filename, content_type=v.content_type, size=v.size, sha256=v.sha256, note=v.note,
                uploaded_by=s.person_data(v.uploaded_by), created_at=v.created_at.isoformat(), viewable=viewable(v.content_type),
                url=f'/api/v1/documents/{v.document_id}/versions/{v.id}/content')


def folder_data(f):
    return dict(id=str(f.id), name=f.name, group={'id': str(f.group_id), 'name': f.group.name} if f.group_id else None, portal=f.portal,
                active=f.active, version=f.row_version)


def document_data(p, d, detail=False):
    out = dict(id=str(d.id), number=d.number, title=d.title, folder={'id': str(d.folder_id), 'name': d.folder.name}, status=d.status,
               status_label=STATUS_LABELS[d.status], current=version_data(d.current) if d.current_id else None,
               created_by=s.person_data(d.created_by), updated_at=d.updated_at.isoformat(), version=d.row_version, can_write=can_write(p, d), on_record=d.folder.system)
    if detail:
        out.update(description=d.description,
                   versions=[version_data(v) for v in d.versions.select_related('uploaded_by').defer('content').order_by('-number')],
                   links=visible_links(p, d))
    return out


# ---- linked objects -------------------------------------------------------------------------------------

def _target(p, kind, ident):
    """The linked object if this person can see it, else BusinessError 404."""
    from . import catalog, change_control as cc, change_work, cmdb, knowledge, slm_evaluation
    getter = {'INCIDENT': s.get_ticket, 'SERVICE_REQUEST': catalog.get_request, 'PROBLEM': cc.get_problem,
              'CHANGE': cc.get_change, 'CI': cmdb.get_ci, 'RELEASE': cc.get_release, 'SLA_EVALUATION': slm_evaluation.get, 'WORK_ORDER': change_work.get_work, 'KNOWLEDGE': knowledge.get}[kind]
    return getter(p, ident)


def _url(kind, obj):
    from .itsm_flow import url
    return url(kind, obj.id)


def _label(kind, obj):
    return f"{getattr(obj, 'number', '') or getattr(obj, 'ci_no', '')} · {getattr(obj, 'title', '') or getattr(obj, 'name', '')}"


def visible_links(p, d):
    out = []
    for link in d.links.order_by('kind', 'created_at'):
        try: obj = _target(p, link.kind, link.object_id)
        except s.BusinessError: continue  # the reader cannot see that object: not even its existence is shown
        out.append(dict(id=str(link.id), kind=link.kind, kind_label=KIND_LABELS[link.kind], object_id=str(link.object_id),
                        label=_label(link.kind, obj), url=_url(link.kind, obj)))
    return out


def documents_for(p, kind, obj):
    """Active documents linked to an object that this person may read (object screens)."""
    ids = DocumentLink.objects.filter(organization=p.organization, kind=kind, object_id=obj.id).values('document_id')
    rows = Document.objects.filter(organization=p.organization, id__in=ids, status='ACTIVE').filter(Q(folder__system=True) | Q(folder__in=folders(p)))
    return list(rows.select_related('folder', 'current', 'current__uploaded_by', 'created_by').defer('current__content').order_by('-updated_at')[:50])


# ---- commands -------------------------------------------------------------------------------------------

def save_folder(p, data, request_id, target):
    if not folder_manager(p): s.fail('FORBIDDEN', '문서함 폴더는 서비스 관리자가 관리합니다.', 403)
    s.check_fields(data, ['name', 'group_id', 'portal', 'active', 'expected_version'], ['name', 'expected_version'])
    if target:
        f = DocumentFolder.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
        if not f: s.fail('NOT_FOUND', '폴더를 찾을 수 없습니다.', 404)
        s.version(f, data)
        before = folder_data(f)
    else:
        if data['expected_version'] != 0: s.fail('VERSION_CONFLICT', '새 폴더는 expected_version 0으로 등록합니다.', 409)
        f, before = DocumentFolder(organization=p.organization, updated_by=p, row_version=0), {}
    f.name = s.text(data, 'name', 100)
    if DocumentFolder.objects.filter(organization=p.organization, name=f.name).exclude(id=f.id).exists(): s.fail('DUPLICATE_NAME', '같은 이름의 폴더가 있습니다.', 409)
    if 'group_id' in data:
        f.group = Group.objects.filter(organization=p.organization, id=s.identifier(data['group_id']), active=True).first() if data['group_id'] else None
        if data['group_id'] and not f.group: s.fail('INVALID_GROUP', '활성 작업그룹을 지정하십시오.')
    for key in ('portal', 'active'):
        if key in data:
            if type(data[key]) is not bool: s.fail('INVALID_FLAG', f'{key}는 참/거짓입니다.')
            setattr(f, key, data[key])
    f.updated_by = p
    f.row_version += 1
    f.save()
    s.record(p, f, 'DOCUMENT_FOLDER_SAVED', request_id, before=before, after=folder_data(f))
    return folder_data(f), 201 if not before else 200


def create(p, data, request_id, target):
    if not staff(p): s.fail('FORBIDDEN', '문서 등록은 서비스 담당자가 합니다.', 403)
    s.check_fields(data, ['folder_id', 'title', 'description'], ['folder_id', 'title'])
    folder = folders(p, True).filter(id=s.identifier(data['folder_id'])).first()
    if not folder: s.fail('INVALID_FOLDER', '문서를 등록할 수 있는 폴더를 지정하십시오.')
    d = Document.objects.create(organization=p.organization, number=numbers.new(p.organization, 'DOC'), folder=folder,
                                title=s.text(data, 'title', 200), description=s.text(data, 'description', 5000, False) or '', created_by=p)
    s.record(p, d, 'DOCUMENT_CREATED', request_id, after={'number': d.number, 'folder': folder.name})
    return document_data(p, d), 201


def update(p, data, request_id, target):
    s.check_fields(data, ['title', 'description', 'folder_id', 'status', 'expected_version'], ['expected_version'])
    d = get_document(p, target, write=True, lock=True)
    s.version(d, data)
    before = dict(title=d.title, folder=d.folder.name, status=d.status)
    if 'title' in data: d.title = s.text(data, 'title', 200)
    if 'description' in data: d.description = s.text(data, 'description', 5000, False) or ''
    if 'folder_id' in data:
        if d.folder.system: s.fail('INVALID_FOLDER', '건에 올린 파일은 문서함 폴더로 옮기지 않습니다.')
        folder = folders(p, True).filter(id=s.identifier(data['folder_id'])).first()
        if not folder: s.fail('INVALID_FOLDER', '옮길 수 있는 폴더를 지정하십시오.')
        d.folder = folder
    if 'status' in data:
        if data['status'] not in STATUS_LABELS: s.fail('INVALID_STATUS', '상태는 ACTIVE 또는 ARCHIVED입니다.')
        d.status = data['status']
    s.bump(d); d.save()
    s.record(p, d, 'DOCUMENT_UPDATED', request_id, before=before, after=dict(title=d.title, folder=d.folder.name, status=d.status))
    return document_data(p, d, True), 200


def _connect(p, d, kind, obj):
    from .policies import value
    most = value(p.organization, 'attachment', 'count')
    linked = DocumentLink.objects.filter(organization=p.organization, kind=kind, object_id=obj.id, document__status='ACTIVE')
    if most and linked.count() >= most and not linked.filter(document=d).exists(): s.fail('TOO_MANY_FILES', f'한 건에는 문서를 {most}개까지 연결합니다.', 409)
    owner = tenancy.of(obj)
    if owner and owner != tenancy.of(d):  # a document written for a record belongs to the customer of that record
        if DocumentLink._base_manager.filter(document=d).exists(): s.fail('TENANT_MIXED', '다른 고객사의 자료에 이미 연결한 문서입니다. 문서를 새로 등록하십시오.', 409)
        d.tenant_id = owner
        d.save(update_fields=['tenant'])
    DocumentLink.objects.get_or_create(organization=p.organization, document=d, kind=kind, object_id=obj.id, defaults={'created_by': p})


def link(p, data, request_id, target):
    s.check_fields(data, ['kind', 'object_id', 'remove'], ['kind', 'object_id'])
    d = get_document(p, target, write=True, lock=True)
    if data['kind'] not in DOCUMENT_LINK_KINDS: s.fail('INVALID_KIND', '연결 대상 종류를 확인하십시오.')
    obj = _target(p, data['kind'], data['object_id'])
    remove = data.get('remove', False)
    if type(remove) is not bool: s.fail('INVALID_FLAG', 'remove는 참/거짓입니다.')
    if d.folder.system: s.fail('INVALID_STATE', '건에 올린 파일은 다른 건에 연결하거나 연결을 해제하지 않습니다. 내리려면 상태를 보관으로 바꾸십시오.', 409)
    record_files.check(p, data['kind'], obj)
    if remove:
        DocumentLink.objects.filter(document=d, kind=data['kind'], object_id=obj.id).delete()
    else: _connect(p, d, data['kind'], obj)
    s.record(p, d, 'DOCUMENT_UNLINKED' if remove else 'DOCUMENT_LINKED', request_id, after={'kind': data['kind'], 'object': _label(data['kind'], obj)})
    return document_data(p, d, True), 200


OPS = {'doc_folder': save_folder, 'doc_create': create, 'doc_update': update, 'doc_link': link}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if op == 'doc_folder':
        if not folder_manager(p): s.fail('FORBIDDEN', '문서함 폴더는 서비스 관리자가 관리합니다.', 403)
    elif op == 'doc_create':
        if not staff(p): s.fail('FORBIDDEN', '문서 등록은 서비스 담당자가 합니다.', 403)
    else:
        get_document(p, target, write=True)


def replay(p, op, data, result, target):
    authorize(p, op, target)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


# ---- upload and content ---------------------------------------------------------------------------------

def detect(filename, head):
    """Content type from the bytes (and, for text and Office files, the extension). Never the client's claim."""
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if head.startswith(b'%PDF-'): return 'application/pdf'
    if head.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    if head.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if head[:6] in (b'GIF87a', b'GIF89a'): return 'image/gif'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP': return 'image/webp'
    if head.startswith(b'PK\x03\x04') and ext in OFFICE: return OFFICE[ext]
    if ext == 'hwp' and head.startswith(b'\xd0\xcf\x11\xe0'): return OFFICE['hwp']
    if ext in TEXT_EXT and b'\x00' not in head:
        try:
            head.decode('utf-8')
            return 'text/plain'
        except UnicodeDecodeError as exc:
            if exc.start >= len(head) - 3: return 'text/plain'  # a multi-byte character cut at the sniff boundary
    return 'application/octet-stream'


def check_type(name, head, kinds):
    # 'photo.exe.' and 'photo.exe ' are saved by Windows as photo.exe
    ext = name.rstrip('. ').rsplit('.', 1)[-1].lower() if '.' in name.rstrip('. ') else ''
    if ext in PROGRAMS or head.startswith(MAGIC): s.fail('FILE_TYPE_REFUSED', '실행 파일은 올릴 수 없습니다.')
    if kinds == 'DOCS' and ext not in DOCUMENTS | TEXT_EXT: s.fail('FILE_TYPE_REFUSED', '문서, 그림, 압축 파일만 올릴 수 있습니다.')


def clean_name(name):
    name = re.sub(r'[\x00-\x1f\x7f/\\"]', '_', (name or '').strip())[-200:]
    return name or 'file'


def upload(p, ident, upload_file, note, key, request_id):
    """Store a new version of a document. The same Idempotency-Key returns the version it created."""
    if not isinstance(key, str) or not 8 <= len(key) <= 100: s.fail('IDEMPOTENCY_KEY_REQUIRED', 'Idempotency-Key 헤더가 필요합니다.', 400)
    scoped = hashlib.sha256(f'{p.id}:{key}'.encode()).hexdigest()  # per-person key, fixed length
    with transaction.atomic():
        d = get_document(p, ident, write=True, lock=True)
        done = DocumentVersion.objects.filter(organization=p.organization, upload_key=scoped).defer('content').select_related('uploaded_by').first()
        if done:
            if done.document_id != d.id: s.fail('IDEMPOTENCY_CONFLICT', '같은 키로 다른 문서에 올린 기록이 있습니다.', 409)
            return version_data(done), 200
        return _store(p, d, upload_file, note, scoped, request_id), 201


def _store(p, d, upload_file, note, scoped, request_id):
    """The next version of a document this person may write, inside the transaction of the caller."""
    if upload_file is None: s.fail('FILE_REQUIRED', '파일을 선택하십시오.')
    from .policies import values
    given = values(p.organization, 'attachment')  # C-19
    limit = given['size'] * 1024 * 1024
    if upload_file.size > limit: s.fail('FILE_TOO_LARGE', f"파일은 {given['size']}MB 이하입니다.", 413)
    if d.status != 'ACTIVE': s.fail('INVALID_STATE', '보관된 문서에는 올릴 수 없습니다. 먼저 사용으로 바꾸십시오.', 409)
    content = upload_file.read(limit + 1)
    if not content: s.fail('FILE_REQUIRED', '빈 파일은 올릴 수 없습니다.')
    if len(content) > limit: s.fail('FILE_TOO_LARGE', f"파일은 {given['size']}MB 이하입니다.", 413)
    name = clean_name(upload_file.name)
    check_type(name, content[:4096], given['types'])
    if note is not None and (not isinstance(note, str) or len(note) > 500): s.fail('INVALID_NOTE', '메모는 500자 이내입니다.')
    number = (d.versions.order_by('-number').values_list('number', flat=True).first() or 0) + 1
    v = DocumentVersion.objects.create(organization=p.organization, document=d, number=number, filename=name, content_type=detect(name, content[:4096]),
                                       size=len(content), sha256=hashlib.sha256(content).hexdigest(), content=content, note=(note or '').strip(),
                                       uploaded_by=p, upload_key=scoped)
    d.current = v
    s.bump(d); d.save()
    s.record(p, d, 'DOCUMENT_VERSION_UPLOADED', request_id, after={'version': number, 'filename': name, 'size': v.size, 'sha256': v.sha256})
    return version_data(v)


def limits(organization):
    """What a file has to be, said before it is chosen (C-19, G-52)."""
    from .policies import values
    given = values(organization, 'attachment')
    kinds = '문서·그림·압축 파일' if given['types'] == 'DOCS' else '실행 파일을 뺀 모든 형식'
    text = f"파일당 {given['size']}MB 이하 · {kinds}" + (f" · 한 건에 {given['count']}개까지" if given['count'] else '')
    return dict(size=given['size'] * 1024 * 1024, count=given['count'], text=text)


def attach(p, kind, ident, upload_file, folder_id, key, request_id, registering=False):
    """One file on a record: a new document with the file as its first version, linked to the record (G-52, ADR-115). With a folder of
    the document box the document lies there and follows the rights of that folder."""
    if kind not in DOCUMENT_LINK_KINDS: s.fail('INVALID_KIND', '연결 대상 종류를 확인하십시오.')
    if folder_id and not staff(p): s.fail('FORBIDDEN', '문서함에는 서비스 담당자가 등록합니다.', 403)
    if not isinstance(key, str) or not 8 <= len(key) <= 100: s.fail('IDEMPOTENCY_KEY_REQUIRED', 'Idempotency-Key 헤더가 필요합니다.', 400)
    if upload_file is None: s.fail('FILE_REQUIRED', '파일을 선택하십시오.')
    scoped = hashlib.sha256(f'{p.id}:{key}'.encode()).hexdigest()
    with transaction.atomic():
        obj = _target(p, kind, ident)
        done = DocumentVersion.objects.filter(organization=p.organization, upload_key=scoped).defer('content').select_related('uploaded_by').first()
        if done: return version_data(done), 200
        record_files.check(p, kind, obj, registering)
        title = clean_name(upload_file.name)
        if folder_id: d = document_query(p, True).get(id=create(p, {'folder_id': folder_id, 'title': title}, request_id, None)[0]['id'])
        else:
            d = Document.objects.create(organization=p.organization, number=numbers.new(p.organization, 'DOC'), folder=record_files.folder(p), title=title, created_by=p)
            s.record(p, d, 'DOCUMENT_CREATED', request_id, after={'number': d.number, 'record': _label(kind, obj)})
        _connect(p, d, kind, obj)
        s.record(p, d, 'DOCUMENT_LINKED', request_id, after={'kind': kind, 'object': _label(kind, obj)})
        return _store(p, d, upload_file, None, scoped, request_id), 201


def content(p, ident, version_id):
    d = get_document(p, ident)
    v = d.versions.filter(id=s.identifier(version_id)).first()
    if not v: s.fail('NOT_FOUND', '문서 버전을 찾을 수 없습니다.', 404)
    return d, v
