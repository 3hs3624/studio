"""Security incidents (INC-19, ADR-073): only the security groups and the requester may open them.

An incident becomes one when its category attribute is SECURITY at registration, or when somebody who handles it hands
it over with [보안 사고로 보내기]. It then waits in the queue of the first active security group (Group.security).
From that moment

- `hidden(person)` takes it out of every incident query and `cleared` out of every command, service managers included;
- its notices carry the number and the words "보안 사고", never the title or the text (`mask`, one hook for all of them);
- it can only be assigned inside a security group, and [접수] does not announce it unless the security group says so;
- it is not transferred to another record nor made into knowledge, and an announcement reaches only people who may open it.

Nothing of this happens while the policy `incident.security` is off."""
from django.db.models import Q
from django.db.models.signals import pre_save
from django.dispatch import receiver

from . import services as s
from .access_cache import cached, read_cached
from .models import Group, Notification, SecurityIncident, Ticket, WorkAssignment

CATEGORY = 'SECURITY'  # the code of the category; its name can be changed
TITLE = '보안 사고'
HIDDEN_BODY = '내용은 로그인한 뒤 화면에서 확인하십시오.'


def used(organization):
    from .policies import on
    return on(organization, 'incident.security')


@read_cached('security_incident')
def _marked(ident): return SecurityIncident.objects.filter(ticket_id=ident).exists()


def secret(t): return t.type == 'INCIDENT' and _marked(t.pk)


@cached('security_member')
def member(p):
    """Belongs to a security group and may process incidents."""
    return Group.objects.filter(id__in=s.group_ids(p), security=True, active=True).exists()


def cleared(p, t): return not secret(t) or member(p)


def hidden(p):
    """Q of the security incidents this person must not see."""
    return Q(pk__in=[]) if member(p) else Q(secret__isnull=False) & ~Q(requested_by=p)


def audience(t, people):
    """Who of these people may hear about the record."""
    return people if not secret(t) else [x for x in people if x and (x.id == t.requested_by_id or member(x))]


def queue(organization):
    """The first security group with somebody in it: a record must never go where nobody can see it."""
    from .admin_access import regular
    from .models import Membership
    members = regular(Membership.objects.filter(organization=organization, person__active=True, person__user__is_active=True))
    group = Group.objects.filter(organization=organization, security=True, active=True, id__in=members.values('group_id')).order_by('created_at').first()
    if not group: s.fail('SECURITY_GROUP_REQUIRED', '구성원이 있는 보안 그룹이 없습니다. 그룹 관리에서 보안 그룹을 지정하고 담당자를 등록하십시오.', 409)
    return group


def only_group(group):
    """Closing this group would leave security incidents, or the policy, without anyone."""
    if not group.security or not group.active: return False
    if Group.objects.filter(organization=group.organization, security=True, active=True).exclude(id=group.id).exists(): return False
    return used(group.organization) or SecurityIncident.objects.filter(organization=group.organization).exists()


def check_group(t, group):
    if not group.security and secret(t): s.fail('SECURITY_GROUP_ONLY', '보안 사고는 보안 그룹에만 배정할 수 있습니다.', 409)


def _scrub(t):
    """The notices sent before the incident became secret: the number stays, the title and the text go."""
    rows = Notification.objects.filter(Q(ticket=t) | Q(object_key='INCIDENT', object_id=t.id)).exclude(recipient=t.requested_by).select_related('recipient')
    keep = [n.id for n in rows if member(n.recipient)]
    rows.exclude(id__in=keep).exclude(subject='').update(subject=f'[{TITLE}] {t.number}')
    rows.exclude(id__in=keep).exclude(body='').update(body=HIDDEN_BODY)


def _mark(p, t, request_id, reason=''):
    group = queue(t.organization)
    SecurityIncident.objects.create(organization=t.organization, ticket=t, marked_by=p)
    if not t.group.security:
        WorkAssignment.objects.create(organization=t.organization, object_key='INCIDENT', object_id=t.id, kind='GROUP', from_group=t.group, to_group=group,
                                      from_person=t.assignee, to_person=None, reason=reason or '보안 사고', actor=p)
        t.group, t.assignee = group, None
        if t.status == 'NEW':  # sent to the group, so its members see it without the right to receive new incidents
            t.status = 'ASSIGNED'
            s.history(p, t, 'NEW', '보안 그룹으로 이동')
    _scrub(t)
    s.bump(t)
    s.record(p, t, 'INCIDENT_SECURITY_MARKED', request_id, after={'group': group.name})
    from .service_desk import notify_assigned
    notify_assigned(t, t.group, t.assignee, '보안 사고로 분류되어', skip=p.id)


def classified(p, t, before, after, request_id):
    """After the attributes of an incident were stored: the category decides."""
    if before.get('category') == after.get('category') or not used(t.organization): return
    marked = secret(t)
    if after.get('category') == CATEGORY and not marked:
        if member(p) or t.requested_by_id == p.id and t.status == 'NEW': return _mark(p, t, request_id)
        s.fail('USE_SECURITY_HANDOVER', '보안 사고는 [보안 사고로 보내기]로 보안 그룹에 넘기십시오.', 409)
    if marked and after.get('category') != CATEGORY:
        if not member(p): s.fail('FORBIDDEN', '보안 사고의 분류는 보안 그룹이 바꿉니다.', 403)
        SecurityIncident.objects.filter(ticket=t).delete()
        s.record(p, t, 'INCIDENT_SECURITY_UNMARKED', request_id)


def can_hand_over(p, t):
    from .incident_rules import OPEN
    return used(t.organization) and t.status in OPEN and not secret(t) and s.staff(p, t)


def hand_over(p, t, data, request_id):
    """[보안 사고로 보내기]: the record leaves the sight of everybody outside the security groups, this person included."""
    s.check_fields(data, ['reason', 'expected_version'], ['reason', 'expected_version'])
    s.version(t, data)
    if not can_hand_over(p, t): s.fail('INVALID_STATE', '진행 중인 장애를 처리하는 사람만 보안 그룹으로 보낼 수 있습니다.', 409)
    reason = s.text(data, 'reason', 2000)
    from .models import Comment
    from .objects import attributes, store
    _mark(p, t, request_id, reason)
    Comment.objects.create(organization=t.organization, ticket=t, author=p, visibility='INTERNAL', body=f'[보안 사고로 보냄] {reason}')
    if any(a.key == 'category' for a in attributes(t.organization, 'INCIDENT')):
        try: store(p, 'INCIDENT', t, {'category': CATEGORY}, source='STAGE', request_id=request_id)
        except s.BusinessError: pass  # this organization has no such category; the mark is what counts
    return dict(id=str(t.id), version=t.row_version), 200


def stay(key, obj):
    """Records and articles made from an incident carry its text to people outside the security groups."""
    if key == 'INCIDENT' and secret(obj): s.fail('SECURITY_INCIDENT', '보안 사고의 내용은 다른 업무나 지식으로 옮길 수 없습니다. 필요한 내용만 새 건으로 등록하십시오.', 409)


def title(t): return TITLE if secret(t) else t.title


@receiver(pre_save, sender=Notification, dispatch_uid='studio.security.mask')
def mask(sender, instance, raw=False, **kwargs):
    if raw or not instance._state.adding or not instance.ticket_id or not secret(instance.ticket): return
    if instance.subject: instance.subject = f'[{TITLE}] {instance.ticket.number}'
    if instance.body: instance.body = HIDDEN_BODY
