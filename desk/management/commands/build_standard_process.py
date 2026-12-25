"""Write desk/package_library/ITSM_PROCESS_STD.json from desk/standard_process.py (ADR-070). For developers."""
from django.core.management.base import BaseCommand

from desk import standard_process
from desk.standard_packages import LIBRARY


class Command(BaseCommand):
    help = 'Generate the standard package ITSM_PROCESS_STD from desk/standard_process.py.'

    def handle(self, *args, **options):
        path = LIBRARY / (standard_process.CODE + '.json')
        path.write_text(standard_process.text(), encoding='utf-8')
        self.stdout.write(f'{path.name} {standard_process.VERSION}')
