import json

from django.core.management.base import BaseCommand

from desk import install_check


class Command(BaseCommand):
    help = ('운영 전환 전 설치 상태를 점검합니다(ADR-050): 설정·비밀키·DB·마이그레이션·관리자·워커·백업 도구·정적 파일·Django 배포 점검. '
            '실패 항목이 있으면 종료 코드 1입니다. 데이터와 설정을 바꾸지 않습니다.')

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true')
        parser.add_argument('--report', default='', help='Markdown 보고서 경로')

    def handle(self, *args, **options):
        rows = install_check.run()
        report = install_check.markdown(rows)
        self.stdout.write(json.dumps(rows, ensure_ascii=False, indent=1) if options['json'] else report)
        if options['report']:
            with open(options['report'], 'w', encoding='utf-8') as f: f.write(report)
        if install_check.summary(rows)[install_check.FAIL]: raise SystemExit(1)
