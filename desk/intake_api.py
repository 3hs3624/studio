"""Intake channel management API and the machine endpoints that receive mail and events (ADR-023)."""
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .api import endpoint, command, query, error, body
from . import services as s, intake
from .inbound import bearer, guarded


def _with_token(request, op, target=None):
    data = body(request)
    result, status = s.execute(request.actor, op, data, request.headers.get('Idempotency-Key'), request.request_id, target)
    # The token is issued after the idempotent response is stored, so a replay never returns it.
    token = intake.issue_token(request.actor, result['id'])
    return JsonResponse({**result, 'token': token, 'issued': True} if token else result, status=status)


@endpoint(['GET', 'POST'])
def channels(request):
    if request.method == 'POST': return _with_token(request, 'in_create')
    intake._require(request.actor)
    query(request, [])
    from .models import IntakeChannel
    rows = IntakeChannel.objects.filter(organization=request.actor.organization).select_related('run_as').order_by('code')
    return {'items': [intake.channel_data(c) for c in rows]}


@endpoint(['GET', 'POST'])
def channel(request, id):
    if request.method == 'POST': return _with_token(request, 'in_update', id)
    intake._require(request.actor)
    return intake.channel_data(intake.get_channel(request.actor, id))


@endpoint(['GET'])
def messages(request, id):
    intake._require(request.actor)
    query(request, [])
    c = intake.get_channel(request.actor, id)
    return {'items': [intake.message_data(m) for m in c.messages.select_related('ticket').order_by('-created_at')[:100]]}


# Machine endpoints: channel bearer token only, never cookie authentication.
@csrf_exempt
@guarded('INTAKE', 'channel_id')
def receive(request, channel_id, kind):
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        if kind not in ('email', 'event'): s.fail('NOT_FOUND', '접수 경로를 찾을 수 없습니다.', 404)
        token = bearer(request)
        # Normalized channels take application/json; adapter channels take the vendor's raw body (JSON or mail text).
        result, status = intake.receive(channel_id, kind.upper(), token, request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError):
        return error(request, 'INVALID_PAYLOAD', 'JSON 입력을 확인하십시오.', 400)


@endpoint(['GET', 'POST'])
def groupware(request):
    """Groupware approval connector (ADR-026): settings and recent mirrored approvals."""
    from . import groupware as gw
    from .models import GroupwareApproval, GroupwareConnector
    if request.method == 'POST': return command(request, 'gw_save')
    gw._require(request.actor)
    query(request, [])
    c = GroupwareConnector.objects.filter(organization=request.actor.organization).first()
    rows = GroupwareApproval.objects.filter(organization=request.actor.organization).select_related('approver', 'ticket', 'change').order_by('-updated_at')[:100]
    return {'connector': gw.connector_data(c) if c else None, 'approvals': [gw.approval_data(a) for a in rows]}


@csrf_exempt
@guarded('GROUPWARE', 'connector_id')
def groupware_decision(request, connector_id):
    """Machine endpoint: the groupware posts a signed approval decision. Never cookie-authenticated."""
    from . import groupware as gw
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        result, status = gw.receive(connector_id, request.headers, request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError):
        return error(request, 'INVALID_PAYLOAD', 'JSON 입력을 확인하십시오.', 400)


@endpoint(['GET', 'POST'])
def pipelines(request, id=None):
    """Deployment pipelines (ADR-027): registration and recent runs. Credentials are never returned."""
    from . import pipelines as pl
    from .models import PipelineConnector, PipelineRun
    if request.method == 'POST': return command(request, 'pl_save', id)
    pl._require(request.actor)
    query(request, [])
    org = request.actor.organization
    runs = PipelineRun.objects.filter(organization=org).select_related('connector', 'work_order', 'requested_by').order_by('-created_at')[:100]
    return {'items': [pl.connector_data(c) for c in PipelineConnector.objects.filter(organization=org).order_by('code')],
            'runs': [pl.run_data(r) for r in runs]}


@csrf_exempt
@guarded('PIPELINE', 'connector_id')
def pipeline_event(request, connector_id):
    """Machine endpoint: Jenkins / GitHub status callbacks, signature-verified. Never cookie-authenticated."""
    from . import pipelines as pl
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        result, status = pl.receive(connector_id, request.headers, request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError):
        return error(request, 'INVALID_PAYLOAD', 'JSON 입력을 확인하십시오.', 400)
