# 무중단 업그레이드와 이중화 운영 절차 (L2)

- 관련: [ADR-048](adr/048-rolling-upgrade-and-ha.md), [ADR-035 운영 점검](adr/035-operations-readiness.md), [훈련 기록](perf/2026-12-20-rolling-upgrade-drill.md)

## 1. 구성

| 구성 요소 | 대수 | 역할 |
|---|---|---|
| 프록시(로드밸런서) | 1 이상 | TLS 종료, 웹 인스턴스 분산, `/readyz`가 실패한 인스턴스 제외, 연결이 거부되면 다른 인스턴스로 재시도 |
| 웹(gunicorn) | 2 이상 | 상태 없음. 세션은 DB에 있으므로 어느 인스턴스로 가도 같다 |
| 작업자(`run_platform_worker`) | 1 이상 | 예약 작업. 작업마다 임대(lease)로 잡으므로 여러 대가 함께 돌아도 중복 실행하지 않는다(ADR-037) |
| 마이그레이션 작업 | 릴리스마다 1회 | `migrate`, 정적 파일, 초기 계정 |
| PostgreSQL 16 | 1(+복제본) | DB 이중화는 관리형 DB나 운영 표준(스트리밍 복제)을 따른다. 이 저장소 범위 밖 |

Docker Compose 참조 구성: `deploy/compose.yaml` 위에 `deploy/compose.ha.yaml`을 겹쳐 씁니다.

```bash
python deploy/configure.py            # 최초 1회, 비밀값은 deploy/.env(0600)에만 생깁니다
docker compose -f deploy/compose.yaml -f deploy/compose.ha.yaml up -d --build --wait
```

프록시 설정은 `deploy/Caddyfile.ha`입니다. 다른 로드밸런서(L4/L7, 쿠버네티스 등)를 쓸 때도 같은 규칙을 지킵니다.

- 상태 확인: `GET /readyz`, 2초 간격, 1회 실패 시 제외. `Host`는 서비스 주소, `X-Forwarded-Proto: https`.
- 연결 실패 재시도: 최대 10초.
- 세션 고정(sticky)은 필요 없습니다.

## 2. 종료 순서 (drain)

웹 컨테이너가 SIGTERM을 받으면 `deploy/run_services.py`가 다음 순서로 멈춥니다.

1. drain 파일을 만들고 `/readyz`가 503(`draining: yes`)을 돌려줍니다. `/healthz`는 계속 200입니다.
2. `DRAIN_SECONDS`(기본 5초) 동안 요청을 계속 처리합니다. 그 사이 프록시가 이 인스턴스를 뺍니다.
3. gunicorn에 SIGTERM을 보내고, 처리 중인 요청은 `GRACEFUL_TIMEOUT`(기본 25초) 안에 끝냅니다.

컨테이너의 정지 유예 시간(`stop_grace_period`, 쿠버네티스는 `terminationGracePeriodSeconds`)은 `DRAIN_SECONDS + GRACEFUL_TIMEOUT`보다 길어야 합니다. 참조 구성은 35초입니다. drain 없이 바로 멈추면 프록시가 이미 넘긴 요청 연결이 끊길 수 있습니다(훈련에서 1건 재현).

## 3. 롤링 업그레이드 순서

1. 새 릴리스의 `check_migration_safety`가 CI에서 통과했는지 확인합니다(4절).
2. 백업을 받습니다(운영 준비 절차 3절).
3. 마이그레이션 작업을 새 이미지로 한 번 실행합니다. 옛 웹 인스턴스는 계속 서비스합니다. 옛 코드는 새 마이그레이션을 모르므로 `/readyz`가 계속 200입니다.
4. 웹 인스턴스를 한 대씩 새 이미지로 바꿉니다. 한 대를 멈추고(2절 순서), 새 인스턴스의 `/readyz`가 200이 된 뒤 다음 대로 넘어갑니다.
5. 작업자를 한 대씩 바꿉니다.
6. 부하 시험(`load_test`)이나 모니터링으로 오류율을 확인합니다.

새 이미지가 마이그레이션 전에 먼저 뜨면 `/readyz`가 `migrations: pending`으로 503을 돌려주므로 프록시가 요청을 보내지 않습니다.

## 4. expand / contract 규칙

롤링 업그레이드 동안에는 옛 코드와 새 스키마가 함께 돕니다. 그래서 스키마 변경은 두 릴리스로 나눕니다.

| 하려는 변경 | 릴리스 N (expand) | 릴리스 N+1 이후 (contract) |
|---|---|---|
| 필드 추가(필수) | `null=True`나 `db_default`로 추가, 새 코드가 값을 채움 | 데이터 채움 확인 후 NOT NULL로 변경(창 작업 또는 확인 기록) |
| 필드 이름 변경 | 새 필드 추가, 양쪽에 쓰기, 기존 데이터 복사 | 옛 필드 제거 |
| 필드 제거 | 코드에서 읽기·쓰기 제거 | 필드 제거 |
| 테이블 제거·이름 변경 | 새 테이블 추가, 코드 전환 | 옛 테이블 제거 |
| 기존 큰 테이블에 색인 추가 | PostgreSQL에서는 `AddIndexConcurrently`(마이그레이션 `atomic = False`) | — |

`python manage.py check_migration_safety`는 기준선(0057) 이후 마이그레이션에서 다음을 찾고, 확인 기록이 없으면 실패합니다. CI `sqlite` job에서 돌아갑니다.

| 등급 | 뜻 | 예 |
|---|---|---|
| BREAKING | 옛 코드가 새 스키마에서 실패 | 필드·테이블 제거·이름 변경, DB 기본값 없는 NOT NULL 추가, 타입·길이 변경 |
| LOCKING | PostgreSQL에서 기존 테이블 쓰기를 막음 | 기존 테이블에 `AddIndex`·`AddConstraint`, 색인 있는 필드 추가 |
| UNKNOWN | 사람이 판단해야 함 | `RunSQL`, `RunPython` |

같은 마이그레이션에서 새로 만든 모델에 대한 색인·제약은 검사하지 않습니다(아직 아무도 쓰지 않음). 의도한 변경이면 마이그레이션 클래스에 근거를 10자 이상 적습니다. 확인 기록이 있는 항목은 실패하지 않지만 목록에 남으므로 릴리스 노트에 옮깁니다.

```python
class Migration(migrations.Migration):
    upgrade_ack = 'contract: x_old_code는 1.4부터 미사용(0061에서 대체 필드 추가)'
```

SQLite는 개발용이므로 이 규칙을 적용받지 않습니다. 다만 SQLite에서 필드를 바꾸면 테이블을 다시 만들면서 조직 경계 트리거가 사라지므로, 해당 마이그레이션에서 트리거를 다시 설치해야 합니다(기존 규칙).

## 5. 무중단이 안 되는 경우

- BREAKING을 확인 기록으로 넘긴 릴리스, PostgreSQL 메이저 버전 업그레이드, DB 서버 교체는 점검 창을 잡고 전체를 멈춘 뒤 진행합니다.
- 큰 테이블의 LOCKING 변경은 사용량이 적은 시간에 하거나 `AddIndexConcurrently`로 바꿉니다.

## 6. 훈련 방법 (개발·스테이징)

1. 웹 2대(`STUDIO_RUN_WORKER=0 PORT=8301/8302 python deploy/run_services.py`)와 프록시를 띄웁니다.
2. `load_test`를 프록시 주소로 돌리는 동안 3절 순서대로 한 대씩 SIGTERM → 새로 기동 → `/readyz` 200 확인을 반복합니다.
3. 오류 0건이면 통과입니다. 결과를 `docs/perf/<날짜>-rolling-upgrade-drill.md`에 남깁니다.
