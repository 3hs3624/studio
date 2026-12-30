"""Base data and records of every process on an installation that is being tested (ADR-105): `python manage.py setup_process_records`."""
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from desk import account_switch
from desk.first_accounts import ADMIN, current
from desk.models import Person
from desk.process_records import NEEDED, Loader


class Command(BaseCommand):
    help = 'Register base data and at least ten records of every process; development and staging only. What exists is left as it is.'

    def handle(self, *args, **options):
        if not account_switch.enabled(): raise CommandError('개발·검증 환경에서만, 운영 환경에서 건을 등록한 적이 없을 때만 쓸 수 있습니다(운영 콘솔의 [운영 환경 선택]). 바꾼 것이 없습니다.')
        call_command('setup_test_accounts', stdout=self.stdout)
        admin = Person.objects.select_related('user', 'organization').get(user__username=current(ADMIN))
        loader = Loader(admin, lambda text: (self.stdout.write(text), self.stdout.flush()))
        missing = [name for name in NEEDED if name not in loader.people]
        if missing: raise CommandError('사용 중인 계정이 없어 데이터를 넣지 않았습니다: ' + ', '.join(missing))
        loader.run()
        for line in loader.problems: self.stdout.write(f'확인 필요: {line}')
        if loader.problems: raise CommandError(f'{len(loader.problems)}건을 만들지 못했습니다. 나머지는 등록했으며, 다시 실행하면 빠진 것만 추가합니다.')
        self.stdout.write('시험 데이터가 모두 준비됐습니다.')
