from django.core.management.base import BaseCommand
from desk.outbox import drain

class Command(BaseCommand):
    help = 'Process one batch of local outbox events. Schedule periodically; external e-mail/messenger delivery is process_notifications.'
    def handle(self,*args,**options):
        self.stdout.write(f'Processed: {drain()}')
