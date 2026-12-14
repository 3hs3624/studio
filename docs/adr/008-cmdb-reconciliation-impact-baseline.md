# ADR-008: CMDB 대사·영향 분석·기준선 (로드맵 D단계)

- 상태: 채택 (2026-12-13)
- 관련: CFG-02(관계), CFG-03(수집·식별·대사), CFG-04(영향 분석·기준선), ADR-006(변경 위험도)

## 배경

기존 `ConfigurationItem`은 번호·이름·유형·상태만 있는 조회 대상이었고 관계, 출처, 등록·수정 경로가 없었습니다. 변경 위험도는 직접 연결한 CI 수만 반영했습니다(ADR-006 한계).

## 결정

1. **데이터 모델(마이그레이션 0028)**: CI에 일련번호, 자산 연결, 수집 속성(`attributes` JSON), 속성별 소유 출처(`attribute_sources`), 최초 출처, 병합 대상(`merged_into`), `row_version`을 추가합니다. 상태는 ACTIVE·INACTIVE·RETIRED·MERGED로 제한하고(기존 자유 입력값은 INACTIVE로 정규화), MERGED는 병합 대상이 반드시 있어야 합니다. 새 테이블: `CIRelation`(방향 있는 관계, 자기 참조 금지, 유형 5종), `DiscoverySource`(우선순위 1~999), `ReconciliationRun`, `ReconciliationConflict`, `CIBaseline`.
2. **관계 방향**: `source → target`은 "source가 target에 기댄다"입니다(DEPENDS_ON, RUNS_ON, USES, HOSTED_BY). target 장애가 source에 영향을 줍니다. CONNECTS_TO만 양방향으로 전파합니다. 의존 계열(DEPENDS_ON·RUNS_ON·HOSTED_BY)은 순환을 거부합니다.
3. **식별 규칙**: CI 번호 → 일련번호 → 이름+유형 순으로 찾습니다. 병합된 CI 번호는 살아남은 CI로 이어집니다. 후보가 둘 이상이면 아무것도 쓰지 않고 AMBIGUOUS 충돌을 만듭니다. 후보가 없으면 출처 소유의 새 CI를 만듭니다.
4. **출처 우선순위(속성 단위)**: 각 속성은 마지막으로 값을 정한 출처를 기억합니다. 들어온 출처의 우선순위 숫자가 소유 출처보다 작거나 같으면 덮어쓰고, 크면 값이 다를 때 ATTRIBUTE 충돌을 만듭니다. 화면 수정(MANUAL)은 우선순위 0으로 항상 이깁니다. 관리자가 기각한 같은 값은 다시 올리지 않습니다.
5. **중복**: 같은 일련번호를 가진 활성 CI가 둘 이상이면 DUPLICATE 충돌을 만듭니다. 병합은 장애·요청 연결(`TicketResource`), 변경 연결(`ChangeCI`), 관계를 살아남은 CI로 옮기고 중복 CI는 삭제하지 않고 MERGED로 남깁니다(감사 추적).
6. **명령 경로**: `cmdb_` 명령은 `services.execute`를 거쳐 멱등키·`row_version`·감사·outbox가 적용됩니다. 권한 `cmdb.manage`(내장 역할 CONFIGURATION_MANAGER), 조회는 `resource.read`. 검증만(dry_run)은 행별 savepoint를 되돌립니다.
7. **수집 경로**: 화면·API(`POST /api/v1/cmdb/reconcile`)와 기존 연동 관리 Webhook 수신(설정 `cmdb_source`)을 지원합니다. Webhook은 실행 계정(run_as)이 `cmdb.manage`를 가져야 합니다. 특정 수집 도구(SCCM, 에이전트 등) 전용 커넥터는 만들지 않고, 도구 출력을 레코드 형식으로 매핑합니다.
8. **영향 분석**: 너비 우선 탐색, 최대 6단계·500개 노드. 결과에 열린 장애·요청 수와 진행 중 변경 수를 붙이고, 조회 권한 밖 CI는 건수만 알립니다.
9. **변경 위험도 보정**: 위험도 계산의 CI 수를 "직접 연결 CI + 그 CI에 기대는 CI(3단계)"로 바꿉니다. 5개 이상이면 한 단계 올립니다(ADR-006 규칙 유지). 변경 상세에 영향 CI 수를 표시합니다.
10. **기준선**: 현재 CI(병합 제외)와 관계 전체를 JSON 스냅샷으로 저장합니다(최대 2만 CI [추정]). 기준선끼리 또는 기준선과 현재 구성을 비교해 추가·제거·변경(필드·속성 단위)·관계 추가·제거를 보여 줍니다.

## 결과와 한계

- 0027(B단계)은 SQLite에서 `desk_rolegrant` 테이블을 재생성하면서 조직 경계 트리거를 잃었습니다. 0028이 RoleGrant와 CI 관련 테이블의 트리거를 내렸다가 다시 겁니다(PostgreSQL은 테이블 재생성이 없어 영향 없음).
- 수집 속성은 스키마 없는 JSON입니다. CI 유형별 속성 정의·검증(CFG-01 확장)은 후속입니다.
- 관계·영향은 CI끼리만 다룹니다. 서비스 카탈로그 항목·자산과 CI의 영향 연결, 토폴로지 그래프 화면은 후속입니다.
- 기준선 스냅샷 크기와 2만 CI 상한, 10만 건 규모 영향 탐색 성능은 실측 전이라 [추정]입니다.
