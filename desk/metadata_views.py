"""Console pages for the metadata catalog: Database Configuration objects, Domains and System Properties (ADR-011)."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render

from . import services as s, metadata
from .views import context


def _render(request, template, build):
    try:
        c = context(request)
        from .permissions import require
        require(c['actor'], 'config.manage')
        result = build(c, c['actor'])
        return result if isinstance(result, HttpResponse) else render(request, 'desk/' + template, c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def domains(request, code=None):
    def build(c, p):
        rows = metadata.domains(p.organization)
        c.update(domains=rows, domain=metadata.domain_data(metadata.get_domain(p.organization, code)) if code else None,
                 domain_users=[] if not code else [dict(object=a.object.key, attribute=a.key) for a in
                                                   metadata.get_domain(p.organization, code).attributes.select_related('object').filter(active=True)])
    return _render(request, 'domains.html', build)


@login_required
def system_properties(request):
    def build(c, p):
        c.update(properties=metadata.properties(p.organization), deployment=metadata.deployment_settings())
    return _render(request, 'system-properties.html', build)
