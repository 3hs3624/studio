"""Process stages (ADR-064): incidents and problems no longer wait in RESOLVED for a separate confirmation.

Records left there are closed. The person who resolved the record is the actor of the added history row, and the closing
time is the time of the upgrade, so a requester still has the full period to send an incident back to processing.
Reversing keeps the closed records: which of them had been waiting stays readable in the history.
"""
from django.db import migrations
from django.db.models import F
from django.utils import timezone

REASON = '단계 개편: 해결 확인 대기를 없애고 종료로 전환'


def close(apps, editor):
    Ticket, StatusHistory = apps.get_model('desk', 'Ticket'), apps.get_model('desk', 'StatusHistory')
    Problem, ChangeHistory = apps.get_model('desk', 'Problem'), apps.get_model('desk', 'ChangeHistory')
    for t in Ticket.objects.filter(type='INCIDENT', status='RESOLVED').iterator():
        last = StatusHistory.objects.filter(ticket_id=t.id).order_by('-created_at', '-id').first()
        StatusHistory.objects.create(organization_id=t.organization_id, ticket_id=t.id, from_status='RESOLVED', to_status='CLOSED', reason=REASON,
                                     actor_id=last.actor_id if last else t.requested_by_id)
        Ticket.objects.filter(id=t.id).update(status='CLOSED', updated_at=timezone.now(), row_version=F('row_version') + 1)
    for pr in Problem.objects.filter(status='RESOLVED').iterator():
        last = ChangeHistory.objects.filter(object_key='PROBLEM', object_id=pr.id).order_by('-created_at', '-id').first()
        ChangeHistory.objects.create(organization_id=pr.organization_id, object_key='PROBLEM', object_id=pr.id, from_status='RESOLVED', to_status='CLOSED',
                                     reason=REASON, actor_id=last.actor_id if last else pr.created_by_id)
        Problem.objects.filter(id=pr.id).update(status='CLOSED', updated_at=timezone.now(), row_version=F('row_version') + 1)


class Migration(migrations.Migration):
    upgrade_ack = 'data only: RESOLVED incidents and problems become CLOSED; the previous version reads and shows CLOSED records'

    dependencies = [('desk', '0067_stage_actions')]
    operations = [migrations.RunPython(close, migrations.RunPython.noop)]
