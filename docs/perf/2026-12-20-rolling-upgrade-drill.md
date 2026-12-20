# 롤링 재시작 훈련 기록 (L2, 2026-12-20)

- 관련: [ADR-048](../adr/048-rolling-upgrade-and-ha.md), [운영 절차](../zero-downtime-upgrade.md)
- 환경: 개발 컨테이너(4 vCPU, 15 GB), PostgreSQL 16 로컬, `DEBUG=0`, 웹 2대(각 gunicorn 26.2.0 worker 2개, `deploy/run_services.py`, `STUDIO_RUN_WORKER=0`), 프록시 Caddy 2.10.2(`deploy/Caddyfile.ha`와 같은 분산·상태 확인 규칙, TLS 없이 :8400)
- 데이터: `seed_load`로 만든 조직(장애 10만 건, 담당자 20명, 요청자 80명)
- 부하: 가상 사용자 40명, 반복 간격 평균 5초, 램프업 15초, 측정 180초(포화 이하 부하)

## 진행

| 시각(UTC) | 사건 |
|---|---|
| 11:16:16 | `migrate` 실행(expand 단계 자리, 적용할 마이그레이션 없음) |
| 11:16:18 | 웹 8301에 SIGTERM, 즉시 drain(`/readyz` 503) |
| 11:16:23 | 웹 8301 종료(drain 5초 후 gunicorn 정상 종료) |
| 11:16:24 | 새 웹 8301 기동, `/readyz` 200 |
| 11:17:04 | 웹 8302에 SIGTERM, drain |
| 11:17:10 | 웹 8302 종료 |
| 11:17:10 | 새 웹 8302 기동, `/readyz` 200 |

## 결과

- 가상 사용자 40명 · 측정 구간 189초 · 반복 1,365회 · 요청 4,215건 · 처리량 22.3 req/s
- 오류 0건 (0.00%) · 전체 p50 118ms · p95 348ms · p99 446ms
- 로그인 40건 · 실패 0건 · p95 520ms

| 단계 | 요청 | 오류 | p50 (ms) | p95 (ms) | p99 (ms) | 최대 (ms) |
|---|---|---|---|---|---|---|
| GET / | 1,282 | 0 | 117 | 294 | 410 | 520 |
| GET /api/v1/incidents?scope=mine | 1,039 | 0 | 65 | 266 | 382 | 506 |
| GET /api/v1/incidents?scope=queue | 244 | 0 | 72 | 253 | 350 | 392 |
| GET /portal/incidents | 1,038 | 0 | 128 | 330 | 425 | 563 |
| GET /work/incidents | 244 | 0 | 151 | 317 | 377 | 553 |
| GET /work/incidents/<id> | 244 | 0 | 338 | 508 | 634 | 799 |
| POST /api/v1/incidents | 124 | 0 | 90 | 273 | 323 | 330 |

판정: 통과

## 비교: drain 없이 멈춘 경우

같은 구성에서 drain 없이 gunicorn에 바로 SIGTERM을 보낸 훈련(사용자 40명, 간격 2초로 포화 상태)에서는 4,661건 중 1건(`POST /api/v1/incidents`)이 프록시와 웹 사이 연결 끊김(connection reset)으로 실패했습니다. 종료 직전 커널이 받아 둔 연결이 처리되지 못한 경우입니다. 이 결과로 종료 전 drain 단계를 넣었습니다. 같은 실행에서 `kill -HUP`(gunicorn worker 교체) 구간은 오류가 없었습니다.

## 한계

- Docker Compose 참조 구성(`compose.ha.yaml`)은 설정 검증(`docker compose config`)만 했습니다. 이 컨테이너에서는 이미지 빌드에 필요한 Debian 패키지 저장소에 접속할 수 없어 실제 기동은 **미검증**입니다. 프록시·웹 동작은 같은 규칙의 Caddy와 같은 기동 스크립트로 훈련했습니다.
- 실제 스키마 변경이 있는 업그레이드(expand 마이그레이션 적용 후 교체)는 다음 실제 마이그레이션이 생길 때 같은 절차로 다시 측정합니다.
- 운영 사양·관리형 로드밸런서 환경 수치는 고객 환경 확정 후 측정합니다.
