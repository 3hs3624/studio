"""Console pages for the metadata catalog: Database Configuration objects, Domains and System Properties (ADR-011)."""
import json

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import render

from . import code_rules, downloads, services as s, metadata
from .views import context


def _config_manager(actor):
    from .permissions import require
    require(actor, 'config.manage')


def _render(request, template, build, access=_config_manager):
    try:
        c = context(request)
        access(c['actor'])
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
        editing = c['domain'] if c['domain'] and c['domain']['type'] in ('NUMERIC', 'TABLE') else None
        import json
        c.update(editing=editing, definition_json=json.dumps(editing['definition'], ensure_ascii=False, indent=2) if editing else
                 '{"values": [{"value": "8", "label": "8 GB"}], "ranges": [{"min": "0", "max": "100", "step": "1"}]}')
    return _render(request, 'domains.html', build)


def _property_row(r):
    shown = lambda v: ('사용' if v else '사용 안 함') if r['type'] == 'boolean' else f"역할 {len(v.split(','))}개" if r['type'] == 'role_minimums' and v else v
    raw = lambda v: str(v).lower() if r['type'] == 'boolean' else str(v)
    data = {k: 'text' if (k, r[k]) == ('type', 'role_minimums') else r[k] for k in ('label', 'type', 'minimum', 'maximum', 'description', 'customized')}
    return dict(r, shown=shown(r['value']), default_shown=shown(r['default']), data=json.dumps(dict(data, now=raw(r['value']), default=raw(r['default'])), ensure_ascii=False))


@login_required
def system_properties(request):
    def build(c, p):
        rows = metadata.properties(p.organization)
        c.update(properties=[_property_row(r) for r in rows if not r['type'].startswith('code_')], code_rules=code_rules.settings_rows(rows),
                 code_terms=next(r for r in rows if r['type'] == 'code_terms'), deployment=metadata.deployment_settings())
    return _render(request, 'system-properties.html', build)


# ---- Operating policies (ADR-071) ----

def _dated(row):
    from django.utils.dateparse import parse_datetime
    return {**row, **{k: parse_datetime(v) for k, v in row.items() if k.endswith('_at') and v}}


def _csv_rows(content):
    import csv, io
    return max(0, sum(1 for _ in csv.reader(io.StringIO(content.decode('utf-8-sig'), newline=''))) - 1)


def _policy_page(request, template, build, name, key=None):
    from . import policies as policy
    def page(c, p):
        if request.GET.get('format') == 'csv':
            content = policy.export(p, key)
            downloads.record(p, 'POLICY', f'정책 설정 {key or "전체"}', _csv_rows(content), request)
            response = HttpResponse(content, content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="{name}.csv"'
            return response
        build(c, p, policy)
    return _render(request, template, page, access=policy.require_reader)


@login_required
def policies(request):
    def build(c, p, policy):
        rows, area, control = policy.listing(p), request.GET.get('area', ''), request.GET.get('control', '')
        c.update(areas=list(dict.fromkeys(r['area'] for r in rows)), controls=policy.CONTROLS, area=area, control=control,
                 rows=[_dated(r) for r in rows if area in ('', r['area']) and control in ('', r['control'])])
    return _policy_page(request, 'policies.html', build, 'policies')


@login_required
def policy(request, key):
    def build(c, p, policy):
        found = policy.detail(p, key)
        c.update(policy=dict(found, history=[_dated(r) for r in found['history']], waiting=_dated(found['waiting']) if found['waiting'] else None))
    return _policy_page(request, 'policy.html', build, f'policy-{key}', key)


# ---- Approved deviations from the standard (ADR-101) ----

def _exception_form(p, request, row=None):
    """What the form starts with: an earlier draft, or what the refused setting says (policy and values, or deviations)."""
    from . import lookups, standard_exceptions as exceptions
    from .policies import POLICIES, _now, _range, target
    given = request.GET
    now = exceptions.data(row, True) if row else {}
    key = row.policy_key if row else given.get('policy', '')
    form = dict(id=now.get('id', ''), row_version=now.get('row_version'), kind=now.get('kind') or ('SET' if key or given.get('covers') else 'DEV'), grade=now.get('grade') or 'MAJOR', standards=', '.join(now.get('standards') or [x for x in given.get('standards', '').split(',') if x]),
                texts=[dict(name=name, label=label, limit=limit, value=now.get(name, ''), rows=2) for name, (label, limit) in exceptions.TEXTS.items()], environments=row.environments if row else [exceptions.environment()],
                starts_on=now.get('starts_on') or timezone.localdate().isoformat(), expires_on=now.get('expires_on', ''), urgent=now.get('urgent', False), change=(now.get('change') or {}).get('number', ''), covers='\n'.join(now.get('covers') or given.getlist('covers')),
                people=lookups.options(p, 'person', [row.responsible if row else p]), policy=None)
    if key in POLICIES:
        d = POLICIES[key]
        try: wanted = row.policy_values if row else {**_now(target(p, key) or p.organization, key), **json.loads(given.get('values') or '{}')}
        except (ValueError, TypeError): wanted = _now(p.organization, key)
        form['policy'] = dict(key=key, no=d['no'], label=d['label'], range=_range(d), fields=[dict(name=n, label=f['label'], unit=f.get('unit', ''), minimum=f.get('min'), maximum=f.get('max'), value=wanted.get(n), options=[dict(value=k, label=v) for k, v in f['options'].items()] if 'options' in f else None) for n, f in d['fields'].items()])
        form['standards'] = form['standards'] or d['no']
        texts = {t['name']: t for t in form['texts']}
        if not row: texts['standard_text']['value'] = f"{d['label']}: {_range(d)}"
    if not row and given.get('text'): next(t for t in form['texts'] if t['name'] == 'applied_text')['value'] = given['text'][:2000]
    form['environment_choices'] = [dict(value=k, label=v) for k, v in exceptions.ENVIRONMENTS.items() if k != 'unspecified' or exceptions.environment() == k or k in form['environments']]
    form['kinds'], form['grades'] = list(exceptions.KINDS.items()), list(exceptions.GRADES.items())
    return form


@login_required
def standard_exceptions(request):
    from . import standard_exceptions as exceptions
    from .lookups import words
    def build(c, p):
        stage, kind, text, tab = (request.GET.get(k, '') for k in ('stage', 'kind', 'q', 'tab'))
        rows = exceptions.visible(p).select_related('created_by', 'responsible', 'tenant', 'change').prefetch_related('documents').order_by('-created_at', '-id')
        open_, late = rows.exclude(status='CLOSED').count(), rows.filter(status__in=exceptions.IN_USE, expires_on__lt=timezone.localdate()).count()
        if stage == 'late': rows = rows.filter(status__in=exceptions.IN_USE, expires_on__lt=timezone.localdate())
        elif stage in exceptions.LABELS: rows = rows.filter(status=stage)
        elif stage != 'all': rows = rows.exclude(status='CLOSED')
        if kind in exceptions.KINDS: rows = rows.filter(kind=kind)
        rows = words(rows, text, 'number', 'standards', 'applied_text', 'scope', 'created_by__profile__full_name', 'created_by__user__username')
        if request.GET.get('format') == 'csv':
            content = exceptions.export(rows)
            downloads.record(p, 'STD_EXCEPTION', '표준 예외 대장', _csv_rows(content), request)
            response = HttpResponse(content, content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="{downloads.file_name("standard-exceptions", "csv")}"'
            return response
        page = Paginator(rows, 25).get_page(request.GET.get('page'))
        shown = request.GET.copy()
        for name in ('page', 'format'): shown.pop(name, None)
        c.update(rows=[exceptions.data(row) for row in page], page=page, stage=stage, kind=kind, text=text, tab=tab, kept=shown.urlencode(), statuses=exceptions.LABELS, kinds=exceptions.KINDS, open_count=open_, late_count=late, can_ask=exceptions.may_ask(p),
                 form=_exception_form(p, request) if exceptions.may_ask(p) else None, opened='new' in request.GET, differences=differences(p) if tab == 'differences' else None)
    def differences(p):
        from .standard_checks import listing
        return listing(p.organization)
    return _render(request, 'standard-exceptions.html', build, access=exceptions.require_reader)


@login_required
def standard_exception(request, id):
    from . import standard_exceptions as exceptions
    def build(c, p):
        if not c['console_mode'] and exceptions.may_open(p):
            from django.shortcuts import redirect
            return redirect(f'/console/standard-exceptions/{id}')
        found = exceptions.detail(p, str(id))
        c.update(x=dict(found, history=[_dated(r) for r in found['history']]), kinds=list(exceptions.DOCUMENTS.items()), today=timezone.localdate().isoformat(), form=_exception_form(p, request, exceptions.find(p, str(id))) if found['can']['edit'] else None)
    return _render(request, 'standard-exception.html', build, access=lambda p: None)


# ---- Settings changes that wait for an approval (ADR-085) ----

@login_required
def setting_changes(request):
    from . import setting_changes as changes
    def build(c, p):
        status, family = request.GET.get('status', 'open'), request.GET.get('family', '')
        rows = changes.visible(p)
        if status == 'open': rows = rows.filter(status__in=changes.OPEN)
        elif status in changes.LABELS: rows = rows.filter(status=status)
        if family: rows = rows.filter(operation__in=[op for op, (name, _, _) in changes.OPS.items() if name == family])
        page = Paginator(rows, 25).get_page(request.GET.get('page'))
        c.update(rows=[_dated(changes.data(row)) for row in page], page=page, status=status, family=family, statuses=changes.LABELS, families=list(dict.fromkeys(name for name, _, _ in changes.OPS.values())))
    return _render(request, 'setting-changes.html', build, access=changes.require_reader)


@login_required
def setting_change(request, id):
    from . import setting_changes as changes
    def build(c, p): c.update(change=_dated(changes.detail(p, str(id))))
    return _render(request, 'setting-change.html', build, access=changes.require_reader)


# ---- Application Designer (console) and application runtime (engine P3, ADR-013) ----

@login_required
def app_designer(request, code=None):
    from . import applications
    from .models import MetaObject
    def build(c, p):
        apps = applications.all_apps(p.organization)
        app = next((a for a in apps if a.code == code), None) if code else None
        if code and not app: s.fail('NOT_FOUND', '앱을 찾을 수 없습니다.', 404)
        import json
        dump = lambda v: json.dumps(v, ensure_ascii=False)
        from . import app_runtime
        generated = bool(app and app.kind == 'SYSTEM' and app_runtime.generated(app.object.key))
        columns, sections = (app.list_columns, app.sections) if app else ([], [])
        if generated:
            sc = app_runtime.screen(app.object.key)
            columns, sections = app_runtime.columns_of(app, sc), app_runtime.sections_of(app, sc)
        dialogs = stale = None
        if generated:
            from . import app_dialogs
            dialogs, stale = app_dialogs.effective(app, app.object.key), app_dialogs.stale(app, app.object.key)
        editor = None
        if app and (app.kind == 'CUSTOM' or generated):  # R1 (ADR-056): visual editor data
            from . import block_layout
            from .models import AuditEvent
            from .applications import MAX_COLUMNS, MAX_SECTIONS
            from .relation_tables import relationship_options
            names = app_runtime.labels(p, app.object.key) if generated else {}
            tabs = app_runtime.screen(app.object.key)['tabs']() if generated else {}
            list_only, detail_only = app_runtime.screen_fields(app.object.key) if generated else ({}, {})
            history = []
            for e in AuditEvent.objects.filter(organization=p.organization, entity_type='MetaApp', entity_id=app.id, action='APPLICATION_SAVED').select_related('actor').order_by('-created_at')[:20]:
                after = e.after_data or {}
                history.append(dict(version=after.get('version'), at=timezone.localtime(e.created_at).strftime('%Y-%m-%d %H:%M'), actor=e.actor.display_name,
                                    reason=after.get('reason') or '', list_columns=after.get('list_columns') or [], sections=after.get('sections') or [],
                                    dialogs=after.get('dialogs') or {}, layout=after.get('layout') or {}))
            from . import count_board
            editor = dict(board=count_board.editor(p, app.object.key) if generated else None, object_key=app.object.key, layout_default=block_layout.DEFAULT, max_width=block_layout.MOST, kind=app.kind, generated=generated, max_columns=MAX_COLUMNS, max_sections=MAX_SECTIONS,
                          attributes=[dict(key=a.key, label=names.get(a.key) or a.label_override or a.label) for a in applications.attributes(app)],
                          list_fields=[dict(key=k, label=v) for k, v in list_only.items()], detail_fields=[dict(key=k, label=v) for k, v in detail_only.items()],
                          related=[dict(key=k, title=v[0]) for k, v in tabs.items()],
                          default_columns=list(app_runtime.screen(app.object.key)['list_columns']) if generated else [],
                          default_sections=list(app_runtime.screen(app.object.key)['sections']) if generated else [],
                          dialog_defaults=app_dialogs.defaults(app.object.key) if generated else None,
                          stage_ends=app_dialogs.stage_ends(p.organization, app.object.key) if generated else None, history=history,
                          relationships=relationship_options(p.organization, app.object.key) if generated else [])
        c.update(editor=editor, apps=apps, app=app, app_json=dict(list_columns=dump(columns), sections=dump(sections), roles=dump(app.roles), layout=dump(app.layout or {}),
                                                   dialogs=json.dumps(app.dialogs or {}, ensure_ascii=False, indent=1)) if app else None,
                 dialogs=dialogs, stale_dialogs=stale,
                 dialog_forms=[(g, label, dialogs[g]) for g, label in (('create', '등록 양식'), ('edit', '수정 양식')) if dialogs and dialogs.get(g)],
                 generated=generated, max_columns=applications.MAX_COLUMNS, max_sections=applications.MAX_SECTIONS, related_keys=app_runtime.related_keys(app.object.key) if generated else [],
                 app_attributes=applications.attributes(app) if app else [],
                 custom_objects=MetaObject.objects.filter(organization=p.organization, kind='CUSTOM', active=True).order_by('key'))
    return _render(request, 'app-designer.html', build)


def _runtime(request, build):
    try:
        c = context(request)
        result = build(c, c['actor'])
        return result if isinstance(result, HttpResponse) else render(request, 'desk/' + c.pop('_template'), c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def app_launcher(request):
    from . import applications
    def build(c, p):
        c.update(apps=applications.visible(p), _template='apps.html')
    return _runtime(request, build)


@login_required
def app_list(request, code):
    from django.shortcuts import redirect
    from . import applications
    def build(c, p):
        app = applications.get_app(p, code)
        if app.kind == 'SYSTEM': return redirect(app.url)
        try: page = int(request.GET.get('page', '1'))
        except ValueError: page = 1
        query = request.GET.get('q', '')[:100]
        c.update(app=app, result=applications.records(p, app, query, page), query=query,
                 can_write=applications.can_open(p, app, write=True), _template='app-list.html')
    return _runtime(request, build)


@login_required
def app_record(request, code, id=None):
    from . import applications
    def build(c, p):
        app = applications.get_app(p, code)
        row, data = applications.record(p, app, id) if id else (None, None)
        hidden, locked = applications.restrictions(p, app, row)
        if row is not None:
            from .statemachine import status_field, custom_rows
            field = status_field(p.organization, app.object.key)
            if field and custom_rows(p.organization, app.object.key): locked = set(locked) | {field['key']}  # changed only through transitions (K3)
        sections, schema = applications.layout(app, data['values'] if data else {}, hidden, locked, p)
        if schema is None: s.fail('ENTITY_UNPUBLISHED', '엔티티를 먼저 게시하십시오.', 409)
        panel = None
        if row is not None:
            from .objects import panel as object_panel
            panel = object_panel(p, app.object.key, row)
            if panel: panel = dict(panel, fields=[], groups=[])  # values are edited in the generated form; keep workflow and actions
            if panel and not panel['binding'] and not panel['actions'] and not panel['transitions']: panel = None
        c.update(app=app, record=data, sections=sections, can_write=applications.can_open(p, app, write=True), object_panel=panel, _template='app-record.html')
    return _runtime(request, build)


@login_required
def packages_console(request):
    """Migration Manager: export the configuration as a package and import one (engine P5, ADR-015)."""
    from . import packages
    from .metadata import PACKAGES
    def build(c, p):
        rows = packages.components(p.organization)
        counts = {}
        for kind, _, obj, _ in rows:
            counts.setdefault(packages._package_of(obj), {}).setdefault(kind, 0)
            counts[packages._package_of(obj)][kind] += 1
        from . import package_releases, standard_packages
        for release in (releases := package_releases.listing(p.organization)):
            for name in ('created_at', 'applied_at'): release[name] = parse_datetime(release[name]) if release[name] else None
        c.update(releases=releases, approval_required=metadata.prop(p.organization, 'package.approval_required'), package_rows=[dict(code=code, name=name, counts=sorted(counts.get(code, {}).items())) for code, name in PACKAGES.items()],
                 component_total=len(rows), standard_rows=standard_packages.overview(p.organization))
    return _render(request, 'packages.html', build)


@login_required
def package_release_console(request, id):
    """Compare, approval and apply of one configuration release (ADR-067)."""
    from . import package_releases
    def build(c, p):
        view = package_releases.detail(p, package_releases.get(p, id))
        for name in ('created_at', 'submitted_at', 'decided_at', 'applied_at'): view[name] = parse_datetime(view[name]) if view[name] else None
        failed = {f['ref'] for f in view['failed']}
        for row in view['rows']: row['failed'] = row['ref'] in failed
        kinds = package_releases.KIND_LABELS
        for f in view['failed']: f['label'] = kinds[f['ref'].partition(':')[0]] + ' ' + f['ref'].partition(':')[2]
        c.update(release=view, changed=[r for r in view['rows'] if r['state'] != 'SAME'],
                 only_here=[kinds[name.partition(':')[0]] + ' ' + name.partition(':')[2] for name in view['only_here']])
    return _render(request, 'package-release.html', build, package_releases.require_reader)


STANDARD_STATUS = dict(NEW='신규', SAME='동일', UPGRADE='업그레이드', CUSTOMIZED='로컬 변경', CONFLICT='충돌', REMOVED='제공 중단')
STANDARD_STATE = dict(NOT_INSTALLED='미설치', UPGRADE_AVAILABLE='업그레이드 가능', CURRENT='최신', NEWER_INSTALLED='설치 버전이 더 높음')


@login_required
def standard_package_console(request, code):
    """Three-way compare of one standard package and its install/upgrade form (ADR-042)."""
    from . import standard_packages
    def build(c, p):
        view = standard_packages.compare(p.organization, code)
        for row in view['rows']: row['label'] = STANDARD_STATUS[row['status']]
        c.update(pkg=view, state_label=STANDARD_STATE[view['state']], status_labels=STANDARD_STATUS,
                 overridable=[r for r in view['rows'] if r['status'] in standard_packages.OVERRIDABLE])
    return _render(request, 'standard-package.html', build)


# ---- generated SYSTEM application screens (ADR-017) ----

@login_required
def system_list(request, key, mode=None, open_only=False):
    from . import app_runtime
    def build(c, p):
        asked = app_runtime.list_view.given(request.GET)
        if request.GET.get('export') == 'xlsx':
            from urllib.parse import quote
            title, count, content = app_runtime.list_export(p, key, asked, mode, open_only)
            downloads.record(p, f'LIST:{key}', title, count, request)
            response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(downloads.file_name(title))}"
            response['Cache-Control'] = 'no-store, private'
            return response
        c.update(app_runtime.list_page(p, key, asked, mode, open_only), _template='system-list.html')
    return _runtime(request, build)


@login_required
def system_record(request, key, id, mode=None):
    from . import app_runtime
    def build(c, p):
        c.update(app_runtime.detail_page(p, key, id, dict(request.GET.dict(), _background=request.headers.get('X-Background') == '1'), mode), _template='system-record.html')
    return _runtime(request, build)


@login_required
def system_new(request, key):
    from . import app_runtime
    def build(c, p):
        c.update(app_runtime.create_page(p, key), _template='system-new.html')
    return _runtime(request, build)
