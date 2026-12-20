from django.core.management.base import BaseCommand, CommandError

from desk import migration_safety


class Command(BaseCommand):
    help = ('무중단(롤링) 업그레이드에 안전하지 않은 마이그레이션 작업을 찾습니다(ADR-048). '
            '확인 기록(upgrade_ack)이 없는 항목이 있으면 실패합니다.')

    def add_arguments(self, parser):
        parser.add_argument('--baseline', type=int, default=migration_safety.BASELINE,
                            help='이 번호 이하의 마이그레이션은 검사하지 않습니다.')

    def handle(self, *args, **options):
        findings = migration_safety.check(options['baseline'])
        for f in findings:
            self.stdout.write(f.line())
        open_ = [f for f in findings if not f.ack]
        if open_:
            raise CommandError(f'{len(open_)}건이 무중단 업그레이드에 안전하지 않습니다. '
                               'expand/contract로 나누거나 upgrade_ack에 근거를 적으세요(docs/zero-downtime-upgrade.md).')
        self.stdout.write(f'검사 완료: 미확인 0건, 확인 기록 {len(findings)}건 (기준선 {options["baseline"]:04d} 이후).')
