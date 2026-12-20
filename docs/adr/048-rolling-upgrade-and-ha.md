# ADR-048 무중단 업그레이드와 이중화 참조 구성 (L2)

- 상태: 채택 (2026-12-20)
- 관련: [ADR-035 운영 점검](035-operations-readiness.md), [ADR-037 예약 작업](037-scheduled-job-console.md), [ADR-047 부하 시험](047-load-test-and-hot-path-fixes.md), [운영 절차](../zero-downtime-upgrade.md), [훈련 기록](../perf/2026-12-20-rolling-upgrade-drill.md)

## 배경

지금까지 업그레이드는 서비스를 멈추고 `migrate` 후 다시 띄우는 방식이었다. 웹은 컨테이너 1개(gunicorn + 작업자)였고, SIGTERM을 받으면 바로 멈췄다. 운영 등급(L 단계)에서는 웹을 여러 대 두고 한 대씩 바꾸는 롤링 업그레이드가 필요하다. 이때 두 가지가 문제다.

1. 업그레이드 중에는 옛 코드가 새 스키마에서 돈다. 필드 제거·이름 변경 같은 마이그레이션은 옛 코드를 깨뜨린다.
2. 인스턴스를 멈출 때 로드밸런서가 이미 보낸 요청이 끊길 수 있다. 훈련에서 실제로 1건이 끊겼다.

## 결정

1. **마이그레이션 안전성 검사.** `desk/migration_safety.py`와 `check_migration_safety` 명령이 기준선(0057) 이후 desk 마이그레이션을 작업 단위로 분류한다.
   - BREAKING: 필드·모델 제거, 이름 변경, 테이블 변경, DB 기본값 없는 NOT NULL 필드 추가, DB가 보는 모양(타입·NULL·유일·색인·FK 대상·열 이름·DB 기본값)이 바뀌는 `AlterField`. NULL 허용으로 완화하거나 색인만 빼는 변경은 안전으로 본다.
   - LOCKING: 기존 테이블에 색인·제약 추가, 색인이나 FK가 있는 필드 추가.
   - UNKNOWN: `RunSQL`, `RunPython`, `SeparateDatabaseAndState`, 분류하지 않은 작업.
   - 같은 마이그레이션에서 만든 모델에 대한 작업, `AddIndexConcurrently`는 안전으로 본다.
   - 마이그레이션 클래스의 `upgrade_ack`(10자 이상 근거)가 있으면 실패하지 않고 목록에만 남긴다. CI `sqlite` job에서 실행한다.
   - 기준선 이전 마이그레이션은 정지 업그레이드로 적용된 것이라 검사하지 않는다. `--baseline 42`처럼 낮추면 과거에 잡혔을 항목(예: 0043 NOT NULL 필드 추가)이 보인다.
2. **expand/contract 규칙.** 깨지는 변경은 두 릴리스로 나눈다. 절차와 표는 운영 절차 문서에 둔다.
3. **종료 전 drain.** `deploy/run_services.py`는 SIGTERM을 받으면 drain 파일(`DRAIN_FILE`)을 만들어 `/readyz`를 503(`draining: yes`)으로 바꾸고, `DRAIN_SECONDS`(기본 5) 뒤 gunicorn에 SIGTERM을 보낸다. gunicorn은 `--graceful-timeout 25`로 처리 중 요청을 끝낸다. 컨테이너 정지 유예는 35초로 늘린다. `/healthz`는 drain 중에도 200이므로 재시작 대상이 되지 않는다.
4. **이중화 참조 구성.** `deploy/compose.ha.yaml`(기존 compose 위에 겹침): 1회성 `migrate` 작업, 웹 2대(`STUDIO_RUN_WORKER=0`), 작업자 2대(임대로 중복 방지), `deploy/Caddyfile.ha`(DNS로 웹 전체 발견, `/readyz` 2초 확인, 연결 실패 시 10초까지 다른 인스턴스로 재시도). CI `docker` job에서 설정 검증을 한다.
5. 업그레이드 중 새 인스턴스가 마이그레이션보다 먼저 뜨면 기존 `/readyz`의 `migrations: pending` 검사로 요청을 받지 않는다. 옛 인스턴스는 새 마이그레이션을 모르므로 계속 준비 상태다. 새 동작은 필요 없다.

## 결과

- 개발 컨테이너 훈련: 웹 2대 + 프록시, 가상 사용자 40명 부하 중 한 대씩 재시작, 요청 4,215건 오류 0건, p95 0.35초. drain 없는 비교 훈련에서는 4,661건 중 1건 끊김.
- 새 비밀값 없음. 새 환경 변수(선택): `DRAIN_SECONDS`, `DRAIN_FILE`, `GRACEFUL_TIMEOUT`, `STUDIO_RUN_WORKER`, `WEB_WORKERS`.

## 한계

- `compose.ha.yaml`의 실제 기동은 이 개발 컨테이너에서 이미지 빌드에 필요한 Debian 저장소에 접속할 수 없어 **미검증**이다. 같은 규칙의 Caddy와 같은 기동 스크립트로 훈련했다.
- DB 이중화(복제·장애 조치)는 관리형 DB나 고객 운영 표준을 따르며 이 저장소 범위 밖이다.
- 검사는 desk 앱만 본다. Django 기본 앱 마이그레이션은 Django 업그레이드 때 릴리스 노트로 따로 확인한다.
- 검사 분류는 정적 판단이다. `RunPython`의 실제 영향, 대용량 테이블의 잠금 시간은 사람이 판단한다.
