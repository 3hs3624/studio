import json

from django.core.management.base import BaseCommand, CommandError

from desk import security_probe


class Command(BaseCommand):
    help = ('실행 중인 서버에 동적 보안 점검을 합니다(ADR-049): 보안 헤더, 비로그인 접근, 역할 우회, 조직 경계, CSRF, '
            '반사형 XSS, 외부 리다이렉트, 오류 정보 노출. 발견이 있으면 종료 코드 1입니다. 운영이 아닌 시험 환경에만 쓰십시오.')

    def add_arguments(self, parser):
        parser.add_argument('--base-url', required=True)
        parser.add_argument('--accounts', required=True,
                            help='JSON: {"privileged": {"username","password"}, "low": {...}, "foreign": {...}} (다른 조직 계정)')
        parser.add_argument('--forwarded-https', action='store_true', help='TLS 종료 프록시 뒤 서버(TRUST_PROXY_HEADERS=1)')
        parser.add_argument('--limit', type=int, default=120, help='관리 계정으로 크롤링할 최대 쪽 수')
        parser.add_argument('--report', default='', help='Markdown 보고서 경로')

    def handle(self, *args, **options):
        try:
            data = json.load(open(options['accounts'], encoding='utf-8'))
            accounts = {k: (data[k]['username'], data[k]['password']) for k in security_probe.ACCOUNTS}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CommandError(f'계정 파일을 읽을 수 없습니다: {type(exc).__name__}') from None
        result = security_probe.run(options['base_url'], accounts, options['forwarded_https'], options['limit'])
        report = security_probe.markdown(result)
        self.stdout.write(report)
        if options['report']:
            with open(options['report'], 'w', encoding='utf-8') as f: f.write(report)
        if result['findings']:
            raise SystemExit(1)
