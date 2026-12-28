"""The search box at the top of every page (ADR-095): one number or part of a title, over the records the reader may open."""
from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from . import app_runtime, list_view, services as s
from .process_lists import stage_name

PLACES = [('INCIDENT', '장애'), ('SERVICE_REQUEST', '서비스 요청'), ('PROBLEM', '문제'), ('CHANGE', '변경'), ('RELEASE', '릴리스'), ('WORK_ORDER', '작업지시'), ('KNOWLEDGE', '지식')]
SHOWN = 10


def found(person, q):
    """[(kind, rows, whether there are more)] by kind of record; a kind the reader has no list of is left out."""
    out = []
    for key, label in PLACES:
        sc = app_runtime.screen(key)
        rows = []
        for mode in [m for m in ('work', 'portal') if m in (sc.get('modes') or {})] or [None]:  # the wider list first
            view = sc['modes'][mode] if mode else sc
            try:
                app_runtime.app_for(person, key)
                rows = list(view['query'](person).filter(sc['search'](q)).order_by('-created_at', '-id')[:SHOWN + 1])
            except s.BusinessError: continue
            base = view.get('base') or sc['base']
            if rows: break
        if rows: out.append(dict(label=label, more=len(rows) > SHOWN, rows=[_row(key, base, x) for x in rows[:SHOWN]]))
    return out


def _row(key, base, record):
    from .secret_incidents import title
    return dict(url=f'{base}/{record.id}', number=record.number, title=title(record) if key in ('INCIDENT', 'SERVICE_REQUEST') else getattr(record, 'title', None) or getattr(record, 'name', ''),
                stage=stage_name(key, record) if key != 'KNOWLEDGE' else record.get_status_display() if hasattr(record, 'get_status_display') else '', tone=list_view.tone(key, record.status))


@login_required
def page(request):
    from .views import context
    c = context(request)
    q = request.GET.get('q', '').strip()[:200]
    c.update(search_q=q, groups=found(c['actor'], q) if q else [], shown=SHOWN)
    return render(request, 'desk/search.html', c)
