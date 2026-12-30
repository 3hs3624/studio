"""Web document box API (ADR-029): folders, documents, versions (multipart upload), content and links."""
from urllib.parse import quote

from django.http import HttpResponse

from .api import endpoint, command, query
from . import services as s, documents as docs
from .models import DocumentFolder


@endpoint(['GET', 'POST'])
def folders(request, id=None):
    if request.method == 'POST': return command(request, 'doc_folder', id)
    query(request, [])
    return {'items': [docs.folder_data(f) for f in docs.folders(request.actor).select_related('group').order_by('name')]}


@endpoint(['GET', 'POST'])
def documents(request):
    if request.method == 'POST': return command(request, 'doc_create')
    params = query(request, ['folder', 'q', 'status'])
    qs = docs.document_query(request.actor).filter(status=params.get('status', 'ACTIVE'))
    if params.get('folder'): qs = qs.filter(folder_id=s.identifier(params['folder']))
    if params.get('q'): qs = qs.filter(title__icontains=params['q'][:100])
    return {'items': [docs.document_data(request.actor, d) for d in qs.order_by('-updated_at')[:200]]}


@endpoint(['GET', 'POST'])
def document(request, id):
    if request.method == 'POST': return command(request, 'doc_update', id)
    query(request, [])
    return docs.document_data(request.actor, docs.get_document(request.actor, id), True)


@endpoint(['POST'])
def links(request, id):
    return command(request, 'doc_link', id)


@endpoint(['POST'])
def versions(request, id):
    """multipart/form-data: file, note. Session (CSRF) authenticated; Idempotency-Key header required."""
    if not request.content_type.startswith('multipart/form-data'): s.fail('INVALID_CONTENT_TYPE', 'multipart/form-data 형식이 필요합니다.', 400)
    from django.http import JsonResponse
    result, status = docs.upload(request.actor, id, request.FILES.get('file'), request.POST.get('note'),
                                 request.headers.get('Idempotency-Key'), getattr(request, 'request_id', None))
    return JsonResponse(result, status=status)


@endpoint(['POST'])
def attach(request):
    """multipart/form-data: file, folder_id, kind, object_id. A file put on a record from the screen of the record."""
    if not request.content_type.startswith('multipart/form-data'): s.fail('INVALID_CONTENT_TYPE', 'multipart/form-data 형식이 필요합니다.', 400)
    from django.http import JsonResponse
    given = request.POST
    result, status = docs.attach(request.actor, given.get('kind'), given.get('object_id'), request.FILES.get('file'), given.get('folder_id'),
                                 request.headers.get('Idempotency-Key'), getattr(request, 'request_id', None), given.get('registering') == '1')
    return JsonResponse(result, status=status)


@endpoint(['GET'])
def content(request, id, version_id):
    params = query(request, ['download'])
    d, v = docs.content(request.actor, id, version_id)
    inline = docs.viewable(v.content_type) and params.get('download') != '1'
    response = HttpResponse(bytes(v.content), content_type=(v.content_type + '; charset=utf-8') if v.content_type == 'text/plain'
                            else v.content_type if inline else 'application/octet-stream')
    response['Content-Disposition'] = f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(v.filename)}"
    response['X-Content-Type-Options'] = 'nosniff'
    # Served content never runs script or loads anything, even when opened directly. Browsers refuse their PDF
    # viewer inside a sandboxed document, so PDFs get every restriction except the sandbox (PDF is not HTML).
    response['Content-Security-Policy'] = ("default-src 'none'; frame-ancestors 'none'" if v.content_type == 'application/pdf' and inline
                                           else "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
    response['Cache-Control'] = 'private, no-store'
    return response
