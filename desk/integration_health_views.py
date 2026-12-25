"""Integration operations console: page and API (ADR-033)."""
from django.contrib.auth.decorators import login_required
from django.utils.dateparse import parse_datetime

from .api import endpoint, command, query
from . import integration_health as health
from .sam_views import _render


def _jsonable(rows):
    return [{k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in r.items()} for r in rows]


@endpoint(['GET', 'POST'])
def api(request, kind=None):
    if request.method == 'POST':
        return command(request, {'retry': 'ih_retry'}.get(kind, 'ih_invalid'))
    query(request, [])
    rows = health.overview(request.actor)
    return {'summary': health.summary(rows), 'connections': _jsonable(rows), 'failures': _jsonable(health.failures(request.actor))}


def _job_state(job):
    if not job['active']: return '중지'
    if job['running']: return '실행 중'
    return {'': '실행 전', None: '실행 전', 'ERROR': '실패'}.get(job['last_status'], '정상')


@login_required
def page(request):
    from .scheduler import operator as platform_operator, overview

    def build(c, p):
        rows = health.overview(p)
        c.update(connections=rows, summary=[dict(key=k, label=label, count=health.summary(rows)[k]) for k, label in health.STATES.items()],
                 failures=health.failures(p), jobs=[dict(x, success=parse_datetime(x['last_success_at'] or ''), next=parse_datetime(x['next_run_at'] or ''), state=_job_state(x)) for x in overview()['jobs']],
                 can_schedule=platform_operator(p))
    return _render(request, 'integration-health.html', build)
