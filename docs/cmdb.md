# CMDB 대사·영향 분석·기준선

설계 결정은 [ADR-008](adr/008-cmdb-reconciliation-impact-baseline.md). 화면 `/work/cmdb`(메뉴: IT서비스 → 구성 관리 → CMDB 대사·영향·기준선), 권한 `cmdb.manage`(내장 역할 구성 관리자 CONFIGURATION_MANAGER), 조회는 `resource.read`.

## 구성항목과 관계

| 작업 | 화면 | API |
|---|---|---|
| CI 등록·수정 | `/work/cmdb`, `/work/cmdb/cis/<id>` | `POST /api/v1/cmdb/cis`, `POST /api/v1/cmdb/cis/<id>` (`expected_version`, `reason`) |
| 관계 추가·해제 | CI 상세 "관계" | `POST /api/v1/cmdb/relations {action: ADD/REMOVE, source_id, target_id, type, reason}` |
| 영향 분석 | CI 상세 "영향 분석" | `GET /api/v1/cmdb/cis/<id>/impact?direction=impacted|dependencies&depth=1~6` |
| 병합 | CI 상세 "중복 CI 병합" | `POST /api/v1/cmdb/merge {survivor_id, duplicate_id, reason}` |

관계 유형: DEPENDS_ON(의존), RUNS_ON(실행 기반), USES(사용), HOSTED_BY(호스팅), CONNECTS_TO(연결, 양방향). `A → B`는 A가 B에 기댄다는 뜻이며 B 장애가 A에 영향을 줍니다.

## 수집 출처와 대사

1. 출처 등록: 코드, 이름, 우선순위(1~999, 작을수록 우선). MANUAL은 예약어이며 사람이 화면에서 고친 값은 항상 우선합니다. 0028 이전부터 있던 CI는 속성별 소유자가 없으므로 CI의 출처(MANUAL)를 소유자로 보아, 수집 값이 다르면 덮어쓰지 않고 속성 충돌로 올립니다.
2. 대사 실행: `POST /api/v1/cmdb/reconcile {source, records, dry_run, reason}` 또는 연동 관리 Webhook 설정에 `cmdb_source`(+`items_path`)를 지정. 레코드 형식:

```json
[{"ci_no": "SRV-01", "serial_number": "SN1", "name": "웹 서버", "type": "SERVER",
  "attributes": {"os": "Linux", "ram_gb": 16},
  "relations": [{"type": "RUNS_ON", "target_ci_no": "VM-01"}]}]
```

3. 결과 건수: created, updated, unchanged, conflicts, relations, failed(행별 오류 최대 200개). 수집 관계도 화면과 같이 의존 순환(RUNS_ON·HOSTED_BY·DEPENDS_ON)을 만들면 그 관계만 건너뛰고 `RELATION_CYCLE` 오류를 남깁니다. 레코드에 `software: [{"name", "version"}]`가 있으면 그 CI의 설치 소프트웨어를 갱신하고 software 건수를 더합니다(SAM, [ADR-010](adr/010-sam-reports-hr-sync.md)).

수집 도구가 직접 보내는 경우에는 CI 자동 수집기를 씁니다([ADR-028](adr/028-discovery-collectors.md)). 수집기 토큰으로 `POST /api/discovery/<id>`에 정규 레코드나 도구 원본(Ansible facts·AWS EC2·Kubernetes 노드, 수집 어댑터 플러그인)을 보내면 위와 같은 대사를 수집기 실행 계정 이름으로 실행합니다.

| 충돌 | 생기는 경우 | 반영(ACCEPT) | 기각(REJECT) |
|---|---|---|---|
| 속성 충돌 | 우선순위가 낮은 출처가 다른 값을 보냄 | 값을 적용하고 그 출처를 소유자로 | 현재 값 유지, 같은 값은 다시 올리지 않음 |
| 식별 모호 | 일련번호 또는 이름+유형 후보가 둘 이상 | 후보 중 선택한 CI에 적용, 선택 없으면 새 CI 생성 | 무시 |
| 중복 의심 | 같은 일련번호의 활성 CI가 둘 이상 | 남길 CI를 골라 병합 | 중복 아님으로 처리 |

## 기준선

`/work/cmdb` "기준선"에서 현재 구성을 저장하고, 기준선 화면에서 현재 구성 또는 다른 기준선과 비교합니다. API: `POST /api/v1/cmdb/baselines {name, note}`, `GET /api/v1/cmdb/baselines/<id>/compare?with=current|<id>`. CI 상세의 관계와 기준선 비교 결과는 조회자의 ROW 데이터 제한으로 보이지 않는 CI(와 그 관계)를 빼고 보여 줍니다.

## 변경 관리 연계

CI 상세의 "변경 예정"에는 진행 중인 변경이 바꿀 속성의 현재 값과 변경 값이, "프로세스 이력"에는 이 CI를 사용한 장애·서비스요청·문제·변경이 티켓 링크와 함께 나옵니다. 변경 반영 값은 사람이 고친 값(MANUAL)으로 기록되어 수집 대사보다 우선합니다([ADR-019](adr/019-change-types-work-orders-ci-updates.md)).

변경 위험도 계산의 CI 수는 직접 연결 CI와 그 CI에 기대는 CI(3단계)를 합친 값입니다. 5개 이상이면 위험도가 한 단계 오릅니다. 변경 상세 "위험 · 일정"에 영향 CI 수가 표시됩니다.


## CI 기본항목·유형별 속성

`CiTypeAttribute`로 CI 속성을 정의합니다([ADR-023](adr/023-intake-channels-ci-attributes-statistics.md)). 적용 유형이 공백이면 모든 CI의 기본항목(설치일자·위치·라이선스 기본 제공)이고, 유형을 지정하면 그 유형 CI에만 적용됩니다. 값은 CI 속성(`attributes`)에 저장되므로 대사·기준선·비교·변경 예정과 그대로 연동됩니다. 화면·API의 수동 등록·수정 시 자료형(문자·숫자·날짜 YYYY-MM-DD·예/아니오)과 필수 항목을 검증하고, 수집 출처 값은 출처 소유 원칙에 따라 검증으로 막지 않습니다.

## 담당 그룹 · 직접 수정 제한 · 폐기 조건 (2026-12-25, [ADR-070](adr/070-standard-process.md) 결정 37·38)

구성항목 상세(`/cis/<id>`)에서 [정보 수정], [담당 그룹 지정], [가동 · 중지], [폐기]를 합니다. 담당 그룹 구성원은 이름·위치·설명을 고칠 수 있고, 나머지는 구성 관리자가 합니다. 고친 앞뒤 값은 감사 기록에 남습니다.

| 설정(표준 워크플로우 `CMDB_CI`) | 기본값 | 표준 패키지 |
|---|---|---|
| 직접 수정(`ci_edit`, 운영 단계) | 모든 항목 | 이름·위치·설명·담당 그룹·자산 연결만. 나머지는 처리 중인 변경으로만 |
| 등록할 때 담당 그룹(`ci_owner`, 운영 단계) | 선택 | 필수 |
| 폐기 조건(`retire_check`, 폐기 단계) | 제한 없음 | 가동 중인 서비스(유형 `SERVICE`)가 의존하면 폐기 불가 |

[구성항목 등록] 창은 담당 그룹, 이 구성항목을 쓰는 연결 서비스, 모든 유형의 기본 항목과 고른 유형의 속성, 설명을 받습니다. 연결 서비스를 고르면 그 서비스가 의존하는(`DEPENDS_ON`) 관계가 함께 생깁니다. API는 `owner_group_id`, `service_id`입니다([ADR-115](adr/115-what-each-stage-takes.md)).

직접 수정을 제한하면 상태·유형·일련번호·그 밖의 속성·관계를 바꿀 때 `change_id`가 필요합니다. 그 구성항목을 대상으로 하고 일정 확정이나 작업 중인 변경이어야 하며, 없으면 `CHANGE_REQUIRED`, 맞지 않으면 `INVALID_CHANGE`입니다. 폐기 조건은 변경에 폐기를 예약할 때와 반영할 때도 확인합니다(`CI_IN_USE`). 화면의 상태 이름은 ACTIVE가 가동, INACTIVE가 중지입니다.

정기 확인 회차, 차이 목록만 만드는 수집, 자산과의 1:1 연결, 관계 종류 추가는 [구성·자산의 표준 규칙](resource-steps.md)에 있습니다. 중지한 구성항목은 영향 범위에서 빠집니다.
