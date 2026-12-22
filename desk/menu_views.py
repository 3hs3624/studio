"""할 일 pages and the console menu layout editor (ADR-062)."""
from django.contrib.auth.decorators import login_required

from . import menu_layout as ml, my_work, services as s
from .api import command, endpoint, query
from .sam_views import _render


@login_required
def tasks(request, name):
    return _render(request, 'my-work.html', lambda c, p: c.update(my_work.page(p, name, request.GET.dict())))


@endpoint(['GET', 'POST'])
def api(request, area):
    if request.method == 'POST': return command(request, 'nav_save', area)
    ml.require(request.actor)
    query(request, [])
    if area not in ml.AREAS: s.fail('NOT_FOUND', '메뉴 영역을 찾을 수 없습니다.', 404)
    return ml.data(request.actor.organization, area)


@login_required
def layout(request, area='SERVICE'):
    def build(c, p):
        ml.require(p)
        if area not in ml.AREAS: s.fail('NOT_FOUND', '메뉴 영역을 찾을 수 없습니다.', 404)
        current = ml.data(p.organization, area)
        items = [dict(key=key, label=value[0]) for key, value in ml.ITEMS.items()]
        c.update(layout=current, layout_area=area, layout_areas=list(ml.AREAS.items()),
                 layout_data=dict(groups=current['groups'], items=items, defaults=ml.default_groups(area)))
    return _render(request, 'menu-layout.html', build)
