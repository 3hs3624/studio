# ADR-087 사내 접속과 AP·DB 서버 두 대 구성

- 상태: 채택 (2026-12-28)
- 관련: [ADR-086](086-postgresql-19-and-major-upgrade.md), [구성 계획](../docker-ap-db-plan.md), [설치 안내](../../deploy/local_split/README.md)

## 배경

`deploy/local_split`은 AP와 DB를 두 Compose 프로젝트로 나누지만 한 PC 안에서만 쓸 수 있었다. 다른 PC에서 접속할 수 없고, DB를 다른 서버에 둘 수 없었다.

## 결정

1. **새 구성을 만들지 않고 `deploy/local_split`을 확장한다.** 한 PC 설치의 기본값(127.0.0.1, 18443)은 바꾸지 않는다.
2. **사내 접속은 이름이나 IP를 지정할 때만 연다.** `--hostname`을 주면 443과 80을 연다. 인증서는 회사 인증서 또는 자체 CA를 쓴다. HTTP로는 서비스하지 않는다.
3. **두 서버는 연결 파일 하나로 잇는다.** DB서버의 `connection` 명령이 만든 `db-connection.json`에 주소, 앱 계정 비밀번호, CA 인증서가 들어 있다. DB 소유자 비밀번호는 넣지 않는다.
4. **AP와 DB 사이는 TLS만 받고 인증서를 확인한다.** DB서버가 자체 CA와 서버 인증서를 만들고, AP는 `verify-full`로 접속한다. `pg_hba.conf`는 지정한 AP 주소의 앱 계정 두 개만 허용한다. DB 소유자는 컨테이너 안에서만 접속한다.
5. **복원은 이름 바꾸기로 한다.** 새 DB에 복원이 끝난 뒤 이름을 바꾸고 이전 DB는 남긴다. 복원이 실패해도 쓰던 DB는 그대로다.

## 결과

- `config/settings.py`에 `DB_SSLMODE`, `DB_SSLROOTCERT`가 생겼다. 값이 없으면 이전과 같다.
- CI의 `two-servers` job이 분리된 Docker 호스트 2개에서 설치, 로그인, 접속 거부, 백업 복원, 재기동을 확인한다.
- DB 이중화, 인터넷 공개, DB서버로 쓰는 Docker Desktop은 범위 밖이거나 미검증이다.
