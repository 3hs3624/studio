"""Vulnerability scanner findings into the remediation app (SEC-01, ADR-053).

A scanner (or the script that runs it) posts its findings to `/api/vuln-feeds/<feed id>` with the feed's bearer
token. For each finding studio:

1. normalizes the severity (CRITICAL/HIGH/MEDIUM/LOW) and drops those below the feed's minimum;
2. maps the reported host or IP address to an asset (asset number or name) or a CI (CI number, name, or the
   `ip`/`hostname` attribute). An unmapped finding is still registered, with the host as its target;
3. deduplicates on (target, vulnerability id): a finding already open only gets its last-seen time and count
   updated; one whose remediation record was marked FIXED and is reported again opens a new record (reopened);
   one marked ACCEPTED (risk accepted) is left alone, and so is one whose record the run-as person can no longer read;
4. registers a new finding as a record of the vulnerability remediation app (standard package
   VULN_REMEDIATION_APP, app SEC_VULN) through the ordinary app record command, as the feed's run-as person, with
   the due date from the feed's per-severity days and the feed's default owner. The app's conditions, lists,
   due-date escalation and notices then apply unchanged.

Formats: NORMALIZED (`{"findings": [{"id", "cve", "title", "severity", "host", "ip"}]}`) and TRIVY (the
`trivy --format json` report: Results[].Vulnerabilities[], target = ArtifactName).
"""
import hashlib
import json
import re
import secrets
import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from . import services as s
from .models import Asset, ConfigurationItem, Organization, Person, VulnFeed, VulnFinding, VULN_FEED_FORMATS, VULN_SEVERITIES

APP = 'SEC_VULN'
PACKAGE = 'VULN_REMEDIATION_APP'
DEFAULT_DUE = {'CRITICAL': 7, 'HIGH': 14, 'MEDIUM': 30, 'LOW': 90}
MAX_FINDINGS = 1000
MAX_BODY = 5 * 1024 * 1024
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
CVE = re.compile(r'CVE-\d{4}-\d{4,}', re.I)
SEVERITY_ALIASES = {'CRITICAL': 'CRITICAL', 'HIGH': 'HIGH', 'MEDIUM': 'MEDIUM', 'MODERATE': 'MEDIUM', 'LOW': 'LOW',
                    'NEGLIGIBLE': 'LOW', 'INFO': 'LOW', 'INFORMATIONAL': 'LOW', 'UNKNOWN': 'LOW'}
RANK = {k: i for i, k in enumerate(VULN_SEVERITIES)}  # 0 = most severe


# ---------------------------------------------------------------- configuration

def can_manage(p):
    return s.has_permission(p, 'integration.manage')


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '취약점 점검 결과 수신은 연계 관리자가 설정합니다.', 403)


def feed_data(f):
    return dict(id=str(f.id), code=f.code, name=f.name, format=f.format, run_as=s.person_data(f.run_as), owner=s.person_data(f.owner),
                due_days=f.due_days, min_severity=f.min_severity, active=f.active, issued=f.issued, version=f.row_version,
                endpoint=f'/api/vuln-feeds/{f.id}')


def _person(p, value, label):
    x = Person.objects.filter(organization=p.organization, id=s.identifier(value), active=True, user__is_active=True).first()
    if not x: s.fail('INVALID_FIELD', f'{label}을(를) 확인하십시오.')
    return x


def save(p, data, request_id, target):
    """Create (no target) or update a feed. Changing the run-as person or re-issuing needs a new token."""
    _require(p)
    s.check_fields(data, ['code', 'name', 'format', 'run_as_id', 'owner_id', 'due_days', 'min_severity', 'active', 'reissue', 'expected_version'],
                   ['name', 'run_as_id', 'owner_id', 'active', 'expected_version'])
    if target:
        f = VulnFeed.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
        if not f: s.fail('NOT_FOUND', '취약점 수신 경로를 찾을 수 없습니다.', 404)
        s.version(f, data)
        before = feed_data(f)
    else:
        code = data.get('code')
        if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_FIELD', '코드는 영문 대문자·숫자·밑줄 40자 이내입니다.')
        if data['expected_version'] != 0: s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
        if VulnFeed.objects.filter(organization=p.organization, code=code).exists(): s.fail('DUPLICATE', '같은 코드가 있습니다.', 409)
        f = VulnFeed(organization=p.organization, code=code, updated_by=p, row_version=0, due_days=dict(DEFAULT_DUE))
        before = {}
    fmt = data.get('format', f.format or 'NORMALIZED')
    if fmt not in VULN_FEED_FORMATS: s.fail('INVALID_FIELD', '형식은 NORMALIZED 또는 TRIVY입니다.')
    due = data.get('due_days', f.due_days)
    if not isinstance(due, dict) or set(due) != set(VULN_SEVERITIES) or any(type(v) is not int or not 1 <= v <= 365 for v in due.values()):
        s.fail('INVALID_FIELD', '위험도별 조치 기한(일)은 CRITICAL·HIGH·MEDIUM·LOW 모두 1~365입니다.')
    minimum = data.get('min_severity', f.min_severity or 'LOW')
    if minimum not in VULN_SEVERITIES: s.fail('INVALID_FIELD', '최소 위험도를 확인하십시오.')
    if type(data['active']) is not bool or type(data.get('reissue', False)) is not bool: s.fail('INVALID_FIELD', 'active·reissue는 참/거짓입니다.')
    run_as = _person(p, data['run_as_id'], '실행 계정')
    from .applications import get_app
    try: get_app(run_as, APP, write=True)
    except s.BusinessError: s.fail('RUN_AS_CANNOT_WRITE', '실행 계정이 취약점 조치 앱에 등록할 수 있어야 합니다(표준 패키지 VULN_REMEDIATION_APP 설치·권한).')
    changed_identity = f.pk and f.run_as_id != run_as.id
    f.name, f.format, f.due_days, f.min_severity, f.active, f.updated_by = s.text(data, 'name', 200), fmt, due, minimum, data['active'], p
    f.run_as, f.owner = run_as, _person(p, data['owner_id'], '기본 조치 담당자')
    if changed_identity or data.get('reissue'): f.token_hash, f.issued = '', False
    f.row_version += 1
    f.save()
    s.record(p, f, 'VULN_FEED_SAVED', request_id, before=before, after=feed_data(f))
    return feed_data(f), 200


OPS = {'vf_save': save}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    _require(p)


def replay(p, op, data, result, target):
    _require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


def issue_token(p, ident):
    """Issue a token once, after the command (and its idempotent response) is stored: never kept in replays."""
    with transaction.atomic():
        f = VulnFeed.objects.select_for_update().filter(organization=p.organization, id=s.identifier(ident)).first()
        if not f or f.issued or not can_manage(p): return None
        token = secrets.token_urlsafe(40)
        f.token_hash, f.issued = hashlib.sha256(token.encode()).hexdigest(), True
        f.save(update_fields=['token_hash', 'issued'])
        return token


def findings(p, feed=None, limit=200):
    _require(p)
    qs = VulnFinding.objects.filter(organization=p.organization).select_related('feed', 'asset', 'ci').order_by('-last_seen')
    if feed: qs = qs.filter(feed_id=s.identifier(feed))
    return qs[:limit]


def finding_data(x):
    return dict(id=str(x.id), feed=x.feed.code, vuln_id=x.vuln_id, cve=x.cve, title=x.title, severity=x.severity, host=x.host,
                asset=dict(id=str(x.asset_id), asset_no=x.asset.asset_no, name=x.asset.name) if x.asset_id else None,
                ci=dict(id=str(x.ci_id), ci_no=x.ci.ci_no, name=x.ci.name) if x.ci_id else None,
                record_id=str(x.record_id) if x.record_id else None, record_url=f'/apps/{APP}/{x.record_id}' if x.record_id else None,
                first_seen=x.first_seen.isoformat(), last_seen=x.last_seen.isoformat(), occurrences=x.occurrences, reopened=x.reopened)


def summary(p):
    _require(p)
    rows = VulnFinding.objects.filter(organization=p.organization).values('severity').annotate(n=Count('id'),
           unmapped=Count('id', filter=Q(asset__isnull=True, ci__isnull=True)))
    return {r['severity']: dict(total=r['n'], unmapped=r['unmapped']) for r in rows}


# ---------------------------------------------------------------- receiving

def _text(value, limit):
    return str(value or '').strip()[:limit]


def parse(fmt, raw):
    """Normalized finding dicts from a scanner report."""
    doc = json.loads(raw)
    out = []
    if fmt == 'TRIVY':
        if not isinstance(doc, dict) or not isinstance(doc.get('Results', []), list): s.fail('INVALID_SCHEMA', 'Trivy JSON 보고서가 아닙니다.')
        host = _text(doc.get('ArtifactName'), 200)
        for result in doc.get('Results') or []:
            for v in (result.get('Vulnerabilities') or []) if isinstance(result, dict) else []:
                if not isinstance(v, dict): continue
                vid = _text(v.get('VulnerabilityID'), 200)
                pkg = _text(v.get('PkgName'), 100)
                title = _text(v.get('Title') or vid, 150)
                out.append(dict(id=f'{vid}:{pkg}' if pkg else vid, cve=vid, title=f'{title} ({pkg})' if pkg else title,
                                severity=v.get('Severity'), host=host, ip=''))
    else:
        items = doc.get('findings') if isinstance(doc, dict) else None
        if not isinstance(items, list): s.fail('INVALID_SCHEMA', 'findings 목록이 필요합니다.')
        for v in items:
            if not isinstance(v, dict): s.fail('INVALID_SCHEMA', '각 finding은 JSON 객체입니다.')
            out.append(dict(id=_text(v.get('id') or v.get('cve'), 200), cve=_text(v.get('cve'), 30), title=_text(v.get('title'), 200),
                            severity=v.get('severity'), host=_text(v.get('host'), 200), ip=_text(v.get('ip'), 64)))
    if len(out) > MAX_FINDINGS: s.fail('TOO_MANY_FINDINGS', f'한 번에 {MAX_FINDINGS}건까지 보냅니다. 나누어 보내십시오.', 413)
    return out


def match(org, host, ip):
    """(asset, ci) for a reported host name or address; CI attributes ip/hostname are checked too."""
    keys = [k for k in {host, ip} if k]
    for k in keys:
        a = Asset.objects.filter(organization=org).filter(Q(asset_no__iexact=k) | Q(name__iexact=k)).order_by('asset_no').first()
        if a: return a, None
    for k in keys:
        c = (ConfigurationItem.objects.filter(organization=org).filter(Q(ci_no__iexact=k) | Q(name__iexact=k) | Q(attributes__ip=k) | Q(attributes__hostname=k))
             .exclude(status='MERGED').order_by('ci_no').first())
        if c: return None, c
    return None, None


def _target(asset, ci, host):
    if asset: return f'자산 {asset.asset_no} · {asset.name}'
    if ci: return f'CI {ci.ci_no} · {ci.name}'
    return f'{host or "대상 미상"} (자산 미매핑)'


def _record_state(run_as, record_id):
    from .applications import get_app, record
    try: return record(run_as, get_app(run_as, APP), record_id)[1]['values'].get('state')
    except s.BusinessError: return None


def _register(f, run_as, item, asset, ci, request_id, key):
    due = (timezone.localdate() + timedelta(days=f.due_days.get(item['severity'], DEFAULT_DUE[item['severity']]))).isoformat()
    values = dict(title=item['title'] or item['id'], cve=item['cve'][:30], target=_target(asset, ci, item['host'])[:200], severity=item['severity'],
                  due_date=due, owner=str(f.owner_id), state='OPEN',
                  action_plan=f"[{f.code}] 자동 등록 · 취약점 ID {item['id']}" + ('' if asset or ci else ' · 자산 매핑 필요'))
    result, _ = s.execute(run_as, 'app_record', {'values': values}, key, request_id, APP)
    return uuid.UUID(result['id'])


def receive(feed_id, token, raw, request_id):
    from .inbound import token_matches
    f = VulnFeed.objects.select_related('organization').filter(id=feed_id, active=True, issued=True).first()
    if not f or not f.organization.active or not token_matches(token, f.token_hash):
        s.fail('VULN_FEED_AUTH_FAILED', '수신 토큰을 확인할 수 없습니다.', 401)
    if len(raw) > MAX_BODY: s.fail('PAYLOAD_TOO_LARGE', '보고서가 너무 큽니다.', 413)
    items = parse(f.format, raw)
    run_as = Person.objects.select_related('user').get(id=f.run_as_id)
    if not (run_as.active and run_as.user.is_active): s.fail('RUN_AS_INACTIVE', '실행 계정이 비활성입니다.', 409)
    from .applications import get_app
    try: get_app(run_as, APP, write=True)
    except s.BusinessError: s.fail('PACKAGE_REQUIRED', '취약점 조치 앱(표준 패키지 VULN_REMEDIATION_APP)을 설치하고 실행 계정에 등록 권한을 주십시오.', 409)
    counts = dict(received=len(items), created=0, duplicate=0, reopened=0, accepted=0, skipped=0, unmapped=0)
    now = timezone.now()
    for item in items:
        severity = SEVERITY_ALIASES.get(str(item.get('severity') or '').upper())
        if not item['id'] or not severity or RANK[severity] > RANK[f.min_severity]:
            counts['skipped'] += 1
            continue
        item['severity'] = severity
        if not item['cve'] and CVE.fullmatch(item['id'].split(':')[0]): item['cve'] = item['id'].split(':')[0]
        asset, ci = match(f.organization, item['host'], item['ip'])
        if not asset and not ci: counts['unmapped'] += 1
        target = f'asset:{asset.id}' if asset else f'ci:{ci.id}' if ci else f"host:{(item['host'] or item['ip']).lower()}"
        dedupe = hashlib.sha256(f"{f.organization_id}:{target}:{item['id'].lower()}".encode()).hexdigest()
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=f.organization_id)
            x = VulnFinding.objects.select_for_update().filter(organization=f.organization, dedupe_key=dedupe).first()
            if x:
                state = _record_state(run_as, x.record_id) if x.record_id else None
                x.last_seen, x.occurrences = now, x.occurrences + 1
                if state == 'FIXED' or not x.record_id:
                    x.record_id = _register(f, run_as, item, asset, ci, request_id, f'vuln-{dedupe[:40]}-{x.reopened + 1}')
                    x.reopened += 1
                    counts['reopened'] += 1
                elif state == 'ACCEPTED':
                    counts['accepted'] += 1
                else:
                    counts['duplicate'] += 1
                x.severity = severity
                x.save(update_fields=['last_seen', 'occurrences', 'record_id', 'reopened', 'severity'])
                continue
            record_id = _register(f, run_as, item, asset, ci, request_id, f'vuln-{dedupe[:40]}-0')
            VulnFinding.objects.create(organization=f.organization, feed=f, dedupe_key=dedupe, vuln_id=item['id'], cve=item['cve'][:30],
                                       title=(item['title'] or item['id'])[:200], severity=severity, host=(item['host'] or item['ip'])[:200],
                                       asset=asset, ci=ci, record_id=record_id, first_seen=now, last_seen=now)
            counts['created'] += 1
    return counts, 200
