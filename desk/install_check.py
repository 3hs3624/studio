"""Installation check (L4, ADR-050): is this server ready to run as production?

Each check returns (status, title, detail) with status OK, WARN or FAIL. FAIL means the installation must not
go live (debug on, weak secret, wrong database, pending migrations, no administrator). WARN means it works but
an operations item is open (no worker heartbeat, mail not configured, backup tools missing). Checks read only;
they never change data or settings and never print secret values.
"""
import os
from datetime import timedelta

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections
from django.utils import timezone

OK, WARN, FAIL = 'OK', 'WARN', 'FAIL'
DEV_SECRET = 'local-development-only-do-not-deploy-this-key'


def _environment():
    """The environment chosen on the screen, else the server setting (ADR-102)."""
    from .environments import chosen, current, label
    try: env, how = current(), '화면에서 선택' if chosen() else '서버 설정값'
    except DatabaseError: env, how = settings.STUDIO_ENVIRONMENT, '서버 설정값'  # the check of the database says what is wrong
    return OK if env in ('production', 'staging') else WARN, '운영 환경', f'{label(env)}({how})'


def _settings():
    out = []
    out.append((FAIL, 'DEBUG', '운영에서는 DEBUG=0이어야 합니다.') if settings.DEBUG else (OK, 'DEBUG', '꺼짐'))
    key = settings.SECRET_KEY or ''
    if key == DEV_SECRET or len(key) < 50 or len(set(key)) < 5:
        out.append((FAIL, 'SECRET_KEY', '50자 이상 무작위 값이 필요합니다(값은 표시하지 않음).'))
    else:
        out.append((OK, 'SECRET_KEY', f'{len(key)}자'))
    hosts = [h for h in settings.ALLOWED_HOSTS if h]
    if not hosts or '*' in hosts: out.append((FAIL, 'ALLOWED_HOSTS', '서비스 주소를 명시하십시오(* 불가).'))
    else: out.append((OK, 'ALLOWED_HOSTS', ', '.join(hosts)))
    out.append(_environment())
    origins = [o for o in getattr(settings, 'CSRF_TRUSTED_ORIGINS', []) if o]
    if origins and any(not o.startswith('https://') for o in origins):
        out.append((WARN, 'CSRF_TRUSTED_ORIGINS', 'https가 아닌 주소가 있습니다.'))
    else:
        out.append((OK, 'CSRF_TRUSTED_ORIGINS', ', '.join(origins) or '설정 없음(같은 호스트만 허용)'))
    backend = settings.EMAIL_BACKEND.rsplit('.', 2)[-2] if '.' in settings.EMAIL_BACKEND else settings.EMAIL_BACKEND
    out.append((OK, '메일 발송', 'SMTP') if backend == 'smtp' else (WARN, '메일 발송', f'{backend} 백엔드: 알림 메일이 나가지 않습니다(EMAIL_HOST 설정).'))
    out.append((OK, 'METRICS_TOKEN', '설정됨') if os.environ.get('METRICS_TOKEN') else (WARN, 'METRICS_TOKEN', '없음: /metrics 수집이 꺼져 있습니다.'))
    return out


SUPPORTED_POSTGRESQL = (19, 16)  # tested in CI: the bundled version and managed databases still on 16 (ADR-086)


def _database():
    out = []
    connection = connections[DEFAULT_DB_ALIAS]
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
    except Exception as exc:  # any driver error
        return [(FAIL, '데이터베이스 연결', type(exc).__name__)], None
    if connection.vendor != 'postgresql':
        out.append((FAIL, '데이터베이스 종류', f'{connection.vendor}: 운영은 PostgreSQL {SUPPORTED_POSTGRESQL[0]}입니다.'))
        major = None
    else:
        major = connection.pg_version // 10000
        out.append((OK if major in SUPPORTED_POSTGRESQL else WARN, '데이터베이스 종류',
                    f'PostgreSQL {major}' + ('' if major in SUPPORTED_POSTGRESQL else f' (검증 기준 {", ".join(map(str, SUPPORTED_POSTGRESQL))})')))
    from django.db.migrations.executor import MigrationExecutor
    executor = MigrationExecutor(connection)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    out.append((FAIL, '마이그레이션', f'미적용 {len(pending)}건: python manage.py migrate') if pending else (OK, '마이그레이션', '모두 적용'))
    return out, major


def _static():
    root = settings.STATIC_ROOT
    if root and os.path.isdir(root) and any(os.scandir(root)):
        return [(OK, '정적 파일', 'collectstatic 완료')]
    return [(WARN, '정적 파일', 'STATIC_ROOT가 비었습니다: python manage.py collectstatic')]


def _deploy_checks():
    from django.core import checks
    messages = checks.run_checks(include_deployment_checks=True)
    errors = [m for m in messages if m.level >= checks.ERROR]
    warnings = [m for m in messages if checks.WARNING <= m.level < checks.ERROR]
    if errors: return [(FAIL, 'Django 점검', ', '.join(m.id or '?' for m in errors[:10]))]
    if warnings: return [(WARN, 'Django 배포 점검', ', '.join(m.id or '?' for m in warnings[:10]))]
    return [(OK, 'Django 배포 점검', '경고 없음')]


def _organizations():
    from .models import Organization, RoleGrant
    from .security_policy import policy, state
    out = []
    orgs = list(Organization.objects.order_by('name'))
    if not orgs: return [(FAIL, '조직', '조직이 없습니다: 초기 계정 생성을 먼저 하십시오.')]
    for org in orgs:
        admins = [g.person for g in RoleGrant.objects.filter(organization=org, role='ORG_ADMIN', person__active=True, person__user__is_active=True).select_related('person')]
        if not admins:
            out.append((FAIL, f'관리자 · {org.name}', '활성 시스템 관리자가 없습니다.')); continue
        detail = f'시스템 관리자 {len(admins)}명'
        without = [a for a in admins if not state(a).mfa_secret]
        if policy(org, 'access').get('admin_mfa_required') and without:
            out.append((WARN, f'관리자 · {org.name}', detail + f', MFA 미등록 {len(without)}명(정책상 필수)'))
        else:
            out.append((OK, f'관리자 · {org.name}', detail))
        from .models import InstalledPackage  # standard dashboards (ADR-060 D3)
        if InstalledPackage.objects.filter(organization=org, code='DASHBOARD_STD').exists():
            out.append((OK, f'표준 대시보드 · {org.name}', 'DASHBOARD_STD 설치됨'))
        else:
            out.append((WARN, f'표준 대시보드 · {org.name}', '미설치: 고정 현황 화면을 씁니다. python manage.py install_standard_package --actor <관리자>'))
    return out


def _worker(now):
    from .models import WorkerHeartbeat
    seen = WorkerHeartbeat.objects.order_by('-last_seen_at').values_list('last_seen_at', flat=True).first()
    if not seen: return [(WARN, '예약 작업 워커', '실행된 적이 없습니다: run_platform_worker를 띄우십시오.')]
    age = now - seen
    if age > timedelta(minutes=2): return [(WARN, '예약 작업 워커', f'마지막 신호 {int(age.total_seconds())}초 전')]
    return [(OK, '예약 작업 워커', f'마지막 신호 {int(age.total_seconds())}초 전')]


def _backup_tools(major):
    if major is None: return []
    from .management.commands.backup_rehearsal import client_major, client_tool
    out = []
    for tool in ('pg_dump', 'pg_restore'):
        path = client_tool(tool, major)
        if not path:
            out.append((WARN, f'백업 도구 {tool}', '없음: backup_rehearsal을 실행할 수 없습니다.')); continue
        client = client_major(path)
        out.append((OK if client == major else WARN, f'백업 도구 {tool}', f'{client}' + ('' if client == major else f' (서버 {major}와 다름)')))
    return out


def run(now=None):
    now = now or timezone.now()
    results = _settings()
    db, major = _database()
    results += db
    if not any(s == FAIL and t == '데이터베이스 연결' for s, t, _ in db):
        results += _organizations() + _worker(now) + _backup_tools(major)
    results += _static() + _deploy_checks()
    return [{'status': s, 'check': t, 'detail': d} for s, t, d in results]


def summary(rows):
    return {k: sum(1 for r in rows if r['status'] == k) for k in (OK, WARN, FAIL)}


def markdown(rows):
    counts = summary(rows)
    lines = ['# 설치 점검 결과', '', f'- 통과 {counts[OK]} · 주의 {counts[WARN]} · 실패 {counts[FAIL]}', '',
             '| 상태 | 항목 | 내용 |', '|---|---|---|']
    lines += [f'| {r["status"]} | {r["check"]} | {r["detail"]} |' for r in rows]
    lines += ['', '판정: ' + ('실패(운영 전환 불가)' if counts[FAIL] else '통과' + (' (주의 항목 확인)' if counts[WARN] else ''))]
    return '\n'.join(lines) + '\n'
