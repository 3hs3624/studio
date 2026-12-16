"""Scheduled job console and API (ADR-037). Platform operators only."""
from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import scheduler, services as s
from .sam_views import _render


@endpoint(['GET', 'PATCH'])
def api(request, code=None):
    if request.method == 'PATCH':
        if code is None: s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        return command(request, 'sj_update', code)
    scheduler.require(request.actor)
    query(request, [])
    if code is None: return scheduler.overview()
    job = scheduler._job(code, lock=False)
    return {**scheduler.job_data(job), 'history': scheduler.history(code)}


@endpoint(['POST'])
def run(request, code):
    return command(request, 'sj_run', code)


@login_required
def page(request):
    def build(c, p):
        scheduler.require(p)
        data = scheduler.overview()
        for job in data['jobs']:
            job['history'] = scheduler.history(job['code'], 10)
        c.update(**data)
    return _render(request, 'scheduler.html', build)
