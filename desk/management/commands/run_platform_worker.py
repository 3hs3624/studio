"""Run scheduled background jobs outside HTTP requests (ADR-037).

Each cycle runs the registered jobs that are due (desk.scheduler.JOBS): API job queue, notification delivery,
escalations, workflow deadlines and waits, contract expiry notices, SLA monthly results, real-time SLM alerts,
groupware documents, deployment pipelines and scheduled reports. Schedules, state and history are managed on
the console page "예약 작업"; several workers can run side by side because each job is claimed with a lease.
"""
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection
from django.utils import timezone

from desk import scheduler


class Command(BaseCommand):
    help = '예약 작업(연계 큐·알림·에스컬레이션·워크플로우 기한·대기·계약 만료·SLA 집계·SLM 경보·그룹웨어·파이프라인·보고서)을 실행합니다. --once는 1회만 실행합니다.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')
        parser.add_argument('--interval', type=float, default=2, help='idle sleep between cycles in seconds (0.1~10)')

    def handle(self, *args, **options):
        stopped = False

        def stop(*args):
            nonlocal stopped
            stopped = True
        for sig in (signal.SIGINT, signal.SIGTERM): signal.signal(sig, stop)
        worker, started = scheduler.worker_id(), timezone.now()
        while not stopped:
            # A single-cycle caller may own a transaction (e.g. integration tests).
            # Closing its connection would discard that transaction on PostgreSQL.
            if not connection.in_atomic_block: close_old_connections()
            scheduler.heartbeat(worker, started)
            progress = scheduler.tick(worker, force=options['once'])
            if options['once']: break
            if not progress: time.sleep(max(.1, min(options['interval'], 10)))
