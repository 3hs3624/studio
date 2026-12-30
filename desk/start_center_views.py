"""Start center designer: console page and API (ADR-040)."""
import json

from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import start_centers as sc, services as s
from .models import ObjectList, ReportDefinition, StartCenter
from .sam_views import _render


@endpoint(['GET', 'POST', 'PATCH'])
def api(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'sc_create')
    if request.method == 'PATCH' and id is not None: return command(request, 'sc_update', str(id))
    if request.method != 'GET': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    sc.require(request.actor)
    query(request, [])
    org = request.actor.organization
    if id is None: return {'items': [sc.center_data(c) for c in StartCenter.objects.filter(organization=org).order_by('priority', 'code')]}
    c = StartCenter.objects.filter(organization=org, id=id).first()
    if not c: s.fail('NOT_FOUND', '시작 센터를 찾을 수 없습니다.', 404)
    return sc.center_data(c)


@login_required
def page(request, id=None):
    def build(c, p):
        from .models import RoleDefinition
        from .permissions import BUILTIN
        from .templatetags.desk_tags import role_label
        sc.require(p)
        org = p.organization
        selected = StartCenter.objects.filter(organization=org, id=id).first() if id else None
        if id and not selected: s.fail('NOT_FOUND', '시작 센터를 찾을 수 없습니다.', 404)
        roles = [dict(key=k, name=role_label(k)) for k in BUILTIN] + [dict(key=str(r.id), name=r.name) for r in RoleDefinition.objects.filter(organization=org, active=True).order_by('name')]
        centers = [dict(sc.center_data(x), area_label=sc.AREA_LABELS[sc.area_of(x)], hidden=sum(1 for item in x.portlets if item.get('hidden'))) for x in StartCenter.objects.filter(organization=org).order_by('priority', 'code')]
        c.update(centers=centers, area_choices=list(sc.AREA_LABELS.items()), system_metrics=[(k, v[0]) for k, v in sc.SYSTEM_METRICS.items()],
                 actions_json=json.dumps(selected.actions or [] if selected else [], ensure_ascii=False, indent=2),
                 selected=sc.center_data(selected) if selected else None,
                 portlets_json=json.dumps(selected.portlets if selected else [{'type': 'INBOX'}], ensure_ascii=False, indent=2),
                 roles_json=json.dumps(selected.roles if selected else ['EVERYONE']),
                 designer_data=dict(roles=roles, areas=[dict(key=k, label=v) for k, v in sc.AREA_LABELS.items()],
                                    metrics=[dict(key=k, label=v[0]) for k, v in sc.SYSTEM_METRICS.items()],
                                    reports=[dict(code=r.code, name=r.name) for r in ReportDefinition.objects.filter(organization=org, active=True).order_by('code')],
                                    lists=[dict(object=l.object_key, code=l.code, name=l.name) for l in ObjectList.objects.filter(organization=org, active=True).order_by('object_key', 'code')]),
                 role_choices=roles, lists=ObjectList.objects.filter(organization=org, active=True).order_by('object_key', 'code'),
                 preview=sc.render(p, selected) if selected else None)
        if c['preview'] and any(x['type'] == 'INBOX' for x in c['preview']):
            from .dashboard_tasks import dashboard
            c.update(dashboard(p, request))
    return _render(request, 'start-centers.html', build)
