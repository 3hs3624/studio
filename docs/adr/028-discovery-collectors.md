# ADR-028 CI 자동 수집기와 수집 어댑터 플러그인

- 상태: 채택 (2026-12-15)
- 관련: [ADR-008 CMDB 대사](008-cmdb-reconciliation-impact-baseline.md), [ADR-023 접수 채널](023-intake-channels-ci-attributes-statistics.md), [ADR-024 접수 어댑터](024-intake-adapter-plugins.md)

## 배경

「ITSM 요건」은 구성항목(CI)을 수집 도구로 자동 등록·갱신하도록 요구한다. 지금까지 CMDB 대사(ADR-008)는 구성 관리자가 API로 정규 레코드를 올리거나, 범용 연계(웹훅) 대상 `cmdb_source`로만 받을 수 있었다. 도구마다 출력 형식이 달라 고객 쪽 변환 스크립트가 필요했다.

## 결정

1. **수집기 `DiscoveryCollector`**: 수집 도구 전용 진입점.
   - 수신 주소: `POST /api/discovery/<수집기 id>`, `Authorization: Bearer <토큰>`. 쿠키 인증은 쓰지 않는다.
   - 토큰은 SHA-256 해시만 저장한다. 등록·재발급 명령의 멱등 응답을 저장한 뒤에 한 번만 발급하므로 재전송 응답에는 토큰이 없다(ADR-023과 같은 방식).
   - 수집기마다 대사 출처(DiscoverySource)와 실행 계정을 지정한다. 실행 계정은 구성 관리 권한(`cmdb.manage`)이 있어야 하고, 수신할 때마다 다시 확인한다.
   - 시간당 호출 한도(1~600, 기본 10)를 둔다. 실패한 호출도 한도에 포함한다.
   - 관리 API: `/api/v1/cmdb/collectors`, `/api/v1/cmdb/collectors/<id>`(구성 관리자). CMDB 화면에 "CI 자동 수집기" 패널을 둔다.
2. **본문 형식**
   - 어댑터 없음: `{"records": [...]}`(ADR-008 대사 레코드, 최대 1,000건).
   - 어댑터 지정: 도구의 원본 JSON을 그대로 받아 플러그인이 레코드로 바꾼다.
3. **플러그인 종류 `discovery_adapter`**(코드 등록, 디지스트 검증. 콘솔은 사용 설정만 한다)
   - `discovery.ansible`: Ansible setup facts. 이름은 fqdn 또는 hostname, 일련번호는 product_serial이다. NA 같은 자리표시 값은 버린다. OS·커널·IP·CPU·메모리·가상화 속성을 채운다.
   - `discovery.aws-ec2`: `aws ec2 describe-instances` 결과. 인스턴스 ID를 일련번호로 쓴다. 종료된 인스턴스는 기본으로 제외한다.
   - `discovery.kubernetes`: `kubectl get nodes -o json` 결과. 노드 systemUUID를 일련번호로 쓰고, 클러스터 이름을 속성으로 넣는다.
   - 어댑터는 입출력과 DB 접근이 없는 순수 함수다.
4. **대사**: 변환된 레코드는 기존 `cmdb.reconcile`을 실행 계정 이름으로 탄다. 출처 우선순위, 식별 규칙, 충돌 검토, 관계, 설치 소프트웨어 처리를 그대로 따른다. 수집기에는 마지막 대사 실행을 남긴다.

## 결과

- 고객 쪽 변환 스크립트 없이 Ansible·AWS·Kubernetes 출력을 그대로 보낼 수 있다.
- `registry.py`가 바뀌어 기존 플러그인의 manifest 디지스트도 바뀐다. 운영 중인 조직은 플러그인 설정을 다시 검증하고 저장해야 한다(ADR-024와 같음).
- 끌어오기(pull)형 수집(vCenter API, 클라우드 API 직접 호출)은 자격 증명 관리와 스케줄이 필요하다. 이번 범위에서 제외하고 후속으로 둔다.
- 실제 도구 연결은 **미검증**이다. 시험은 각 도구의 공개 출력 형식 예시로만 했다.
- 마이그레이션 0047: 테이블 생성과 조직 가드 설치.
