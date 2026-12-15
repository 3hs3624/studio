# ADR-027 배포 파이프라인 연계 (Jenkins · GitHub Actions)

- 상태: 채택 (2026-12-15)
- 관련: [ADR-019 변경 작업지시](019-change-types-work-orders-ci-updates.md), [ADR-026 그룹웨어 결재 연계](026-groupware-approval-bridge.md)

## 배경

「ITSM 요건」의 연계 항목은 변경 이행 시 Jenkins·GitHub 배포를 ITSM에서 실행하고 결과를 기록하는 기능을 요구한다. 변경 관리 화면은 지금까지 "실제 배포 실행은 연계 도구에서 수행"한다고만 안내했고, 배포 결과와 변경·작업지시 사이의 연결 기록이 없었다.

## 결정

1. **파이프라인 등록 `PipelineConnector`(조직당 여러 개)**
   - 종류: `JENKINS`(작업 URL), `GITHUB`(워크플로 dispatches API 주소 + 브랜치 ref).
   - 주소는 HTTPS이고 허용 호스트에 등록된 호스트만 쓴다. GitHub 주소는 `.../repos/<소유자>/<저장소>/actions/workflows/<워크플로>/dispatches` 형식만 받는다(GitHub Enterprise의 `/api/v3` 접두어 허용).
   - 인증값(Jenkins 사용자·API 토큰, GitHub 토큰)과 회신 서명 비밀값은 암호화 보관하며 응답·화면에 다시 보이지 않는다. 수정 시 비워 두면 기존 값을 유지한다.
   - 연계 관리 권한(`integration.manage`)으로 콘솔 "API · 데이터 연계"에서 등록한다. API: `/api/v1/pipelines`, `/api/v1/pipelines/<id>`.
2. **실행 요청 (`pl_run`)**
   - 조건: 변경이 작업 중(IMPLEMENTING)이고 작업지시가 작업 중(IN_PROGRESS)이며, 요청자가 그 작업지시를 처리할 수 있는 작업자(담당자·대결자)다.
   - 같은 작업지시·같은 파이프라인에 진행 중 실행이 있으면 409 `RUN_IN_PROGRESS`.
   - 명령은 `PipelineRun`(QUEUED)만 기록한다. 외부 호출은 업무 트랜잭션 밖에서 플랫폼 워커가 한다.
   - API: `POST /api/v1/work-orders/<id>/pipeline-runs`. 작업지시 상세 화면에 "배포 실행" 구역과 "배포 파이프라인 실행" 명령을 둔다.
3. **발송 (워커)**
   - Jenkins: `POST <작업 URL>/buildWithParameters`, Basic 인증, 파라미터 `STUDIO_RUN`·`STUDIO_CHANGE`·`STUDIO_WORK_ORDER`.
   - GitHub: `POST <dispatches 주소>`, Bearer 토큰, `{"ref", "inputs": {"studio_run", "studio_change", "studio_work_order"}}`.
   - 성공하면 TRIGGERED. 대상이 명시적으로 거절한 429·503만 2^n분 간격으로 최대 5회 다시 보낸다.
   - 연결 끊김·시간 초과·그 밖의 재시도 가능 오류는 대상이 요청을 이미 받았을 수 있어 다시 보내지 않고 UNKNOWN(결과 불명)으로 둔다. 다시 보내면 배포가 두 번 실행될 수 있기 때문이다. UNKNOWN도 회신으로 실제 결과가 갱신되며, 작업자는 파이프라인에서 확인한 뒤 새 실행을 요청할 수 있다. 그 밖의 오류는 ERROR로 끝낸다.
   - 발송 직전에 작업지시를 잠그고 변경 IMPLEMENTING·작업지시 IN_PROGRESS를 다시 확인한다. 대기 중에 변경·작업지시가 취소·완료됐으면 보내지 않고 CANCELLED(`WORK_NOT_RUNNABLE`)로 끝낸다.
   - 잠금 후에도 상태(QUEUED)와 재시도 시각을 다시 확인해 다중 워커가 백오프를 건너뛰지 않게 한다(ADR-026 Codex 지적 반영).
4. **결과 회신** `POST /api/pipeline/<파이프라인 id>/event` (쿠키 인증 없음)
   - GitHub: `workflow_run` 웹훅. `X-Hub-Signature-256`(본문 HMAC-SHA256)을 검증한다. 웹훅에는 dispatch 입력이 없으므로 워크플로 `run-name`에 `inputs.studio_run`을 넣어 실행 번호를 찾는다. `ping` 등 다른 이벤트는 202로 무시한다.
   - Jenkins(또는 다른 도구): `{"run", "status", "url"}`를 ADR-026과 같은 방식(`X-Studio-Timestamp`·`X-Studio-Signature`, 5분 이내)으로 서명한다. 상태 STARTED·SUCCESS·FAILURE·UNSTABLE·ABORTED를 받는다.
   - 실행은 그 파이프라인의 것이어야 한다(다른 파이프라인 서명으로는 404). 종료 상태(SUCCESS·FAILURE·CANCELLED·ERROR)는 최종이며, 이후 회신은 duplicate로 응답하고 바꾸지 않는다.
   - 실행 기록 링크는 `https://` 주소만 저장한다. 종료 시 요청자 명의 감사 이벤트 `PIPELINE_RUN_FINISHED`를 남긴다.
5. **작업지시 완료는 사람의 판단**: 배포 성공이 작업지시·변경을 자동 완료하지 않는다. 작업자가 결과를 확인해 작업 완료를 기록한다.

## 결과

- 변경 → 작업지시 → 배포 실행 → 결과가 한 기록으로 이어진다.
- 실제 Jenkins·GitHub 연결 시험은 **미검증**이다(테스트는 전송 계층 모의). Jenkins 쪽 회신은 파이프라인 마지막 단계에서 서명한 curl 호출 등 고객 환경 스크립트가 필요하다.
- 마이그레이션 0046: 두 테이블 생성 + 조직 가드 설치.
