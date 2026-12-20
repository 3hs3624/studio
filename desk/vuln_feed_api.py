"""Endpoints for vulnerability scanner feeds (SEC-01, ADR-053)."""
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import services as s, vuln_feeds as vf
from .api import endpoint, command, error, query
from .inbound import bearer, guarded


@csrf_exempt
@guarded('VULN_FEED', 'feed_id')
def receive(request, feed_id):
    """Machine endpoint: a scanner posts its report with the feed's bearer token. Never cookie-authenticated."""
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        result, status = vf.receive(feed_id, bearer(request), request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError, UnicodeDecodeError):
        return error(request, 'INVALID_PAYLOAD', 'JSON 보고서를 확인하십시오.', 400)


def _with_token(request, target=None):
    from .api import body
    result, status = s.execute(request.actor, 'vf_save', body(request), request.headers.get('Idempotency-Key'), request.request_id, target)
    # The token is issued after the idempotent response is stored, so a replay never returns it.
    token = vf.issue_token(request.actor, result['id'])
    return JsonResponse({**result, 'token': token, 'issued': True} if token else result, status=status)


@endpoint(['GET', 'POST'])
def feeds(request, id=None):
    if request.method == 'POST': return _with_token(request, str(id) if id else None)
    vf._require(request.actor)
    query(request, [])
    from .models import VulnFeed
    return {'items': [vf.feed_data(f) for f in VulnFeed.objects.filter(organization=request.actor.organization).select_related('run_as__profile', 'owner__profile').order_by('code')],
            'summary': vf.summary(request.actor)}


@endpoint(['GET'])
def findings(request):
    params = query(request, ['feed'])
    return {'items': [vf.finding_data(x) for x in vf.findings(request.actor, params.get('feed'))]}
