# Studio 설치 매뉴얼

> 기준: 2026-12-29 제품(마이그레이션 0099, 표준 프로세스 묶음 1.16.1, Docker 구성의 DB는 PostgreSQL 19). 명령은 저장소의 구성 파일과 대조했고, 실제로 따라 해 본 범위와 아직 확인하지 못한 범위는 14장에 적었습니다.

이 매뉴얼은 Studio를 처음 설치하는 사람이 순서대로 따라 하면 접속까지 되도록 쓴 문서입니다. Python으로 직접 설치하는 방법과 Docker로 설치하는 방법을 모두 다룹니다. 설치한 뒤 업무를 설정하는 방법은 운영자 매뉴얼(3HS-STU_ES801-A2)에 있습니다.

## 1. 설치 방법 고르기

### 1.1 상황별 추천

| 상황 | 방법 | 설명하는 장 |
|---|---|---|
| 내 PC에서 제품을 써 보거나 시연 | C. Docker로 PC에 설치 | 5장 |
| 소스를 고치며 개발 | A. PC에 직접 설치 | 3장 |
| 사내 여러 사람이 접속하는 서버 한 대 | D. Docker AP·DB 분리 | 6장 |
| AP서버와 DB서버를 따로 두는 고객사 | D. Docker AP·DB 분리(두 대) | 6.5절 |
| Docker를 쓸 수 없는 Linux 서버 | B. 서버에 직접 설치 | 4장 |
| 도메인과 공인 인증서로 여는 서버, 웹 이중화 | E. Docker HTTPS 서버 | 7장 |
| 서버 없이 외부 주소로 임시 시연 | F. Render | 8장 |

처음이라면 C를 권합니다. 명령 두 줄이면 설치되고, 지우는 것도 명령 한 줄입니다.

### 1.2 방법별 차이

| 항목 | A | B | C | D | E | F |
|---|---|---|---|---|---|---|
| 운영체제 | Windows, macOS, Linux | Linux | Windows, macOS, Linux | Linux 권장, Windows, macOS | Linux, macOS | 필요 없음 |
| 데이터베이스 | SQLite | PostgreSQL 직접 설치 | PostgreSQL 19 포함 | PostgreSQL 19 포함 | PostgreSQL 19 포함 | 외부 PostgreSQL |
| 접속 주소 | http, 그 PC만 | https, 다른 PC 가능 | http, 그 PC만 | https, 다른 PC 가능 | https, 다른 PC 가능 | https, 인터넷 |
| 예시 데이터 | 선택 | 없음 | 기본으로 들어감 | 없음 | 없음 | 기본으로 들어감 |
| 운영 사용 | 불가 | 가능 | 불가 | 가능(6.6절 확인) | 가능 | 불가(시연용) |

- Windows 서버에는 직접 설치(B)를 쓸 수 없습니다. 웹 서버 프로그램 gunicorn이 Linux와 macOS에서만 동작하기 때문입니다. Linux 가상 서버를 만들어 B, D, E 중 하나를 쓰십시오.
- Docker Desktop은 Windows Server를 지원하지 않습니다.

### 1.3 설치되는 구성 요소

| 구성 요소 | 하는 일 | 없으면 |
|---|---|---|
| 웹(gunicorn, Django) | 화면과 API | 접속 불가 |
| 작업자(`run_platform_worker`) | 알림 발송, 기한 처리, 연계, 예약 작업 | 화면은 열리지만 알림과 자동 처리가 멈춤 |
| 데이터베이스 | 모든 업무 자료와 올린 파일 | 접속 불가 |
| 프록시(Caddy 또는 Nginx) | HTTPS 접속 창구 | 다른 PC에서 안전하게 접속할 수 없음 |
| SLA 판정(`evaluate_sla`) | 장애 SLA의 임박·초과 알림 | 해당 알림이 나가지 않음. 어떤 설치 방법에도 자동으로 들어 있지 않아 9.5절에서 등록 |

## 2. 공통 준비

### 2.1 사양

아래는 시작할 때의 권장값이며 부하를 재서 정한 값이 아닙니다. 사용자가 많으면 운영과 같은 장비에서 부하 시험을 한 뒤 정합니다.

| 용도 | CPU | 메모리 | 디스크 여유 |
|---|---|---|---|
| PC(A, C, 6.8절의 D) | 2코어 이상 | 8GB 이상 | 10GB |
| 서버 한 대(B, D, E) | 4코어 | 8GB | 50GB 이상 |
| AP서버(D 두 대) | 4코어 | 8GB | 30GB |
| DB서버(D 두 대) | 4코어 | 8GB 이상 | 업무 자료와 백업 크기에 맞게 |

### 2.2 필요한 프로그램

| 프로그램 | A | B | C | D | E |
|---|---|---|---|---|---|
| Git | 필요 | 필요 | 필요 | 필요 | 필요 |
| Python 3.12 | 필요 | 필요 | - | - | - |
| Python 3.10 이상 | - | - | - | 필요 | 필요 |
| Docker와 Compose 2.24 이상 | - | - | 필요 | 필요 | 필요 |
| PostgreSQL 19 또는 16 | - | 필요 | - | - | - |
| Nginx | - | 필요 | - | - | - |

Python은 3.12를 쓰십시오. 제품을 검증하는 버전입니다.

### 2.3 접속이 필요한 인터넷 주소

설치하는 동안 아래 주소로 HTTPS 접속이 되어야 합니다. 막혀 있으면 방화벽 담당자에게 허용을 요청하거나 11.3절의 인터넷 없는 설치를 따릅니다.

| 주소 | 용도 | 방법 |
|---|---|---|
| `github.com`, `codeload.github.com` | 소스 | 전체 |
| `pypi.org`, `files.pythonhosted.org` | Python 라이브러리 | 전체 |
| `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com` | Docker 이미지 | C, D, E |
| `deb.debian.org` | 이미지 안에 넣는 백업 도구 | E |
| `apt.postgresql.org` | PostgreSQL 19 | B |

### 2.4 소스 받기

Windows는 PowerShell, macOS와 Linux는 터미널에서 실행합니다.

```bash
git clone https://github.com/3hs3624/studio.git
cd studio
```

Git이 없으면 GitHub 화면의 "Code > Download ZIP"을 받아 풀어도 됩니다. 다만 업데이트할 때 `git pull`을 쓸 수 없으므로 Git 설치를 권합니다. 이후 명령은 따로 적지 않으면 모두 이 `studio` 폴더에서 실행합니다.

### 2.5 설치 전에 정할 값

서버에 설치한다면(B, D, E) 먼저 표를 채웁니다. 본문의 `studio.example.com`, `10.0.0.11` 같은 값은 예시이므로 정한 값으로 바꿔 입력합니다.

| 정할 값 | 예시 | 정하는 기준 |
|---|---|---|
| 접속 이름 | `studio.example.com` | 사내 DNS에 등록할 이름. 등록할 수 없으면 서버 IP |
| 서버 IP | `10.0.0.11` | 바뀌지 않는 고정 IP |
| DB서버 IP(두 대일 때) | `10.0.0.12` | AP서버에서 갈 수 있는 사내 주소 |
| 인증서 | 회사 인증서 | 회사 인증서, 공인 인증서, 자체 인증서 중 하나 |
| 환경 구분 | `production` | `development`(개발), `staging`(시험), `production`(운영) |
| 메일 서버 | `smtp.example.com:587` | 알림 메일을 보낼 서버와 계정 |
| 백업 보관 위치 | 다른 서버의 폴더 | Studio 서버가 고장 나도 남는 곳 |

### 2.6 Docker 설치하기(C, D, E)

이미 있으면 건너뜁니다. `docker compose version`이 2.24 이상을 보여 주면 됩니다.

**Windows PC**

1. 작업 관리자 > 성능 > CPU에서 "가상화: 사용"인지 확인합니다. 사용 안 함이면 BIOS에서 켭니다.
2. PowerShell을 관리자 권한으로 열어 `wsl --install`을 실행하고 다시 시작합니다. 이미 설치되어 있으면 `wsl --update`를 실행합니다.
3. [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)을 기본값(WSL 2)으로 설치하고 실행합니다. 왼쪽 아래 상태가 "Engine running"이면 준비가 끝난 것입니다.

Docker 문서(2026-12 확인)의 조건은 Windows 10 22H2 또는 Windows 11 23H2 이상, 메모리 8GB 이상, WSL 2.1.5 이상입니다. **직원이 250명을 넘거나 연 매출이 1,000만 달러를 넘는 회사, 정부 기관은 Docker Desktop 유료 구독이 필요합니다.** Linux 서버에 설치하는 Docker Engine에는 이 조건이 없습니다.

**Ubuntu 서버**

```bash
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker $USER
```

마지막 명령은 `sudo` 없이 docker를 쓰게 합니다. 로그아웃한 뒤 다시 로그인해야 적용됩니다. docker 그룹은 서버 관리자와 같은 권한이므로 운영 담당자만 넣습니다. 다른 Linux는 [Docker 설치 안내](https://docs.docker.com/engine/install/ubuntu)에서 배포판을 골라 따릅니다.

**macOS**: Docker Desktop을 설치하고 실행합니다.

## 3. 방법 A: PC에 직접 설치(Python)

개발과 간단한 확인에 씁니다. 데이터베이스를 따로 설치하지 않고 `studio` 폴더의 `db.sqlite3` 파일 하나에 저장합니다. **개발 모드(`DEBUG=1`)로 동작하므로 다른 사람에게 열거나 실제 자료를 넣지 마십시오.**

### 3.1 준비

- Windows: [python.org](https://www.python.org/downloads/)에서 Python 3.12를 설치하며 "Add python.exe to PATH"를 켭니다.
- macOS: python.org 설치 파일 또는 `brew install python@3.12`.
- Ubuntu 24.04: `sudo apt install -y python3.12 python3.12-venv git`.

### 3.2 설치

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:DEBUG = '1'
python manage.py migrate
python manage.py setup_demo
python manage.py runserver 127.0.0.1:8000
```

**macOS, Linux**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export DEBUG=1
python manage.py migrate
python manage.py setup_demo
python manage.py runserver 127.0.0.1:8000
```

| 명령 | 하는 일 | 정상일 때 |
|---|---|---|
| `python -m venv` | 이 폴더 전용 Python 환경 생성 | `.venv` 폴더가 생김 |
| 활성화 | 전용 환경 사용 | 명령줄 앞에 `(.venv)` 표시 |
| `pip install` | 라이브러리 설치 | `Successfully installed` |
| `migrate` | 테이블 생성 | 마지막 줄까지 `OK`. 몇 분 걸리며 확인할 때 약 4분 |
| `setup_demo` | 예시 조직과 계정 생성 | 비밀번호를 물음. 8자 이상으로 직접 정하며 입력해도 화면에 보이지 않음 |
| `runserver` | 서버 시작 | `Starting development server at http://127.0.0.1:8000/` |

브라우저에서 `http://127.0.0.1:8000/login/`을 엽니다. 모든 계정의 비밀번호는 `setup_demo`에서 정한 값입니다.

| 계정 | 역할 |
|---|---|
| `orgadmin` | 조직 관리자(운영 콘솔) |
| `manager` | 서비스 관리자 |
| `agent` | 처리 담당자 |
| `employee` | 요청하는 직원 |
| `assetadmin`, `stockadmin`, `buyer` | 자산, 재고, 구매 담당자 |

### 3.3 알림과 자동 처리 켜기

`runserver`는 화면만 띄웁니다. 창을 하나 더 열어 가상 환경을 켜고 `DEBUG`를 지정한 뒤 작업자를 실행합니다.

```bash
python manage.py run_platform_worker
```

### 3.4 예시 업무 자료 넣기(선택)

```bash
python manage.py setup_sample_data --operator manager --requester employee
```

장애, 문제, 변경, 릴리스, 지식, 서비스 요청 각 10건과 서버, 네트워크 등 7종 장비 각 20건이 들어갑니다. 한 번만 들어갑니다.

### 3.5 끄기, 다시 켜기, 처음부터 다시

- 끄기: 서버 창에서 Ctrl+C.
- 다시 켜기: 가상 환경 활성화, `DEBUG` 지정, `runserver` 세 가지만 다시 합니다.
- 처음부터 다시: 서버를 끄고 `db.sqlite3`을 지운 뒤 `migrate`부터 실행합니다. 넣은 자료가 모두 사라집니다.

## 4. 방법 B: Linux 서버에 직접 설치

Docker 없이 PostgreSQL, Python, Nginx로 운영 서버를 만듭니다. Ubuntu 24.04 기준입니다. RHEL 계열은 패키지 이름과 경로가 다르고 확인하지 않았습니다(14장).

| 위치 | 내용 |
|---|---|
| `/opt/studio/app` | 소스 |
| `/opt/studio/venv` | Python 환경 |
| `/opt/studio/private` | 최초 계정 파일 |
| `/etc/studio/studio.env` | 설정과 비밀번호 |

### 4.1 프로그램 설치

```bash
sudo apt update
sudo apt install -y git python3.12 python3.12-venv nginx openssl postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh
sudo apt install -y postgresql-19
pg_lsclusters
```

- 세 번째 명령은 PostgreSQL 공식 저장소를 등록합니다. 저장소에 접속할 수 없으면 세 번째와 네 번째 명령 대신 `sudo apt install -y postgresql`로 Ubuntu의 PostgreSQL 16을 설치합니다. 제품은 19와 16에서 모두 검증합니다.
- `pg_lsclusters`에서 상태가 `online`이고 포트가 5432인지 봅니다. 다른 버전이 이미 있으면 새 버전의 포트가 5433이 되므로, 이후 설정의 `DB_PORT`를 그 값으로 바꾸고 `psql`, `createdb`, `pg_dump`에 `-p 5433`을 붙입니다.

### 4.2 계정과 소스

```bash
sudo useradd --system --home-dir /opt/studio --shell /usr/sbin/nologin studio
sudo install -d /opt/studio /etc/studio
sudo git clone https://github.com/3hs3624/studio.git /opt/studio/app
sudo python3.12 -m venv /opt/studio/venv
sudo /opt/studio/venv/bin/pip install -r /opt/studio/app/deploy/requirements.txt
sudo install -d -o studio -g studio /opt/studio/app/staticfiles
sudo install -d -m 700 -o studio -g studio /opt/studio/private
```

서버용 라이브러리 목록은 `deploy/requirements.txt`입니다. 최상위 폴더의 `requirements.txt`에는 웹 서버 프로그램이 없습니다.

### 4.3 데이터베이스와 설정 파일

아래 블록은 비밀번호와 비밀키를 무작위로 만들어 DB와 설정 파일에 함께 넣습니다. **한 창에서 이어서 실행하고, `HOST`만 정한 접속 이름으로 바꿉니다.**

```bash
HOST=studio.example.com
DBPW=$(openssl rand -hex 24)
KEY=$(openssl rand -hex 40)

sudo -u postgres createdb studio
sudo -u postgres env APP_DB_PASSWORD="$DBPW" psql -v ON_ERROR_STOP=1 -d studio -f /opt/studio/app/deploy/init-database.sql

sudo install -m 640 -o root -g studio /dev/null /etc/studio/studio.env
sudo tee /etc/studio/studio.env >/dev/null <<END
DEBUG=0
SECRET_KEY=$KEY
STUDIO_ENVIRONMENT=production
ALLOWED_HOSTS=$HOST
CSRF_TRUSTED_ORIGINS=https://$HOST
STUDIO_BASE_URL=https://$HOST
TRUST_PROXY_HEADERS=1
SERVE_STATIC=1
AUTH_MODE=local
DB_ENGINE=postgresql
DB_NAME=studio
DB_USER=studio
DB_PASSWORD=$DBPW
DB_HOST=127.0.0.1
DB_PORT=5432
STUDIO_PLATFORM_OPERATORS=admin
END
unset DBPW KEY
```

`CREATE ROLE`과 `GRANT` 두 줄이 나오면 정상입니다. 앱 계정 `studio`에는 DB를 만들거나 계정을 만드는 권한을 주지 않습니다. `/etc/studio/studio.env`에는 비밀값이 들어 있으므로 메일이나 메신저로 보내지 마십시오.

### 4.4 관리 명령 만들기

이후 관리 명령을 `sudo -u studio studio-manage 명령`으로 쓰기 위한 준비입니다.

```bash
sudo tee /usr/local/bin/studio-manage >/dev/null <<'END'
#!/bin/bash
set -a
. /etc/studio/studio.env
set +a
cd /opt/studio/app
exec /opt/studio/venv/bin/python manage.py "$@"
END
sudo chmod 755 /usr/local/bin/studio-manage
```

### 4.5 테이블, 화면 파일, 최초 계정

```bash
cd /tmp
sudo -u studio studio-manage migrate --noinput
sudo -u studio studio-manage collectstatic --noinput
sudo -u studio studio-manage bootstrap_local_access --credential-file /opt/studio/private/accounts.json
sudo -u studio studio-manage install_standard_package --code DASHBOARD_STD --actor admin
sudo cat /opt/studio/private/accounts.json
```

`migrate`는 몇 분 걸립니다. 마지막 명령이 최초 계정 5개와 비밀번호를 보여 줍니다. 계정 설명은 9.1절에 있습니다.

### 4.6 서비스 등록

```bash
sudo tee /etc/systemd/system/studio-web.service >/dev/null <<'END'
[Unit]
Description=Studio web
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
User=studio
Group=studio
WorkingDirectory=/opt/studio/app
EnvironmentFile=/etc/studio/studio.env
ExecStart=/opt/studio/venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 2 --timeout 60 --graceful-timeout 25 --access-logfile - --error-logfile -
Restart=always
RestartSec=5
TimeoutStopSec=35

[Install]
WantedBy=multi-user.target
END

sudo tee /etc/systemd/system/studio-worker.service >/dev/null <<'END'
[Unit]
Description=Studio background worker
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
User=studio
Group=studio
WorkingDirectory=/opt/studio/app
EnvironmentFile=/etc/studio/studio.env
ExecStart=/opt/studio/venv/bin/python manage.py run_platform_worker
Restart=always
RestartSec=5
TimeoutStopSec=35

[Install]
WantedBy=multi-user.target
END

sudo systemctl daemon-reload
sudo systemctl enable --now studio-web studio-worker
systemctl status studio-web studio-worker --no-pager
```

두 서비스가 `active (running)`이면 정상입니다. 웹은 `127.0.0.1`에만 열어 Nginx를 거치지 않은 접속을 막습니다. 이 주소를 `0.0.0.0`으로 바꾸지 마십시오. `TRUST_PROXY_HEADERS=1`은 프록시 뒤에서만 안전합니다.

### 4.7 HTTPS(Nginx)

운영 모드는 HTTPS로만 로그인할 수 있습니다. 인증서 파일은 중간 인증서까지 합친 것을 씁니다.

```bash
sudo install -d -m 700 /etc/nginx/tls
sudo install -m 600 서버인증서.crt /etc/nginx/tls/studio.crt
sudo install -m 600 개인키.key /etc/nginx/tls/studio.key
```

회사 인증서가 아직 없으면 시험용 자체 인증서를 만듭니다. 접속하는 PC마다 신뢰 등록(9.2절)이 필요합니다.

```bash
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=studio.example.com -addext subjectAltName=DNS:studio.example.com -keyout /etc/nginx/tls/studio.key -out /etc/nginx/tls/studio.crt
```

이름 대신 IP로 접속한다면 `DNS:이름`을 `IP:10.0.0.11`처럼 씁니다. Nginx 설정에서 `server_name` 두 곳을 접속 이름으로 바꿉니다.

```bash
sudo tee /etc/nginx/sites-available/studio >/dev/null <<'END'
server {
    listen 80;
    server_name studio.example.com;
    return 301 https://$host$request_uri;
}
server {
    listen 443 ssl;
    server_name studio.example.com;
    ssl_certificate     /etc/nginx/tls/studio.crt;
    ssl_certificate_key /etc/nginx/tls/studio.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 20m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_read_timeout 90s;
    }
}
END
sudo ln -sf /etc/nginx/sites-available/studio /etc/nginx/sites-enabled/studio
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

`X-Forwarded-Proto` 줄이 없으면 로그인 화면이 끝없이 이동합니다. 방화벽은 443과 80만 사내망에 엽니다.

```bash
sudo ufw allow OpenSSH
sudo ufw allow from 10.0.0.0/8 to any port 443,80 proto tcp
sudo ufw enable
```

### 4.8 확인

`https://studio.example.com/login/`에 `admin`으로 로그인합니다. 이어서 점검 명령을 실행하고 9장으로 갑니다.

```bash
curl -s https://studio.example.com/readyz
sudo -u studio studio-manage check_install
```

`readyz`가 `"status": "ok"`, 점검의 실패가 0이면 설치가 끝난 것입니다.

### 4.9 DB를 다른 서버에 둘 때

DB서버에서 PostgreSQL의 접속 주소(`listen_addresses`)와 `pg_hba.conf`에 AP서버 주소만 `hostssl`로 허용하고 서버 인증서를 넣습니다. AP서버의 설정 파일에는 아래 값을 씁니다. 이 구성은 직접 설치로는 확인하지 않았습니다. 서버 두 대가 필요하면 자동 시험을 거친 6.5절을 권합니다.

```
DB_HOST=db.example.com
DB_SSLMODE=verify-full
DB_SSLROOTCERT=/etc/studio/db-ca.pem
```

## 5. 방법 C: PC에 Docker로 설치

Python, PostgreSQL, 인증서를 따로 설치하지 않습니다. 설치한 PC 안에서만 접속됩니다.

### 5.1 설치

Docker Desktop을 켠 상태로 `studio` 폴더에서 실행합니다. Windows, macOS, Linux 명령이 같습니다.

```bash
docker compose up -d --build --wait
docker compose exec web python deploy/local_pc/start.py accounts
```

첫 번째 명령은 이미지를 받아 만들고, 테이블과 최초 계정, 표준 대시보드, 예시 자료를 넣은 뒤 서비스가 준비될 때까지 기다립니다. 확인할 때 약 5분 걸렸고 회선 속도에 따라 더 걸립니다. 두 번째 명령이 계정과 비밀번호를 보여 줍니다.

### 5.2 접속

`http://localhost:8000`을 열어 `admin`과 표시된 비밀번호로 로그인합니다.

![로그인 화면](images/installation/login.png)

로그인한 뒤 `http://localhost:8000/console`을 열면 운영 콘솔이 나옵니다. 위쪽에 "개발 환경"처럼 환경 구분이 표시됩니다.

![운영 콘솔 첫 화면](images/installation/console.png)

### 5.3 설정 바꾸기

`studio` 폴더에 `.env` 파일을 만들어 값을 적습니다. 파일에 적으면 다음에 켤 때도 같은 값이 쓰입니다.

```
STUDIO_PORT=8010
STUDIO_SAMPLE_DATA=0
STUDIO_ENVIRONMENT=staging
```

| 값 | 기본값 | 의미 |
|---|---|---|
| `STUDIO_PORT` | 8000 | 접속 포트 |
| `STUDIO_SAMPLE_DATA` | 1 | 0이면 예시 자료를 넣지 않음. 처음 설치하기 전에 정함 |
| `STUDIO_ENVIRONMENT` | development | 첫 로그인의 "운영 환경 선택"에서 미리 골라 둘 환경 |
| `STUDIO_BUILD_CA` | 없음 | 회사 보안 장비가 HTTPS를 검사할 때 회사 루트 인증서(PEM) 경로 |

바꾼 뒤 `docker compose up -d --wait`를 실행합니다. 메일처럼 표에 없는 값은 `docker-compose.override.yml` 파일을 만들어 넣습니다. Compose가 자동으로 읽습니다. 비밀번호를 적은 파일을 저장소에 올리지 마십시오.

```yaml
services:
  web:
    environment:
      EMAIL_HOST: smtp.example.com
      EMAIL_PORT: '587'
      DEFAULT_FROM_EMAIL: studio@example.com
```

### 5.4 한 PC에 두 벌 띄우기

개발용과 시험용을 나눌 때 프로젝트 이름(`-p`)과 포트를 다르게 줍니다. DB도 따로 만들어집니다. 이때는 `.env` 파일을 쓰지 말고 창마다 값을 지정합니다.

```powershell
$env:STUDIO_PORT='8100'; $env:STUDIO_ENVIRONMENT='staging'
docker compose -p studio-test up -d --build --wait
docker compose -p studio-test exec web python deploy/local_pc/start.py accounts
```

이후 명령에도 같은 `-p`와 값을 씁니다. 두 환경을 한 브라우저에서 열면 서로 로그아웃되므로 한쪽은 시크릿 창을 씁니다.

### 5.5 관리

| 할 일 | 명령 |
|---|---|
| 끄기(자료 유지) | `docker compose down` |
| 다시 켜기 | `docker compose up -d --wait` |
| 상태 | `docker compose ps` |
| 로그 | `docker compose logs web --tail 80` |

**`docker compose down -v`는 자료와 비밀번호까지 지웁니다.** 완전히 지울 때만 쓰십시오.

관리 명령(`manage.py`)은 비밀값을 읽어야 해서 아래 모양으로 실행합니다. 끝의 `check_install`을 필요한 명령으로 바꿉니다. PowerShell에서도 그대로 됩니다.

```bash
docker compose exec web sh -c 'SECRET_KEY=$(cat /run/studio/secret_key) DB_PASSWORD=$(cat /run/studio/db_password) python manage.py check_install'
```

## 6. 방법 D: Docker AP·DB 분리

AP와 DB를 별도 묶음으로 설치하고 HTTPS로 접속합니다. 한 대에 모두 설치할 수도, 두 대에 나눌 수도 있습니다. 관리 도구는 `deploy/local_split/control.py` 하나입니다. **Windows PC에서는 6.8절의 순서대로 WSL Ubuntu 안에서 설치하십시오.** 그 안에서는 아래 명령을 그대로 씁니다.

| 컨테이너 | 역할 | 밖으로 여는 포트 |
|---|---|---|
| proxy | HTTPS 접속 창구 | 443, 80(그 PC에서만 쓸 때는 18443, 18080) |
| web | 화면과 API | 없음 |
| worker | 예약 작업, 알림 | 없음 |
| initialize | 테이블과 최초 계정을 만들고 종료 | 없음 |
| database | PostgreSQL 19 | 없음(두 대일 때 5432, AP서버만 허용) |

### 6.1 한 대에 설치, 그 PC에서만 접속

```bash
python3 deploy/local_split/control.py configure
python3 deploy/local_split/control.py check-config
python3 deploy/local_split/control.py up
python3 deploy/local_split/control.py verify
```

`configure`가 비밀번호를 만들고, `up`이 설치하고, `verify`가 다섯 계정으로 로그인과 화면을 자동 확인합니다. 확인할 때 `up`은 약 4분 걸렸습니다. 주소는 `https://localhost:18443/login/`입니다.

### 6.2 한 대에 설치, 다른 PC에서 접속

`configure`에 접속 이름이나 IP를 주는 것만 다릅니다.

```bash
python3 deploy/local_split/control.py configure --hostname studio.example.com
python3 deploy/local_split/control.py up
python3 deploy/local_split/control.py verify
```

이미 6.1로 설치했다면 주소만 바꿉니다. 비밀번호와 자료는 그대로이고, 이전 주소로는 접속할 수 없게 됩니다.

```bash
python3 deploy/local_split/control.py access --hostname studio.example.com
python3 deploy/local_split/control.py ap-up
```

| 옵션 | 쓰는 경우 |
|---|---|
| `--https-port 8443 --http-port 8080` | 443과 80을 다른 프로그램이 쓰고 있을 때 |
| `--bind 10.0.0.11` | 네트워크 카드가 여러 개라 접속을 받을 주소를 정할 때 |
| `--tls-cert 파일 --tls-key 파일` | 회사 인증서를 쓸 때 |
| `--tls-ca 회사루트.crt` | `verify`가 회사 인증서를 신뢰하지 못할 때 |
| `--name 이름` | 한 서버에 여러 벌을 설치할 때(`configure`에만) |
| `--environment production` | 운영 서버일 때. 검증 서버는 `staging`, 기본값은 `development`(`configure`에만) |
| `--build-ca 파일` | 회사 보안 장비가 HTTPS를 검사할 때(`configure`에만, 전체 경로) |

### 6.3 인증서

| 방법 | 설정 | 접속하는 PC에서 할 일 |
|---|---|---|
| 회사 인증서 | `configure`나 `access`에 `--tls-cert`와 `--tls-key` 추가. 인증서 파일에 중간 인증서 포함, 개인 키는 암호 없는 PEM | 회사 루트 인증서가 배포되어 있으면 없음 |
| 자체 인증서(기본) | 없음 | `deploy/local_split/local-root.crt`를 신뢰 등록(9.2절) |

회사 인증서는 만료 전에 새 파일로 `access`와 `ap-up`을 다시 실행합니다. `access`는 주소도 함께 저장하므로 `--hostname`과 포트 옵션을 설치할 때와 똑같이 줍니다. 자체 인증서는 자동으로 갱신됩니다.

### 6.4 최초 계정

계정과 비밀번호는 `deploy/local_split/access/accounts.json`에 있습니다. 표준 대시보드는 처음 켤 때 자동으로 설치되고, 업데이트하면 조직이 바꾸지 않은 화면만 새 버전으로 올라갑니다.

다른 관리 명령은 아래처럼 실행합니다. `python manage.py` 뒤만 바꿉니다. 예시는 설치 점검입니다.

```bash
docker compose --env-file deploy/local_split/.env.ap -f deploy/local_split/ap.compose.yaml exec web python manage.py check_install
```

### 6.5 AP서버와 DB서버 두 대에 설치

두 서버 모두 2장의 준비를 마치고 같은 버전의 소스를 받습니다. DB서버는 Linux의 Docker Engine을 씁니다. Docker Desktop은 접속한 컴퓨터의 주소를 그대로 전달하지 않을 수 있어 접속 제한이 제대로 동작하지 않을 수 있습니다. 예시는 AP서버 10.0.0.11, DB서버 10.0.0.12입니다.

**1단계. DB서버**

```bash
python3 deploy/local_split/control.py configure-db --db-host 10.0.0.12 --ap-address 10.0.0.11
python3 deploy/local_split/control.py db-up
python3 deploy/local_split/control.py connection
```

`deploy/local_split/db-connection.json`이 만들어집니다. DB 비밀번호가 들어 있으므로 `scp`처럼 암호화된 방법으로 AP서버의 `studio` 폴더에 옮깁니다.

```bash
scp deploy/local_split/db-connection.json 계정@10.0.0.11:studio/
```

**2단계. AP서버**

```bash
python3 deploy/local_split/control.py configure-ap --connection db-connection.json --hostname studio.example.com --environment production
python3 deploy/local_split/control.py ap-up
python3 deploy/local_split/control.py verify
```

**3단계. 정리.** `verify`가 통과하면 두 서버에서 `db-connection.json`을 지웁니다.

두 서버 사이는 다음처럼 보호됩니다.

- 암호화된 연결만 받고, AP서버는 DB서버의 인증서와 이름을 확인합니다.
- DB는 지정한 AP서버에서 온 앱 계정만 받습니다. 비밀번호가 맞아도 다른 컴퓨터는 거부합니다.
- Docker가 연 포트는 `ufw` 규칙을 거치지 않습니다. 네트워크 방화벽이나 `DOCKER-USER` 규칙으로 5432를 AP서버에만 허용하십시오.
- 켤 때는 DB서버를 먼저, 끌 때는 AP서버를 먼저 합니다.

### 6.6 운영 설정

개발·검증·운영 환경은 `admin`으로 처음 로그인하면 뜨는 "운영 환경 선택" 창에서 고릅니다(9.6절). 설치할 때 `configure`나 `configure-ap`에 `--environment production`을 붙이면 그 창에 운영 환경이 미리 골라져 있습니다. 나중에는 운영 콘솔 > 시스템 관리 > 운영 환경 선택에서 바꿉니다. 화면에서 고른 뒤에는 `.env.ap`의 `STUDIO_ENVIRONMENT`를 고쳐도 바뀌지 않습니다.

메일, 로그인 방식, 지표 수집도 같은 `.env.ap`에 필요한 것만 한 줄씩 적습니다.

| 이름 | 용도 |
|---|---|
| `EMAIL_HOST` 등 메일 값 | 알림 메일 발송(9.4절) |
| `AUTH_MODE`, `SSO_BREAK_GLASS_USERS` | 로그인 방식(11.1절) |
| `METRICS_TOKEN` | 지표(`/metrics`) 수집용 토큰. 없으면 수집이 꺼짐 |
| `STUDIO_PLATFORM_OPERATORS` | 예약 작업 주기를 바꿀 수 있는 계정. 쉼표로 여러 개 |

고친 뒤 반영합니다.

```bash
python3 deploy/local_split/control.py ap-up
```

`$`나 `#`이 들어간 값은 작은따옴표로 감쌉니다. 이 파일에 적은 값만 쓰며, 서버에 따로 지정한 환경변수는 읽지 않습니다.

### 6.7 관리

| 할 일 | 명령(`python3 deploy/local_split/control.py` 뒤에) |
|---|---|
| 상태 | `status` |
| 끄기(자료 유지) | `stop` |
| 켜기 | `up`(한 대), `db-up` 또는 `ap-up`(두 대) |
| 이미지를 다시 만들지 않고 켜기 | `up --no-build`, `ap-up --no-build` |
| 다시 시작 | `restart` |
| 동작 확인 | `verify` |
| 백업 | `backup` |
| 복원 | `restore 백업파일` |
| 시험 계정 준비(개발·검증 환경) | `test-accounts` |
| 시험 데이터 등록(개발·검증 환경, 먼저 백업) | `sample-data` |

두 대일 때 `backup`과 `restore`는 DB서버에서, `verify`는 AP서버에서 실행합니다. `.env.ap`, `.env.db`, `access` 폴더를 잃어버리면 기존 DB에 접속할 수 없습니다. `configure`를 다시 실행해도 비밀번호가 새로 만들어져 맞지 않으므로 이 파일들을 백업해 두십시오.

### 6.8 Windows PC에 설치(WSL Ubuntu)

노트북이나 사무실 PC를 시험 서버로 쓰면서 사내의 다른 PC에서도 접속하게 할 때의 순서입니다. 2026-12-28에 실제 Windows 노트북에 설치해 노트북에서는 인증서를 등록해 경고 없이 열리고, 사내의 다른 PC에서도 접속되는 것을 확인했습니다. 다른 PC는 그 PC에도 인증서를 등록해야 경고가 없어집니다. 같은 노트북의 PowerShell에서 D 드라이브 폴더로 설치했을 때는 `Access is denied` 오류로 실패했습니다.

**1단계. Docker Desktop과 Ubuntu 준비**

1. 2.6절대로 WSL과 Docker Desktop을 설치하고 Docker Desktop을 켭니다.
2. PowerShell에서 `wsl -l -v`를 실행해 Ubuntu가 있고 VERSION이 2인지 확인합니다. 없으면 `wsl --install -d Ubuntu`로 설치하고, 처음 열 때 묻는 Ubuntu 계정과 비밀번호를 정합니다.
3. Docker Desktop의 Settings > Resources > WSL integration에서 Ubuntu를 켜고 적용합니다.
4. 시작 메뉴에서 Ubuntu를 열고 확인합니다. 두 명령 모두 오류가 없어야 합니다.

```bash
docker version
python3 --version
```

`docker`를 찾지 못하거나 `docker.sock` 오류가 나오면 3번 설정을 다시 보고 Docker Desktop을 다시 시작합니다. `wsl --shutdown`을 실행한 뒤에도 Docker Desktop을 다시 시작해야 합니다.

**2단계. 이 PC의 IP 확인.** 사내 DNS에 이름을 등록할 수 없으면 IP로 설치합니다. PowerShell에서 `ipconfig`를 실행해 실제로 쓰는 Wi-Fi나 이더넷의 IPv4 주소를 적습니다. `vEthernet (WSL)`의 주소는 이 PC 안에서만 쓰므로 고르지 않습니다. 예시는 10.0.0.11입니다.

**3단계. 설치.** Ubuntu 창에서 실행합니다. 소스는 `/mnt/c`나 `/mnt/d` 같은 Windows 드라이브가 아니라 Ubuntu 홈 폴더에 받습니다.

```bash
cd ~
git clone https://github.com/3hs3624/studio.git
cd studio
python3 deploy/local_split/control.py configure --hostname 10.0.0.11
python3 deploy/local_split/control.py up
python3 deploy/local_split/control.py verify
```

실제 노트북에서 컨테이너가 모두 준비되는 데 약 6분 걸렸습니다. 끝나면 `URL: https://10.0.0.11/login/`이 나옵니다. 443 포트를 쓰므로 주소에 포트를 적지 않습니다. 계정은 `cat deploy/local_split/access/accounts.json`으로 봅니다.

**4단계. 인증서 등록.** Ubuntu에서 인증서를 Windows 폴더로 복사합니다.

```bash
cp deploy/local_split/local-root.crt /mnt/c/Users/Public/Downloads/
```

PowerShell에서 등록하고 브라우저를 모두 닫았다가 엽니다. 접속할 다른 PC에도 이 파일을 옮겨 9.2절대로 등록합니다.

```powershell
Import-Certificate -FilePath C:\Users\Public\Downloads\local-root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

**5단계. 다른 PC에 열기.** Windows 방화벽이 막으면 관리자 권한 PowerShell에서 사내망에만 허용합니다.

```powershell
New-NetFirewallRule -DisplayName "Studio HTTPS" -Direction Inbound -Protocol TCP -LocalPort 443 -Profile Private,Domain -RemoteAddress LocalSubnet -Action Allow
```

현재 네트워크가 "공용"으로 되어 있으면 이 규칙이 적용되지 않습니다. 설정 > 네트워크 및 인터넷에서 회사 네트워크인지 확인하고 "개인"으로 바꿉니다. 다른 대역의 PC도 접속해야 하면 `LocalSubnet` 자리에 `10.0.0.0/16`처럼 사내 대역을 적습니다. 그래도 안 되면 무선 공유기가 기기끼리의 접속을 막는지 확인합니다.

**PC를 서버로 쓸 때 주의할 점**

- IP를 자동으로 받는(DHCP) PC는 주소가 바뀔 수 있습니다. 네트워크 담당자에게 주소 고정(DHCP 예약)을 요청하십시오. 바뀌었다면 새 IP로 `access --hostname 새IP`와 `ap-up`을 실행합니다. 자료와 비밀번호는 그대로입니다.
- PC가 절전 모드로 들어가거나 Docker Desktop이 꺼지면 접속이 끊깁니다.
- 시연과 시험용입니다. 운영은 고정 IP를 쓰는 Linux 서버에 설치하십시오.

**실패한 설치가 남아 있을 때.** 앞서 다른 폴더에서 설치하다 실패했으면 그때 만든 DB가 남아 비밀번호가 맞지 않습니다. 새로 설치하기 전에 지웁니다. **이 명령은 DB 자료를 모두 지웁니다.** 쓰던 자료가 있는 PC에서는 실행하지 마십시오.

```bash
docker compose -p itsm-local-ap down -v
docker compose -p itsm-local-db down -v
```

## 7. 방법 E: Docker HTTPS 서버

도메인으로 접속하는 서버 한 대 구성입니다. 인터넷에서 확인되는 도메인이면 공인 인증서를 자동으로 받습니다. Linux나 macOS에서 설치합니다. 설정 도구 `deploy/configure.py`는 Windows에서 실행되지 않습니다.

### 7.1 설치

공인 인증서를 받으려면 도메인이 이 서버를 가리키고 인터넷에서 80과 443으로 들어올 수 있어야 합니다. 사내 전용이면 6.2절이 맞습니다.

```bash
python3 deploy/configure.py --hostname studio.example.com
```

`deploy/.env`에 비밀번호와 주소가 만들어집니다. 파일 끝에 아래 값을 추가합니다.

```
STUDIO_ENVIRONMENT=production
STUDIO_BASE_URL=https://studio.example.com
STUDIO_PLATFORM_OPERATORS=admin
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=계정
EMAIL_HOST_PASSWORD=비밀번호
DEFAULT_FROM_EMAIL=studio@example.com
```

메일 서버가 아직 없으면 `EMAIL_`로 시작하는 줄과 마지막 줄은 빼고 나중에 넣습니다. 이어서 설치합니다.

```bash
docker compose -f deploy/compose.yaml up -d --build --wait
docker compose -f deploy/compose.yaml exec web python manage.py install_standard_package --code DASHBOARD_STD --actor admin
```

`https://studio.example.com/login/`에 접속합니다. 계정과 비밀번호는 `deploy/access/temporary-accounts.json`에 있습니다. 관리 명령은 `docker compose -f deploy/compose.yaml exec web python manage.py 명령`으로 실행합니다.

`--hostname`을 빼면 `https://localhost:8443`으로 설치됩니다. 이때는 자체 인증서를 꺼내 신뢰 등록합니다.

```bash
docker compose -f deploy/compose.yaml cp proxy:/data/caddy/pki/authorities/local/root.crt studio-root.crt
```

### 7.2 웹 이중화

웹 2대와 작업자 2대로 띄우려면 두 파일을 겹쳐 씁니다. 이후 모든 명령에도 `-f` 두 개를 같이 씁니다.

```bash
docker compose -f deploy/compose.yaml -f deploy/compose.ha.yaml up -d --build --wait
```

서버 한 대 안에서 웹을 여러 개 띄우는 참조 구성입니다. 서버나 DB가 고장 나면 서비스가 멈춥니다. 서버 이중화는 고객사의 로드밸런서와 DB 이중화 표준에 맞춰 따로 설계합니다.

## 8. 방법 F: Render에 올리기

서버 없이 외부 주소로 시연할 때 씁니다. 실제 고객 자료를 넣지 마십시오.

### 8.1 새로 만들기

1. TLS로 접속되는 PostgreSQL 16을 준비합니다. 현재 미리보기 서버는 Neon을 씁니다. 연결 문자열은 `postgresql://계정:비밀번호@주소/DB이름?sslmode=require` 모양이고, 풀러(pooler)를 거치지 않는 직접 연결 주소를 씁니다.
2. Render에 로그인하고 [배포 시작](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2F3hs3624%2Fstudio%2Ftree%2Fmain)을 엽니다.
3. 웹과 DB의 요금제가 Free인지 확인합니다.
4. `DATABASE_URL`을 물으면 1번의 연결 문자열을 넣고 배포를 승인합니다. 나머지 비밀값은 Render가 만듭니다.
5. 로그에서 기동을 확인하고, 화면에 나온 주소 뒤에 `/login/`을 붙여 접속합니다.
6. 비밀번호는 Render의 Environment 화면에서 확인합니다. `admin`은 `STUDIO_LOCAL_TEMP_ADMIN_PASSWORD`입니다. 다른 계정도 같은 규칙입니다.

### 8.2 이미 있는 미리보기 서버에 새 버전 올리기

자동 배포가 꺼져 있습니다. Render의 해당 서비스에서 Manual Deploy > Deploy latest commit을 누릅니다. 계정과 자료는 그대로입니다.

### 8.3 무료 요금제의 제한

Render 문서(2026-12 확인) 기준입니다.

- 15분 동안 접속이 없으면 멈추고, 다음 접속 때 다시 켜지는 데 약 1분 걸립니다. 멈춘 동안에는 알림과 예약 작업도 돌지 않습니다.
- Render의 무료 PostgreSQL은 만든 지 30일 뒤 만료되고, 14일의 유예가 지나면 자료까지 지워집니다. 백업도 지원하지 않습니다. 계속 쓸 DB는 다른 곳에 둡니다.

## 9. 설치 직후 할 일

어떤 방법으로 설치했든 이 장을 순서대로 합니다. PC에서 써 보는 것이 목적이면 9.1절만 봐도 됩니다. `manage.py` 명령을 실행하는 모양은 방법마다 다릅니다.

| 방법 | 관리 명령 실행 |
|---|---|
| A | `python manage.py 명령` |
| B | `sudo -u studio studio-manage 명령` |
| C | 5.5절의 긴 명령 |
| D | `docker compose --env-file deploy/local_split/.env.ap -f deploy/local_split/ap.compose.yaml exec web python manage.py 명령` |
| E | `docker compose -f deploy/compose.yaml exec web python manage.py 명령` |

### 9.1 최초 계정 정리

B~F는 아래 계정 5개를 만듭니다. 계정마다 비밀번호가 다르고, 다시 켜도 바뀌지 않습니다.

| 계정 | 역할 |
|---|---|
| `admin` | 시스템 관리자. 모든 업무 역할과 작업 그룹도 자동 배정 |
| `manager` | 서비스 관리자, 처리 담당자 |
| `employee` | 요청하는 직원 |
| `assets` | 자산·재고 담당자 |
| `buyer` | 구매 담당자 |

2026-12-30 전에 설치한 곳은 계정 이름이 `temp-admin`처럼 `temp-`로 시작했습니다. 새 버전으로 업데이트하면 `temp-`가 빠진 이름으로 자동으로 바뀝니다. 비밀번호, 역할, 그룹, 이력은 그대로이고 옛 이름으로는 로그인할 수 없습니다. 같은 이름의 다른 계정이 이미 있으면 그 계정만 옛 이름으로 남습니다. `STUDIO_PLATFORM_OPERATORS`에 적은 옛 이름은 바꾸지 않아도 통합니다.

`admin`은 설치하거나 업데이트할 때 모든 역할, 작업 그룹, 고객사에 자동으로 들어갑니다. 이미 쓰는 설치도 다음 업데이트 때 들어가며, 이때 로그인이 한 번 풀립니다. 화면에서 뺀 역할과 그룹에는 다시 들어가지 않습니다. 자세한 내용은 운영자 매뉴얼 1.3절에 있습니다.

비밀번호를 보는 곳은 설치 방법마다 다릅니다.

| 방법 | 비밀번호를 보는 곳 |
|---|---|
| B | `/opt/studio/private/accounts.json` |
| C | `docker compose exec web python deploy/local_pc/start.py accounts` |
| D | `deploy/local_split/access/accounts.json` |
| E | `deploy/access/temporary-accounts.json` |
| F | Render의 Environment 화면 |

운영 서버에서는 다음 순서로 정리합니다.

1. `admin`으로 로그인해 콘솔 > 시스템 관리 > 사용자 관리에서 실제 관리자 계정을 **두 명 이상** 만들고 조직 관리자 역할을 줍니다.
2. 새 관리자로 로그인되는지 확인합니다.
3. 임시 계정을 중지합니다. `admin`은 모든 권한을 가지므로 반드시 중지합니다. 계속 써야 하면 시스템 속성 `admin.join_all`을 끄고 필요 없는 역할과 그룹을 뺍니다. `STUDIO_PLATFORM_OPERATORS`도 새 관리자의 로그인 ID로 바꿉니다.
4. 계정 파일은 비밀번호 관리 도구로 옮기고 접근을 제한합니다. D와 E는 다시 켤 때 이 파일이 있는지 확인하므로 원래 위치에서 지우지 마십시오.

비밀번호를 잊었으면 관리 명령 `changepassword 로그인ID`로 새로 정합니다.

### 9.2 자체 인증서를 PC에 신뢰 등록

자체 인증서를 쓰는 설치에서만 합니다. 서버 담당자에게서 직접 받은 파일인지 확인한 뒤 등록합니다. 예시 파일 이름은 `local-root.crt`입니다.

| PC | 방법 |
|---|---|
| Windows | PowerShell에서 `Import-Certificate -FilePath .\local-root.crt -CertStoreLocation Cert:\CurrentUser\Root` |
| macOS | 키체인 접근에 파일을 추가하고 신뢰 > 항상 신뢰 |
| Ubuntu | `sudo cp local-root.crt /usr/local/share/ca-certificates/studio-root.crt` 후 `sudo update-ca-certificates` |

Windows에서 명령 대신 마우스로 등록하려면 다음 순서로 합니다. 관리자 권한이 필요하며, 그 PC의 모든 계정에 적용됩니다.

1. `local-root.crt`를 그 PC로 옮겨 두 번 누르고 "인증서 설치"를 누릅니다.
2. 저장소 위치에서 "로컬 컴퓨터"를 고르고 다음을 누릅니다.
3. "모든 인증서를 다음 저장소에 저장"을 고르고 찾아보기에서 "신뢰할 수 있는 루트 인증 기관"을 선택합니다. 자동 선택으로 두면 다른 곳에 들어갈 수 있습니다.
4. 다음과 마침을 누르고 "가져오기를 완료했습니다"가 나오는지 확인합니다.

등록한 뒤 브라우저를 모두 닫았다가 엽니다.

주소창에 "주의 요함"이 나오고 `https`에 빨간 줄이 그어져 있으면 그 PC가 인증서를 아직 믿지 않는 상태입니다. 화면은 열려도 접속한 서버가 진짜인지 확인되지 않은 것이므로, 접속하는 PC마다 위의 등록을 해야 합니다. 등록했는데도 남아 있으면 다음을 차례로 확인합니다.

1. Chrome, Edge, Whale 같은 브라우저의 창을 모두 닫고 다시 엽니다. 남아 있으면 PC를 다시 시작합니다.
2. 등록할 때와 같은 Windows 계정인지 확인합니다. PowerShell 명령은 현재 계정에만 등록합니다.
3. "신뢰할 수 있는 루트 인증 기관"에 들어갔는지 확인합니다. PowerShell에서 `Get-ChildItem Cert:\CurrentUser\Root, Cert:\LocalMachine\Root | Where-Object Subject -like "*Caddy*"`를 실행해 Caddy가 들어간 줄이 나오면 등록된 것입니다.
4. 서버를 지우고 새로 설치했으면 인증서도 새로 만들어집니다. 이전 것이 등록되어 있어도 소용없으므로 새 `local-root.crt`를 다시 등록합니다.
5. 설치할 때 정한 이름이나 IP로 접속했는지 확인합니다.

Firefox는 설정 > 인증서에서 따로 가져와야 할 수 있습니다. 브라우저의 인증서 경고를 무시하고 쓰지 마십시오.

### 9.3 설치 점검

관리 명령 `check_install`을 실행합니다. **실패(FAIL)가 0건이어야 운영할 수 있습니다.** 주의(WARN)는 동작하지만 확인할 항목입니다.

| 주의 항목 | 조치 |
|---|---|
| `STUDIO_ENVIRONMENT` | 운영이면 `production`으로 지정 |
| 메일 발송 | 9.4절 |
| `METRICS_TOKEN` | Prometheus로 지표를 모을 때만 긴 무작위 값을 지정 |
| 표준 대시보드 | D는 `ap-up`을 다시 실행. 다른 방법은 `install_standard_package --code DASHBOARD_STD --actor admin` |
| 예약 작업 워커 | 작업자가 떠 있는지 확인 |
| 백업 도구 | C와 D의 웹 이미지에는 백업 도구가 없음. 10장의 방법으로 백업하면 되므로 그대로 둠 |

A는 개발 모드이므로 `DEBUG`, `SECRET_KEY`, 데이터베이스 종류가 실패로 나오는 것이 정상입니다.

### 9.4 메일

`EMAIL_HOST`가 없으면 알림 메일이 나가지 않습니다. 화면 안의 알림함은 메일과 상관없이 동작합니다.

| 값 | 예시 |
|---|---|
| `EMAIL_HOST`, `EMAIL_PORT` | `smtp.example.com`, `587` |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | 메일 계정 |
| `EMAIL_USE_TLS` | `1`(587 포트). 465 포트면 `0`으로 하고 `EMAIL_USE_SSL=1` |
| `DEFAULT_FROM_EMAIL` | `studio@example.com` |

넣는 곳은 B `/etc/studio/studio.env`, C `docker-compose.override.yml`(5.3절), D `deploy/local_split/.env.ap`(6.6절), E `deploy/.env`입니다. 넣은 뒤 B는 `sudo systemctl restart studio-web studio-worker`, C와 E는 `up -d --wait`, D는 `ap-up`을 실행합니다.

### 9.5 장애 SLA 알림 등록

장애의 SLA 임박·초과 알림은 관리 명령 `evaluate_sla`를 1분마다 실행해야 나갑니다.

**B: systemd 타이머**

```bash
sudo tee /etc/systemd/system/studio-sla.service >/dev/null <<'END'
[Unit]
Description=Studio SLA evaluation

[Service]
Type=oneshot
User=studio
Group=studio
WorkingDirectory=/opt/studio/app
EnvironmentFile=/etc/studio/studio.env
ExecStart=/opt/studio/venv/bin/python manage.py evaluate_sla
END
sudo tee /etc/systemd/system/studio-sla.timer >/dev/null <<'END'
[Unit]
Description=Run Studio SLA evaluation every minute

[Timer]
OnCalendar=minutely

[Install]
WantedBy=timers.target
END
sudo systemctl daemon-reload
sudo systemctl enable --now studio-sla.timer
```

**D와 E: cron.** `crontab -e`에 한 줄을 추가합니다. `/srv/studio`는 소스 폴더입니다. 예시는 D이며, E는 `docker compose` 뒤를 `-f deploy/compose.yaml exec -T web python manage.py evaluate_sla`로 바꿉니다.

```
* * * * * cd /srv/studio && docker compose --env-file deploy/local_split/.env.ap -f deploy/local_split/ap.compose.yaml exec -T web python manage.py evaluate_sla >/dev/null 2>&1
```

### 9.6 표준 프로세스와 기초 자료

1. 콘솔 > 구성 패키지에서 "ITSM 표준 프로세스"를 설치합니다. 검토하는 사람과 설치하는 사람이 달라야 하므로 관리자 계정이 둘 필요합니다. 절차는 운영자 매뉴얼 2.1절입니다.
2. 부서, 사용자, 그룹, 자산이 많으면 관리 명령 `initial_load`로 엑셀 양식을 받아 한 번에 넣습니다. 절차는 저장소의 `docs/installation-and-initial-load.md`에 있습니다.
3. **첫 건을 등록하기 전에** 시스템 관리자로 처음 로그인하면 "운영 환경 선택" 창이 먼저 뜹니다. 개발, 검증, 운영 가운데 하나를 고르면 이어서 뜨는 "운영 시작 전 확인" 창에서 설정 여덟 가지를 확인합니다. 건 번호 형식과 고객사 구분은 첫 건을 등록하면 바꿀 수 없고, 나머지는 언제든 바꿀 수 있습니다. 운영 환경에서는 이 두 설정을 확정해야 첫 건을 등록할 수 있습니다. 시험 건이나 샘플 데이터도 첫 건입니다.

| 설정 | 나중에 바꾸려면 |
|---|---|
| 건 번호 형식 | 바꿀 수 없습니다 |
| 고객사 구분(한 고객사, 여러 고객사) | 바꿀 수 없습니다. 여러 고객사로 정하면 고객사는 운영 중에도 언제든 추가할 수 있습니다 |
| 업무 달력, 장애 목표, 처리 기한 기준 | 언제든 바꿀 수 있습니다. 새 건부터 적용됩니다 |
| 우선순위 표, 결재선, 역할별 최소 인원 | 언제든 바꿀 수 있습니다. 접수, 다음 상신, 배정 때부터 적용됩니다 |

값이 맞으면 [이대로 확정]이나 [확인], 다르면 [수정]을 누릅니다. 수정한 뒤에는 설정 화면 위의 [확인 목록으로 돌아가기]로 돌아옵니다. [나중에 하기]로 닫았으면 통합 홈의 [확인하기]로 다시 엽니다. 모두 마치면 창이 더 뜨지 않고, 이력은 콘솔 > 시스템 관리 > 운영 시작 전 확인에 남습니다.

### 9.7 설치 완료 확인표

| 확인 | 결과 |
|---|---|
| 다른 PC에서 인증서 경고 없이 로그인된다(B, D, E) | |
| 관리 명령 `check_install`의 실패가 0건이다 | |
| 실제 관리자 두 명이 로그인하고 임시 계정을 중지했다 | |
| 운영 시작 전 확인의 설정을 모두 확인했다(아래 시험 등록보다 먼저) | |
| 장애를 한 건 등록하면 처리 담당자의 알림함에 알림이 온다 | |
| 시험 메일이 도착한다 | |
| 백업 파일이 다른 서버에 저장되고, 한 번 복원해 봤다 | |
| 서버를 다시 시작해도 서비스가 자동으로 켜진다 | |
| 설정 파일과 비밀번호의 보관 위치를 적어 두었다 | |

## 10. 백업, 업데이트, 제거

### 10.1 함께 백업할 것

DB만 백업하면 복구가 완전하지 않습니다. 특히 `SECRET_KEY`를 잃으면 등록한 2단계 인증(MFA)을 풀 수 없어 모두 다시 등록해야 합니다.

| 방법 | DB | 설정과 비밀값 |
|---|---|---|
| A | `db.sqlite3` 파일(서버를 끄고 복사) | 없음 |
| B | `pg_dump` | `/etc/studio`, `/opt/studio/private`, `/etc/nginx/tls` |
| C | `pg_dump` | `docker compose cp web:/run/studio ./studio-private`로 꺼낸 폴더 |
| D | `control.py backup` | `deploy/local_split`의 `.env.ap`, `.env.db`, `access`, `tls`, `db-ca.pem` |
| E | `pg_dump` | `deploy/.env`, `deploy/access` |

백업 파일에는 개인정보와 비밀번호 정보가 들어 있습니다. 접근을 제한하고 다른 서버에도 보관하십시오.

### 10.2 백업과 복원 명령

복원은 새 DB에 먼저 넣고 이름을 바꾸는 방식입니다. 복원이 실패해도 쓰던 DB는 그대로입니다. 이전 DB는 `studio_before`로 남으니 확인한 뒤 지웁니다. 다시 복원할 때는 이 이름을 먼저 지우거나 다른 이름을 씁니다.

**B 백업**

```bash
sudo install -d -m 700 -o postgres -g postgres /var/backups/studio
sudo -u postgres sh -c 'umask 077; pg_dump -Fc -d studio -f /var/backups/studio/studio-$(date +%Y%m%d-%H%M).dump'
```

**B 복원**

```bash
sudo systemctl stop studio-web studio-worker studio-sla.timer
sudo -u postgres createdb studio_restore
sudo -u postgres pg_restore -d studio_restore --single-transaction --exit-on-error /var/backups/studio/파일이름.dump
sudo -u postgres psql -c "ALTER DATABASE studio RENAME TO studio_before" -c "ALTER DATABASE studio_restore RENAME TO studio"
sudo systemctl start studio-web studio-worker studio-sla.timer
```

`studio-sla.timer`는 9.5절에서 등록한 경우에만 씁니다.

**C와 E 백업.** E는 `docker compose`를 모두 `docker compose -f deploy/compose.yaml`로 바꿉니다. PowerShell에서 `>`로 저장하면 파일이 깨지므로 아래처럼 컨테이너 안에 만든 뒤 꺼냅니다.

```bash
docker compose exec database pg_dump -U studio_owner -d studio -Fc -f /tmp/studio.dump
docker compose cp database:/tmp/studio.dump ../studio.dump
```

**C와 E 복원**

```bash
docker compose stop web
docker compose cp ../studio.dump database:/tmp/studio.dump
docker compose exec database psql -U studio_owner -d postgres -c "CREATE DATABASE studio_restore"
docker compose exec database pg_restore -U studio_owner -d studio_restore --single-transaction --exit-on-error /tmp/studio.dump
docker compose exec database psql -U studio_owner -d postgres -c "ALTER DATABASE studio RENAME TO studio_before" -c "ALTER DATABASE studio_restore RENAME TO studio"
docker compose up -d --wait
```

**D.** `control.py backup`은 `deploy/local_split/backups`에 저장합니다. 복원은 `control.py restore 파일`입니다. 두 대일 때는 AP서버에서 `stop`을 먼저 하고, DB서버에서 `restore`를 실행한 뒤, AP서버에서 `ap-up`을 합니다.

운영 서버는 매일 백업하고 분기에 한 번 이상 복원해 봅니다.

### 10.3 새 버전으로 업데이트

먼저 백업하고, 사용자가 없는 시간에 합니다.

| 방법 | 순서 |
|---|---|
| A | `git pull` → `pip install -r requirements.txt` → `python manage.py migrate` → 다시 시작 |
| B | 아래 명령 |
| C | `git pull` → `docker compose up -d --build --wait` |
| D | `git pull` → `control.py up`. 두 대면 DB서버 `db-up`, AP서버 `ap-up` 순서 |
| E | `git pull` → `docker compose -f deploy/compose.yaml up -d --build --wait` |

```bash
cd /tmp
sudo git -C /opt/studio/app pull
sudo /opt/studio/venv/bin/pip install -r /opt/studio/app/deploy/requirements.txt
sudo -u studio studio-manage migrate --noinput
sudo -u studio studio-manage collectstatic --noinput
sudo systemctl restart studio-web studio-worker
```

**2026-12-28 이전에 Docker로 설치했다면** DB가 PostgreSQL 16입니다. `git pull` 뒤 그냥 켜면 `upgrade-check`에서 멈춥니다. 자료는 바뀌지 않으며, 아래 명령을 한 번 실행하면 19로 옮겨집니다.

| 방법 | 명령 |
|---|---|
| C | `docker compose down`, `docker compose run --rm upgrade`, `docker compose up -d --build --wait` |
| D | `python3 deploy/local_split/control.py upgrade` |
| E | C와 같고 `docker compose -f deploy/compose.yaml`로 시작 |

되돌리는 방법은 저장소의 `docs/postgresql-upgrade.md`에 있습니다.

### 10.4 이전 버전으로 되돌리기

새 버전이 테이블을 바꿨다면 소스만 되돌려서는 동작하지 않을 수 있습니다. 업데이트 직전 백업을 복원하고 소스를 이전 버전(`git checkout 이전커밋`)으로 맞춥니다. `migrate desk zero`는 자료를 모두 지우므로 쓰지 마십시오. 되돌린 뒤에는 업데이트 이후 입력한 자료가 없습니다.

### 10.5 제거

자료가 필요 없는지 확인하고 백업한 뒤 합니다. 되돌릴 수 없습니다.

| 방법 | 제거 |
|---|---|
| A | `studio` 폴더 삭제 |
| B | `sudo systemctl disable --now studio-web studio-worker`, 서비스 파일과 Nginx 설정 삭제, `sudo -u postgres dropdb studio`, `/opt/studio`와 `/etc/studio` 삭제 |
| C | `docker compose down -v` 후 폴더 삭제 |
| D | `control.py stop` 후 `docker volume ls`에서 `itsm-local`로 시작하는 볼륨을 확인해 `docker volume rm`으로 삭제 |
| E | `docker compose -f deploy/compose.yaml down -v` 후 `deploy/.env`, `deploy/access` 삭제 |

## 11. 고려사항

### 11.1 보안

- **운영은 HTTPS로만 엽니다.** 운영 모드의 로그인 쿠키는 HTTPS에서만 동작합니다.
- **브라우저가 HTTPS를 기억합니다.** 한 번 접속하면 브라우저는 1년 동안 그 이름과 하위 이름에 HTTPS만 씁니다. 회사 대표 도메인(`example.com`)을 바로 쓰면 다른 하위 사이트에 영향을 줄 수 있으므로 `studio.example.com`처럼 전용 이름을 씁니다.
- **DB와 웹 포트(5432, 8000)를 사용자망에 열지 않습니다.** 사용자는 443만 씁니다.
- **비밀값을 저장소, 메신저, 화면 캡처에 남기지 않습니다.** `docker compose config`의 출력에도 비밀번호가 나옵니다.
- D는 사내망 접속용으로 확인했습니다. 인터넷에 공개하려면 웹 방화벽, 접속 기록, 취약점 점검을 회사 기준에 맞춰 추가하십시오.
- SSO를 쓰려면 `AUTH_MODE=hybrid`로 시작해 확인한 뒤 `sso`로 바꿉니다. `sso`에는 비상용 계정(`SSO_BREAK_GLASS_USERS`)이 반드시 필요합니다. D는 `.env.ap`에 적습니다(6.6절). E는 `deploy/compose.yaml`에 `AUTH_MODE`가 고정되어 있어 파일을 고쳐야 합니다.

### 11.2 용량과 이중화

- 웹 문서함에 올린 파일도 DB에 저장됩니다. DB 디스크와 백업 용량에 파일 크기까지 넣어 계산합니다.
- 웹의 처리 능력은 gunicorn 작업 수로 늘립니다. B는 서비스 파일의 `--workers`, E는 `deploy/.env`의 `WEB_WORKERS`입니다.
- 기본 구성은 DB가 한 대라 고장 나면 백업에서 복구하는 동안 멈춥니다. 허용할 수 있는 중단 시간과 자료 손실 범위를 고객과 먼저 정하고, 필요하면 DB 이중화를 별도로 설계합니다.
- 서버 시각이 틀리면 SLA와 2단계 인증이 어긋납니다. 서버에 시각 동기화(NTP)를 켭니다.

### 11.3 인터넷이 없는 서버에 설치

인터넷이 되는 같은 종류(CPU, 운영체제)의 컴퓨터에서 준비해 파일로 옮깁니다. Docker가 이미 설치되어 있어야 합니다.

**C(PC용 구성)**

```bash
docker compose build
docker pull postgres:19-bookworm
docker save -o studio-images.tar studio-pc-app:dev postgres:19-bookworm
```

`studio-images.tar`와 `studio` 폴더를 옮긴 뒤 대상 서버에서 실행합니다. `--build`를 붙이지 않습니다.

```bash
docker load -i studio-images.tar
docker compose up -d --wait
```

**D(AP·DB 분리).** 두 컴퓨터의 소스 버전과 CPU 종류가 같아야 합니다. 인터넷이 되는 컴퓨터에서 이미지를 만들어 저장합니다. 회사 보안 장비가 HTTPS를 검사하면 `src=` 뒤에 회사 루트 인증서 파일을 적습니다.

```bash
docker build --secret id=proxy_ca,src=deploy/local_split/build-ca.pem -f deploy/local_split/Dockerfile -t itsm-local-app:dev .
docker pull postgres:19-bookworm
docker pull caddy:2-alpine
docker save -o studio-images.tar itsm-local-app:dev postgres:19-bookworm caddy:2-alpine
```

`studio-images.tar`와 소스 폴더를 옮긴 뒤 대상 서버에서 실행합니다. 준비하는 컴퓨터에 Studio를 설치해 쓰고 있었다면 `.env.ap`, `.env.db`, `access` 폴더는 옮기지 않습니다.

```bash
docker load -i studio-images.tar
python3 deploy/local_split/control.py configure --hostname studio.example.com --environment production
python3 deploy/local_split/control.py up --no-build
python3 deploy/local_split/control.py verify
```

- `configure`에 `--name`을 주면 이미지 이름도 `이름-app:dev`로 바뀝니다. 이미지를 만들 때 같은 이름을 씁니다.
- 서버가 두 대면 두 서버에서 모두 `docker load`를 실행하고, 6.5절의 순서에서 `ap-up`만 `ap-up --no-build`로 바꿉니다.
- 새 버전으로 업데이트할 때도 이미지를 다시 만들어 옮긴 뒤 `up --no-build`를 실행합니다. PostgreSQL 16 자료를 옮기는 `upgrade` 명령은 인터넷이 있어야 합니다.

**B(직접 설치).** 라이브러리를 파일로 받아 옮깁니다. PostgreSQL, Nginx, Python 패키지는 사내 저장소나 설치 매체로 준비합니다.

```bash
pip download -r deploy/requirements.txt -d wheels
sudo /opt/studio/venv/bin/pip install --no-index --find-links wheels -r /opt/studio/app/deploy/requirements.txt
```

첫 줄은 인터넷이 되는 컴퓨터에서 Python 3.12로, 둘째 줄은 대상 서버에서 실행합니다.

### 11.4 회사 보안 장비가 HTTPS를 검사하는 경우

설치 중 `CERTIFICATE_VERIFY_FAILED`가 나오면 회사 루트 인증서(PEM)를 지정합니다. 인증서 확인을 끄지 마십시오.

| 방법 | 지정 |
|---|---|
| A, B | `pip install --cert 회사루트.pem -r ...` |
| C | `STUDIO_BUILD_CA`에 파일의 전체 경로 |
| D | `configure --build-ca 파일의 전체 경로` |

이미지 자체를 받지 못하면(`x509: certificate signed by unknown authority`) Docker가 쓰는 운영체제에도 회사 루트 인증서를 등록하고 Docker를 다시 시작합니다.

### 11.5 방법을 바꿔 옮기기

- 구성(화면, 워크플로우, 코드)만 옮길 때는 콘솔의 구성 패키지를 씁니다. 사용자와 업무 자료는 옮겨지지 않습니다.
- PostgreSQL을 쓰는 방법끼리 전체 자료를 옮기는 것은 DB 이름, 소유자, 비밀키가 달라 10.2절 명령만으로는 되지 않습니다. 처음부터 운영할 방법으로 설치하십시오.
- A의 SQLite 자료를 PostgreSQL로 옮기는 도구는 없습니다. 시험용 자료를 운영으로 가져갈 계획이라면 처음부터 PostgreSQL을 쓰는 방법으로 시작합니다.

## 12. 문제 해결

| 증상 | 원인 | 조치 |
|---|---|---|
| `Cannot connect to the Docker daemon` | Docker가 꺼져 있음 | Docker Desktop을 켜거나 `sudo systemctl start docker` |
| WSL에서 `docker`를 찾지 못하거나 `docker.sock`이 없음 | Ubuntu 연동이 꺼져 있거나 WSL만 다시 시작됨 | Docker Desktop의 WSL integration에서 Ubuntu를 켜고 Docker Desktop을 다시 시작(6.8절) |
| Windows에서 `python`을 실행하면 Microsoft Store가 열리거나 Python을 찾지 못함 | Windows의 앱 실행 별칭 | 새 창을 열고 `py`로 실행. 설정 > 앱 > 고급 앱 설정 > 앱 실행 별칭에서 `python.exe`를 끄는 방법도 있음 |
| Windows에서 D를 설치할 때 `Error response from daemon: Access is denied` | 확인하지 못함. PowerShell에서 D 드라이브 폴더로 설치할 때 발생 | WSL Ubuntu의 홈 폴더에서 설치(6.8절) |
| `verify`에서 `local-root.crt`를 찾지 못함(`FileNotFoundError`) | `up`이 끝나지 않아 인증서가 없음 | 위쪽에 나온 `up`의 오류부터 해결하고 `up`을 다시 실행 |
| `permission denied ... docker.sock` | docker 그룹이 아님 | 2.6절의 `usermod` 실행 후 다시 로그인 |
| `port is already allocated`, `address already in use` | 다른 프로그램이 포트를 씀 | C는 `STUDIO_PORT`, D는 포트 옵션. A와 C를 같은 PC에 함께 띄우면 8000이 겹침 |
| `service "upgrade-check" didn't complete successfully` | PostgreSQL 16 자료가 있음 | 10.3절의 이전 명령 |
| `Existing configuration retained` | 이미 설정 파일이 있음 | 정상적인 보호. 주소만 바꾸려면 D는 `access`. 다시 설치하려면 10.5절로 제거 후 진행 |
| 웹 컨테이너가 몇 분 동안 `health: starting` | 처음 켤 때 테이블을 만드는 중 | 10분까지 기다린 뒤 로그 확인 |
| `SECRET_KEY is required` | 설정 없이 명령을 실행 | A는 `DEBUG=1`, B는 `studio-manage`, C는 5.5절 명령 사용 |
| `Production requires DB_ENGINE=postgresql` | 운영 모드인데 DB 설정이 없음 | 4.3절의 `DB_` 값 확인 |
| 로그인 화면이 계속 이동(리디렉션 반복) | 프록시가 HTTPS 정보를 전달하지 않음 | Nginx의 `X-Forwarded-Proto`와 `TRUST_PROXY_HEADERS=1` 확인 |
| `Bad Request (400)` | 접속 주소가 허용 목록에 없음 | `ALLOWED_HOSTS`에 주소창의 이름이나 IP 추가 |
| 로그인할 때 CSRF 오류 | 주소나 포트가 다름 | `CSRF_TRUSTED_ORIGINS`를 `https://이름:포트`로 맞춤(443이면 포트 생략) |
| 화면에 색과 배치가 없음 | 화면 파일을 만들지 않음 | B는 `collectstatic` 실행과 `SERVE_STATIC=1` 확인 |
| 브라우저의 인증서 경고, 주소창의 "주의 요함" | 자체 인증서를 등록하지 않았거나 이름이 다름 | 9.2절, 인증서의 이름과 접속 이름이 같은지 확인 |
| 다른 PC에서 접속이 안 됨 | 그 PC 전용으로 설치, 방화벽 | C는 다른 PC에서 접속할 수 없음. D는 `--hostname`으로 설치. 방화벽 443 확인 |
| `502 Bad Gateway` | 웹이 꺼져 있음 | `systemctl status studio-web`, `docker compose ps` |
| `password authentication failed` | DB와 설정 파일의 비밀번호가 다름 | 설정 파일을 새로 만들지 말고 설치할 때의 파일을 복구. 실패한 설치가 남은 것이면 6.8절의 마지막 순서로 지움 |
| 알림이나 자동 처리가 안 됨 | 작업자가 꺼져 있음 | `check_install`의 워커 항목, `studio-worker`나 worker 컨테이너 확인 |
| PowerShell에서 스크립트를 실행할 수 없음 | 실행 정책 | 3.2절의 `Set-ExecutionPolicy` 줄 실행 |
| `no space left on device` | 디스크 부족 | `docker image prune`으로 쓰지 않는 이미지 정리. `docker volume prune`은 자료를 지울 수 있어 쓰지 않음 |

로그는 다음 명령으로 봅니다. 문의할 때는 로그 마지막 80줄, 설치 방법, 실행한 명령, `git rev-parse --short HEAD`의 결과를 함께 보냅니다. 비밀번호가 보이면 가립니다.

| 방법 | 로그 |
|---|---|
| B | `sudo journalctl -u studio-web -u studio-worker -n 80` |
| C | `docker compose logs --tail 80` |
| D | `docker compose --env-file deploy/local_split/.env.ap -f deploy/local_split/ap.compose.yaml logs --tail 80` |
| E | `docker compose -f deploy/compose.yaml logs --tail 80` |

## 13. 설정값과 포트

### 13.1 주요 설정값

전체 목록은 저장소의 `.env.example`에 있습니다.

| 이름 | 의미 | 주의 |
|---|---|---|
| `DEBUG` | 1이면 개발 모드 | 운영은 반드시 0 |
| `SECRET_KEY` | 암호화에 쓰는 비밀키 | 50자 이상 무작위. 바꾸면 모두 로그아웃되고 2단계 인증을 다시 등록 |
| `ALLOWED_HOSTS` | 접속을 허용하는 이름 | 쉼표로 여러 개. `*`는 쓰지 않음 |
| `CSRF_TRUSTED_ORIGINS` | 허용하는 전체 주소 | `https://`부터 적음 |
| `STUDIO_BASE_URL` | 알림 링크와 SSO에 쓰는 주소 | 없으면 메일의 링크가 맞지 않음 |
| `STUDIO_ENVIRONMENT` | 환경의 처음 값. 화면에서 고르면 고른 값이 앞섬 | `development`, `staging`, `production`. 운영은 반드시 `production`. 앞의 두 값에서는 `admin`이 모든 화면의 맨 위 줄에서 다른 계정으로 전환할 수 있음 |
| `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | DB 접속 | 운영은 `DB_ENGINE=postgresql` |
| `DATABASE_URL` | DB 접속을 한 줄로 지정 | TLS 연결만 허용. 있으면 `DB_` 값보다 먼저 씀 |
| `DB_SSLMODE`, `DB_SSLROOTCERT` | 다른 서버의 DB를 확인하는 방법 | `verify-full` 권장 |
| `TRUST_PROXY_HEADERS` | 프록시가 알려 준 HTTPS 정보를 믿음 | 프록시 뒤에서만 1 |
| `SERVE_STATIC` | 웹이 화면 파일을 직접 제공 | B는 1 |
| `AUTH_MODE` | 로그인 방식 | `local`, `hybrid`, `sso` |
| `STUDIO_PLATFORM_OPERATORS` | 예약 작업 화면을 쓰는 로그인 ID | 쉼표로 여러 개 |

### 13.2 포트

| 방법 | 사용자가 접속 | 내부 |
|---|---|---|
| A | 8000(그 PC만) | - |
| B | 443, 80 | 8000, 5432(서버 안에서만) |
| C | 8000(그 PC만) | - |
| D | 18443, 18080(그 PC만) 또는 443, 80 | 두 대면 5432(AP서버만) |
| E | 443, 80 또는 8443, 8080(그 서버만) | - |

### 13.3 상태 확인 주소

| 주소 | 의미 |
|---|---|
| `/healthz` | 프로그램이 살아 있음 |
| `/readyz` | DB 연결과 테이블 버전까지 정상. 문제가 있으면 503. 감시 도구에는 이 주소를 등록 |

## 14. 확인한 범위와 남은 확인

2026-12-28에 Ubuntu 24.04 개발 컨테이너에서 이 매뉴얼의 명령을 실행한 결과입니다. 6.8절은 같은 날 실제 Windows 노트북에서 설치한 결과입니다. 자동 시험(CI)은 저장소에서 변경할 때마다 도는 시험입니다.

| 방법 | 확인한 내용 | 확인하지 못한 내용 |
|---|---|---|
| A | Linux에서 설치, 계정 생성, 화면, 예시 자료, 작업자 | Windows와 macOS에서의 실행 |
| B | PostgreSQL 16에서 설치, HTTPS 로그인, 화면 파일, 콘솔, 설치 점검 실패 0건, 백업과 복원. 서비스 파일은 문법 검사와 같은 명령의 직접 실행 | 부팅 때 자동 시작, PostgreSQL 19 패키지 설치, 방화벽 명령, RHEL 계열, DB를 다른 서버에 두는 구성 |
| C | 설치, 다섯 계정 로그인, 백업과 복원, 이미지를 파일로 옮겨 다시 켜기 | 실제 Windows PC의 Docker Desktop |
| D | 한 대 설치, IP로 주소 변경, 백업과 복원, 표준 대시보드 자동 설치, 환경 표시 변경, 시험용 메일 서버로 발송, 지표 토큰, 이미지를 파일로 옮겨 `--no-build`로 설치. 두 대 구성은 자동 시험에서 확인 | 실제 서버 두 대, 인터넷을 실제로 끊은 서버 |
| D(Windows PC, 6.8절) | WSL Ubuntu에서 IP 주소로 설치해 컨테이너가 모두 정상으로 켜지고 인증서를 등록한 노트북에서 경고 없이 접속, 사내의 다른 PC에서 접속(등록 전이라 "주의 요함" 표시) | `verify` 명령의 결과, 다른 PC에서 인증서를 등록한 뒤의 화면, 방화벽 규칙이 꼭 필요한지, IP가 바뀐 뒤 주소 변경. PowerShell에서 직접 설치하면 실패한 원인 |
| E | 자동 시험에서 localhost 설치, 로그인, 백업 복원 연습. 이중화는 설정 문법만 | 실제 도메인의 공인 인증서 발급 |
| F | 구성 파일 대조. 현재 미리보기 서버가 이 구성으로 동작 | 새 계정에서 처음부터 만들기 |

회사 메일 서버, SSO, 회사 인증서와 보안 장비는 고객 환경에서 확인해야 합니다. 확인하지 못한 항목을 실제로 해 보면 결과를 이 표에 반영합니다.
