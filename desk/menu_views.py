"""할 일 pages and the console menu layout editor (ADR-062)."""
from django.contrib.auth.decorators import login_required

from . import menu_layout as ml, metadata, my_work, services as s
from .api import command, endpoint, query
from .menu_icons import ICONS, ITEM_ICONS
from .models import SystemProperty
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
        items = [dict(key=key, label=value[0], icon=ITEM_ICONS[key]) for key, value in ml.ITEMS.items()]
        c.update(home_link=metadata.prop(p.organization, 'nav.home_link'),
                 home_link_version=SystemProperty.objects.filter(organization=p.organization, key='nav.home_link').values_list('row_version', flat=True).first() or 0)
        c.update(layout=current, layout_area=area, layout_areas=list(ml.AREAS.items()),
                 layout_data=dict(groups=current['groups'], items=items, defaults=ml.default_groups(area),
                                  icons=[dict(key=key, label=label, path=path) for key, (label, path) in ICONS.items()]))
    return _render(request, 'menu-layout.html', build)
