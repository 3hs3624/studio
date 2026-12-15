"""Web document box pages (ADR-029)."""
from django.contrib.auth.decorators import login_required

from . import documents as docs, services as s
from .models import Group
from .sam_views import _render


@login_required
def home(request):
    def build(c, p):
        folder = request.GET.get('folder', '')[:40]
        q = request.GET.get('q', '')[:100]
        archived = request.GET.get('status') == 'ARCHIVED'
        qs = docs.document_query(p).filter(status='ARCHIVED' if archived else 'ACTIVE')
        if folder:
            try: qs = qs.filter(folder_id=s.identifier(folder))
            except s.BusinessError: qs = qs.none()
        if q: qs = qs.filter(title__icontains=q)
        c.update(folders=[docs.folder_data(f) for f in docs.folders(p).select_related('group').order_by('name')],
                 writable=[docs.folder_data(f) for f in docs.folders(p, True).select_related('group').order_by('name')],
                 documents=[docs.document_data(p, d) for d in qs.order_by('-updated_at')[:200]], folder=folder, q=q, archived=archived,
                 can_manage_folders=docs.folder_manager(p),
                 groups=Group.objects.filter(organization=p.organization, active=True).order_by('name') if docs.folder_manager(p) else [])
    return _render(request, 'documents.html', build)


@login_required
def detail(request, id):
    def build(c, p):
        d = docs.get_document(p, id)
        data = docs.document_data(p, d, True)
        text = None
        if d.current_id and d.current.content_type == 'text/plain':
            raw = bytes(d.current.content[:200000])
            text = raw.decode('utf-8', 'replace') + ('\n…(이하 생략, 내려받아 확인)' if d.current.size > 200000 else '')
        c.update(doc=data, preview_text=text, link_kinds=docs.KIND_LABELS.items(),
                 move_folders=[docs.folder_data(f) for f in docs.folders(p, True).order_by('name')] if data['can_write'] else [])
    return _render(request, 'document.html', build)
