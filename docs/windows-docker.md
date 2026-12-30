# Windows PC에서 Docker로 실행하고 개발계 구성을 운영계로 옮기기

기준일: 2026-12-24. 결정 배경은 [ADR-066](adr/066-one-command-pc-installation.md)입니다. PC 안에서만 접속하는 구성이며, 다른 PC에서 접속하는 서버는 [HTTPS 구성](temporary-local-access.md)을 씁니다.

## 1. 준비

1. [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)를 WSL 2 방식(기본값)으로 설치하고 실행합니다. 회사 규모에 따라 유료 구독이 필요할 수 있으니 [라이선스 조건](https://docs.docker.com/subscription-billing/desktop-license/)을 확인하십시오.
2. [Git for Windows](https://git-scm.com/download/win)를 설치합니다. Git 없이 GitHub의 "Download ZIP"을 풀어도 됩니다.

Python, PostgreSQL, 인증서 설치는 필요 없습니다.

## 2. 실행

PowerShell에서 실행합니다.

```powershell
git clone https://github.com/3hs3624/studio.git
cd studio
docker compose up -d --build --wait
docker compose exec web python deploy/local_pc/start.py accounts
```

마지막 명령이 계정과 비밀번호를 보여 줍니다. http://localhost:8000 에 접속합니다.

| 계정 | 용도 |
|---|---|
| temp-admin | 시스템 관리자, 운영 콘솔 |
| temp-manager | 서비스 담당자 |
| temp-employee | 요청 사용자 |
| temp-assets | 자산·재고 담당자 |
| temp-buyer | 구매 담당자 |

처음에는 이미지를 받고 DB와 예시 데이터를 만드느라 몇 분 걸립니다. 비밀번호와 비밀키는 설치할 때 무작위로 만들어 Docker 볼륨에만 둡니다.

## 3. 관리

| 할 일 | 명령 |
|---|---|
| 멈추기(데이터 유지) | `docker compose down` |
| 다시 켜기 | `docker compose up -d --wait` |
| 새 버전으로 올리기 | `git pull` 후 `docker compose up -d --build --wait`. 2026-12-28 이전 설치본은 [PostgreSQL 올리기](postgresql-upgrade.md)를 먼저 한 번 실행 |
| 상태·로그 | `docker compose ps`, `docker compose logs web --tail 80` |
| DB 백업 | `docker compose exec database pg_dump -U studio_owner -d studio -Fc -f /tmp/studio.dump` 후 `docker compose cp database:/tmp/studio.dump .` |

`docker compose down -v`는 DB와 비밀번호까지 지웁니다. 처음부터 다시 만들 때만 쓰십시오.

설정은 실행 전에 환경 변수로 바꿉니다(PowerShell은 `$env:STUDIO_PORT = '8010'`).

| 변수 | 기본값 | 의미 |
|---|---|---|
| `STUDIO_PORT` | 8000 | 접속 포트 |
| `STUDIO_SAMPLE_DATA` | 1 | 0이면 예시 데이터를 넣지 않음 |
| `STUDIO_ENVIRONMENT` | development | 첫 로그인의 "운영 환경 선택"에서 미리 골라 둘 환경(development, staging, production). 고른 뒤에는 운영 콘솔에서 바꿈 |
| `STUDIO_BUILD_CA` | 없음 | 회사 보안 장비가 HTTPS를 검사할 때 회사 루트 인증서(PEM) 경로 |

문제 해결:

- `service "upgrade-check" didn't complete`: 이전 버전 데이터가 있습니다. [PostgreSQL 올리기](postgresql-upgrade.md)를 실행합니다.
- `port is already allocated`: `STUDIO_PORT`를 바꿉니다.
- 빌드 중 `CERTIFICATE_VERIFY_FAILED`: `STUDIO_BUILD_CA`를 지정합니다.
- `Cannot connect to the Docker daemon`: Docker Desktop을 먼저 실행합니다.

## 4. 개발계와 운영계를 한 PC에 띄우기

프로젝트 이름(`-p`)과 포트를 다르게 주면 DB까지 분리된 두 환경이 됩니다.

```powershell
# 개발계: http://localhost:8010
$env:STUDIO_PORT='8010'; $env:STUDIO_ENVIRONMENT='development'; $env:STUDIO_SAMPLE_DATA='1'
docker compose -p studio-dev up -d --build --wait
docker compose -p studio-dev exec web python deploy/local_pc/start.py accounts

# 운영계: http://localhost:8100
$env:STUDIO_PORT='8100'; $env:STUDIO_ENVIRONMENT='production'; $env:STUDIO_SAMPLE_DATA='0'
docker compose -p studio-prod up -d --build --wait
docker compose -p studio-prod exec web python deploy/local_pc/start.py accounts
```

- 이후 명령에도 같은 `-p`를 붙입니다. 다시 켤 때는 그 환경의 변수도 같은 값으로 지정합니다.
- 두 환경의 로그인 쿠키는 이름과 호스트가 같아 한 브라우저에서 서로 로그아웃시킵니다. 한쪽은 시크릿 창이나 다른 브라우저로 여십시오.

## 5. 개발계 구성을 운영계로 배포하기

소스 변경은 Git으로(`git pull` 후 재빌드), 화면에서 만든 구성은 구성 패키지로 옮깁니다. 콘솔 > 업무 구성 > 구성 패키지(`/console/packages`)를 씁니다.

1. **운영계 준비(처음 한 번).** 콘솔에서 승인자 계정을 만들고 솔루션 운영자 역할을 줍니다. 요청·적용하는 사람과 승인자는 달라야 합니다. 요청·적용하는 관리자에게는 옮길 내용에 맞는 역할도 필요합니다. SLA·카탈로그·규칙·유형별 프로세스는 서비스 관리자, CI 유형 속성은 구성 관리자 역할입니다. 부족하면 화면에 표시됩니다.
2. **개발계.** 워크플로·화면을 게시하고, 객체 연결이 새 게시 버전을 가리키는지 확인한 뒤 "전체" JSON을 내려받습니다.
3. **운영계, 관리자.** "이관 요청"에 파일을 올립니다. 현재 값과 패키지 값이 구성 요소별로 비교됩니다. 이 단계에서는 아무것도 바뀌지 않습니다.
4. **운영계, 관리자.** 옮기지 않을 구성 요소는 "제외"를 고르고 "다시 비교하고 승인 요청"을 누릅니다. 검증 실패가 있으면 사유가 나오고 승인 요청으로 넘어가지 않습니다.
5. **운영계, 승인자.** 비교 내용을 보고 승인하거나 반려합니다.
6. **운영계, 관리자.** "운영 구성에 적용"을 누릅니다. 하나라도 실패하면 전부 되돌아갑니다. 승인 뒤에 운영계의 해당 값이 바뀌었으면 적용이 거부되므로 다시 비교합니다.

혼자 쓰는 개발계에서 승인 없이 가져오려면 시스템 속성 `package.approval_required`를 false로 바꿉니다. 운영계에서는 바꾸지 마십시오.

### 옮겨지는 것과 따로 설정할 것

| 옮겨짐 | 옮겨지지 않음(운영계에서 따로 설정) |
|---|---|
| 엔티티, 확장 속성, 관계, 숫자·테이블 도메인, 공통코드 | 게시하지 않은 초안 |
| 상태 전이, 세부 상태, 워크플로·결재선·화면의 게시본과 연결, 유형별 프로세스 | 사용자, 그룹 구성원, 역할 보유자 |
| 단계 설정(표준 워크플로우를 열어 게시한 경우) | API 정의·연계 채널·알림 채널·SSO와 인증값 |
| 조건식, 액션, 에스컬레이션, 통신 템플릿, 목록, 서명, 데이터 제한 | 보안 정책, `package.approval_required` 속성 |
| 앱 화면, 시작 센터, 메뉴 배치, 시스템 속성 | 보고서(만든 사람 소유), SLA 계약, 업무 데이터 |
| 부서, 그룹, 사용자 정의 역할, 역할별 메뉴·데이터 범위, 부서·그룹에 준 역할 | |
| 서비스 카탈로그, SLA 정책·업무 달력, 적기처리 기준, SLM KPI, CI 유형 속성 | |
| 우선순위 표, 이관 경로, 자동 할당 규칙, 결정 테이블 | |

### 주의

- **연결은 버전을 따라가지 않습니다.** 개발계에서 워크플로 새 버전을 게시해도 객체 연결이 이전 버전이면, 운영계에 정의는 올라가도 연결은 이전 버전으로 남습니다. 개발계에서 연결을 새 버전으로 바꾼 뒤 내보내십시오. 패키지 JSON의 `object_workflow` 값이 `@process:코드#번호`이면 이전 버전에 고정된 상태입니다. 번호는 환경마다 따로 매겨지므로 고정된 채로 옮기지 마십시오.
- **삭제는 옮겨지지 않습니다.** 개발계에서 사용 중지로 바꾼 뒤 옮깁니다.
- **진행 중인 건은 기존 버전으로 끝납니다.** 새 버전은 새로 등록한 건부터 적용됩니다.
- **되돌리기.** 적용한 이관 요청에서 "적용 전 구성 내려받기"를 누르면 바뀐 구성 요소의 이전 값이 패키지로 나옵니다. 이 파일을 새 이관 요청으로 올리면 이전 값으로 돌아갑니다. 새로 생긴 구성 요소는 지워지지 않으므로 사용 중지하십시오. 중요한 적용 전에는 DB도 백업하십시오.
- **사람을 가리키는 설정은 로그인 ID가 같아야 합니다.** 카탈로그 승인자, 지정 담당자가 해당합니다. 운영계에 같은 ID가 없으면 검증 실패로 나오며, 계정을 만들거나 그 구성 요소를 제외합니다.
- 2026-12-24 이전에 만든 환경은 기본 그룹 "IT 서비스 데스크"의 코드가 환경마다 다릅니다(`G_`로 시작). 코드는 바꿀 수 없으므로 운영계에 개발계와 같은 코드의 그룹을 만들어 맞춥니다. 이름도 겹칠 수 없으니 운영계의 기존 그룹 이름을 먼저 바꾸십시오.

### 확인 기록 (2026-12-24)

Linux 컨테이너에서 이 구성으로 개발계·운영계를 띄우고 실제로 옮겼습니다.

- 1차: 구성 요소 44개 중 16개 생성, 28개 변경 없음, 실패 0. 운영계에 새로 등록한 문제가 옮겨 온 워크플로로 시작됨.
- 재실행: 44개 모두 변경 없음.
- 2차(워크플로 단계 추가, 속성 이름 변경): 3개 갱신. 진행 중이던 건은 버전 1을 유지. 연결을 새 버전으로 바꿔 다시 옮긴 뒤 버전 2로 연결됨.
- 고친 문제: 64KB가 넘는 패키지를 거부하던 제한(8MB로 변경), 설치마다 달라 워크플로 이관을 막던 기본 그룹 코드(`IT_SERVICE_DESK`로 고정).
- 이관 요청 절차(ADR-067): 구성 요소 57개를 비교해 신규 12개, 동일 45개. 승인 없이 바로 가져오기는 `PACKAGE_APPROVAL_REQUIRED`로 거부됨. 승인 요청, 다른 계정의 승인, 적용을 거쳐 12개 생성, 실패 0. 적용 뒤 다시 비교하면 57개 모두 동일. 검증 때는 운영계에 승인자 계정과 적용자 권한을 미리 만들어 두었음.
- 값을 바꾼 패키지(역할 권한, SLA 시간·휴일, 워크플로 단계 이름, 카탈로그 승인자)는 항목별 현재 값과 패키지 값이 표시되고, 운영계에 없는 사용자를 가리키는 카탈로그는 검증 실패로 표시됨.
- **미검증**: 실제 Windows PC의 Docker Desktop에서의 실행, 외부 API를 부르는 워크플로의 이관.
