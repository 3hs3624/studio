"""Endpoints for two-way ChatOps (COL-01, ADR-052)."""
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import services as s, chatops as cx
from .api import endpoint, command, error, query
from .inbound import guarded


@csrf_exempt
@guarded('CHATOPS', 'connector_id')
def receive(request, connector_id):
    """Machine endpoint: Slack slash commands and Teams outgoing webhooks. Never cookie-authenticated."""
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        if len(request.body) > 64 * 1024: s.fail('PAYLOAD_TOO_LARGE', '요청 본문이 너무 큽니다.', 413)
        result, status = cx.receive(connector_id, request.headers, request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError, UnicodeDecodeError):
        return error(request, 'INVALID_PAYLOAD', '요청 본문을 확인하십시오.', 400)


@endpoint(['GET', 'POST'])
def connectors(request, id=None):
    if request.method == 'POST': return command(request, 'cx_save', str(id) if id else None)
    cx._require(request.actor)
    query(request, [])
    from .models import ChatOpsConnector
    return {'items': [cx.connector_data(c) for c in ChatOpsConnector.objects.filter(organization=request.actor.organization).order_by('kind')]}


@endpoint(['GET'])
def links(request):
    query(request, [])
    return {'items': [cx.link_data(link) for link in cx.links(request.actor)[:200]]}


@endpoint(['POST'])
def revoke(request, id):
    return command(request, 'cx_revoke', str(id))
