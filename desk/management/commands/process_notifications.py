from django.core.management.base import BaseCommand
from desk.notification_delivery import drain

class Command(BaseCommand):
    help = '이메일·메신저 알림 발송 대기열을 1회 처리합니다. run_platform_worker도 같은 처리를 반복합니다.'
    def add_arguments(self,parser):parser.add_argument('--limit',type=int,default=100)
    def handle(self,*args,**options):
        self.stdout.write(f'Sent: {drain(options["limit"])}')
