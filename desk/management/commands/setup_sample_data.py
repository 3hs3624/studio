"""Load the synthetic sample set (desk/sample_data.py, ADR-054) into an existing organization; idempotent."""
import json

from django.core.management.base import BaseCommand, CommandError

from desk.models import Person
from desk.sample_data import load
from desk.services import BusinessError


class Command(BaseCommand):
    help = 'Load sample ITSM/ITAM records through business commands. Does nothing when already loaded.'

    def add_arguments(self, parser):
        parser.add_argument('--operator', required=True, help='Service manager + agent in the triage group (performs ITSM steps).')
        parser.add_argument('--requester', required=True, help='Person who raises the sample incidents and requests.')
        parser.add_argument('--if-present', action='store_true', help='Exit quietly when the operator account does not exist.')

    def handle(self, *args, **options):
        people = {p.user.username: p for p in Person.objects.select_related('user', 'organization')
                  .filter(user__username__in=[options['operator'], options['requester']], active=True)}
        if options['operator'] not in people or options['requester'] not in people:
            if options['if_present']:
                self.stdout.write('SAMPLE_DATA skipped: accounts not present.')
                return
            raise CommandError('Operator or requester account not found.')
        try:
            result = load(people[options['operator']], people[options['requester']])
        except BusinessError as exc:
            raise CommandError(f'{exc.code}: {exc.message}') from None
        self.stdout.write('SAMPLE_DATA ' + json.dumps(result, ensure_ascii=False))
