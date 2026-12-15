"""Run durable integration jobs and workflow timers outside HTTP requests."""
import signal,time,uuid
from django.core.management.base import BaseCommand
from django.db import transaction,close_old_connections,connection
from django.utils import timezone
from desk.models import ProcessTask,ProcessRun,Organization
from desk.integrations.service import process_one
from desk import process_engine as engine

class Command(BaseCommand):
    help='API 실행 큐·워크플로우 시간 대기·태스크 기한·에스컬레이션·알림 발송·계약 만료 알림·SLA 월 실적 집계·예약 보고서 처리. --once는 1회만 실행합니다.'
    def add_arguments(self,parser):parser.add_argument('--once',action='store_true');parser.add_argument('--interval',type=float,default=2)
    def handle(self,*args,**options):
        stopped=False
        last_contract_check=-600.0
        def stop(*args):
            nonlocal stopped
            stopped=True
        for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,stop)
        while not stopped:
            # A single-cycle caller may own a transaction (e.g. integration tests).
            # Closing its connection would discard that transaction on PostgreSQL.
            if not connection.in_atomic_block:close_old_connections()
            job=process_one();progress=bool(job)
            from desk.notification_delivery import drain as drain_notifications
            progress=bool(drain_notifications(20)) or progress
            from desk.automation import run_due as run_escalations
            progress=bool(run_escalations()) or progress
            progress=bool(engine.process_timeouts()) or progress
            if time.monotonic()-last_contract_check>=600:  # contract expiry notices: at most every 10 minutes
                from desk.lifecycle import expiry_notices
                progress=bool(expiry_notices()) or progress;last_contract_check=time.monotonic()
                from desk.slm import run_due as slm_monthly  # SLA KPI: last month's automatic indicators, once per contract
                progress=bool(slm_monthly()) or progress
                from desk.slm_live import alert_due as slm_live_alerts  # in-period KPI alerts to service managers (ADR-032)
                progress=bool(slm_live_alerts()) or progress
            from desk.groupware import run_due as groupware_due  # approval documents to the groupware (ADR-026)
            progress=bool(groupware_due()) or progress
            from desk.pipelines import run_due as pipeline_due  # Jenkins / GitHub Actions runs (ADR-027)
            progress=bool(pipeline_due()) or progress
            from desk.reports import run_due as run_reports
            progress=bool(run_reports()) or progress
            due=list(ProcessTask.objects.filter(kind='WAIT',status='OPEN',due_at__lte=timezone.now(),run__status__in=['ACTIVE','BLOCKED']).values_list('run_id',flat=True).distinct()[:50])
            for id in due:
                with transaction.atomic():
                    candidate=ProcessRun.objects.get(id=id);Organization.objects.select_for_update().get(pk=candidate.organization_id);run=ProcessRun.objects.select_for_update().get(pk=id)
                    if run.status not in ('ACTIVE','BLOCKED'):continue
                    tokens=[];actor=run.started_by
                    if not actor.active or not actor.user.is_active or not actor.organization.active:continue
                    for task in run.tasks.filter(kind='WAIT',status='OPEN',due_at__lte=timezone.now()):
                        task.status='COMPLETED';task.save(update_fields=['status']);node=next(n for n in run.graph['nodes'] if n['key']==task.node_key);tokens.append((node['next'],task.frames));engine.event(actor,run,'WAIT_ELAPSED',task.node_key,{'worker':True})
                    if tokens:run.row_version+=1;engine.advance(actor,run,tokens);progress=True
            if options['once']:break
            if not progress:time.sleep(max(.1,min(options['interval'],10)))
