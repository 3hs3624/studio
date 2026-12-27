# 운영 준비 절차 (G3)

운영 투입 전과 정기 점검에서 실행하는 절차입니다. 결정 배경은 [ADR-035](adr/035-operations-readiness.md).

## 1. 상태 점검 주소

| 주소 | 용도 | 정상 | 비정상 |
|---|---|---|---|
| `GET /healthz` | 생존(liveness). 프로세스 재시작 판단 | 200 `{"status":"ok"}` | 응답 없음 |
| `GET /readyz` | 준비(readiness). 트래픽 투입 판단 | 200, `checks.database`·`checks.migrations` 모두 `ok` | 503, 실패 항목 표시 |

- 내부망에서 HTTP로 불러도 HTTPS로 리다이렉트하지 않습니다. `Host` 헤더는 `ALLOWED_HOSTS`에 있어야 합니다.
- Docker Compose(`deploy/compose.yaml`)와 로컬 분리 구성의 헬스체크는 `/readyz`를 씁니다.

## 2. Prometheus 지표

1. 비밀 저장소에 긴 무작위 값을 `METRICS_TOKEN`으로 넣고 서비스를 재시작합니다. 값이 없으면 `/metrics`는 404입니다.
2. 수집 설정 예:

```yaml
scrape_configs:
  - job_name: studio
    metrics_path: /metrics
    authorization: {type: Bearer, credentials_file: /etc/prometheus/studio-token}
    static_configs: [{targets: ['studio-web:8000']}]
```

3. 경보 규칙 예: `studio_ready == 0` 5분 지속, `studio_queue_pending > 100` 15분 지속, `increase(studio_failures_24h[1h]) > 0`, `studio_worker_seconds_since_heartbeat > 120 or studio_worker_seconds_since_heartbeat == -1`(워커 정지), `studio_job_failing == 1` 10분 지속.

워커 작업별 상태·주기·실행 기록은 콘솔 > 플랫폼 운영 > 예약 작업에서 봅니다([ADR-037](adr/037-scheduled-job-console.md)). 이 화면은 `STUDIO_PLATFORM_OPERATORS`에 사용자 이름을 넣은 운영자만 씁니다.

지표는 전 조직 합계입니다. 원인 확인과 재처리는 콘솔 > 플랫폼 운영 > 연계 · 자동 처리 현황에서 합니다. 토큰은 내부망 HTTP로 전달되므로 지표 수집 경로를 외부에 공개하지 마십시오.

## 3. 백업 복원 리허설

운영 DB 백업이 실제로 복원되는지 분기 1회 이상, 그리고 버전 업그레이드 전에 확인합니다.

```bash
# PostgreSQL, CREATE DATABASE 권한이 있는 계정
python manage.py backup_rehearsal --output /backup/studio-$(date +%Y%m%d).dump

# 관리형 DB 등 권한이 없을 때: 소유자 계정으로 빈 DB를 먼저 만들고
#   CREATE DATABASE studio_restore_check OWNER studio;
python manage.py backup_rehearsal --existing --restore-database studio_restore_check
#   확인 후 DROP DATABASE studio_restore_check;

# 결과를 증적으로 보관
python manage.py backup_rehearsal --json > rehearsal-$(date +%Y%m%d).json
```

- 임시 DB 이름이 이미 있으면 명령은 지우지 않고 멈춥니다. 이전 `--keep` 결과라면 직접 삭제한 뒤 다시 실행합니다.
- PASS/FAIL, 표 수, 행 수, 백업 크기, 백업·복원 소요 시간이 나옵니다. 복원 소요 시간을 복구 시간 목표(RTO) 검토에 씁니다.
- CHANGED는 백업 중 사용자가 데이터를 바꾼 표입니다. 실패가 아닙니다. 정확한 비교가 필요하면 업무 시간 밖에 실행합니다.
- `pg_dump`·`pg_restore` 주 버전이 서버와 다르면 실행을 거부합니다(새 버전 도구의 백업이 이전 서버에 복원되지 않는 경우가 있음, 예: 17 → 16).
- MISMATCH가 있으면 종료 코드 1입니다. 백업 도구(`pg_dump`) 버전과 서버 버전을 확인하고, 해결 전까지 그 백업으로 복원하지 마십시오.
- Docker 이미지에는 `pg_dump`·`pg_restore` 19와 16이 들어 있고 서버 버전에 맞는 것을 씁니다. 컨테이너에서 `docker compose exec web python manage.py backup_rehearsal ...`로 실행합니다.
- CI `temporary-access` 작업이 같은 리허설을 매 PR마다 실제 운영 이미지로 실행합니다.

## 4. 보안 자동 점검

- CI `security` 작업: `pip-audit --strict`로 요구사항 파일의 알려진 취약점을, `manage.py check --deploy --fail-level WARNING`으로 운영 보안 설정(HTTPS 리다이렉트, HSTS, 보안 쿠키 등)을 점검합니다.
- 로컬에서 같은 점검:

```bash
pip install pip-audit==2.10.1
pip-audit --strict -r requirements.txt -r deploy/requirements.txt -r requirements-e2e.txt
SECRET_KEY=$(python -c 'import secrets;print(secrets.token_urlsafe(50))') ALLOWED_HOSTS=itsm.example.com \
  DB_ENGINE=postgresql DB_NAME=studio DB_USER=studio DB_HOST=localhost STUDIO_ENVIRONMENT=production \
  python manage.py check --deploy --fail-level WARNING
```

- 같은 job에서 `bandit`(시큐어코딩 정적 분석, 중간 이상)을 돌립니다. 검토 기록은 [보안·개인정보 처리 요건](security-privacy-requirements.md) 4절입니다.
- 릴리스 전 시험 환경에서 `python manage.py security_probe`로 동적 점검을 합니다(같은 문서 3절). 테스트 스위트도 같은 점검을 테스트 서버에 돌립니다.
- 개인정보 접속기록은 월 1회 `/console/privacy-access`에서 점검하고 점검 완료를 기록합니다(같은 문서 2절).
- 취약점이 나오면 같은 LTS 안의 패치 버전으로 올리고 ADR 또는 작업 기록에 이유를 남깁니다(AGENTS.md 공통 원칙 8).

## 5. 성능 재측정

운영과 같은 사양(CPU·메모리·디스크·PostgreSQL 설정)의 **일회용** DB에서 실행합니다. 이 명령은 조직과 장애 10만 건을 만들고 지우지 않습니다.

```bash
DB_ENGINE=postgresql DB_NAME=studio_bench ... python manage.py migrate
python manage.py benchmark_catalog --yes --tickets 100000 --runs 20 > docs/perf/$(date +%Y-%m-%d)-<환경>.md
```

- 기준: 목록 1페이지 p95 1초 이하(로드맵 기본값). 개발 컨테이너 기준 결과는 [docs/perf/2026-12-14-engine-p6.md](perf/2026-12-14-engine-p6.md)(p95 0.25초 이하)입니다.
- 결과 파일에 하드웨어 사양과 PostgreSQL 주요 설정(`shared_buffers`, `work_mem`)을 함께 적습니다.
- 운영 하드웨어 수치는 고객 환경 확정 후 측정합니다. 현재 **미측정**입니다.

### 5.1 동시 사용자 부하 시험 (L1, ADR-047)

실제 서버(gunicorn)를 띄운 상태에서, 다른 셸에서 가상 사용자를 돌립니다. 일회용 DB와 계정만 씁니다.

```bash
export LOAD_TEST_PASSWORD=<12자 이상, 저장소에 쓰지 않음>
python manage.py seed_load --yes --agents 20 --requesters 80 --tickets 100000 --accounts /tmp/load-accounts.json
# 서버: TLS 종료 프록시 뒤 형태라면 TRUST_PROXY_HEADERS=1 로 띄우고 아래에 --forwarded-https
python manage.py load_test --base-url http://<서버>:8000 --accounts /tmp/load-accounts.json \
  --users 100 --duration 120 --ramp 40 --think-ms 10000 --forwarded-https \
  --report docs/perf/$(date +%Y-%m-%d)-load-<환경>.md
```

- 기본 기준: 단계별 p95 1초, 오류율 1%. 넘으면 종료 코드 1입니다(`--p95-ms`, `--max-error-rate`로 조정).
- 포화점을 보려면 `--users 50 --think-ms 1000`처럼 간격을 줄입니다.
- 개발 컨테이너 결과: [docs/perf/2026-12-20-load-test.md](perf/2026-12-20-load-test.md) (100명 p95 0.6초 이하, 포화 약 42 req/s).

## 6. 무중단 업그레이드와 이중화 (L2, ADR-048)

- 롤링 업그레이드 순서, 종료 전 drain, expand/contract 규칙: [zero-downtime-upgrade.md](zero-downtime-upgrade.md)
- 릴리스 전 `python manage.py check_migration_safety`가 통과해야 합니다(CI `sqlite` job).
- 이중화 참조 구성: `docker compose -f deploy/compose.yaml -f deploy/compose.ha.yaml up -d --build --wait`
- `/readyz`는 drain 중 `draining: yes`로 503을 돌려줍니다. 로드밸런서 상태 확인은 `/readyz`, 프로세스 생존 확인은 `/healthz`를 씁니다.

## 7. 설치 점검과 초기 구축 적재 (L4, ADR-050)

- 운영 전환 전 `python manage.py check_install`로 설정·DB·관리자·워커·백업 도구를 점검합니다. FAIL이 있으면 종료 코드 1입니다.
- 기초 데이터는 `python manage.py initial_load --template ...`로 양식을 받아 채우고, 검증 실행 뒤 `--apply`로 반영합니다.
- 절차: [installation-and-initial-load.md](installation-and-initial-load.md)
