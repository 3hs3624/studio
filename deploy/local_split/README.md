# 로컬 AP·DB 분리 Docker 구성

기존 Render 서비스와 Neon DB를 유지한 채 **새 로컬 설치**를 구성합니다.
Render/Neon의 운영 데이터나 계정을 자동 복제하지 않으며, 기존 서비스 설정도 변경하지 않습니다.

## 구성

| 프로젝트 | 컨테이너 | 역할 |
|---|---|---|
| itsm-local-db | database | PostgreSQL 19, 영속 데이터 볼륨 |
| itsm-local-ap | initialize | 스키마 마이그레이션 및 최초 계정 생성 후 종료 |
| itsm-local-ap | web | 사용자 포털·운영 콘솔·API, Gunicorn |
| itsm-local-ap | proxy | HTTPS 종료, 웹 요청 전달, 로컬 CA |

AP와 DB는 서로 다른 Compose 프로젝트입니다. 기본 구성은 **한 PC에서 AP와 DB 컨테이너를 분리**합니다. 서버 두 대에 나누어 설치하려면 [AP서버와 DB서버를 따로 설치](#ap서버와-db서버를-따로-설치)를 보십시오.
한 PC 구성에서는 DB 프로젝트가 만드는 전용 Docker 네트워크에 AP가 연결됩니다.
DB와 web은 호스트 포트를 공개하지 않습니다. proxy만 포트를 열며, 기본값은 이 PC 안에서만 접속되는 127.0.0.1의 18080/18443입니다. 다른 PC에서도 접속하려면 [다른 PC에서 접속](#다른-pc에서-접속)을 보십시오.

## 준비

- Docker Desktop 또는 Docker Engine + Compose v2.24 이상
- Python 3.10 이상 (Windows에서는 아래 python3 대신 python 사용)
- 소스 저장 공간 외에 Docker 이미지·DB를 위한 여유 디스크 최소 4GB 권장
- 저장소의 main 브랜치

저장소 최상위 폴더에서 실행합니다.

```bash
git clone --branch main https://github.com/3hs3624/studio.git
cd studio
python3 deploy/local_split/control.py configure
python3 deploy/local_split/control.py check-config
python3 deploy/local_split/control.py up
python3 deploy/local_split/control.py verify
```

이미 소스를 내려받으셨다면 clone을 반복하지 말고 해당 브랜치의 최신 소스를 사용하십시오.
configure는 기존 .env.ap/.env.db가 있으면 **덮어쓰지 않습니다**.
이전에 시험 구성한 파일이 남아 있다면 기존 파일·DB 볼륨을 보존하고, 새 빈 소스 폴더와 다른 --name으로 검증하십시오.
다른 스택을 동시에 실행할 때는 --http-port와 --https-port도 다르게 지정해야 합니다.

## 접속 및 계정

**https://localhost:18443/login/**

up이 내보낸 deploy/local_split/local-root.crt를 해당 PC의 신뢰할 루트 인증서로 등록하십시오.
직접 만든 로컬 스택의 인증서인지 확인하고 등록하며, 브라우저의 인증서 검증을 끄지 마십시오.
Windows는 현재 사용자 인증서 관리자의 신뢰할 수 있는 루트 인증 기관, macOS는 키체인 접근의 신뢰 설정을 사용합니다.
verify는 이 CA를 명시적으로 신뢰하므로 OS 인증서 등록 전에도 HTTPS 검증을 수행할 수 있습니다.

최초 관리자 계정은 **admin**입니다.
자동 생성된 비밀번호는 **deploy/local_split/access/accounts.json**에서 확인하십시오.
나머지 manager, employee, assets, buyer도 이 파일에 각각 다른 비밀번호로 기록됩니다.
운영 콘솔은 시스템 관리자·개발자·운영자·서비스 관리자 역할만 접근할 수 있으며, 최초 계정 중에는 admin과 manager가 해당합니다. manager에게는 서비스 설정 메뉴만 보입니다.
`temp-`로 시작하는 이름으로 설치한 곳은 다음 `up`에서 이름과 이 파일이 함께 바뀌고 비밀번호는 그대로입니다([ADR-104](../../docs/adr/104-names-of-the-first-accounts.md)).
새 로컬 설치이므로 Render 로그인 비밀번호와 같지 않습니다.

.env.ap, .env.db, access/accounts.json, backups는 비공개 파일입니다.
POSIX에서는 설정/계정 파일을 0600으로 생성합니다. Windows에서는 사용자 폴더의 NTFS 접근 권한도 확인하십시오.
설정 파일이나 계정 파일이 손실된 상태에서 configure를 다시 실행하면 기존 DB 비밀번호와 맞지 않으므로, 원래 파일을 복구해야 합니다.

## 다른 PC에서 접속

AP서버의 이름이나 IP를 정해 설정하면 사내의 다른 PC에서 `https://그이름/`으로 접속합니다. 이름을 쓰려면 사내 DNS에 그 이름이 등록돼 있어야 합니다. 등록할 수 없으면 IP를 그대로 씁니다.

| 상황 | 명령 |
|---|---|
| 새로 설치 | `python3 deploy/local_split/control.py configure --hostname studio.회사도메인` 후 `up` |
| 이미 설치함 | `python3 deploy/local_split/control.py access --hostname studio.회사도메인` 후 `ap-up` |

- 포트는 443과 80을 씁니다. 다른 프로그램이 쓰고 있으면 `--https-port 8443 --http-port 8080`처럼 바꿉니다.
- 서버의 네트워크 카드가 여러 개면 `--bind 10.0.0.5`처럼 접속을 받을 주소를 지정합니다.
- 서버 방화벽에서 사내망에만 443과 80을 허용하십시오. 인터넷에 공개하는 용도로는 검증하지 않았습니다.
- `access`는 비밀번호와 데이터를 바꾸지 않습니다. 이전 주소로는 접속할 수 없게 됩니다.

인증서는 둘 중 하나를 고릅니다.

| 방법 | 설정 | 접속하는 PC에서 할 일 |
|---|---|---|
| 회사 인증서 | `--tls-cert server.crt --tls-key server.key`를 추가. 인증서 파일에는 중간 인증서까지 넣음 | 회사 루트 인증서가 이미 배포돼 있으면 없음 |
| 자체 인증서(기본값) | 추가 설정 없음 | `deploy/local_split/local-root.crt`를 신뢰할 수 있는 루트 인증 기관에 등록 |

회사 인증서는 만료 전에 새 파일로 `access`를 다시 실행하고 `ap-up`을 실행합니다. 자체 인증서는 자동으로 갱신됩니다. 개인 키는 `deploy/local_split/tls`에 0600으로 저장하며 Git과 이미지에 넣지 않습니다.

회사 인증서를 쓸 때 `verify`가 인증서를 신뢰하지 못하면 `--tls-ca 회사루트.crt`를 함께 지정합니다.

## AP서버와 DB서버를 따로 설치

두 서버 모두 [준비](#준비) 항목을 갖추고 저장소를 받습니다. 두 서버의 소스는 같은 버전이어야 합니다. 아래 예는 DB서버가 10.0.0.12, AP서버가 10.0.0.11입니다.

**1. DB서버에서**

```bash
python3 deploy/local_split/control.py configure-db --db-host 10.0.0.12 --ap-address 10.0.0.11
python3 deploy/local_split/control.py db-up
python3 deploy/local_split/control.py connection
```

`connection`이 `deploy/local_split/db-connection.json`을 만듭니다. DB 비밀번호가 들어 있으므로 scp처럼 암호화된 방법으로 AP서버에 옮깁니다.

**2. AP서버에서**

```bash
python3 deploy/local_split/control.py configure-ap --connection db-connection.json --hostname studio.회사도메인
python3 deploy/local_split/control.py ap-up
python3 deploy/local_split/control.py verify
```

`verify`가 통과하면 두 서버에서 `db-connection.json`을 지웁니다. 주소와 인증서 선택은 [다른 PC에서 접속](#다른-pc에서-접속)과 같습니다.

### 두 서버 사이의 보호

- 연결은 TLS로만 받습니다. AP는 DB서버의 인증서와 이름을 확인합니다(`verify-full`).
- DB는 `--ap-address`로 지정한 주소에서 온 앱 계정만 받습니다. DB 소유자 계정은 네트워크로 접속할 수 없습니다.
- DB 포트는 `--db-host`의 주소에서만 엽니다. `--db-host`에 이름을 쓰면 `--bind`로 IP를 지정합니다. 포트는 `--db-port`로 바꿉니다.
- Docker가 연 포트는 `ufw` 규칙을 거치지 않습니다. 네트워크 장비나 서버 방화벽(`DOCKER-USER` 체인)에서도 5432를 AP서버에만 허용하십시오.
- **DB서버는 Linux의 Docker Engine을 쓰십시오.** Windows·macOS의 Docker Desktop은 접속한 컴퓨터의 주소를 컨테이너에 그대로 전달하지 않을 수 있어, 주소 제한이 정상 접속까지 막을 수 있습니다. 이 조합은 검증하지 않았습니다.

### 운영

- 서버마다 자기 부분만 관리합니다. `status`, `stop`, `restart`는 그 서버의 컨테이너에, `backup`, `restore`, `upgrade`는 DB서버에서, `verify`는 AP서버에서 실행합니다.
- 켤 때는 DB서버를 먼저, 끌 때는 AP서버를 먼저 합니다.
- AP서버 주소가 바뀌면 DB서버의 `.env.db`에서 `AP_ADDRESSES`를 고치고(여러 개는 쉼표) `db-up`을 실행합니다.
- DB 인증서는 10년짜리 자체 인증서입니다. DB서버 이름을 바꾸면 `.env.db`의 `DB_SERVER`와 `DB_BIND`를 고치고 `db-up`을 실행한 뒤, AP서버 `.env.ap`의 `DB_HOST`를 고치고 `ap-up`을 실행합니다.

## 통합테스트 준비

개발·검증 환경에서 시험용 계정, 역할, 그룹과 통합시험 시나리오에 나오는 서비스 항목, 구성항목을 한 번에 만듭니다. 없는 것만 더하고, 새 계정은 비밀번호 없이 통합 홈의 계정 전환으로 들어갑니다([ADR-100](../../docs/adr/100-test-account-switch.md)).

```bash
python3 deploy/local_split/control.py test-accounts
```

기준 데이터(표준 프로세스 패키지, 부서, 작업그룹, 카탈로그)와 자산, 구성항목, 프로세스별 건을 함께 등록하려면 아래를 실행합니다. 종료된 건뿐 아니라 최근 넉 달에 걸쳐 단계마다 진행 중인 건도 넣습니다. 위 명령도 안에서 실행하며 7~10분 걸립니다. 이미 있는 것은 바꾸지 않습니다([ADR-105](../../docs/adr/105-process-records.md)). 지우는 명령은 없으므로 먼저 `backup`을 실행합니다.

```bash
python3 deploy/local_split/control.py backup
python3 deploy/local_split/control.py sample-data
```

## 운영 설정

개발·검증·운영 환경은 새로 설치한 뒤 `admin`으로 처음 로그인하면 뜨는 "운영 환경 선택" 창에서 고릅니다. 나중에 바꾸려면 운영 콘솔 > 시스템 관리 > 운영 환경 선택을 씁니다([ADR-102](../../docs/adr/102-environment-choice.md)). `configure`나 `configure-ap`의 `--environment`(development, staging, production)는 그 창에서 미리 골라 둘 값입니다. 화면에서 고른 뒤에는 `.env.ap`의 `STUDIO_ENVIRONMENT`를 고쳐도 바뀌지 않습니다.

아래 이름은 `deploy/local_split/.env.ap`에 한 줄씩 적고 `ap-up`을 실행하면 반영됩니다. `$`나 `#`이 들어간 값은 작은따옴표로 감쌉니다. 서버의 다른 환경변수는 읽지 않습니다.

| 이름 | 용도 |
|---|---|
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `DEFAULT_FROM_EMAIL` | 알림 메일 발송. `EMAIL_HOST`가 없으면 보내지 않음 |
| `AUTH_MODE`, `SSO_BREAK_GLASS_USERS` | 로그인 방식([SSO 안내](../../docs/sso.md)) |
| `METRICS_TOKEN` | `/metrics` 수집용 토큰. 없으면 수집이 꺼짐 |
| `STUDIO_PLATFORM_OPERATORS` | 백그라운드 작업 주기를 바꿀 수 있는 계정 |

표준 대시보드(`DASHBOARD_STD`)는 `up`이나 `ap-up` 때 설치합니다. 이미 설치돼 있으면 조직이 바꾸지 않은 정의만 새 버전으로 올리고, 고친 정의는 그대로 둡니다.

## 인터넷이 없는 서버

인터넷이 되는 컴퓨터에서 이미지를 만들어 옮깁니다. 두 컴퓨터의 소스 버전과 CPU 종류(예: 둘 다 x86-64)가 같아야 하고, `configure`의 `--name`도 같아야 합니다(기본값 `itsm-local`).

```bash
# 인터넷이 되는 컴퓨터
docker build --secret id=proxy_ca,src=deploy/local_split/build-ca.pem -f deploy/local_split/Dockerfile -t itsm-local-app:dev .
docker pull postgres:19-bookworm
docker pull caddy:2-alpine
docker save -o studio-images.tar itsm-local-app:dev postgres:19-bookworm caddy:2-alpine
# 인터넷이 없는 서버(설정은 위와 같이 configure로 먼저 만듦)
docker load -i studio-images.tar
python3 deploy/local_split/control.py up --no-build
```

서버가 두 대면 두 서버에서 모두 `docker load`를 실행하고, AP서버에서는 `ap-up --no-build`를 씁니다. 소스를 새 버전으로 바꾸면 이미지도 다시 만들어 옮깁니다. PostgreSQL 16에서 올리는 `upgrade`는 이미지를 새로 만들므로 이 절차로는 실행할 수 없습니다.

## 관리

```bash
python3 deploy/local_split/control.py status
python3 deploy/local_split/control.py restart
python3 deploy/local_split/control.py verify
python3 deploy/local_split/control.py backup
python3 deploy/local_split/control.py restore deploy/local_split/backups/파일이름.dump
python3 deploy/local_split/control.py stop
```

- stop은 AP를 먼저 내리고 DB를 내립니다. DB·인증서 named volume과 설정·계정 파일을 보존합니다.
- up은 DB 상태 확인 후 AP 초기화를 실행합니다. 기존 계정과 비밀번호는 유지합니다.
- AP/DB를 따로 시작하려면 db-up 후 ap-up을 사용합니다.
- backup은 로컬 DB의 PostgreSQL custom-format 덤프를 backups에 0600으로 저장하고 아카이브 목록을 검사합니다. 실제 복원 검증은 별도 빈 DB에서 수행해야 합니다.
- restore는 백업을 새 DB에 먼저 복원한 뒤 이름을 바꿉니다. 이전 DB는 `itsm_local_before_날짜시각`으로 남으므로 확인 뒤 직접 지웁니다. 복원하는 동안 서비스가 멈추며, 서버 두 대 구성에서는 AP서버에서 stop을 먼저 실행해야 합니다.
- DB 볼륨 이름은 기본 itsm-local-db-postgres입니다(PostgreSQL 16을 쓰던 이전 설치는 itsm-local-db-data). 데이터가 필요하면 docker compose down -v 또는 docker volume rm으로 삭제하지 마십시오.
- DB 소유자, 마이그레이션 사용자, 웹 실행 사용자 계정을 분리합니다. web 컨테이너에 소유자·마이그레이션 비밀번호를 전달하지 않습니다.
- 소스는 비관리자 UID로 실행하며, 호스트 파일 권한이 0600이어도 이미지 안에서는 애플리케이션 코드를 읽을 수 있도록 빌드합니다.

## 장애 확인

```bash
docker compose --env-file deploy/local_split/.env.ap -f deploy/local_split/ap.compose.yaml logs --tail 80 initialize web proxy
docker compose --env-file deploy/local_split/.env.db -f deploy/local_split/db.compose.yaml logs --tail 80 database
```

로그에는 비밀번호를 추가 출력하지 마십시오. 설정 검사에는 check-config를 사용합니다.
docker compose config 전체 출력은 비밀값을 포함할 수 있으므로 공유하지 마십시오.

- Docker 연결 실패: Docker Desktop/daemon이 실행 중인지 확인합니다.
- 포트 사용 중: 새 설치에서 configure --http-port 18081 --https-port 18444처럼 지정합니다.
- CA 오류: up 후 내보낸 인증서와 현재 스택이 같은지 확인합니다.
- DB 인증 실패: 기존 DB 볼륨과 .env.ap/.env.db가 같은 설치의 파일인지 확인합니다. 파일을 임의 재생성하지 마십시오.
- 기업용 HTTPS 빌드 프록시: configure --build-ca /absolute/path/to/ca-bundle.pem을 사용합니다. CA는 빌드 secret mount로만 전달하며 이미지에 저장하지 않습니다.

## 운영 환경 전환

기본 설정은 PC 내부 접속용입니다. 사내 접속은 `--hostname`을 지정해야 열립니다.
운영 공개 전에는 공인 HTTPS 인증서, 호스트/CSRF 설정, 비밀키 관리, DB 백업/복원, 첨부파일 영속 저장소 및 모니터링을 갖춰야 합니다.
비동기 워커나 파일 저장소는 실제 해당 기능 구현에 맞춰 추가합니다. 이 구성이 새로운 업무 기능을 구현한 것은 아닙니다.

자동 검증은 .github/workflows/local-docker.yml에 있습니다.
새 설치, HTTPS/CSRF 로그인, 3개 업무 영역, API·정적 파일, 운영콘솔 권한, 런타임 DB 권한, 컨테이너 재생성 후 계정 보존, 재시작 및 백업 아카이브를 확인합니다.

## 기존 설치 업데이트

2026-12-28 이전 설치본은 PostgreSQL 16을 씁니다. 소스를 업데이트한 뒤 `python3 deploy/local_split/control.py upgrade`를 한 번 실행하십시오. 계정과 데이터를 19로 옮기며 이전 볼륨은 지우지 않습니다. 자세한 내용은 [PostgreSQL 올리기](../../docs/postgresql-upgrade.md)에 있습니다.

엔티티 기본 필드·관계 기능 및 기존 데이터 보존 업데이트 절차는 [엔티티 관리 안내](../../docs/entity-relationships.md#로컬-docker-업데이트)를 참고하십시오. 기존 설정·계정 파일과 Docker 볼륨을 유지하며 소스만 업데이트합니다.

조직·권한 탭, 업무번호 생성 플러그인, 공통코드 관리의 사용법은 [운영 콘솔 구성 관리](../../docs/console-configuration.md)를 참고하십시오.
