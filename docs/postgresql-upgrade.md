# PostgreSQL 16 설치본을 19로 올리기

기준일: 2026-12-28. 결정 배경은 [ADR-086](adr/086-postgresql-19-and-major-upgrade.md)입니다. 2026-12-28 이전에 설치한 Docker 환경에만 필요합니다. 새로 설치하면 처음부터 19입니다.

소스를 새로 받은 뒤 그냥 시작하면 `upgrade-check`에서 멈춥니다. 데이터는 바뀌지 않지만 서비스는 옮길 때까지 멈춰 있습니다. 아래 명령을 한 번 실행하십시오. 옮기는 동안 서비스는 중단됩니다.

| 설치 방식 | 명령 |
|---|---|
| PC용 한 줄 설치(`docker-compose.yml`) | `docker compose down`<br>`docker compose run --rm upgrade`<br>`docker compose up -d --build --wait` |
| 서버용 HTTPS(`deploy/compose.yaml`) | 위와 같고, 명령마다 `docker compose -f deploy/compose.yaml`로 시작 |
| AP·DB 분리(`deploy/local_split`) | `python3 deploy/local_split/control.py upgrade` |

- `-p`나 `STUDIO_PORT`를 써서 설치했으면 세 명령 모두 같은 값으로 실행합니다.
- `down`에 `-v`를 붙이지 마십시오. 데이터가 지워집니다.
- 계정과 비밀번호는 그대로입니다.

## 확인

`docker compose logs database`에 `Upgrade finished: 248 tables loaded with equal row counts.`처럼 나오면 모든 테이블의 건수가 같습니다. 건수가 다르거나 복원이 실패하면 새 DB를 비우고 시작하지 않습니다.

## 되돌리기

16 데이터 볼륨은 그대로 남아 있습니다. 이전 소스(`git checkout 2073c0a`)로 `docker compose up -d --build --wait`를 실행하면 이전 상태로 돌아갑니다. 19에서 새로 입력한 자료는 16에 없습니다. 되돌려 쓴 뒤 다시 19로 올릴 때는 이름이 `_postgres`(분리 구성은 `-db-postgres`)로 끝나는 볼륨을 먼저 지워야 합니다. 남겨 두면 예전에 옮긴 19 데이터로 시작합니다.

충분히 확인한 뒤 디스크를 비우려면 `docker volume ls`에서 이름이 `_database`, `_database_secure`, `-db-data`로 끝나는 이전 볼륨과 `_upgrade`, `-db-upgrade` 볼륨(덤프)을 직접 확인하고 지웁니다. 지우면 되돌릴 수 없습니다.

## 다시 옮기기

19에 옮긴 결과를 버리고 16 데이터를 다시 옮기려면 `docker compose down`을 실행하고, 이름이 `_postgres`(분리 구성은 `-db-postgres`)로 끝나는 볼륨을 `docker volume rm`으로 지운 뒤 이전 명령을 다시 실행합니다. 19에 새로 입력한 자료는 사라지므로 먼저 백업하십시오.

## 문제 해결

| 메시지 | 조치 |
|---|---|
| `service "upgrade-check" didn't complete successfully` | 위 이전 명령을 실행합니다. 자세한 내용은 `docker compose logs upgrade-check` |
| `The old database is running or was not stopped cleanly` | `docker compose down`을 실행합니다. `docker ps`에 DB 컨테이너가 없는데도 나오면 `docker compose run --rm -e UPGRADE_IGNORE_LOCK=1 upgrade` |

## 다른 버전 쓰기

`POSTGRES_VERSION`을 정하면 그 버전으로 설치합니다(예: 18). 이후 모든 명령에 같은 값을 써야 합니다. 값이 달라지면 `upgrade-check`가 시작을 막습니다. CI에서 검증하는 버전은 19와 16입니다. `POSTGRES_VERSION`에는 데이터 위치가 바뀐 18 이상만 쓸 수 있습니다.
