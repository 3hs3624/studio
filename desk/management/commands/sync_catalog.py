from django.core.management.base import BaseCommand
from desk.models import Organization
from desk import metadata


class Command(BaseCommand):
    help = 'Register system objects, domains and configured attributes in the metadata catalog (idempotent, ADR-011).'

    def handle(self, *args, **options):
        for org in Organization.objects.order_by('name'):
            changed = metadata.ensure(org)
            self.stdout.write(f'{org.name}: {"synchronised" if changed else "up to date"}')
