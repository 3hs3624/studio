# ADR-035 운영 점검: 상태 점검·지표, 백업 복원 리허설, 보안 자동 점검

- 상태: 채택 (2026-12-16)
- 관련: [ADR-033 연계 운영 콘솔](033-integration-operations-console.md), [ADR-034 연동 샌드박스](034-integration-sandbox.md), [운영 준비 절차](../operations-readiness.md), [외부 PostgreSQL 이관](../external-postgres-migration.md)

## 배경

운영 투입 전 점검 항목 네 가지가 비어 있었다.

- 상태 점검 주소가 없어 Compose·Render 헬스체크가 로그인 화면(`/login/`)을 불렀다. 화면이 뜨는지만 알 수 있고 DB 연결이나 미적용 마이그레이션은 알 수 없었다.
- 대기열 적체와 실패 건수를 외부 모니터링(Prometheus 등)이 읽을 방법이 없었다. 연계 운영 콘솔(ADR-033)은 사람이 보는 화면이다.
- 백업 절차는 외부 PostgreSQL 이관 문서에만 있었고, 백업을 실제로 복원해 본 기록이 없었다.
- 의존성 취약점과 Django 배포 설정 점검이 CI에 없었다. 이번 점검에서 `pip-audit`가 Django 5.2.19의 알려진 취약점 7건(CVE-2026-132092, -132809, -115868, -127929, -124827, -119642, -125673)을 찾았다.

## 결정

1. **상태 점검 주소** (`desk/ops_health.py`)
   - `GET /healthz`: 프로세스 생존만 확인한다. DB를 건드리지 않는다.
   - `GET /readyz`: `SELECT 1`과 미적용 마이그레이션 여부를 본다. 하나라도 실패하면 503과 실패 항목을 돌려준다. 예외 메시지는 내보내지 않고 예외 이름만 쓴다.
   - 두 주소는 세션·조직 데이터를 쓰지 않으므로 메뉴 권한 대상이 아니다. 내부망 헬스체크가 HTTP로 부르므로 `SECURE_REDIRECT_EXEMPT`에 넣어 HTTPS 리다이렉트에서 뺀다. `ALLOWED_HOSTS` 검사는 그대로 받는다.
   - `deploy/compose.yaml`과 `deploy/local_split`의 헬스체크를 `/readyz`로 바꾼다. Render 설정(`render.yaml`)은 공급자 쪽 동작을 확인하지 못해 이번에 바꾸지 않는다.
2. **지표** `GET /metrics` (Prometheus 텍스트 형식 0.0.4)
   - 환경 변수 `METRICS_TOKEN`이 없으면 404로 꺼져 있다. 있으면 `Authorization: Bearer <토큰>`이 맞아야 한다(상수 시간 비교).
   - 전 조직 합계만 낸다: 대기 건수(`studio_queue_pending`: 알림 발송, API 연계 작업, 그룹웨어 결재, 배포 파이프라인, 내부 이벤트), 최근 24시간 실패(`studio_failures_24h`: 같은 다섯 종류와 접수 거부), 준비 상태(`studio_ready`). 조직 이름·식별자는 레이블에 넣지 않는다. 조직별 상세는 연계 운영 콘솔에서 본다.
   - 워커 생존 신호(heartbeat)는 H2 예약 작업 콘솔에서 작업 실행 이력과 함께 추가한다.
3. **백업 복원 리허설** `manage.py backup_rehearsal`
   - SQLite: 온라인 백업 API로 복사본을 만들고 `PRAGMA integrity_check` 후 표별 행 수를 비교한다.
   - PostgreSQL: `pg_dump --format=custom --no-owner --no-acl` → 임시 DB(`<이름>_restore_check`)에 `pg_restore` → 표별 행 수 비교 → 임시 DB 삭제. 같은 이름의 DB가 이미 있으면 지우지 않고 멈춘다(이번 실행이 만든 DB만 삭제). `CREATE DATABASE` 권한이 없는 관리형 DB는 빈 DB를 미리 만들고 `--existing`으로 실행한다.
   - 백업 도중 행 수가 바뀐 표는 CHANGED로 표시하고 실패로 보지 않는다. 그 밖의 차이는 실패(종료 코드 1)다. 결과에 백업 크기, 백업·복원 소요 시간을 남겨 복구 시간 목표(RTO) 근거로 쓴다.
   - `pg_dump`·`pg_restore` 주 버전이 서버와 다르면 거부한다. CI 러너의 17 도구가 16 서버 복원에서 `transaction_timeout` 설정으로 실패한 것을 확인했다. CI `postgresql` 작업은 16 클라이언트를 설치한다.
   - 트랜잭션 안에서는 실행을 거부한다(SQLite 백업이 자기 쓰기 잠금을 기다리며 멈추고, `pg_dump`는 미확정 행을 보지 못한다).
   - 비밀번호는 `PGPASSWORD` 환경 변수로만 넘기고 출력하지 않는다.
4. **CI**
   - 새 `security` 작업: `pip-audit --strict`(runtime·deploy·E2E 요구사항 파일)와 운영 설정으로 `manage.py check --deploy --fail-level WARNING`.
   - `temporary-access` 작업에 실제 운영 이미지(PostgreSQL 16, `pg_dump` 16 포함)로 `/healthz`·`/readyz` 확인과 백업 복원 리허설(`--existing`) 단계를 추가한다. 앱 DB 계정은 `NOCREATEDB`라 임시 DB는 소유자 계정으로 만든다.
5. **Django 5.2.19 → 5.2.20** (`requirements.txt`): 같은 5.2 LTS 안의 보안 패치다. 위 7건이 5.2.20에서 고쳐졌다. 공통 원칙 8(버전 변경 이유 기록)에 따라 여기에 남긴다.
6. **성능 재측정 절차**: 기존 `benchmark_catalog` 명령을 운영과 같은 사양의 일회용 DB에서 실행하는 절차를 [운영 준비 절차](../operations-readiness.md)에 적는다. 운영 하드웨어 수치는 고객 환경이 정해진 뒤 측정한다(미측정).

## 결과

- 로드밸런서·컨테이너 런타임이 DB 연결과 마이그레이션 상태까지 보고 트래픽을 넣을 수 있다.
- 모니터링이 적체·실패 증가를 경보로 받을 수 있다.
- 백업이 복원된다는 증거를 CI와 운영 리허설에서 남긴다.
- 의존성 취약점이 생기면 PR이 막힌다. 새 CVE 공개만으로 기존 PR이 실패할 수 있으며, 그때는 패치 버전으로 올리고 이 문서처럼 이유를 기록한다.

## 제외·한계

- `/metrics`는 조직별 지표를 내지 않는다. 다조직 운영에서 조직별 경보가 필요하면 별도 결정으로 다룬다.
- 리허설은 행 수 비교다. 열 값 비교(체크섬)는 하지 않는다.
- 웹 취약점 동적 점검(DAST)은 넣지 않았다. 정적 설정 점검(`check --deploy`)과 기존 보안 헤더 테스트로 대신한다.
