import json

from django.core.management.base import BaseCommand, CommandError

from desk import initial_load


class Command(BaseCommand):
    help = ('초기 구축 데이터(부서·사용자·작업그룹·구성원·역할·공급업체·계약·자산·CI·CI 관계)를 적재합니다(ADR-050). '
            '기본은 검증만 하고 되돌립니다. --apply로 반영합니다. --template로 빈 양식을 만듭니다.')

    def add_arguments(self, parser):
        parser.add_argument('--template', default='', help='빈 적재 양식(.xlsx)을 이 경로에 만들고 끝냅니다.')
        parser.add_argument('--file', default='', help='적재할 .xlsx 또는 시트 이름의 .csv(예: ASSETS.csv)')
        parser.add_argument('--actor', default='', help='적재를 수행할 관리자 로그인 ID(권한·감사 기준)')
        parser.add_argument('--apply', action='store_true', help='검증이 아니라 실제로 반영합니다.')
        parser.add_argument('--report', default='', help='Markdown 보고서 경로')
        parser.add_argument('--json', action='store_true', help='결과를 JSON으로 출력합니다.')

    def handle(self, *args, **options):
        if options['template']:
            with open(options['template'], 'wb') as f: f.write(initial_load.template())
            self.stdout.write(f'양식을 만들었습니다: {options["template"]}')
            return
        if not options['file'] or not options['actor']: raise CommandError('--file과 --actor가 필요합니다.')
        from desk.models import Person
        actor = Person.objects.filter(user__username=options['actor'], active=True, user__is_active=True).select_related('organization').first()
        if not actor: raise CommandError('활성 관리자 계정을 찾을 수 없습니다.')
        try:
            with open(options['file'], 'rb') as f: sheets = initial_load.read_file(options['file'], f.read())
        except OSError as exc: raise CommandError(f'파일을 읽을 수 없습니다: {type(exc).__name__}') from None
        except ValueError as exc: raise CommandError(f'파일 형식 오류: {exc}') from None
        result = initial_load.run(actor, sheets, apply=options['apply'])
        report = initial_load.markdown(result)
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=1) if options['json'] else report)
        if options['report']:
            with open(options['report'], 'w', encoding='utf-8') as f: f.write(report)
        if result['errors']: raise SystemExit(1)
