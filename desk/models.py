import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q, F
from django.utils import timezone

from . import tenancy

ROLES = ['SERVICE_MANAGER', 'AGENT', 'ORG_ADMIN', 'RESOURCE_READER', 'ASSET_MANAGER', 'PROCUREMENT_MANAGER', 'STOCK_MANAGER', 'DEVELOPER', 'SOLUTION_OPERATOR', 'CHANGE_MANAGER', 'CONFIGURATION_MANAGER', 'LICENSE_MANAGER', 'INTAKE', 'POLICY_APPROVER',
         'PROBLEM_MANAGER', 'RELEASE_MANAGER', 'KNOWLEDGE_REVIEWER', 'SERVICE_OWNER', 'RESULT_ENTRY', 'STANDARD_MANAGER']
ASSET_STATUSES = ['UNVERIFIED','STOCK','IN_USE','IN_REPAIR','RETURNED','RETIRED','CANCELLED']
STATUSES = ['TRANSFERRED', 'RETURNED', 'NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED', 'CLOSED', 'CANCELLED']
REQUEST_STATUSES = ['TRANSFERRED','RETURNED','PENDING_APPROVAL','APPROVED','IN_PROGRESS','PENDING','FULFILLED','CLOSED','REJECTED','CANCELLED']

class Base(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = tenancy.TenantManager()  # leaves out the rows of customers the person asking does not handle (ADR-081)
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        tenancy.fill(self)
        if not kwargs.get('update_fields'): tenancy.check(self)
        super().save(*args, **kwargs)

class Organization(Base):
    """The operation this installation is run by. Its customers are its Tenants (ADR-081)."""
    access_version = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)
    # ADR-079: policy values this organization did not set come from the organization that gives the common values
    code = models.CharField(max_length=30, blank=True, default='', db_default='')
    common = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='followers')
    row_version = models.PositiveIntegerField(default=1, db_default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['code'], condition=~Q(code=''), name='organization_code'),
                       models.CheckConstraint(condition=Q(common__isnull=True) | ~Q(common=models.F('id')), name='organization_common_other')]

    def save(self, *args, **kwargs):
        new = self._state.adding
        super().save(*args, **kwargs)
        if new: Tenant.objects.create(organization=self, code=self.code or 'MAIN', name=self.name, is_default=True)


class Tenant(Base):
    """고객사 (C-40, ADR-081): the unit that records and settings are divided by. An affiliate is a customer as well."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name='tenants')
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=200)
    is_default = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    calendar = models.ForeignKey('BusinessCalendar', null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='tenant_code'), models.UniqueConstraint(fields=['organization'], condition=Q(is_default=True), name='tenant_default_once'),
                       models.CheckConstraint(condition=Q(is_default=False) | Q(active=True), name='tenant_default_active')]


class TenantMember(Base):
    """A person who handles a customer besides the own one (Person.tenant)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    person = models.ForeignKey('Person', on_delete=models.PROTECT, related_name='handled_tenants')
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name='members')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['person', 'tenant'], name='tenant_member_once')]


class Person(Base):
    department = models.ForeignKey('Department',null=True,blank=True,on_delete=models.PROTECT)
    session_epoch = models.UUIDField(default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='person')
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    expires_on = models.DateField(null=True, blank=True)

    @property
    def display_name(self):
        if hasattr(self, '_pending_display_name'):
            return self._pending_display_name
        try:
            return self.profile.full_name
        except UserProfile.DoesNotExist:
            return ''

    @display_name.setter
    def display_name(self, value):
        self._pending_display_name = value

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if hasattr(self, '_pending_display_name'):
            UserProfile.objects.update_or_create(person=self, defaults=dict(organization_id=self.organization_id,full_name=self._pending_display_name))
            del self._pending_display_name

def group_code():
    return 'G_' + uuid.uuid4().hex[:20].upper()

class Group(Base):
    code = models.CharField(max_length=40, default=group_code)
    description = models.CharField(max_length=500, blank=True)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)
    triage = models.BooleanField(default=False)
    security = models.BooleanField(default=False, db_default=False)  # handles security incidents, which nobody else sees (ADR-073)
    row_version = models.PositiveIntegerField(default=1)
    # A deleted group stays as a row: finished records and the history show its name (ADR-069). Its records in progress
    # went to `successor`, which also receives a finished record that is reopened later.
    deleted_at = models.DateTimeField(null=True)
    successor = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], condition=Q(deleted_at__isnull=True), name='group_org_code'),
                       models.UniqueConstraint(fields=['organization', 'name'], condition=Q(deleted_at__isnull=True), name='group_org_name'),
                       models.CheckConstraint(condition=Q(deleted_at__isnull=True) | Q(active=False, triage=False), name='group_deleted_inactive'),
                       models.UniqueConstraint(fields=['organization'], condition=Q(triage=True, active=True), name='one_active_triage')]

class Membership(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    group = models.ForeignKey(Group, on_delete=models.PROTECT)
    person = models.ForeignKey(Person, on_delete=models.PROTECT)
    # Group manager (그룹 매니저, ADR-063): may reassign and transfer the group's records. Nullable so that the previous
    # release can keep inserting rows during a rolling upgrade; null means no.
    manager = models.BooleanField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['group', 'person'], name='member_unique')]

class RoleGrant(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    person = models.ForeignKey(Person, on_delete=models.PROTECT)
    role = models.CharField(max_length=40, choices=[(x, x) for x in ROLES])
    class Meta:
        constraints = [models.UniqueConstraint(fields=['person', 'role'], name='role_unique'),
                       models.CheckConstraint(condition=Q(role__in=ROLES), name='role_allowlist')]

class AdminAccess(Base):
    """A role, group or customer the first administrator account got automatically (ADR-107). `kept` is false once an
    administrator took it away; the row stays, so it is not given again."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    role_key = models.CharField(max_length=40, blank=True, default='')
    group = models.ForeignKey(Group, null=True, on_delete=models.CASCADE, related_name='+')
    customer = models.ForeignKey(Tenant, null=True, on_delete=models.CASCADE, related_name='+')
    kept = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['person', 'role_key'], condition=~Q(role_key=''), name='admin_access_role'),
                       models.UniqueConstraint(fields=['person', 'group'], condition=Q(group__isnull=False), name='admin_access_group'),
                       models.UniqueConstraint(fields=['person', 'customer'], condition=Q(customer__isnull=False), name='admin_access_customer')]

class Asset(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    asset_no = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    model = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    portal_visible = models.BooleanField(default=False)
    manufacturer = models.CharField(max_length=200, blank=True)
    serial_number = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, default='UNVERIFIED')
    custodian = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='held_assets')
    department = models.ForeignKey('Department', null=True, on_delete=models.PROTECT, related_name='held_assets')  # issued to a department instead of a person
    lost_at = models.DateTimeField(null=True)  # 분실 표시 of an asset in use (ADR-076); it stays on one retired as lost
    lost_note = models.TextField(blank=True, default='', db_default='')
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        # a cancelled receipt gives its number and serial number back
        constraints = [models.UniqueConstraint(fields=['organization', 'asset_no'], condition=~Q(status='CANCELLED'), name='asset_org_number'),
            models.UniqueConstraint(fields=['organization','manufacturer','serial_number'],condition=~Q(serial_number='') & ~Q(status='CANCELLED'),name='asset_serial_unique'),
            models.CheckConstraint(condition=Q(lost_at__isnull=True)|Q(status__in=['IN_USE','RETIRED']),name='asset_lost'),
            models.CheckConstraint(condition=Q(status__in=ASSET_STATUSES),name='asset_status'),
            # one holder while in use; a repair may start from the stock or from a holder, who keeps the asset on record (ADR-070)
            models.CheckConstraint(condition=(Q(status='IN_USE',custodian__isnull=False,department__isnull=True)|Q(status='IN_USE',custodian__isnull=True,department__isnull=False)|
                (Q(status='IN_REPAIR')&(Q(custodian__isnull=True)|Q(department__isnull=True)))|
                (~Q(status__in=['IN_USE','IN_REPAIR'])&Q(custodian__isnull=True,department__isnull=True))),name='asset_custodian_state')]
        indexes = [models.Index(fields=['organization','status','-created_at']),models.Index(fields=['organization','custodian'])]

class ConfigurationItem(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    ci_no = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    type = models.CharField(max_length=80)
    status = models.CharField(max_length=40, default='ACTIVE')
    portal_visible = models.BooleanField(default=False)
    # CMDB (roadmap phase D): identification keys, discovered attributes and the source that owns each one.
    serial_number = models.CharField(max_length=200, blank=True, default='')
    asset = models.ForeignKey(Asset, null=True, blank=True, on_delete=models.PROTECT, related_name='cis')
    attributes = models.JSONField(default=dict, blank=True)
    attribute_sources = models.JSONField(default=dict, blank=True)
    source = models.CharField(max_length=40, default='MANUAL')
    merged_into = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='merged_from')
    # keeps the name, place and description of the CI itself (ADR-070)
    owner_group = models.ForeignKey('Group', null=True, on_delete=models.PROTECT, related_name='+')
    critical = models.BooleanField(default=False, db_default=False)  # 핵심 서비스: a P1 on it is a candidate for 주요 장애 (ADR-073)
    retired_at = models.DateTimeField(null=True)  # the asset managers decide about its asset from here on (ADR-076)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True, null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'ci_no'], name='ci_org_number'),
                       models.CheckConstraint(condition=Q(status__in=['ACTIVE', 'INACTIVE', 'RETIRED', 'MERGED']), name='ci_status'),
                       models.CheckConstraint(condition=Q(status='MERGED', merged_into__isnull=False) | (~Q(status='MERGED') & Q(merged_into__isnull=True)), name='ci_merged_target')]

class Ticket(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40, unique=True)
    type = models.CharField(max_length=20, default='INCIDENT', editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField()
    requested_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='requested_tickets')
    status = models.CharField(max_length=30, default='NEW')
    group = models.ForeignKey(Group, on_delete=models.PROTECT)
    assignee = models.ForeignKey(Person, on_delete=models.PROTECT, null=True, related_name='assigned_tickets')
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=STATUSES+REQUEST_STATUSES), name='ticket_status'),
                       models.CheckConstraint(condition=Q(type__in=['INCIDENT','SERVICE_REQUEST']), name='ticket_type'),
                       models.CheckConstraint(condition=(Q(type='INCIDENT',status__in=STATUSES)|Q(type='SERVICE_REQUEST',status__in=REQUEST_STATUSES)),name='ticket_type_status')]
        indexes = [models.Index(fields=['organization', 'requested_by', '-created_at', '-id']),
                   models.Index(fields=['organization', 'group', 'status', '-created_at']),
                   models.Index(fields=['organization', 'assignee', 'status', '-created_at']),
                   # newest-first queues and lists of one ticket type (L1 load test, ADR-047)
                   models.Index(fields=['organization', 'type', '-created_at', '-id'], name='ticket_org_type_recent')]

INCIDENT_CHANNELS = ['SCREEN', 'PHONE', 'MAIL', 'EVENT', 'TRANSFER']


class Incident(models.Model):
    ticket = models.OneToOneField(Ticket, primary_key=True, on_delete=models.PROTECT)
    impact = models.PositiveSmallIntegerField()
    urgency = models.PositiveSmallIntegerField()
    priority = models.PositiveSmallIntegerField()
    pending_reason = models.TextField(blank=True)
    resolution = models.TextField(blank=True)
    channel = models.CharField(max_length=10, default='SCREEN', db_default='SCREEN')  # how it was registered (INCIDENT_CHANNELS)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(channel__in=INCIDENT_CHANNELS), name='incident_channel'),
                       models.CheckConstraint(condition=Q(impact__range=(1,3)), name='impact_range'),
                       models.CheckConstraint(condition=Q(urgency__range=(1,3)), name='urgency_range'),
                       models.CheckConstraint(condition=Q(priority__range=(1,5)), name='priority_range')]

class TicketResource(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='resources')
    asset = models.ForeignKey(Asset, null=True, on_delete=models.PROTECT)
    ci = models.ForeignKey(ConfigurationItem, null=True, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.CheckConstraint(condition=(Q(asset__isnull=False,ci__isnull=True)|Q(asset__isnull=True,ci__isnull=False)), name='one_resource_target'),
                       models.UniqueConstraint(fields=['ticket', 'asset'], condition=Q(asset__isnull=False), name='ticket_asset_unique'),
                       models.UniqueConstraint(fields=['ticket', 'ci'], condition=Q(ci__isnull=False), name='ticket_ci_unique')]

class Comment(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT)
    author = models.ForeignKey(Person, on_delete=models.PROTECT)
    visibility = models.CharField(max_length=10)
    body = models.TextField()
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(visibility__in=['PUBLIC','INTERNAL']), name='comment_visibility')]

class RecordComment(Base):
    """A comment on a record that is no ticket (ADR-111): problem, change, release, work order, article, asset and others."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    object_id = models.UUIDField()
    author = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    visibility = models.CharField(max_length=10)
    body = models.TextField()
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(visibility__in=['PUBLIC', 'INTERNAL']), name='record_comment_visibility')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id', 'created_at'], name='record_comment_object')]

class StatusHistory(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT)
    from_status = models.CharField(max_length=30, blank=True)
    to_status = models.CharField(max_length=30)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)

class AuditEvent(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    entity_type = models.CharField(max_length=80)
    entity_id = models.UUIDField()
    before_data = models.JSONField(default=dict)
    after_data = models.JSONField(default=dict)
    request_id = models.UUIDField()

class OutboxEvent(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    event_type = models.CharField(max_length=80)
    entity_id = models.UUIDField()
    payload = models.JSONField(default=dict)
    processed_at = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=200, blank=True)
    class Meta:
        indexes = [models.Index(fields=['processed_at','next_attempt_at'])]

class IdempotencyRecord(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    operation = models.CharField(max_length=200)
    key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    response_code = models.PositiveSmallIntegerField()
    response_body = models.JSONField(default=dict)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','actor','operation','key'], name='idempotency_unique')]

class BusinessCalendar(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    timezone = models.CharField(max_length=80)
    weekdays = models.JSONField()
    starts_at = models.CharField(max_length=5)
    ends_at = models.CharField(max_length=5)
    holidays = models.JSONField(default=list)
    holiday_names = models.JSONField(null=True, blank=True)  # the date: its name, for those that have one

class SLAPolicy(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    calendar = models.ForeignKey(BusinessCalendar, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    priority = models.PositiveSmallIntegerField()
    version = models.PositiveIntegerField()
    response_minutes = models.PositiveIntegerField()
    resolution_minutes = models.PositiveIntegerField()
    warning_percent = models.PositiveSmallIntegerField(default=80)
    pause_on_pending = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'priority', 'version'], condition=Q(tenant__isnull=True), name='sla_policy_version'),
                       models.UniqueConstraint(fields=['tenant', 'priority', 'version'], condition=Q(tenant__isnull=False), name='sla_policy_version_own'),
            models.CheckConstraint(condition=Q(priority__range=(1,5)),name='sla_priority_range'),
            models.CheckConstraint(condition=Q(response_minutes__gt=0,resolution_minutes__gt=0),name='sla_positive_budgets'),
            models.CheckConstraint(condition=Q(warning_percent__range=(1,99)),name='sla_warning_range')]

class SLAInstance(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='sla_instance')
    policy = models.ForeignKey(SLAPolicy, on_delete=models.PROTECT)
    snapshot = models.JSONField()
    accounted_at = models.DateTimeField()
    response_elapsed_us = models.PositiveBigIntegerField(default=0)
    resolution_elapsed_us = models.PositiveBigIntegerField(default=0)
    response_due_at = models.DateTimeField()
    resolution_due_at = models.DateTimeField()
    response_completed_at = models.DateTimeField(null=True)
    resolved_at = models.DateTimeField(null=True)
    paused_at = models.DateTimeField(null=True)
    next_evaluation_at = models.DateTimeField(null=True)
    class Meta:
        indexes = [models.Index(fields=['response_due_at'],condition=Q(response_completed_at__isnull=True),name='sla_response_pending'),
                   models.Index(fields=['resolution_due_at'],condition=Q(resolved_at__isnull=True,paused_at__isnull=True),name='sla_resolution_pending'),
                   models.Index(fields=['next_evaluation_at'],condition=Q(next_evaluation_at__isnull=False),name='sla_next_evaluation')]

class SLAClockEvent(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    instance = models.ForeignKey(SLAInstance, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=30)
    occurred_at = models.DateTimeField()
    detail = models.JSONField(default=dict)

class SLAAlert(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    instance = models.ForeignKey(SLAInstance, on_delete=models.PROTECT)
    goal = models.CharField(max_length=20)
    level = models.CharField(max_length=10)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['instance','goal','level'],name='sla_alert_once'),
                       models.CheckConstraint(condition=Q(goal__in=['RESPONSE','RESOLUTION']),name='sla_goal'),
                       models.CheckConstraint(condition=Q(level__in=['WARNING','BREACH','ESCALATE']),name='sla_alert_level')]

class Notification(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    recipient = models.ForeignKey(Person, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT)
    alert = models.ForeignKey(SLAAlert, null=True, on_delete=models.PROTECT)
    event = models.ForeignKey(AuditEvent, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=30, default='SLA')
    read_at = models.DateTimeField(null=True)
    # TEMPLATE notifications (communication templates) may target any business object, not only tickets.
    template = models.ForeignKey('CommTemplate', null=True, on_delete=models.PROTECT, related_name='+')
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=300, blank=True)
    object_key = models.CharField(max_length=40, blank=True, default='')
    object_id = models.UUIDField(null=True)
    dispatch_key = models.CharField(max_length=40, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['recipient','alert'],name='notification_recipient_alert'),
            models.UniqueConstraint(fields=['recipient','event'],condition=Q(event__isnull=False),name='notification_recipient_event'),
            models.CheckConstraint(condition=(Q(kind='SLA',alert__isnull=False,event__isnull=True,ticket__isnull=False)|
                Q(kind__in=['APPROVAL_REQUESTED','APPROVAL_DECIDED','REQUEST_READY','REQUEST_FULFILLED','REQUEST_CANCELLED'],alert__isnull=True,event__isnull=False,ticket__isnull=False)|
                Q(kind='TEMPLATE',alert__isnull=True,event__isnull=True,template__isnull=False)|
                Q(kind__in=['CONTRACT_EXPIRY','REPORT_READY','SLM_ALERT'],alert__isnull=True,event__isnull=True,template__isnull=True,ticket__isnull=True,object_id__isnull=False)|
                Q(kind__in=['INCIDENT_BROADCAST','WORK_ASSIGNED','RECORD_NOTICE'],alert__isnull=True,event__isnull=True,template__isnull=True,ticket__isnull=False,object_id__isnull=False)|
                # problems and changes are not tickets: object_key and object_id name the record
                Q(kind__in=['WORK_ASSIGNED','RECORD_NOTICE'],object_key__in=['PROBLEM','CHANGE','RELEASE','WORK_ORDER','KNOWLEDGE','SLA_CONTRACT','SLA_EVALUATION','ASSET','POLICY','SYSTEM','STD_EXCEPTION'],alert__isnull=True,event__isnull=True,template__isnull=True,ticket__isnull=True,object_id__isnull=False)),name='notification_source'),
            models.UniqueConstraint(fields=['recipient','dispatch_key'],condition=Q(kind__in=['CONTRACT_EXPIRY','REPORT_READY','SLM_ALERT']),name='notification_dispatch_once')]
        indexes = [models.Index(fields=['recipient','-created_at','-id'])]

class CatalogItem(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    code = models.CharField(max_length=40)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='catalog_item_code')]

class CatalogVersion(Base):
    workflow_version = models.ForeignKey('ProcessVersion',null=True,on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name='versions')
    version = models.PositiveIntegerField()
    name = models.CharField(max_length=200)
    description = models.TextField()
    fulfillment_group = models.ForeignKey(Group, on_delete=models.PROTECT)
    approval_required = models.BooleanField(default=True)
    approver = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    public_to_org = models.BooleanField(default=True)
    available = models.BooleanField(default=True)
    fields = models.JSONField(default=list)
    asset_action = models.CharField(max_length=10, default='NONE', db_default='NONE')  # the request is fulfilled once this was done (ADR-070)
    category = models.CharField(max_length=10, default='', db_default='', blank=True)  # catalog.CATEGORIES; '' before ADR-073
    priority = models.PositiveSmallIntegerField(null=True)  # of every request for this item
    target_minutes = models.PositiveIntegerField(null=True)  # instead of the target of the timeliness policy
    class Meta:
        constraints = [models.UniqueConstraint(fields=['item','version'],name='catalog_version_unique'),
            models.CheckConstraint(condition=Q(asset_action__in=['NONE','ISSUE','RETURN']),name='catalog_asset_action'),
            models.CheckConstraint(condition=(Q(approval_required=True,approver__isnull=False)|Q(approval_required=False,approver__isnull=True)),name='catalog_approval_config')]

class CatalogAudience(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    catalog_version = models.ForeignKey(CatalogVersion, on_delete=models.PROTECT, related_name='audiences')
    group = models.ForeignKey(Group, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['catalog_version','group'],name='catalog_audience_unique')]

class ServiceRequest(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='service_request')
    catalog_version = models.ForeignKey(CatalogVersion, on_delete=models.PROTECT)
    values = models.JSONField(default=dict)
    snapshot = models.JSONField()
    resubmission_of = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT, related_name='resubmissions')

class RequestApproval(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='request_approval')
    approver = models.ForeignKey(Person, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, default='PENDING')
    closed_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['PENDING','APPROVED','REJECTED','CANCELLED']),name='request_approval_status')]
        indexes = [models.Index(fields=['approver','-created_at'],condition=Q(status='PENDING'),name='request_approval_pending')]

class ApprovalDecision(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    approval = models.ForeignKey(RequestApproval, on_delete=models.PROTECT, related_name='decisions')  # one per round: a returned request asks again
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    decision = models.CharField(max_length=10)
    reason = models.TextField(blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(decision__in=['APPROVE','REJECT']),name='approval_decision_value')]

class AssetCustody(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name='custodies')
    person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    department = models.ForeignKey('Department', null=True, on_delete=models.PROTECT, related_name='+')
    issued_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='issued_custodies')
    issue_request = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT)
    issue_location = models.CharField(max_length=200)
    issue_reason = models.TextField()
    returned_at = models.DateTimeField(null=True)
    returned_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='returned_custodies')
    return_location = models.CharField(max_length=200, blank=True)
    return_reason = models.TextField(blank=True)
    return_due = models.DateField(null=True)  # 반납 예정일 (ADR-076)
    accept_asked = models.BooleanField(default=False, db_default=False)  # 사용자 변경: the new holder confirms the hand-over
    accepted_at = models.DateTimeField(null=True)
    accepted_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset'],condition=Q(returned_at__isnull=True),name='asset_single_active_custody'),
            models.CheckConstraint(condition=(Q(person__isnull=False,department__isnull=True)|Q(person__isnull=True,department__isnull=False)),name='asset_custody_holder'),
            models.CheckConstraint(condition=(Q(returned_at__isnull=True,returned_by__isnull=True)|Q(returned_at__isnull=False,returned_by__isnull=False)),name='asset_return_fields')]
        indexes = [models.Index(fields=['organization','person','-created_at'])]

class AssetHistory(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name='history')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    custody = models.ForeignKey(AssetCustody, null=True, on_delete=models.PROTECT)
    request = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=20)
    reason = models.TextField()
    before_data = models.JSONField(default=dict)
    after_data = models.JSONField()
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=['REGISTER','UPDATE','VERIFY','ISSUE','RETURN','MOVE','RETIRE','REPAIR','REPAIRED','CHECK','CANCEL','REASSIGN','ACCEPT','LOSE','FOUND']),name='asset_history_kind')]
        indexes = [models.Index(fields=['asset','-created_at','-id'])]

class Supplier(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    contact = models.CharField(max_length=200, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='supplier_code')]

class Contract(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    starts_on = models.DateField()
    ends_on = models.DateField()
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    notes = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='contract_code'),
            models.CheckConstraint(condition=Q(ends_on__gte=models.F('starts_on')),name='contract_dates'),
            models.CheckConstraint(condition=Q(amount__gt=0),name='contract_amount')]

class Stockroom(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    location = models.CharField(max_length=200)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='stockroom_code')]

class StockItem(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    tracking = models.CharField(max_length=12)
    manufacturer = models.CharField(max_length=200, blank=True)
    model = models.CharField(max_length=200, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='stock_item_code'),
            models.CheckConstraint(condition=Q(tracking__in=['BULK','SERIALIZED']),name='stock_tracking')]

class StockBalance(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    stockroom = models.ForeignKey(Stockroom, on_delete=models.PROTECT)
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT)
    quantity = models.PositiveBigIntegerField(default=0)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['stockroom','item'],name='stock_balance_pair')]

class PurchaseRequisition(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    currency = models.CharField(max_length=3)
    max_unit_price = models.DecimalField(max_digits=16, decimal_places=2)
    requester = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='purchase_requests')
    approver = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='purchase_approvals')
    source_request = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT)
    reason = models.TextField()
    status = models.CharField(max_length=15, default='PENDING')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0,max_unit_price__gt=0),name='purchase_request_positive'),
            models.CheckConstraint(condition=~Q(requester=models.F('approver')),name='purchase_no_self_approval'),
            models.CheckConstraint(condition=Q(status__in=['PENDING','APPROVED','REJECTED','ORDERED','CANCELLED']),name='purchase_request_status')]

class PurchaseDecision(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    requisition = models.OneToOneField(PurchaseRequisition, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    decision = models.CharField(max_length=10)
    reason = models.TextField(blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(decision__in=['APPROVE','REJECT']),name='purchase_decision_value')]

class PurchaseOrder(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    requisition = models.ForeignKey(PurchaseRequisition, on_delete=models.PROTECT)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    contract = models.ForeignKey(Contract, null=True, on_delete=models.PROTECT)
    number = models.CharField(max_length=40, unique=True)
    currency = models.CharField(max_length=3)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=16, decimal_places=2)
    total = models.DecimalField(max_digits=16, decimal_places=2)
    received_quantity = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, default='DRAFT')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['requisition'],condition=~Q(status='CANCELLED'),name='one_active_order'),
            models.CheckConstraint(condition=Q(quantity__gt=0,unit_price__gt=0,total__gt=0),name='purchase_order_positive'),
            models.CheckConstraint(condition=Q(received_quantity__lte=models.F('quantity')),name='purchase_no_overreceipt'),
            models.CheckConstraint(condition=Q(status__in=['DRAFT','ORDERED','PART_RECEIVED','RECEIVED','CANCELLED']),name='purchase_order_status')]

class GoodsReceipt(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT)
    stockroom = models.ForeignKey(Stockroom, on_delete=models.PROTECT)
    reference = models.CharField(max_length=80)
    quantity = models.PositiveIntegerField()
    received_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    serials = models.JSONField(default=list)
    reason = models.TextField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['order','reference'],name='receipt_reference_unique'),
            models.CheckConstraint(condition=Q(quantity__gt=0),name='receipt_quantity_positive')]

class StockAsset(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    asset = models.OneToOneField(Asset, on_delete=models.PROTECT, related_name='stock_record')
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT)
    stockroom = models.ForeignKey(Stockroom, null=True, on_delete=models.PROTECT)
    receipt = models.ForeignKey(GoodsReceipt, on_delete=models.PROTECT)

class StockMovement(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT)
    source = models.ForeignKey(Stockroom, null=True, on_delete=models.PROTECT, related_name='outgoing_stock')
    target = models.ForeignKey(Stockroom, null=True, on_delete=models.PROTECT, related_name='incoming_stock')
    quantity = models.PositiveIntegerField()
    kind = models.CharField(max_length=10)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    recipient = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='stock_issues')
    request = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT)
    receipt = models.ForeignKey(GoodsReceipt, null=True, on_delete=models.PROTECT)
    asset = models.ForeignKey(Asset, null=True, on_delete=models.PROTECT)
    asset_ids = models.JSONField(default=list)
    destination = models.CharField(max_length=200, blank=True)
    reason = models.TextField()
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0),name='stock_move_positive'),
            models.CheckConstraint(condition=(Q(kind__in=['RECEIPT','RETURN','ADJUST_IN'],source__isnull=True,target__isnull=False)|
                Q(kind__in=['ISSUE','RETIRE','ADJUST_OUT','VENDOR_RET'],source__isnull=False,target__isnull=True)|
                Q(kind='TRANSFER',source__isnull=False,target__isnull=False)&~Q(source=models.F('target'))),name='stock_move_direction')]
        indexes = [models.Index(fields=['organization','item','-created_at'])]

class AssetContractLink(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT)
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT)
    reason = models.TextField()
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset','contract'],name='asset_contract_unique')]

class SecurityEvent(Base):
    organization = models.ForeignKey(Organization, null=True, on_delete=models.PROTECT)
    person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=200, blank=True, default='', db_default='')  # identity checks (ADR-094): the way, or the task and why it was skipped
    request_id = models.UUIDField()
    class Meta:
        indexes = [models.Index(fields=['organization','-created_at'])]
    @property
    def label(self):
        from .security import EVENTS
        return EVENTS.get(self.action,self.action)

class PluginBinding(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    plugin_id = models.CharField(max_length=100)
    plugin_version = models.CharField(max_length=30)
    manifest_digest = models.CharField(max_length=64)
    configuration = models.JSONField(default=dict)
    enabled = models.BooleanField(default=False)
    row_version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'plugin_id'], name='plugin_binding_unique')]


class PluginRun(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    binding = models.ForeignKey(PluginBinding, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    plugin_id = models.CharField(max_length=100)
    plugin_version = models.CharField(max_length=30)
    manifest_digest = models.CharField(max_length=64)
    binding_version = models.PositiveIntegerField()
    configuration = models.JSONField()
    input_length = models.PositiveIntegerField()
    output_length = models.PositiveIntegerField()
    request_id = models.UUIDField()

    class Meta:
        indexes = [models.Index(fields=['organization', '-created_at'], name='plugin_runs_org_created')]

class EntityDefinition(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    draft_fields = models.JSONField(default=list)
    draft_junction = models.JSONField(default=dict)
    row_version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='entity_definition_code')]


class EntitySchemaVersion(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    entity = models.ForeignKey(EntityDefinition, on_delete=models.PROTECT, related_name='schema_versions')
    version = models.PositiveIntegerField()
    name = models.CharField(max_length=200)
    fields = models.JSONField()
    junction = models.JSONField(default=dict)
    schema_digest = models.CharField(max_length=64)
    published_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    request_id = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['entity', 'version'], name='entity_schema_version')]


class EntityRecord(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    entity = models.ForeignKey(EntityDefinition, on_delete=models.PROTECT)
    schema_version = models.ForeignKey(EntitySchemaVersion, on_delete=models.PROTECT)
    values = models.JSONField()
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='updated_entity_records')
    row_version = models.PositiveIntegerField(default=1, editable=False)
    junction_left = models.ForeignKey('self', on_delete=models.PROTECT, null=True, editable=False, related_name='left_junctions')
    junction_right = models.ForeignKey('self', on_delete=models.PROTECT, null=True, editable=False, related_name='right_junctions')
    request_id = models.UUIDField()

    class Meta:
        indexes = [models.Index(fields=['organization', 'entity', '-created_at'], name='entity_records_org_entity')]
        constraints = [
            models.UniqueConstraint(fields=['entity', 'junction_left', 'junction_right'], name='entity_junction_pair'),
            models.CheckConstraint(condition=Q(junction_left__isnull=True, junction_right__isnull=True) | Q(junction_left__isnull=False, junction_right__isnull=False), name='entity_junction_both'),
            models.CheckConstraint(condition=Q(row_version__gte=1), name='entity_record_version_positive'),
        ]


class EntityRecordLink(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    source_entity = models.ForeignKey(EntityDefinition, on_delete=models.PROTECT)
    source = models.ForeignKey(EntityRecord, on_delete=models.PROTECT, related_name='outgoing_links')
    target = models.ForeignKey(EntityRecord, on_delete=models.PROTECT, related_name='incoming_links')
    field_key = models.CharField(max_length=40)
    scalar = models.BooleanField(default=True)
    exclusive = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['source', 'field_key', 'target'], name='entity_link_pair'),
            models.UniqueConstraint(fields=['source', 'field_key'], condition=Q(scalar=True), name='entity_link_single_source'),
            models.UniqueConstraint(fields=['source_entity', 'field_key', 'target'], condition=Q(exclusive=True), name='entity_link_single_target'),
        ]


class CommonCodeGroup(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True)
    locked = models.BooleanField(default=False, editable=False)
    row_version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='common_group_code')]


class CommonCodeItem(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    group = models.ForeignKey(CommonCodeGroup, on_delete=models.PROTECT, related_name='items')
    code = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['group', 'code'], name='common_item_code')]
        ordering = ['sort_order', 'code']


class NumberSequence(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    namespace = models.CharField(max_length=64)
    period = models.CharField(max_length=10)
    last_value = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'namespace', 'period'], name='number_sequence_scope')]


class NumberIssue(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    binding = models.ForeignKey(PluginBinding, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    run = models.OneToOneField(PluginRun, on_delete=models.PROTECT)
    value = models.CharField(max_length=100)
    request_id = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'value'], name='number_issue_unique')]


class PluginFailure(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    binding = models.ForeignKey(PluginBinding, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    operation = models.CharField(max_length=30)
    binding_version = models.PositiveIntegerField(default=1)
    error_code = models.CharField(max_length=60)
    key_digest = models.CharField(max_length=64)
    request_id = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'actor', 'binding', 'operation', 'key_digest'], name='plugin_failure_retry')]


class UserProfile(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.OneToOneField(Person,on_delete=models.PROTECT,related_name='profile')
    full_name = models.CharField(max_length=200)
    given_name = models.CharField(max_length=150,blank=True)
    family_name = models.CharField(max_length=150,blank=True)
    email = models.EmailField(max_length=254,blank=True)
    mobile_phone = models.CharField(max_length=40,blank=True,db_column='phone')  # text messages go here (ADR-122); the column keeps its older name
    office_phone = models.CharField(max_length=40,blank=True,default='',db_default='')
    employee_id = models.CharField(max_length=80,blank=True)
    mail_off = models.BooleanField(null=True)  # the person turned notice e-mails off; app notices and approval mails still come


class PrivacyAccessEvent(Base):
    """Personal-data access record (접속기록): who, when, from where, whose data, what (ADR-049)."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    actor = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    subject = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    action = models.CharField(max_length=30)
    request_id = models.UUIDField()
    client_ip = models.GenericIPAddressField(null=True,blank=True)

    def save(self,*args,**kwargs):
        if self.client_ip is None:
            from .request_context import CLIENT_IP
            self.client_ip = CLIENT_IP.get()
        super().save(*args,**kwargs)


class RoleDefinition(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500,blank=True)
    permissions = models.JSONField(default=list)
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='role_definition_code')]


class CustomRoleGrant(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.ForeignKey(Person,on_delete=models.PROTECT)
    role = models.ForeignKey(RoleDefinition,on_delete=models.PROTECT)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['person','role'],name='custom_role_person')]


class SecurityPolicy(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    category = models.CharField(max_length=20)
    configuration = models.JSONField(default=dict)
    row_version = models.PositiveIntegerField(default=1)
    applied_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    applied_at = models.DateTimeField(default=timezone.now)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','category'],name='organization_security_policy')]


class CredentialState(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.OneToOneField(Person,on_delete=models.PROTECT,related_name='credential_state')
    password_changed_at = models.DateTimeField(default=timezone.now)
    password_policy_version = models.PositiveIntegerField(default=0)
    force_change = models.BooleanField(default=False)
    reactivated_at = models.DateTimeField(null=True)
    failed_count = models.PositiveIntegerField(default=0)
    first_failed_at = models.DateTimeField(null=True)
    locked_until = models.DateTimeField(null=True)
    mfa_secret = models.TextField(blank=True)
    mfa_last_counter = models.BigIntegerField(default=-1)
    recovery_hashes = models.JSONField(default=list)


class PasswordHistory(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.ForeignKey(Person,on_delete=models.PROTECT)
    password_hash = models.CharField(max_length=128)


class LoginThrottle(Base):
    key = models.CharField(max_length=64,unique=True)
    count = models.PositiveIntegerField(default=0)
    since = models.DateTimeField(default=timezone.now)


class LoginSession(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.ForeignKey(Person,on_delete=models.PROTECT)
    session_key = models.CharField(max_length=40,unique=True)
    started_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    revoked = models.BooleanField(default=False)


class DeliveryRecord(Base):
    """Provider observations only; viewing records never starts a build or deploy."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    provider = models.CharField(max_length=10, choices=[('github','GitHub'),('jenkins','Jenkins')])
    external_id = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=[('SOURCE','소스 변경'),('DEPLOYMENT','배포')])
    title = models.CharField(max_length=300)
    repository = models.CharField(max_length=200, blank=True)
    branch = models.CharField(max_length=200, blank=True)
    revision = models.CharField(max_length=64, blank=True)
    service = models.CharField(max_length=200, blank=True)
    version = models.CharField(max_length=200, blank=True)
    environment = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=24)
    build_status = models.CharField(max_length=12, default='NONE')
    external_actor = models.CharField(max_length=150, blank=True)
    external_url = models.URLField(max_length=1000)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['organization','provider','external_id'],name='delivery_provider_id'),
            models.CheckConstraint(condition=Q(kind='SOURCE',provider='github',status__in=['OPEN','APPROVED','MERGED','CLOSED','COMMITTED']) | Q(kind='DEPLOYMENT',provider='jenkins',status__in=['QUEUED','AWAITING_APPROVAL','RUNNING','SUCCESS','FAILED','CANCELLED']),name='delivery_kind_status'),
            models.CheckConstraint(condition=Q(build_status__in=['NONE','QUEUED','RUNNING','SUCCESS','FAILED']),name='delivery_build_status'),
        ]
        indexes = [models.Index(fields=['organization','kind','-occurred_at'],name='delivery_recent')]


class DeliveryImport(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    provider = models.CharField(max_length=10, choices=[('github','GitHub'),('jenkins','Jenkins')])
    imported_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    record_count = models.PositiveIntegerField()
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(provider__in=['github','jenkins']),name='delivery_import_provider')]


class Department(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    parent = models.ForeignKey('self',null=True,blank=True,on_delete=models.PROTECT,related_name='children')
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=500,blank=True)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','code'],name='department_org_code'),models.CheckConstraint(condition=~Q(id=models.F('parent_id')),name='department_not_self')]


class GroupDepartment(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    group = models.ForeignKey(Group,on_delete=models.PROTECT)
    department = models.ForeignKey(Department,on_delete=models.PROTECT)
    include_children = models.BooleanField(default=False)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['group','department'],name='group_department_unique')]


class ScopedRoleGrant(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    role_key = models.CharField(max_length=40)
    role = models.ForeignKey(RoleDefinition,null=True,on_delete=models.PROTECT)
    department = models.ForeignKey(Department,null=True,on_delete=models.PROTECT)
    group = models.ForeignKey(Group,null=True,on_delete=models.PROTECT)
    include_children = models.BooleanField(default=False)
    class Meta:
        constraints=[models.CheckConstraint(condition=Q(department__isnull=False,group__isnull=True)|Q(department__isnull=True,group__isnull=False),name='scoped_role_one_target'),models.UniqueConstraint(fields=['organization','role_key','department'],condition=Q(department__isnull=False),name='department_role_unique'),models.UniqueConstraint(fields=['organization','role_key','group'],condition=Q(group__isnull=False),name='group_role_unique')]


class RoleMenuPolicy(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    role_key = models.CharField(max_length=40)
    role = models.ForeignKey(RoleDefinition,null=True,on_delete=models.PROTECT)
    menu_keys = models.JSONField(default=list)
    console_button = models.BooleanField(default=False)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','role_key'],name='role_menu_unique')]


class ProcessDefinition(Base):
    validation_errors = models.JSONField(default=list)
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    kind = models.CharField(max_length=12,choices=[('WORKFLOW','워크플로우'),('APPROVAL','결재선'),('SCREEN','화면')])
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)
    draft = models.JSONField(default=dict)
    row_version = models.PositiveIntegerField(default=1)
    draft_author = models.ForeignKey(Person,on_delete=models.PROTECT)
    published = models.ForeignKey('ProcessVersion',null=True,on_delete=models.PROTECT,related_name='+')
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','code'],name='process_org_code'),models.CheckConstraint(condition=Q(kind__in=['WORKFLOW','APPROVAL','SCREEN']),name='process_kind')]


class ProcessReview(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    definition = models.ForeignKey(ProcessDefinition,on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    digest = models.CharField(max_length=64)
    reviewer = models.ForeignKey(Person,on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)


class ProcessVersion(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    definition = models.ForeignKey(ProcessDefinition,on_delete=models.PROTECT,related_name='versions')
    version = models.PositiveIntegerField()
    graph = models.JSONField()
    digest = models.CharField(max_length=64)
    published_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    reviewed_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    reason = models.CharField(max_length=500)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['definition','version'],name='process_definition_version')]


class ProcessRetirement(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    version = models.OneToOneField(ProcessVersion,on_delete=models.PROTECT)
    actor = models.ForeignKey(Person,on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)


class ProcessRun(Base):
    block_reason = models.CharField(max_length=80,blank=True)
    parent_task = models.ForeignKey('ProcessTask',null=True,on_delete=models.PROTECT,related_name='child_runs')
    root_run = models.ForeignKey('self',null=True,on_delete=models.PROTECT,related_name='descendant_runs')
    ticket = models.OneToOneField(Ticket,null=True,on_delete=models.PROTECT,related_name='process_run')
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    version = models.ForeignKey(ProcessVersion,on_delete=models.PROTECT)
    started_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    title = models.CharField(max_length=300)
    data = models.JSONField(default=dict)
    inputs = models.JSONField(null=True)  # collected for the command behind the next stage (staged runs, ADR-065)
    graph = models.JSONField()
    status = models.CharField(max_length=12,default='ACTIVE')
    row_version = models.PositiveIntegerField(default=1)
    object_key = models.CharField(max_length=40,blank=True,default='')
    object_id = models.UUIDField(null=True)
    class Meta:
        constraints=[models.CheckConstraint(condition=Q(status__in=['ACTIVE','BLOCKED','COMPLETED','REJECTED','CANCELLED','TRANSFERRED']),name='process_run_status')]
        indexes=[models.Index(fields=['organization','object_key','object_id'],name='process_run_object')]


class ProcessTask(Base):
    child_ids = models.JSONField(default=list)
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    run = models.ForeignKey(ProcessRun,on_delete=models.PROTECT,related_name='tasks')
    node_key = models.CharField(max_length=250)
    kind = models.CharField(max_length=12)
    label = models.CharField(max_length=300)
    selector = models.JSONField(default=dict)
    person_ids = models.JSONField(default=list)
    frames = models.JSONField(default=list)
    mode = models.CharField(max_length=3,default='ALL')
    status = models.CharField(max_length=12,default='OPEN')
    due_at = models.DateTimeField(null=True)
    timed_out_at = models.DateTimeField(null=True)
    required_ids = models.JSONField(default=list)  # voter slots for ALL mode; empty on legacy rows = person_ids
    represents = models.JSONField(default=dict)    # delegate person id -> represented required person ids
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints=[models.CheckConstraint(condition=Q(status__in=['OPEN','COMPLETED','REJECTED','CANCELLED']),name='process_task_status'),models.CheckConstraint(condition=Q(kind__in=['TASK','APPROVAL','WAIT','SUBPROCESS','TRANSFER','API']),name='process_task_kind'),models.CheckConstraint(condition=Q(mode__in=['ALL','ANY','MAJORITY']),name='process_task_mode')]


class ProcessVote(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    task = models.ForeignKey(ProcessTask,on_delete=models.PROTECT)
    actor = models.ForeignKey(Person,on_delete=models.PROTECT)
    decision = models.CharField(max_length=12)
    reason = models.CharField(max_length=2000,blank=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['task','actor'],name='process_task_actor_vote'),models.CheckConstraint(condition=Q(decision__in=['COMPLETE','APPROVE','REJECT']),name='process_vote_value')]


class ProcessArrival(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    run = models.ForeignKey(ProcessRun,on_delete=models.PROTECT)
    fork_id = models.UUIDField()
    branch = models.PositiveIntegerField()
    class Meta:
        constraints=[models.UniqueConstraint(fields=['run','fork_id','branch'],name='process_fork_arrival')]


class ProcessEvent(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    run = models.ForeignKey(ProcessRun,on_delete=models.PROTECT,related_name='events')
    actor = models.ForeignKey(Person,on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    node_key = models.CharField(max_length=250,blank=True)
    details = models.JSONField(default=dict)


class ProcessBinding(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    menu_key = models.CharField(max_length=80)
    version = models.ForeignKey(ProcessVersion,on_delete=models.PROTECT)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    row_version = models.PositiveIntegerField(default=1)
    reason = models.CharField(max_length=500)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','menu_key'],name='process_menu_binding')]


class ProcessAssignment(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    task = models.ForeignKey(ProcessTask,on_delete=models.PROTECT,related_name='assignments')
    person = models.ForeignKey(Person,on_delete=models.PROTECT)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['task','person'],name='process_task_assignee')]


class RoleDataPolicy(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    role_key = models.CharField(max_length=40)
    role = models.ForeignKey(RoleDefinition,null=True,on_delete=models.PROTECT)
    menu_key = models.CharField(max_length=40)
    read_scope = models.CharField(max_length=12,default='LEGACY')
    write_scope = models.CharField(max_length=12,default='LEGACY')
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','role_key','menu_key'],name='role_data_scope_unique'),models.CheckConstraint(condition=Q(read_scope__in=['LEGACY','SELF','ASSIGNED','DEPARTMENT','SUBTREE','NONE']),name='read_data_scope'),models.CheckConstraint(condition=Q(write_scope__in=['LEGACY','SELF','ASSIGNED','DEPARTMENT','SUBTREE','NONE']),name='write_data_scope')]


class TimelinessPolicy(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    ticket_type = models.CharField(max_length=20,default='SERVICE_REQUEST')
    version = models.PositiveIntegerField()
    name = models.CharField(max_length=200)
    basis = models.CharField(max_length=20,default='RECEIPT')
    target_minutes = models.PositiveIntegerField(default=1440)
    calendar = models.ForeignKey(BusinessCalendar,null=True,on_delete=models.PROTECT)
    published_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization', 'ticket_type', 'version'], condition=Q(tenant__isnull=True), name='timeliness_policy_version'),
                       models.UniqueConstraint(fields=['tenant', 'ticket_type', 'version'], condition=Q(tenant__isnull=False), name='timeliness_policy_version_own'),models.CheckConstraint(condition=Q(basis__in=['RECEIPT','STAGE','AGREED_START','REQUESTED_DUE','AGREED_DUE']),name='timeliness_basis'),models.CheckConstraint(condition=Q(ticket_type__in=['INCIDENT','SERVICE_REQUEST']),name='timeliness_ticket_type'),models.CheckConstraint(condition=Q(target_minutes__gte=1,target_minutes__lte=525600),name='timeliness_budget')]

class TimelinessTarget(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket,on_delete=models.PROTECT)
    policy = models.ForeignKey(TimelinessPolicy,null=True,on_delete=models.PROTECT)
    snapshot = models.JSONField()
    received_at = models.DateTimeField()
    stage_at = models.DateTimeField(null=True)  # the receiving stage began, for the basis STAGE
    item_minutes = models.PositiveIntegerField(null=True)  # the target of the catalog item, instead of the policy's
    agreed_start_at = models.DateTimeField(null=True)
    requested_due_at = models.DateTimeField(null=True)
    agreed_due_at = models.DateTimeField(null=True)
    due_at = models.DateTimeField(null=True)
    completed_at = models.DateTimeField(null=True)
    completion_source = models.CharField(max_length=40,blank=True)
    status_observed = models.CharField(max_length=30)
    row_version = models.PositiveIntegerField(default=1)

class TimelinessEvent(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    target = models.ForeignKey(TimelinessTarget,on_delete=models.PROTECT)
    actor = models.ForeignKey(Person,null=True,on_delete=models.PROTECT)
    action = models.CharField(max_length=30)
    details = models.JSONField(default=dict)
    reason = models.CharField(max_length=500,blank=True)

class TimelinessReport(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    generated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    starts_on = models.DateField()
    ends_on = models.DateField()
    cohort = models.CharField(max_length=12)
    as_of = models.DateTimeField()
    totals = models.JSONField()
    rows = models.JSONField()
    digest = models.CharField(max_length=64)
    class Meta:
        constraints=[models.CheckConstraint(condition=Q(cohort__in=['COMPLETION','DUE']),name='timeliness_report_cohort')]

class IntegrationNetworkPolicy(Base):
    organization = models.OneToOneField(Organization,on_delete=models.PROTECT)
    allowed_hosts = models.JSONField(default=list)
    allowed_private_cidrs = models.JSONField(default=list)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    row_version = models.PositiveIntegerField(default=1)

class IntegrationCredential(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    auth_type = models.CharField(max_length=20)
    encrypted_secret = models.TextField()
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    class Meta:
        constraints=[models.CheckConstraint(condition=Q(auth_type__in=['NONE','BEARER','BASIC','API_KEY','OAUTH2_CLIENT']),name='integration_auth_type')]

class IntegrationDefinition(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    protocol = models.CharField(max_length=12)
    active = models.BooleanField(default=True)
    draft = models.JSONField(default=dict)
    validation_errors = models.JSONField(default=list)
    row_version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    run_as = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    published = models.ForeignKey('IntegrationVersion',null=True,on_delete=models.PROTECT,related_name='+')
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','code'],name='integration_code'),models.CheckConstraint(condition=Q(protocol__in=['REST','SOAP','GRAPHQL','WEBHOOK']),name='integration_protocol')]

class IntegrationVersion(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    definition = models.ForeignKey(IntegrationDefinition,on_delete=models.PROTECT,related_name='versions')
    version = models.PositiveIntegerField()
    settings = models.JSONField()
    credential = models.ForeignKey(IntegrationCredential,null=True,on_delete=models.PROTECT)
    published_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    digest = models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['definition','version'],name='integration_version')]

class IntegrationClient(Base):
    auth_mode = models.CharField(max_length=20,default='API_KEY')
    secret_cipher = models.TextField(blank=True)
    rate_limit = models.PositiveIntegerField(default=60)
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    version = models.ForeignKey(IntegrationVersion,on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    token_hash = models.CharField(max_length=64,blank=True)
    active = models.BooleanField(default=True)
    issued = models.BooleanField(default=False)
    calls = models.PositiveIntegerField(default=0)
    window_started = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(Person,on_delete=models.PROTECT)

class IntegrationJob(Base):
    mapping_version = models.ForeignKey('IntegrationVersion',null=True,on_delete=models.PROTECT,related_name='+')
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    version = models.ForeignKey(IntegrationVersion,on_delete=models.PROTECT)
    initiated_by = models.ForeignKey(Person,on_delete=models.PROTECT)
    process_task = models.ForeignKey(ProcessTask,null=True,on_delete=models.PROTECT)
    external_key = models.CharField(max_length=128)
    input_cipher = models.TextField()
    response_cipher = models.TextField(blank=True)
    mapped_cipher = models.TextField(blank=True)
    status = models.CharField(max_length=20,default='QUEUED')
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    http_status = models.PositiveIntegerField(null=True)
    error_code = models.CharField(max_length=80,blank=True)
    completed_at = models.DateTimeField(null=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['organization','version','initiated_by','external_key'],name='integration_job_key'),models.CheckConstraint(condition=Q(status__in=['QUEUED','RUNNING','SUCCESS','FAILED','MAPPING_FAILED','UNKNOWN']),name='integration_job_status')]
        indexes=[models.Index(fields=['status','next_attempt_at'],name='integration_due_job')]

class IntegrationEvent(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    job = models.ForeignKey(IntegrationJob,on_delete=models.PROTECT)
    actor = models.ForeignKey(Person,null=True,on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict)

class IntegrationDataLink(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    definition = models.ForeignKey(IntegrationDefinition,on_delete=models.PROTECT)
    entity = models.ForeignKey(EntityDefinition,on_delete=models.PROTECT)
    external_hash = models.CharField(max_length=64)
    record = models.ForeignKey(EntityRecord,on_delete=models.PROTECT)
    row_digest = models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['definition','entity','external_hash'],name='integration_external_record')]

class IntegrationDataRevision(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    link = models.ForeignKey(IntegrationDataLink,on_delete=models.PROTECT)
    record = models.ForeignKey(EntityRecord,on_delete=models.PROTECT)
    job = models.ForeignKey(IntegrationJob,on_delete=models.PROTECT)


NOTIFICATION_CHANNEL_KINDS = ['EMAIL','SLACK','TEAMS','KAKAOWORK','WEBHOOK','SMS']
NOTIFICATION_DELIVERY_STATUSES = ['PENDING','SENT','FAILED','SKIPPED']

class NotificationChannel(Base):
    """Organization-level outbound channel. Secrets (webhook URL, app key) are sealed, never shown again."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    kind = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    event_kinds = models.JSONField(default=list,blank=True)
    encrypted_config = models.TextField(blank=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','name'],name='notification_channel_name'),
                       models.CheckConstraint(condition=Q(kind__in=NOTIFICATION_CHANNEL_KINDS),name='notification_channel_kind')]

class NotificationDelivery(Base):
    """One outbound attempt series per channel and dedupe key (personal: per recipient, shared: per source event)."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    channel = models.ForeignKey(NotificationChannel,on_delete=models.PROTECT,related_name='deliveries')
    notification = models.ForeignKey(Notification,on_delete=models.PROTECT,related_name='deliveries')
    dedupe_key = models.CharField(max_length=120)
    status = models.CharField(max_length=20,default='PENDING')
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=80,blank=True)
    sent_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel','dedupe_key'],name='notification_delivery_once'),
                       models.CheckConstraint(condition=Q(status__in=NOTIFICATION_DELIVERY_STATUSES),name='notification_delivery_status')]
        indexes = [models.Index(fields=['status','next_attempt_at'])]


SSO_PROTOCOLS = ['OIDC']

class IdentityProvider(Base):
    """Organization-scoped external IdP. Protocol adapters live in desk/sso; only OIDC is implemented."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    slug = models.SlugField(max_length=40,unique=True)
    name = models.CharField(max_length=100)
    protocol = models.CharField(max_length=10,default='OIDC')
    active = models.BooleanField(default=False)
    issuer = models.URLField(max_length=300)
    client_id = models.CharField(max_length=200)
    encrypted_secret = models.TextField(blank=True)
    scopes = models.CharField(max_length=200,default='openid email profile')
    username_claim = models.CharField(max_length=60,default='preferred_username')
    email_claim = models.CharField(max_length=60,default='email')
    name_claim = models.CharField(max_length=60,default='name')
    allowed_domains = models.JSONField(default=list,blank=True)
    link_by_email = models.BooleanField(default=False)
    auto_provision = models.BooleanField(default=False)
    trust_idp_mfa = models.BooleanField(default=False)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(protocol__in=SSO_PROTOCOLS),name='identity_provider_protocol')]

class ExternalIdentity(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    provider = models.ForeignKey(IdentityProvider,on_delete=models.PROTECT,related_name='identities')
    subject = models.CharField(max_length=255)
    person = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='external_identities')
    last_login_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['provider','subject'],name='external_identity_subject'),
                       models.UniqueConstraint(fields=['provider','person'],name='external_identity_person')]


class ObjectAttribute(Base):
    """Database Configuration: an operator-added attribute on a fixed business object (no runtime DDL)."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    key = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    type = models.CharField(max_length=20)
    required = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    options = models.JSONField(default=dict,blank=True)
    position = models.PositiveIntegerField(default=0)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key','key'],name='object_attribute_key')]
        ordering = ['position','key']

class ObjectExtension(Base):
    """Extension attribute values of one business object row, validated against ObjectAttribute."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    object_id = models.UUIDField()
    values = models.JSONField(default=dict)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key','object_id'],name='object_extension_row')]

class ObjectScreen(Base):
    """Application Designer binding: the published SCREEN shown on an object's detail page."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    version = models.ForeignKey('ProcessVersion',on_delete=models.PROTECT,related_name='+')
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    reason = models.CharField(max_length=500)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key'],name='object_screen_binding')]

class ObjectProcessBinding(Base):
    """Workflow on any object: published workflow started manually or on object creation."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    version = models.ForeignKey('ProcessVersion',on_delete=models.PROTECT,related_name='+')
    auto_start = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    reason = models.CharField(max_length=500)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key'],name='object_process_binding')]

class ConditionDefinition(Base):
    """Reusable conditional expression (JSON tree, no code). Optional object_key validates attribute keys."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=1000,blank=True)
    object_key = models.CharField(max_length=40,blank=True,default='')
    expression = models.JSONField()
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='condition_definition_code')]


class CommTemplate(Base):
    """Communication template: subject/body with {{attribute}} placeholders and recipient rules."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=40)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    recipients = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='comm_template_code')]

class ActionDefinition(Base):
    """Action / action group: SET_ATTRIBUTE, NOTIFY, START_WORKFLOW, CHANGE_STATUS, GROUP.

    invocable actions appear as buttons on the object's detail panel; dialog holds the input fields
    (designed like screen fields) that the user fills before the action runs.
    """
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=40)
    kind = models.CharField(max_length=20)
    params = models.JSONField(default=dict)
    invocable = models.BooleanField(default=False)
    dialog = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='action_definition_code'),
                       models.CheckConstraint(condition=Q(kind__in=['SET_ATTRIBUTE','NOTIFY','START_WORKFLOW','CHANGE_STATUS','GROUP']),name='action_definition_kind')]

class Escalation(Base):
    """Scheduled escalation over one object type; definition = {condition, points[]}."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=40)
    definition = models.JSONField(default=dict)
    interval_minutes = models.PositiveIntegerField(default=60)
    active = models.BooleanField(default=True)
    last_run_at = models.DateTimeField(null=True)
    next_run_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=200,blank=True)
    scan_cursor = models.JSONField(default=dict)  # {created_at, id} of the last object scanned; empty = start over
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='escalation_code')]
        indexes = [models.Index(fields=['active','next_run_at'])]

class EscalationLog(Base):
    """One firing of an escalation point for one object; sequence > 0 only for repeating points."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    escalation = models.ForeignKey(Escalation,on_delete=models.PROTECT,related_name='logs')
    point_key = models.CharField(max_length=40)
    object_id = models.UUIDField()
    sequence = models.PositiveIntegerField(default=0)
    fired_at = models.DateTimeField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['escalation','point_key','object_id','sequence'],name='escalation_fire_once')]

DELEGATION_PROCESSES = ['', 'SERVICE_REQUEST', 'INCIDENT', 'PROBLEM', 'CHANGE', 'WORK_ORDER', 'RELEASE', 'KNOWLEDGE', 'SLM', 'PURCHASE', 'STD_EXCEPTION', 'WORKFLOW']


class Delegation(Base):
    """During the period the delegate does the person's work and decides in their place (desk.delegations). `process` empty:
    everything; otherwise this process only, and there it takes the place of the general one."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    person = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='delegations')
    delegate = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='delegated_to_me')
    process = models.CharField(max_length=20,blank=True,default='',db_default='')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=models.F('starts_at')),name='delegation_period'),
                       models.CheckConstraint(condition=Q(process__in=DELEGATION_PROCESSES),name='delegation_process'),
                       models.CheckConstraint(condition=~Q(person=models.F('delegate')),name='delegation_not_self')]


class ObjectSignature(Base):
    """Signature option: who may run one object operation (status action, attribute edit, workflow start, invocable action).

    Narrows the existing business permission, never widens it. Empty roles means any role; the optional
    condition (expression on object values) must also hold.
    """
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    option = models.CharField(max_length=60)
    roles = models.JSONField(default=list)
    condition = models.JSONField(null=True)
    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=500)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key','option'],name='object_signature_option')]


class DataRestriction(Base):
    """Conditional data restriction: hide or lock an attribute, or hide whole objects (ROW), for people holding given roles."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    object_key = models.CharField(max_length=40)
    kind = models.CharField(max_length=10)
    attribute = models.CharField(max_length=40,blank=True,default='')
    roles = models.JSONField(default=list)
    condition = models.JSONField(null=True)
    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=500)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='data_restriction_code'),
                       models.CheckConstraint(condition=Q(kind__in=['HIDDEN','READONLY','ROW']),name='data_restriction_kind')]
        indexes = [models.Index(fields=['organization','object_key','active'],name='data_restriction_object')]


class ObjectList(Base):
    """List designer: columns, filter expression and sort for one object's list view."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=40)
    columns = models.JSONField(default=list)
    condition = models.JSONField(null=True)
    sort_key = models.CharField(max_length=81)
    sort_desc = models.BooleanField(default=True)
    page_size = models.PositiveIntegerField(default=25)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','code'],name='object_list_code')]


class ObjectRelationship(Base):
    """Named relationship from one object to another, used as `key.attribute` in conditions, lists and templates."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    key = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    target_key = models.CharField(max_length=40)
    source = models.CharField(max_length=10)
    source_name = models.CharField(max_length=40)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key','key'],name='object_relationship_key'),
                       models.CheckConstraint(condition=Q(source__in=['BUILTIN','ATTRIBUTE']),name='object_relationship_source')]


class ObjectAttributeIndex(Base):
    """Search index of extension values (one row per object attribute) so lists can filter in the database."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    object_id = models.UUIDField()
    key = models.CharField(max_length=40)
    text_value = models.CharField(max_length=200,blank=True,default='')
    number_value = models.DecimalField(max_digits=30,decimal_places=10,null=True)
    date_value = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization','object_key','object_id','key'],name='object_attribute_index_row')]
        indexes = [models.Index(fields=['organization','object_key','key','text_value'],name='object_index_text'),
                   models.Index(fields=['organization','object_key','key','number_value'],name='object_index_number'),
                   models.Index(fields=['organization','object_key','key','date_value'],name='object_index_date')]


class ObjectImport(Base):
    """One inbound batch (CSV file or API message) that updated extension attributes of existing objects."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    source = models.CharField(max_length=10)
    actor = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    dry_run = models.BooleanField(default=False)
    counts = models.JSONField(default=dict)
    errors = models.JSONField(default=list)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(source__in=['CSV','API']),name='object_import_source')]


# --- Change control: problem, change, release (roadmap phase B, ADR-006) ---------------------------
PROBLEM_STATUSES = ['RETURNED','NEW','ANALYSIS','KNOWN_ERROR','RESOLVED','CLOSING','CLOSED','CANCELLED']
CHANGE_TYPES = ['STANDARD','NORMAL','EMERGENCY']
CHANGE_STATUSES = ['RETURNED','DRAFT','ASSESSMENT','APPROVAL','SCHEDULED','IMPLEMENTING','POST_APPROVAL','REVIEW','CLOSED','REJECTED','CANCELLED']
CHANGE_APPROVAL_PARTS = ['APPROVER','MANAGER','CAB','BOTH','OPERATION','FINAL']
CHANGE_RISKS = ['LOW','MEDIUM','HIGH']
CHANGE_OUTCOMES = ['SUCCESSFUL','FAILED','PARTIAL']
RELEASE_STATUSES = ['PLANNING','BUILD','TESTING','DEPLOY_APPROVAL','DEPLOYMENT','DEPLOY_REVIEW','CLOSED','CANCELLED']
RELEASE_TYPES = ['REGULAR','EMERGENCY']


class Problem(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40,unique=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    status = models.CharField(max_length=20,default='NEW')
    priority = models.PositiveSmallIntegerField(default=3)
    group = models.ForeignKey(Group,on_delete=models.PROTECT)
    assignee = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='assigned_problems')
    created_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    root_cause = models.TextField(blank=True)
    workaround = models.TextField(blank=True)
    resolution = models.TextField(blank=True)
    impact = models.PositiveSmallIntegerField(null=True)  # with urgency: the priority table decides (ADR-070)
    urgency = models.PositiveSmallIntegerField(null=True)
    known_error = models.BooleanField(null=True)  # asked when the workflow says so; yes registers the known error
    resolution_kind = models.CharField(max_length=20,blank=True,default='')
    review_on = models.DateField(null=True)  # an accepted risk is looked at again (ADR-074)
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=PROBLEM_STATUSES),name='problem_status'),
                       models.CheckConstraint(condition=Q(impact__isnull=True)|Q(impact__range=(1,3)),name='problem_impact'),
                       models.CheckConstraint(condition=Q(urgency__isnull=True)|Q(urgency__range=(1,3)),name='problem_urgency'),
                       models.CheckConstraint(condition=Q(resolution_kind__in=['','PERMANENT','RISK_ACCEPTED','UNKNOWN']),name='problem_resolution_kind'),
                       models.CheckConstraint(condition=Q(priority__range=(1,5)),name='problem_priority'),
                       models.CheckConstraint(condition=~Q(status='KNOWN_ERROR')|(~Q(root_cause='')&~Q(workaround='')),name='problem_known_error_fields')]
        indexes = [models.Index(fields=['organization','status','-created_at'])]


class ProblemIncident(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    problem = models.ForeignKey(Problem,on_delete=models.PROTECT,related_name='incident_links')
    ticket = models.ForeignKey(Ticket,on_delete=models.PROTECT,related_name='problem_links')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['problem','ticket'],name='problem_incident_unique')]


class Release(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40,unique=True)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20,default='PLANNING')
    planned_start = models.DateTimeField(null=True)
    planned_end = models.DateTimeField(null=True)
    owner = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    tester = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')  # empty: the owner tests (ADR-082)
    # standard process (ADR-070, release_rules)
    type = models.CharField(max_length=10,default='REGULAR',db_default='REGULAR')
    test_result = models.CharField(max_length=10,blank=True,default='',db_default='')
    test_notes = models.TextField(blank=True,default='',db_default='')
    approved_by = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')
    approved_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=20,blank=True,default='',db_default='')
    outcome_notes = models.TextField(blank=True,default='',db_default='')
    backout_performed = models.BooleanField(default=False,db_default=False)
    actual_start = models.DateTimeField(null=True)
    actual_end = models.DateTimeField(null=True)
    review_notes = models.TextField(blank=True,default='',db_default='')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    group_id = None  # a release belongs to its owner; the stage rules and transfers read these names
    @property
    def assignee_id(self): return self.owner_id
    @property
    def assignee(self): return self.owner
    @property
    def requested_by_id(self): return self.owner_id
    @property
    def requested_by(self): return self.owner
    @property
    def title(self): return self.name
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=RELEASE_STATUSES),name='release_status'),
                       models.CheckConstraint(condition=Q(type__in=RELEASE_TYPES),name='release_type'),
                       models.CheckConstraint(condition=Q(planned_start__isnull=True)|Q(planned_end__isnull=True)|Q(planned_end__gt=models.F('planned_start')),name='release_window')]


class ChangeRequest(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40,unique=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    type = models.CharField(max_length=20,default='NORMAL')
    status = models.CharField(max_length=20,default='DRAFT')
    impact = models.PositiveSmallIntegerField(default=2)
    likelihood = models.PositiveSmallIntegerField(default=2)
    risk = models.CharField(max_length=10,default='MEDIUM')
    requested_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='requested_changes')
    group = models.ForeignKey(Group,on_delete=models.PROTECT)
    assignee = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='assigned_changes')
    problem = models.ForeignKey(Problem,null=True,on_delete=models.PROTECT,related_name='changes')
    release = models.ForeignKey(Release,null=True,on_delete=models.PROTECT,related_name='changes')
    implementation_plan = models.TextField(blank=True)
    backout_plan = models.TextField(blank=True)
    test_plan = models.TextField(blank=True)
    planned_start = models.DateTimeField(null=True)
    planned_end = models.DateTimeField(null=True)
    actual_start = models.DateTimeField(null=True)
    actual_end = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=20,blank=True)
    backout_performed = models.BooleanField(default=False)
    outcome_notes = models.TextField(blank=True)
    review_notes = models.TextField(blank=True)
    conflict_override = models.TextField(blank=True)
    # standard process (ADR-070, change_rules)
    pre_approved = models.ForeignKey('PreApprovedChange',null=True,on_delete=models.PROTECT,related_name='changes')
    emergency_reason = models.TextField(blank=True,default='',db_default='')
    start_report = models.TextField(blank=True,default='',db_default='')  # who was told that an emergency change starts, and when
    cab_review = models.BooleanField(null=True)  # answer of [계획완료] to CAB 심의 여부; empty when the workflow does not ask
    freeze_override = models.JSONField(null=True)
    first_completed_at = models.DateTimeField(null=True)  # kept when a refused 사후 결재 sends the change back
    post_due_at = models.DateTimeField(null=True)
    # ADR-075, change_steps
    cab_skip_reason = models.TextField(blank=True,default='',db_default='')  # why a change of grade 1 or 2 goes without the CAB
    emergency_kind = models.CharField(max_length=10,blank=True,default='',db_default='')
    emergency_ref = models.CharField(max_length=500,blank=True,default='',db_default='')  # the incident number or the evidence
    decide_by = models.DateTimeField(null=True)  # 되돌리기 결정 시각
    backout_choice = models.CharField(max_length=10,blank=True,default='',db_default='')
    backout_reason = models.TextField(blank=True,default='',db_default='')
    backout_chosen_at = models.DateTimeField(null=True)
    backout_confirmed_by = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')
    deploy_outcome = models.CharField(max_length=20,blank=True,default='',db_default='')  # result of its release, written by [배포완료]
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=CHANGE_STATUSES),name='change_status'),
                       models.CheckConstraint(condition=Q(type__in=CHANGE_TYPES),name='change_type'),
                       models.CheckConstraint(condition=Q(risk__in=CHANGE_RISKS),name='change_risk'),
                       models.CheckConstraint(condition=Q(impact__range=(1,3))&Q(likelihood__range=(1,3)),name='change_risk_inputs'),
                       models.CheckConstraint(condition=Q(outcome='')|Q(outcome__in=CHANGE_OUTCOMES),name='change_outcome'),
                       models.CheckConstraint(condition=Q(emergency_kind__in=['','INCIDENT','SECURITY','LEGAL']),name='change_emergency_kind'),
                       models.CheckConstraint(condition=Q(backout_choice__in=['','CONTINUE','BACKOUT']),name='change_backout_choice'),
                       models.CheckConstraint(condition=Q(deploy_outcome='')|Q(deploy_outcome__in=CHANGE_OUTCOMES),name='change_deploy_outcome'),
                       models.CheckConstraint(condition=Q(planned_start__isnull=True)|Q(planned_end__isnull=True)|Q(planned_end__gt=models.F('planned_start')),name='change_window'),
                       models.CheckConstraint(condition=Q(status__in=['RETURNED','DRAFT','ASSESSMENT','APPROVAL','REJECTED','CANCELLED'])|(Q(planned_start__isnull=False)&Q(planned_end__isnull=False)),name='change_scheduled_window')]
        indexes = [models.Index(fields=['organization','status','-created_at']),
                   models.Index(fields=['organization','planned_start','planned_end'])]


class PreApprovedChange(Base):
    """An entry of the list of 단순 changes: work that is approved in advance for a period (ADR-070)."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    implementation_plan = models.TextField(blank=True)
    backout_plan = models.TextField(blank=True)
    valid_from = models.DateField()
    valid_until = models.DateField()
    active = models.BooleanField(default=True)
    pending = models.JSONField(null=True)  # values that wait for another change manager (policy change.allowed)
    proposed_by = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(valid_until__gte=models.F('valid_from')),name='pre_approved_change_period')]


class CabMember(Base):
    """A member of the CAB for a service (empty: every service) and the deputy who votes while the member is away (ADR-075).
    Without any row the members of the CAB work group vote."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    service = models.CharField(max_length=100,blank=True,default='')
    person = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    deputy = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')
    active = models.BooleanField(default=True)
    pending = models.JSONField(null=True)
    proposed_by = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'service', 'person'], condition=Q(tenant__isnull=True), name='cab_member_unique'),
                       models.UniqueConstraint(fields=['tenant', 'service', 'person'], condition=Q(tenant__isnull=False), name='cab_member_unique_own')]


class ChangeCI(Base):
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    change = models.ForeignKey(ChangeRequest,on_delete=models.PROTECT,related_name='ci_links')
    ci = models.ForeignKey(ConfigurationItem,on_delete=models.PROTECT,related_name='change_links')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['change','ci'],name='change_ci_unique')]


class ChangeApproval(Base):
    """One approver per row; `part` says which votes a round needs (change_rules.result). APPROVER: every designated person."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    change = models.ForeignKey(ChangeRequest,on_delete=models.PROTECT,related_name='approvals')
    approver = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    round = models.PositiveSmallIntegerField(default=1)
    part = models.CharField(max_length=10,default='APPROVER',db_default='APPROVER')
    decision = models.CharField(max_length=10,default='PENDING')
    reason = models.TextField(blank=True)
    decided_at = models.DateTimeField(null=True)
    decided_by = models.ForeignKey(Person,null=True,on_delete=models.PROTECT,related_name='+')  # the delegate who voted for the approver
    class Meta:
        constraints = [models.UniqueConstraint(fields=['change','round','approver'],name='change_approval_unique'),
                       models.CheckConstraint(condition=Q(part__in=CHANGE_APPROVAL_PARTS),name='change_approval_part'),
                       models.CheckConstraint(condition=Q(decision__in=['PENDING','APPROVED','REJECTED']),name='change_approval_decision')]


class ChangeHistory(Base):
    """Append-only status history shared by problems, changes and releases."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    actor = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    from_status = models.CharField(max_length=20,blank=True)
    to_status = models.CharField(max_length=20)
    reason = models.TextField(blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(object_key__in=['PROBLEM','CHANGE','RELEASE','KNOWLEDGE','SLA_CONTRACT','SLA_EVALUATION']),name='change_history_object')]
        indexes = [models.Index(fields=['organization','object_key','object_id','created_at'])]


class ChangeFreeze(Base):
    """Change freeze (blackout) window. NORMAL/STANDARD changes cannot be scheduled into an active window."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    name = models.CharField(max_length=200)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    active = models.BooleanField(default=True)
    reason = models.TextField(blank=True)
    updated_by = models.ForeignKey(Person,on_delete=models.PROTECT,related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=models.F('starts_at')),name='change_freeze_window')]


# --- CMDB reconciliation, impact analysis and baselines (roadmap phase D, ADR-008) ---
CI_RELATION_TYPES = ['DEPENDS_ON', 'RUNS_ON', 'USES', 'HOSTED_BY', 'CONNECTS_TO']


class CIRelation(Base):
    """Directed relation: `source` relies on `target`, so a failure of the target impacts the source.

    CONNECTS_TO is the only symmetric type and propagates impact both ways.
    """
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    source = models.ForeignKey(ConfigurationItem, on_delete=models.PROTECT, related_name='outgoing')
    target = models.ForeignKey(ConfigurationItem, on_delete=models.PROTECT, related_name='incoming')
    type = models.CharField(max_length=20)
    origin = models.CharField(max_length=40, default='MANUAL')
    created_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['source', 'target', 'type'], name='ci_relation_unique'),
                       models.CheckConstraint(condition=~Q(source=F('target')), name='ci_relation_not_self')]


class DiscoverySource(Base):
    """A data source for CIs. Lower priority numbers win; manual edits use priority 0 and always win."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    priority = models.PositiveSmallIntegerField(default=50)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='discovery_source_code'),
                       models.CheckConstraint(condition=Q(priority__range=(1, 999)), name='discovery_source_priority')]


class ReconciliationRun(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    source = models.ForeignKey(DiscoverySource, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    dry_run = models.BooleanField(default=False)
    counts = models.JSONField(default=dict)
    errors = models.JSONField(default=list)


RECONCILIATION_KINDS = ['AMBIGUOUS', 'ATTRIBUTE', 'DUPLICATE', 'NEW', 'RELATION', 'FAILED', 'MISSING', 'CHECK']


class ReconciliationConflict(Base):
    """A discovered value the reconciler would not apply on its own; a configuration manager decides."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    # a difference found by a person in 구성 정보 확인 has neither a run nor a source (ADR-076)
    run = models.ForeignKey(ReconciliationRun, null=True, on_delete=models.PROTECT, related_name='conflicts')
    source = models.ForeignKey(DiscoverySource, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12)
    ci = models.ForeignKey(ConfigurationItem, null=True, on_delete=models.PROTECT, related_name='conflicts')
    attribute = models.CharField(max_length=80, blank=True)
    current_value = models.JSONField(null=True)
    incoming_value = models.JSONField(null=True)
    record = models.JSONField(default=dict)
    candidates = models.JSONField(default=list)
    status = models.CharField(max_length=10, default='OPEN')
    resolved_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    resolved_at = models.DateTimeField(null=True)
    resolution = models.TextField(blank=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=RECONCILIATION_KINDS), name='reconciliation_kind'),
                       models.CheckConstraint(condition=Q(status__in=['OPEN', 'ACCEPTED', 'REJECTED']), name='reconciliation_status')]


class CIReview(Base):
    """One periodic check of the registered CIs against the real ones or the collected results (ADR-076)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    period = models.CharField(max_length=20)
    due_on = models.DateField()
    total = models.PositiveIntegerField(default=0)
    closed_at = models.DateTimeField(null=True)
    closed_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'period'], name='ci_review_period'),
                       models.UniqueConstraint(fields=['organization'], condition=Q(closed_at__isnull=True), name='ci_review_one_open')]


CI_CHECK_RESULTS = ['SAME', 'DIFFERENT', 'MISSING', 'FAILED']


class CICheck(Base):
    """What a check found for one CI: by a person, or by the collection of a source."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    review = models.ForeignKey(CIReview, on_delete=models.PROTECT, related_name='checks')
    ci = models.ForeignKey(ConfigurationItem, on_delete=models.PROTECT, related_name='checks')
    result = models.CharField(max_length=10)
    note = models.TextField(blank=True)
    source = models.CharField(max_length=40, blank=True)  # blank: checked by a person
    actor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['review', 'ci'], name='ci_check_once'),
                       models.CheckConstraint(condition=Q(result__in=CI_CHECK_RESULTS), name='ci_check_result')]


class CIBaseline(Base):
    """An immutable snapshot of CIs and relations used to compare configuration over time."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    name = models.CharField(max_length=200)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    snapshot = models.JSONField(default=dict)
    counts = models.JSONField(default=dict)


# --- Asset lifecycle completion (roadmap phase E, ADR-009) ---
class StockCount(Base):
    """Physical count of one stockroom. Lines snapshot the book quantity and balance version when opened;
    posting adjusts the books only if no stock moved since (otherwise the line must be recounted)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    stockroom = models.ForeignKey(Stockroom, on_delete=models.PROTECT)
    number = models.CharField(max_length=40, unique=True)
    status = models.CharField(max_length=10, default='OPEN')
    opened_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    posted_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    posted_at = models.DateTimeField(null=True)
    reason = models.TextField()
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['OPEN', 'POSTED', 'CANCELLED']), name='stock_count_status'),
                       models.UniqueConstraint(fields=['stockroom'], condition=Q(status='OPEN'), name='stock_count_one_open')]


class StockCountLine(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    count = models.ForeignKey(StockCount, on_delete=models.PROTECT, related_name='lines')
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT)
    book_quantity = models.PositiveBigIntegerField()
    balance_version = models.PositiveIntegerField(default=0)
    counted_quantity = models.PositiveBigIntegerField(null=True)
    counted_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    movement = models.ForeignKey(StockMovement, null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['count', 'item'], name='stock_count_line_item')]


class SupplierReturn(Base):
    """Goods sent back to the supplier from a stockroom against a purchase order (replacement may be received)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='returns')
    stockroom = models.ForeignKey(Stockroom, on_delete=models.PROTECT)
    reference = models.CharField(max_length=80)
    quantity = models.PositiveIntegerField()
    asset_ids = models.JSONField(default=list)
    returned_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    movement = models.ForeignKey(StockMovement, on_delete=models.PROTECT, related_name='+')
    reason = models.TextField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['order', 'reference'], name='supplier_return_reference'),
                       models.CheckConstraint(condition=Q(quantity__gt=0), name='supplier_return_positive')]


class ContractRenewal(Base):
    """Contracts are immutable records; a renewal is a new contract linked to the one it replaces."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    previous = models.OneToOneField(Contract, on_delete=models.PROTECT, related_name='renewal')
    contract = models.OneToOneField(Contract, on_delete=models.PROTECT, related_name='renews')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    reason = models.TextField()
    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(previous=F('contract')), name='contract_renewal_not_self')]


# --- SAM, reports and HR sync (roadmap phase F, ADR-010) ---
LICENSE_METRICS = ['DEVICE', 'USER']


class SoftwareProduct(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    publisher = models.CharField(max_length=200)
    name = models.CharField(max_length=200)
    version = models.CharField(max_length=80, blank=True)  # blank: any version
    metric = models.CharField(max_length=10, default='DEVICE')
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'publisher', 'name', 'version'], name='software_product_identity'),
                       models.CheckConstraint(condition=Q(metric__in=LICENSE_METRICS), name='software_product_metric')]


class SoftwareRule(Base):
    """Normalization: a discovered name containing `pattern` (case-insensitive) maps to `product`."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    pattern = models.CharField(max_length=200)
    version_prefix = models.CharField(max_length=80, blank=True)
    product = models.ForeignKey(SoftwareProduct, on_delete=models.PROTECT, related_name='rules')
    priority = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'pattern', 'version_prefix'], name='software_rule_pattern')]


class SoftwareInstall(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ci = models.ForeignKey(ConfigurationItem, on_delete=models.PROTECT, related_name='software')
    raw_name = models.CharField(max_length=300)
    raw_version = models.CharField(max_length=80, blank=True)
    product = models.ForeignKey(SoftwareProduct, null=True, on_delete=models.PROTECT, related_name='installs')
    source = models.CharField(max_length=40, default='MANUAL')
    last_seen_at = models.DateTimeField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['ci', 'raw_name', 'raw_version'], name='software_install_identity')]


class Entitlement(Base):
    """A purchased right to use a product, optionally backed by a contract."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    product = models.ForeignKey(SoftwareProduct, on_delete=models.PROTECT, related_name='entitlements')
    contract = models.ForeignKey(Contract, null=True, blank=True, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name='entitlement_quantity'),
                       models.CheckConstraint(condition=Q(ends_on__isnull=True) | Q(ends_on__gte=F('starts_on')), name='entitlement_dates')]


class LicenseAssignment(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    entitlement = models.ForeignKey(Entitlement, on_delete=models.PROTECT, related_name='assignments')
    person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='license_assignments')
    ci = models.ForeignKey(ConfigurationItem, null=True, on_delete=models.PROTECT, related_name='license_assignments')
    assigned_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    revoked_at = models.DateTimeField(null=True)
    revoked_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    reason = models.TextField()
    class Meta:
        constraints = [models.CheckConstraint(condition=(Q(person__isnull=False, ci__isnull=True) | Q(person__isnull=True, ci__isnull=False)), name='license_assignment_target'),
                       models.UniqueConstraint(fields=['entitlement', 'person'], condition=Q(revoked_at__isnull=True, person__isnull=False), name='license_assignment_person_once'),
                       models.UniqueConstraint(fields=['entitlement', 'ci'], condition=Q(revoked_at__isnull=True, ci__isnull=False), name='license_assignment_ci_once')]


REPORT_SCHEDULES = ['NONE', 'DAILY', 'WEEKLY']


class ReportDefinition(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    dataset = models.CharField(max_length=40)
    params = models.JSONField(default=dict)
    owner = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='reports')
    schedule = models.CharField(max_length=10, default='NONE')
    hour = models.PositiveSmallIntegerField(default=8)
    weekday = models.PositiveSmallIntegerField(default=0)
    recipients = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    next_run_at = models.DateTimeField(null=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='report_code'),
                       models.CheckConstraint(condition=Q(schedule__in=REPORT_SCHEDULES), name='report_schedule'),
                       models.CheckConstraint(condition=Q(hour__lte=23, weekday__lte=6), name='report_schedule_time')]


class ReportRun(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    definition = models.ForeignKey(ReportDefinition, on_delete=models.PROTECT, related_name='runs')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    trigger = models.CharField(max_length=10)
    status = models.CharField(max_length=10)
    columns = models.JSONField(default=list)
    rows = models.JSONField(default=list)
    row_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(trigger__in=['MANUAL', 'SCHEDULE']), name='report_run_trigger'),
                       models.CheckConstraint(condition=Q(status__in=['OK', 'FAILED']), name='report_run_status')]


class HRLink(Base):
    """Maps an HR employee key (HMAC of the employee id, never the raw id) to a person."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    employee_key = models.CharField(max_length=64)
    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name='hr_link')
    status = models.CharField(max_length=12, default='ACTIVE')
    deactivated_by_hr = models.BooleanField(default=False)
    synced_at = models.DateTimeField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'employee_key'], name='hr_link_employee'),
                       models.CheckConstraint(condition=Q(status__in=['ACTIVE', 'LEAVE', 'TERMINATED']), name='hr_link_status')]


class HRSyncRun(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    source = models.CharField(max_length=10)
    dry_run = models.BooleanField(default=False)
    counts = models.JSONField(default=dict)
    errors = models.JSONField(default=list)
    warnings = models.JSONField(default=list)


# ---- Metadata catalog (ADR-011): single source of object, attribute, relationship, domain and property definitions ----

META_KINDS = ['SYSTEM', 'CUSTOM']
META_STORAGE = ['NATIVE', 'ENTITY']
META_PERSISTENCE = ['NATIVE', 'EXTENSION', 'ENTITY']
META_DOMAIN_TYPES = ['ALN', 'NUMERIC', 'SYNONYM', 'TABLE']


class MetaObject(Base):
    """Database Configuration object. SYSTEM rows are registered from code by metadata.sync; CUSTOM rows mirror entities."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    key = models.CharField(max_length=60)
    label = models.CharField(max_length=200)
    label_override = models.CharField(max_length=200, blank=True, default='')
    description = models.CharField(max_length=500, blank=True, default='')
    kind = models.CharField(max_length=10)
    package = models.CharField(max_length=20)
    storage = models.CharField(max_length=10)
    source = models.CharField(max_length=100)
    natural_key = models.CharField(max_length=40, blank=True, default='')
    status_attribute = models.CharField(max_length=40, blank=True, default='')
    table = models.CharField(max_length=63, blank=True, default='')
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'key'], name='meta_object_key'),
                       models.CheckConstraint(condition=Q(kind__in=META_KINDS), name='meta_object_kind'),
                       models.CheckConstraint(condition=Q(storage__in=META_STORAGE), name='meta_object_storage')]
        ordering = ['kind', 'package', 'key']


class MetaDomain(Base):
    """Domain: ALN values (backed by a common code group), SYNONYM status values with fixed internal values,
    operator NUMERIC (values/ranges) and TABLE (records of an object, optional CROSSOVER) domains (R4, ADR-059)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=200)
    type = models.CharField(max_length=10)
    code_group = models.ForeignKey(CommonCodeGroup, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    definition = models.JSONField(null=True, blank=True, default=dict)  # NUMERIC values/ranges, TABLE object/condition/crossover (R4)
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='meta_domain_code'),
                       models.CheckConstraint(condition=Q(type__in=META_DOMAIN_TYPES), name='meta_domain_type'),
                       models.CheckConstraint(condition=Q(type='ALN', code_group__isnull=False) | ~Q(type='ALN'), name='meta_domain_aln_group')]
        ordering = ['code']


class MetaDomainValue(Base):
    """A domain value. For SYNONYM domains internal_value is the value business rules understand."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    domain = models.ForeignKey(MetaDomain, on_delete=models.PROTECT, related_name='values')
    value = models.CharField(max_length=40)
    internal_value = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    position = models.PositiveIntegerField(default=0)
    is_default = models.BooleanField(default=False)
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['domain', 'value'], name='meta_domain_value')]
        ordering = ['position', 'value']


class MetaAttribute(Base):
    """Attribute of a catalog object: NATIVE column, no-code EXTENSION attribute or ENTITY field."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='attributes')
    key = models.CharField(max_length=40)
    label = models.CharField(max_length=200)
    label_override = models.CharField(max_length=200, blank=True, default='')
    description = models.CharField(max_length=500, blank=True, default='')
    type = models.CharField(max_length=20)
    persistence = models.CharField(max_length=10)
    column = models.CharField(max_length=120, blank=True, default='')
    required = models.BooleanField(default=False)
    domain = models.ForeignKey(MetaDomain, null=True, blank=True, on_delete=models.PROTECT, related_name='attributes')
    position = models.PositiveIntegerField(default=0)
    system = models.BooleanField(default=False)
    searchable = models.BooleanField(default=False)
    applied = models.BooleanField(default=False)  # physical column exists (Apply Configuration Changes)
    options = models.JSONField(default=dict, blank=True)  # column shape: decimal precision/scale
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object', 'key'], name='meta_attribute_key'),
                       models.CheckConstraint(condition=Q(persistence__in=META_PERSISTENCE), name='meta_attribute_persistence')]
        ordering = ['position', 'key']


class MetaRelationship(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='relationships')
    key = models.CharField(max_length=40)
    label = models.CharField(max_length=200)
    target = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='+')
    many = models.BooleanField(default=False)
    source = models.CharField(max_length=10)
    source_name = models.CharField(max_length=40, blank=True, default='')
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object', 'key'], name='meta_relationship_key'),
                       models.CheckConstraint(condition=Q(source__in=['BUILTIN', 'ATTRIBUTE']), name='meta_relationship_source')]
        ordering = ['key']


class MetaCatalogState(Base):
    """Fingerprint of the definitions the catalog was last synchronised from (code + configuration rows)."""
    organization = models.OneToOneField(Organization, on_delete=models.PROTECT)
    digest = models.CharField(max_length=64)
    synced_at = models.DateTimeField()


class SystemProperty(Base):
    """Organization value of a registered system property (definitions and defaults live in metadata.PROPERTIES)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    key = models.CharField(max_length=80)
    value = models.CharField(max_length=500)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'key'], name='system_property_key')]


class ConfigApplyRun(Base):
    """Apply Configuration Changes: one run of catalog DDL (columns, tables, indexes) with the statements it executed."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    status = models.CharField(max_length=10)
    statements = models.JSONField(default=list)
    counts = models.JSONField(default=dict)
    error = models.CharField(max_length=500, blank=True, default='')
    reason = models.CharField(max_length=500)
    finished_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['APPLIED', 'FAILED', 'NOTHING']), name='config_apply_status')]


class MetaStatusTransition(Base):
    """Configurable state machine: one status transition of a catalog object (engine P2).

    SYSTEM rows are registered from the business code (statemachine.TRANSITIONS). Operators may disable a
    transition, restrict it to roles, guard it with a condition and rename it; they cannot add transitions
    the business command does not implement."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='transitions')
    action = models.CharField(max_length=40)
    from_values = models.JSONField(default=list)
    to_value = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    label_override = models.CharField(max_length=100, blank=True, default='')
    roles = models.JSONField(default=list, blank=True)
    condition = models.JSONField(null=True, blank=True)
    # what the business command accepts: [{key, label, required}]; NULL = no command a workflow can run (ADR-065)
    inputs = models.JSONField(null=True, blank=True)
    system = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object', 'action'], name='meta_transition_action')]
        ordering = ['action']


class MetaStage(Base):
    """One stage of a catalog object: an ordered group of internal statuses (ADR-065).

    SYSTEM objects only; the stages of a custom object are the values of its status attribute."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='stages')
    code = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    statuses = models.JSONField(default=list, blank=True)  # empty = before the record exists (registration)
    position = models.PositiveIntegerField(default=0)
    final = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object', 'code'], name='meta_stage_code')]
        ordering = ['position', 'code']


class MetaStageAction(Base):
    """An occasional action (reassignment, transfer, broadcast ...) the stages of an object may offer (ADR-063, ADR-065)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='stage_actions')
    key = models.CharField(max_length=40)
    label = models.CharField(max_length=100)
    target = models.CharField(max_length=40, blank=True, default='')  # object a transfer creates
    statuses = models.JSONField(default=list, blank=True)             # statuses that may offer it
    defaults = models.JSONField(default=list, blank=True)             # statuses that offer it until configured
    position = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object', 'key'], name='meta_stage_action_key')]
        ordering = ['position', 'key']


class MetaApp(Base):
    """Application Designer: an application over a catalog object (engine P3).

    SYSTEM apps are registered for the system objects and open their native screens. CUSTOM apps are
    generated for custom objects: the list columns and detail sections are metadata, rendered by /apps/<code>."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    title = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True, default='')
    object = models.ForeignKey(MetaObject, on_delete=models.PROTECT, related_name='apps')
    kind = models.CharField(max_length=10)  # SYSTEM | CUSTOM
    url = models.CharField(max_length=200, blank=True, default='')  # SYSTEM: native list screen
    list_columns = models.JSONField(default=list, blank=True)
    sections = models.JSONField(default=list, blank=True)  # [{"title": str, "attributes": [key, ...]}]
    roles = models.JSONField(default=list, blank=True)  # empty: entity.read / entity.write permissions
    dialogs = models.JSONField(null=True, blank=True, default=dict)  # R2: operator changes to the dialogs of a generated SYSTEM screen (app_dialogs)
    layout = models.JSONField(null=True, blank=True, default=dict)  # columns of the record and of its entry forms (block_layout, ADR-096)
    menu = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='meta_app_code'),
                       models.CheckConstraint(condition=Q(kind__in=['SYSTEM', 'CUSTOM']), name='meta_app_kind')]
        ordering = ['code']


class RecordStatusDetail(Base):
    """Current detail status (user synonym) of a SYSTEM record (engine R3, status_detail).

    Applies only while the record's internal status equals internal_value; status changes by business
    commands therefore never leave a wrong detail status visible."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    object_id = models.UUIDField()
    value = models.CharField(max_length=40)
    internal_value = models.CharField(max_length=40)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'object_key', 'object_id'], name='record_status_detail_once')]
        indexes = [models.Index(fields=['organization', 'object_key', 'value'], name='record_status_detail_value')]


class PackageReview(Base):
    """Independent review of a configuration package (ADR-016): required before an import publishes workflow definitions."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    digest = models.CharField(max_length=64)
    reviewer = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    reason = models.CharField(max_length=500)
    consumed_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        indexes = [models.Index(fields=['organization', 'digest'], name='package_review_digest')]


PACKAGE_RELEASE_STATUSES = ['DRAFT', 'SUBMITTED', 'APPROVED', 'REJECTED', 'APPLIED', 'CANCELLED']


class PackageRelease(Base):
    """A configuration package brought to this environment: compare, approval by another person, apply (ADR-067).

    before holds this environment's data of every component that differed at the last compare; target_digest is the
    fingerprint of the selected components' current data, so an approval stops being valid once they change."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=10, default='DRAFT')
    manifest = models.JSONField()
    excluded = models.JSONField(default=list)  # "kind:key" of components left as they are here
    before = models.JSONField(default=dict)
    target_digest = models.CharField(max_length=64, blank=True)
    checks = models.JSONField(default=dict)  # last validation or apply: counts, failures, components only this environment has
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    submitted_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    submitted_at = models.DateTimeField(null=True)
    submit_reason = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True)
    decision_reason = models.CharField(max_length=500, blank=True)
    applied_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    applied_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=PACKAGE_RELEASE_STATUSES), name='package_release_status')]
        indexes = [models.Index(fields=['organization', '-created_at'], name='package_release_recent')]


# --- ITSM work handling: group assignment, reassignment, delegation, process transfer (ADR-018) ---
ITSM_OBJECTS = ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'WORK_ORDER', 'KNOWLEDGE', 'RELEASE']


class WorkAssignment(Base):
    """Assignment history of an ITSM record: group queue assignment, reassignment (담당자 이관) and take-over."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    kind = models.CharField(max_length=10)  # GROUP: to a work group queue, PERSON: to a person, TAKE: the actor takes it
    from_group = models.ForeignKey(Group, null=True, on_delete=models.PROTECT, related_name='+')
    to_group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name='+')
    from_person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    to_person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    on_behalf_of = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')  # delegation (대결)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(object_key__in=ITSM_OBJECTS), name='work_assignment_object'),
                       models.CheckConstraint(condition=Q(kind__in=['GROUP', 'PERSON', 'TAKE']), name='work_assignment_kind')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id', 'created_at'], name='work_assignment_object')]


class ProcessLink(Base):
    """Process transfer (프로세스 이관): the source record stays open and is linked to the record created in the target process."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    source_key = models.CharField(max_length=20)
    source_id = models.UUIDField()
    source_number = models.CharField(max_length=40)
    target_key = models.CharField(max_length=20)
    target_id = models.UUIDField()
    target_number = models.CharField(max_length=40)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    on_behalf_of = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    finished_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=20, blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(source_key__in=ITSM_OBJECTS) & Q(target_key__in=ITSM_OBJECTS), name='process_link_objects'),
                       models.UniqueConstraint(fields=['target_key', 'target_id'], name='process_link_target_once')]
        indexes = [models.Index(fields=['organization', 'source_key', 'source_id'], name='process_link_source')]


# --- Change management: per-type processes, work orders, planned CI updates (ADR-019) ---
WORK_ORDER_STATUSES = ['OPEN', 'IN_PROGRESS', 'DONE', 'CANCELLED']


class ProcessVariant(Base):
    """Per-type process (유형별 프로세스): which steps a record of one type goes through.

    The value of `attribute` on the record selects the variant. The flags are read by the business commands
    (change: approval, full plan, work orders, expedited handling, post review, CI required); `workflow`
    optionally starts a published workflow for records of that type on creation (any object)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=40)
    attribute = models.CharField(max_length=60, default='type')
    value = models.CharField(max_length=100)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True, default='')
    approval = models.BooleanField(default=True)
    full_plan = models.BooleanField(default=True)
    work_orders = models.BooleanField(default=True)
    expedite = models.BooleanField(default=False)
    review_required = models.BooleanField(default=False)
    ci_required = models.BooleanField(default=False)
    workflow = models.ForeignKey('ProcessVersion', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'object_key', 'attribute', 'value'], name='process_variant_value')]
        ordering = ['object_key', 'value']


class ChangeWorkOrder(Base):
    """Work order (작업지시) of a change, a release or a service request (ADR-070): one unit of work for a person or a
    work group. The record can only be completed after every work order is done or cancelled."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    change = models.ForeignKey('ChangeRequest', null=True, on_delete=models.PROTECT, related_name='work_orders')
    release = models.ForeignKey('Release', null=True, on_delete=models.PROTECT, related_name='work_orders')
    ticket = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT, related_name='work_orders')
    position = models.PositiveSmallIntegerField(default=1, db_default=1)  # 순서 1~999
    number = models.CharField(max_length=40, unique=True)
    title = models.CharField(max_length=200)
    instructions = models.TextField()
    status = models.CharField(max_length=20, default='OPEN')
    group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name='+')
    assignee = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='assigned_work_orders')
    planned_start = models.DateTimeField(null=True)
    planned_end = models.DateTimeField(null=True)
    actual_start = models.DateTimeField(null=True)
    actual_end = models.DateTimeField(null=True)
    result = models.TextField(blank=True)
    # ADR-075: how the work ended, and what the owner of the record decided about a failure
    outcome = models.CharField(max_length=10, blank=True, default='', db_default='')
    follow_up = models.CharField(max_length=10, blank=True, default='', db_default='')
    follow_reason = models.TextField(blank=True, default='', db_default='')
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=WORK_ORDER_STATUSES), name='work_order_status'),
                       models.CheckConstraint(condition=Q(outcome__in=['', 'SUCCESS', 'FAILED']) & Q(follow_up__in=['', 'REWORK', 'BACKOUT', 'CONTINUE']), name='work_order_outcome'),
                       models.CheckConstraint(condition=Q(change__isnull=False, release__isnull=True, ticket__isnull=True) | Q(change__isnull=True, release__isnull=False, ticket__isnull=True)
                                              | Q(change__isnull=True, release__isnull=True, ticket__isnull=False), name='work_order_parent'),
                       models.CheckConstraint(condition=~Q(status='DONE') | Q(actual_end__isnull=False), name='work_order_done_end')]
        indexes = [models.Index(fields=['organization', 'status', '-created_at']), models.Index(fields=['organization', 'assignee', 'status'])]

    @property
    def parent_key(self): return 'CHANGE' if self.change_id else 'RELEASE' if self.release_id else 'SERVICE_REQUEST'
    @property
    def parent(self): return self.change if self.change_id else self.release if self.release_id else self.ticket


class WorkOrderPredecessor(Base):
    """선후행: `work_order` starts only after `before` is done or cancelled. Both belong to the same record."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    work_order = models.ForeignKey(ChangeWorkOrder, on_delete=models.PROTECT, related_name='predecessors')
    before = models.ForeignKey(ChangeWorkOrder, on_delete=models.PROTECT, related_name='followers')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['work_order', 'before'], name='work_order_predecessor_once'),
                       models.CheckConstraint(condition=~Q(work_order=models.F('before')), name='work_order_not_before_itself')]


class WorkTemplate(Base):
    """작업 묶음 (ADR-070): work orders that are added together. `items`: title, instructions, group code, position,
    positions that come before, start (minutes after the planned start of the record) and length in minutes. With a
    catalog item, the requests of that item get them when they are received."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    object_key = models.CharField(max_length=20)
    items = models.JSONField(default=list)
    catalog_item = models.ForeignKey('CatalogItem', null=True, on_delete=models.PROTECT, related_name='work_templates')
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'name'], name='work_template_name'),
                       models.CheckConstraint(condition=Q(object_key__in=['CHANGE', 'RELEASE', 'SERVICE_REQUEST']), name='work_template_object')]


class ChangeCIUpdate(Base):
    """Planned CI attribute change (구성정보 변경 예정): kept with the change and applied to the CI when the change closes
    successfully; discarded when the change fails, is rejected or cancelled. FAILED: the change closed but the value could
    not be written; a configuration manager applies it again or drops it (ADR-082)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    change = models.ForeignKey('ChangeRequest', on_delete=models.PROTECT, related_name='ci_updates')
    ci = models.ForeignKey(ConfigurationItem, on_delete=models.PROTECT, related_name='planned_updates')
    attribute = models.CharField(max_length=100)
    baseline = models.JSONField(null=True, blank=True)  # value when planned
    proposed = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=10, default='PENDING')
    chosen = models.BooleanField(null=True)  # answer of a partly successful [처리완료]; empty when it was not asked (ADR-075)
    applied_at = models.DateTimeField(null=True)
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['PENDING', 'APPLIED', 'DISCARDED', 'FAILED']), name='change_ci_update_status'),
                       models.UniqueConstraint(fields=['change', 'ci', 'attribute'], condition=Q(status='PENDING'), name='change_ci_update_pending_once')]
        indexes = [models.Index(fields=['organization', 'ci', 'status'])]


# ---- knowledge management and incident broadcast (ADR-020) ----

KNOWLEDGE_KINDS = ['HOWTO', 'FAQ', 'GUIDE', 'KEDB']
KNOWLEDGE_STATUSES = ['DRAFT', 'REVIEW', 'PUBLISHED', 'RETIRED']
KNOWLEDGE_AUDIENCES = ['PUBLIC', 'INTERNAL', 'GROUP']


class KnowledgeArticle(Base):
    """A knowledge article: FAQ for requesters, KEDB (known error: symptom, cause, workaround) or a work guide."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40, unique=True)
    kind = models.CharField(max_length=10, default='KEDB')
    title = models.CharField(max_length=200)
    symptom = models.TextField(blank=True)
    cause = models.TextField(blank=True)
    resolution = models.TextField()
    keywords = models.CharField(max_length=300, blank=True)
    category = models.CharField(max_length=100, blank=True)
    audience = models.CharField(max_length=10, default='INTERNAL')  # PUBLIC: requesters see it once published; GROUP: the members of the groups of KnowledgeAudience
    status = models.CharField(max_length=10, default='DRAFT')
    source_key = models.CharField(max_length=40, blank=True)
    source_id = models.UUIDField(null=True)
    source_number = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    published_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    published_at = models.DateTimeField(null=True)
    # Review and revisions (ADR-070). A revision is a second row that names the article it will replace. When it is
    # published the two rows trade their contents, so the article keeps its id, number and links and the second row
    # becomes the retired earlier version.
    edited_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    revises = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='revisions')
    revision = models.PositiveIntegerField(default=1, db_default=1)
    confirmed_at = models.DateTimeField(null=True)  # last time a reviewer found it still valid
    expiry_notified_at = models.DateTimeField(null=True)
    views = models.PositiveIntegerField(default=0, db_default=0)
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=KNOWLEDGE_KINDS), name='knowledge_kind'),
                       models.CheckConstraint(condition=Q(status__in=KNOWLEDGE_STATUSES), name='knowledge_status'),
                       models.CheckConstraint(condition=Q(audience__in=KNOWLEDGE_AUDIENCES), name='knowledge_audience'),
                       models.UniqueConstraint(fields=['revises'], condition=Q(status__in=['DRAFT', 'REVIEW']), name='knowledge_open_revision'),
                       models.CheckConstraint(condition=~Q(status='PUBLISHED') | Q(published_at__isnull=False), name='knowledge_published_at')]
        indexes = [models.Index(fields=['organization', 'status', 'kind']), models.Index(fields=['organization', 'source_key', 'source_id'])]


class KnowledgeAudience(Base):
    """A work group that may read an article with the audience GROUP."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    article = models.ForeignKey(KnowledgeArticle, on_delete=models.CASCADE, related_name='audiences')
    group = models.ForeignKey(Group, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['article', 'group'], name='knowledge_audience_once')]


class KnowledgeRating(Base):
    """Whether an article helped one reader; the latest answer counts."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    article = models.ForeignKey(KnowledgeArticle, on_delete=models.CASCADE, related_name='ratings')
    person = models.ForeignKey(Person, on_delete=models.PROTECT)
    helpful = models.BooleanField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['article', 'person'], name='knowledge_rating_once')]


class IncidentBroadcast(Base):
    """An incident announcement (장애 전파) sent at receipt to work groups and people."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='broadcasts')
    message = models.TextField()
    group_ids = models.JSONField(default=list)
    person_ids = models.JSONField(default=list)
    recipients = models.PositiveIntegerField(default=0)
    sent_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    point = models.CharField(max_length=10, default='PROGRESS')  # RECEIVE and RECOVERY are sent by [접수] and [처리완료]
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(point__in=['RECEIVE', 'PROGRESS', 'RECOVERY']), name='broadcast_point'),
                       models.UniqueConstraint(fields=['ticket'], condition=Q(point='RECEIVE'), name='broadcast_receive_once')]
        indexes = [models.Index(fields=['organization', 'ticket', 'created_at'])]


class CatalogProposal(Base):
    """A catalog version that waits for another service manager (policy catalog.review, ADR-073)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    data = models.JSONField()
    status = models.CharField(max_length=10, default='REVIEW')
    requested_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True)
    reason = models.TextField(blank=True, default='')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['REVIEW', 'APPROVED', 'REJECTED']), name='catalog_proposal_status'),
                       models.CheckConstraint(condition=Q(decided_by__isnull=True) | ~Q(decided_by=models.F('requested_by')), name='catalog_proposal_two_people'),
                       models.UniqueConstraint(fields=['organization', 'code'], condition=Q(status='REVIEW'), name='catalog_proposal_open_once')]


class SecurityIncident(Base):
    """Marks an incident only the security groups and its requester may open (ADR-073)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='secret')
    marked_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')


class MajorIncident(Base):
    """An incident with a person in charge and a review of its own (주요 장애, ADR-070)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='major')
    lead = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    reason = models.TextField()
    declared_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    review = models.TextField(blank=True)
    ended_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(ended_at__isnull=True) | ~Q(review=''), name='major_incident_review')]


class IncidentParent(Base):
    """One incident handled with another one that has the same cause; one level (ADR-070)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    child = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='parent_link')
    parent = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='child_links')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(child=models.F('parent')), name='incident_parent_not_self')]


# --- Service level management (SLM): SLA contracts by 차수, service catalog, KPI pool and monthly results (ADR-021) ---
SLA_CONTRACT_STATUSES = ['DRAFT', 'APPLYING', 'ACTIVE', 'CLOSED', 'CANCELLED']
SLA_EVALUATION_STATUSES = ['COLLECT', 'RESULT_APPROVAL', 'EVALUATE', 'FINALIZE', 'REPORT', 'CLOSED']
SLA_EXCLUSIONS = ['DISASTER', 'CUSTOMER', 'AGREED_WORK', 'MEASURE_ERROR', 'DUPLICATE', 'OTHER']
KPI_MEASURES = ['AUTO', 'MANUAL']
KPI_PERIODS = ['MONTHLY', 'QUARTERLY', 'YEARLY']


class SlaKpiDefinition(Base):
    """KPI Pool entry: a reusable indicator (measure type, unit, period, direction) that contracts pick from."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    formula = models.CharField(max_length=500, blank=True)  # 산식 (human-readable)
    measure = models.CharField(max_length=10, default='MANUAL')
    metric = models.CharField(max_length=40, blank=True)  # built-in calculation for AUTO indicators
    unit = models.CharField(max_length=20, default='%')
    direction = models.CharField(max_length=10, default='HIGHER')
    period = models.CharField(max_length=10, default='MONTHLY')
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='slm_kpi_code'),
                       models.CheckConstraint(condition=Q(measure__in=KPI_MEASURES), name='slm_kpi_measure'),
                       models.CheckConstraint(condition=Q(period__in=KPI_PERIODS), name='slm_kpi_period'),
                       models.CheckConstraint(condition=Q(direction__in=['HIGHER', 'LOWER']), name='slm_kpi_direction'),
                       models.CheckConstraint(condition=Q(measure='MANUAL') | ~Q(metric=''), name='slm_kpi_auto_metric')]


class SlaContract(Base):
    """An SLA contract revision (차수). Renewal creates the next 차수 as a draft copy of the structure."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40, unique=True)
    code = models.CharField(max_length=40)
    degree = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=200)
    customer = models.CharField(max_length=200, blank=True)
    provider = models.CharField(max_length=200, blank=True)
    starts_on = models.DateField()
    ends_on = models.DateField()
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, default='DRAFT')
    previous = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    requested_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')  # who asked to apply it (적용 요청, ADR-070)
    activated_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code', 'degree'], name='slm_contract_degree'),
                       models.CheckConstraint(condition=Q(status__in=SLA_CONTRACT_STATUSES), name='slm_contract_status'),
                       models.CheckConstraint(condition=Q(ends_on__gte=F('starts_on')), name='slm_contract_period')]
        indexes = [models.Index(fields=['organization', 'status', 'code'])]


class SlaServiceNode(Base):
    """Service catalog of a contract: level 1 service group, level 2 service (KPIs are level 3)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    contract = models.ForeignKey(SlaContract, on_delete=models.PROTECT, related_name='nodes')
    parent = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='children')
    level = models.CharField(max_length=10)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    order = models.PositiveSmallIntegerField(default=0)
    class Meta:
        constraints = [models.CheckConstraint(condition=(Q(level='GROUP', parent__isnull=True) | Q(level='SERVICE', parent__isnull=False)), name='slm_node_level')]


class SlaContractKpi(Base):
    """A KPI of a contract service with its target, minimum level and weight."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    contract = models.ForeignKey(SlaContract, on_delete=models.PROTECT, related_name='kpis')
    service = models.ForeignKey(SlaServiceNode, on_delete=models.PROTECT, related_name='kpis')
    kpi = models.ForeignKey(SlaKpiDefinition, on_delete=models.PROTECT, related_name='+')
    target = models.DecimalField(max_digits=12, decimal_places=2)
    minimum = models.DecimalField(max_digits=12, decimal_places=2)
    weight = models.DecimalField(max_digits=5, decimal_places=2)
    group = models.ForeignKey(Group, null=True, on_delete=models.PROTECT, related_name='+')  # optional scope for AUTO indicators
    bands = models.JSONField(null=True)  # 구간표: [[value, score], ...]; none: the workflow setting scores it (ADR-070)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['service', 'kpi'], name='slm_contract_kpi_once'),
                       models.CheckConstraint(condition=Q(weight__gt=0, weight__lte=100), name='slm_contract_kpi_weight')]


class SlaKpiResult(Base):
    """Result of one contract KPI for one measurement period (month, quarter or year)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    contract_kpi = models.ForeignKey(SlaContractKpi, on_delete=models.PROTECT, related_name='results')
    period_start = models.DateField()
    period_end = models.DateField()
    value = models.DecimalField(max_digits=14, decimal_places=2, null=True)  # null: no data in the period (not scored)
    numerator = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    denominator = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    score = models.DecimalField(max_digits=6, decimal_places=2, null=True)
    level = models.CharField(max_length=10, blank=True)  # MET / MINIMUM / BELOW / NODATA
    source = models.CharField(max_length=10)
    note = models.CharField(max_length=500, blank=True)
    evidence = models.CharField(max_length=500, blank=True, db_default='')  # 증빙: document and where it is kept
    excluded = models.CharField(max_length=20, blank=True, db_default='')  # reason this period is left out of the score
    recorded_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['contract_kpi', 'period_start'], name='slm_result_period'),
                       models.CheckConstraint(condition=Q(source__in=KPI_MEASURES), name='slm_result_source')]


class SlaEvaluation(Base):
    """One month of a contract: results, their approval, the score, its confirmation and the report (ADR-070). A confirmed
    evaluation never changes; a correction is the next revision (정정 차수)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    contract = models.ForeignKey(SlaContract, on_delete=models.PROTECT, related_name='evaluations')
    number = models.CharField(max_length=40, unique=True)
    month = models.DateField()  # first day
    revision = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=20, default='COLLECT')
    previous = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    correction_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    submitted_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    approved_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    requested_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    finalized_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    finalized_at = models.DateTimeField(null=True)
    lines = models.JSONField(default=list)  # the scores as they were approved
    score = models.DecimalField(max_digits=6, decimal_places=2, null=True)
    summary = models.TextField(blank=True)
    customer_opinion = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['contract', 'month', 'revision'], name='slm_evaluation_revision'),
                       models.CheckConstraint(condition=Q(status__in=SLA_EVALUATION_STATUSES), name='slm_evaluation_status'),
                       models.CheckConstraint(condition=Q(status__in=['REPORT', 'CLOSED'], finalized_at__isnull=False) | Q(status__in=SLA_EVALUATION_STATUSES[:4], finalized_at__isnull=True), name='slm_evaluation_final')]
        indexes = [models.Index(fields=['organization', 'status', 'month'], name='slm_evaluation_open')]

    @property
    def title(self): return f'{self.contract.name} · {self.month:%Y-%m}' + (f' · 정정 {self.revision - 1}차' if self.revision > 1 else '')


class SlaReport(Base):
    """The monthly service report of an evaluation (ADR-077): what the service manager writes, and with the end of the
    evaluation everything it showed. A closed report never changes; a correction of the evaluation has its own."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    evaluation = models.OneToOneField(SlaEvaluation, on_delete=models.PROTECT, related_name='report')
    points = models.JSONField(default=list)  # up to three things to watch
    causes = models.JSONField(default=dict)  # number of a record beyond its target -> reason and measure
    content = models.JSONField(null=True)  # the closed report
    closed_at = models.DateTimeField(null=True)
    updated_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(content__isnull=True, closed_at__isnull=True) | Q(content__isnull=False, closed_at__isnull=False), name='slm_report_closed')]


NOTICE_KINDS = ['OUTAGE', 'MAINTENANCE', 'INFO']


class ServiceNotice(Base):
    """공지: an interruption, a maintenance window or other news for everybody of the organization."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    kind = models.CharField(max_length=20)
    title = models.CharField(max_length=200)
    body = models.TextField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=NOTICE_KINDS), name='service_notice_kind'),
                       models.CheckConstraint(condition=Q(ends_at__isnull=True) | Q(ends_at__gte=models.F('starts_at')), name='service_notice_period')]
        indexes = [models.Index(fields=['organization', '-starts_at'], name='service_notice_recent')]


class SlaImprovement(Base):
    """What is done about a missed KPI of an evaluation (개선 조치), with the problem or change it became."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    evaluation = models.ForeignKey(SlaEvaluation, on_delete=models.PROTECT, related_name='improvements')
    contract_kpi = models.ForeignKey(SlaContractKpi, on_delete=models.PROTECT, related_name='+')
    plan = models.TextField()
    owner = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    due_on = models.DateField()
    problem = models.ForeignKey('Problem', null=True, on_delete=models.PROTECT, related_name='+')
    change = models.ForeignKey('ChangeRequest', null=True, on_delete=models.PROTECT, related_name='+')
    result = models.TextField(blank=True)
    done_at = models.DateTimeField(null=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(problem__isnull=True) | Q(change__isnull=True), name='slm_improvement_one_link')]


# --- Service desk common functions: SR priority, rule-based assignment, feedback (ADR-022) ---
FEEDBACK_STATUSES = ['NEW', 'ACCEPTED', 'DONE', 'REJECTED']


class RequestPriority(Base):
    """Impact × urgency priority of a service request (incidents keep theirs on Incident)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='request_priority')
    impact = models.PositiveSmallIntegerField()
    urgency = models.PositiveSmallIntegerField()
    priority = models.PositiveSmallIntegerField()
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(impact__range=(1, 3), urgency__range=(1, 3), priority__range=(1, 5)), name='request_priority_range')]


class RequestSurvey(Base):
    """How the requester's confirmation of a service request ended (ADR-064): a rating, or closed without an answer."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='survey')
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    comment = models.TextField(blank=True)
    automatic = models.BooleanField(default=False)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(rating__isnull=True) | Q(rating__range=(1, 5), automatic=False), name='request_survey_rating')]


class AssignmentRule(Base):
    """Classification rule: a new incident or service request that matches goes to a work group (and person)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=20)
    order = models.PositiveSmallIntegerField(default=100)
    keywords = models.CharField(max_length=300, blank=True)  # any of these words in title or description
    max_priority = models.PositiveSmallIntegerField(null=True)  # incidents: priority <= this (1 = highest)
    catalog_item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name='+')
    department = models.ForeignKey(Department, null=True, on_delete=models.PROTECT, related_name='+')  # requester department
    group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name='+')
    assignee = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    notify = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(object_key__in=['INCIDENT', 'SERVICE_REQUEST']), name='assignment_rule_object'),
                       models.CheckConstraint(condition=Q(max_priority__isnull=True) | Q(max_priority__range=(1, 5)), name='assignment_rule_priority')]
        indexes = [models.Index(fields=['organization', 'object_key', 'active', 'order'])]


class Feedback(Base):
    """User feedback on the system: improvement idea or defect report, handled by operators."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40, unique=True)
    kind = models.CharField(max_length=12)
    title = models.CharField(max_length=200)
    body = models.TextField()
    page = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, default='NEW')
    response = models.TextField(blank=True)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    handled_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=['IMPROVEMENT', 'DEFECT']), name='feedback_kind'),
                       models.CheckConstraint(condition=Q(status__in=FEEDBACK_STATUSES), name='feedback_status')]
        indexes = [models.Index(fields=['organization', 'status', '-created_at'])]


# --- Intake channels: e-mail and monitoring events become incidents (ADR-023) ---
INTAKE_KINDS = ['EMAIL', 'EVENT']
INTAKE_SEVERITIES = ['CRITICAL', 'MAJOR', 'MINOR', 'WARNING', 'INFO']
INTAKE_OUTCOMES = ['CREATED', 'COMMENTED', 'CLEARED', 'IGNORED', 'REJECTED']


class IntakeChannel(Base):
    """A machine entry point (mail gateway, monitoring tool) authenticated by its own bearer token."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=10)
    run_as = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    impact = models.PositiveSmallIntegerField(default=2)
    urgency = models.PositiveSmallIntegerField(default=2)
    min_severity = models.CharField(max_length=10, default='MINOR')
    accept_unknown = models.BooleanField(default=True)
    adapter = models.CharField(max_length=100, blank=True)  # intake_adapter plugin id (ADR-024); blank = normalized JSON
    rate_limit = models.PositiveIntegerField(default=120)
    calls = models.PositiveIntegerField(default=0)
    window_started = models.DateTimeField(null=True)
    token_hash = models.CharField(max_length=64, blank=True)
    issued = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='intake_channel_code'),
                       models.CheckConstraint(condition=Q(kind__in=INTAKE_KINDS), name='intake_channel_kind'),
                       models.CheckConstraint(condition=Q(min_severity__in=INTAKE_SEVERITIES), name='intake_channel_severity'),
                       models.CheckConstraint(condition=Q(impact__range=(1, 3), urgency__range=(1, 3), rate_limit__range=(1, 6000)), name='intake_channel_ranges')]


class IntakeMessage(Base):
    """One received mail or event, unique per channel and external id (dedupe), with what was done with it."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    channel = models.ForeignKey(IntakeChannel, on_delete=models.PROTECT, related_name='messages')
    external_id = models.CharField(max_length=200)
    alert_key = models.CharField(max_length=200, blank=True)
    severity = models.CharField(max_length=10, blank=True)
    sender = models.CharField(max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    outcome = models.CharField(max_length=10)
    note = models.CharField(max_length=300, blank=True)
    ticket = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel', 'external_id'], name='intake_message_once'),
                       models.CheckConstraint(condition=Q(outcome__in=INTAKE_OUTCOMES), name='intake_message_outcome')]
        indexes = [models.Index(fields=['channel', 'alert_key', '-created_at']), models.Index(fields=['channel', '-created_at'])]


class CiTypeAttribute(Base):
    """Attribute definition for configuration items: ci_type '' applies to every type (base items such as install
    date, location, license); values live in ConfigurationItem.attributes and are validated against these."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ci_type = models.CharField(max_length=80, blank=True)
    key = models.CharField(max_length=80)
    label = models.CharField(max_length=200)
    data_type = models.CharField(max_length=10, default='TEXT')
    required = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'ci_type', 'key'], name='ci_type_attribute_key'),
                       models.CheckConstraint(condition=Q(data_type__in=['TEXT', 'NUMBER', 'DATE', 'BOOLEAN']), name='ci_type_attribute_type')]


# --- Groupware approval bridge (ADR-026) ---
GROUPWARE_STATUSES = ['QUEUED', 'SENT', 'DECIDED', 'CLOSED', 'FAILED']


class GroupwareConnector(Base):
    """One per organization: where approval requests are posted and the shared secret both directions sign with."""
    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, related_name='groupware')
    url = models.CharField(max_length=500)
    encrypted_secret = models.TextField()
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)


class GroupwareApproval(Base):
    """One studio approval (service request approver, or change approver of a round) mirrored to the groupware."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    kind = models.CharField(max_length=10)
    ticket = models.ForeignKey(Ticket, null=True, on_delete=models.PROTECT, related_name='+')
    change = models.ForeignKey('ChangeRequest', null=True, on_delete=models.PROTECT, related_name='+')
    approver = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    round = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, default='QUEUED')
    external_id = models.CharField(max_length=200, blank=True)
    decision = models.CharField(max_length=10, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=100, blank=True)
    next_attempt_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind='REQUEST', ticket__isnull=False, change__isnull=True) | Q(kind='CHANGE', change__isnull=False, ticket__isnull=True), name='groupware_approval_target'),
                       models.CheckConstraint(condition=Q(status__in=GROUPWARE_STATUSES), name='groupware_approval_status'),
                       models.UniqueConstraint(fields=['ticket', 'round', 'approver'], condition=Q(kind='REQUEST'), name='groupware_request_round_once'),
                       models.UniqueConstraint(fields=['change', 'round', 'approver'], condition=Q(kind='CHANGE'), name='groupware_change_once')]
        indexes = [models.Index(fields=['organization', 'status', 'next_attempt_at'])]


PIPELINE_KINDS = ['JENKINS', 'GITHUB']
PIPELINE_RUN_STATUSES = ['QUEUED', 'TRIGGERED', 'RUNNING', 'SUCCESS', 'FAILURE', 'CANCELLED', 'ERROR', 'UNKNOWN']


class PipelineConnector(Base):
    """A deployment pipeline (Jenkins job or GitHub Actions workflow) a change work order can start (ADR-027).
    Credentials and the webhook secret are sealed and never returned."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10)
    url = models.CharField(max_length=500)
    ref = models.CharField(max_length=100, blank=True)
    encrypted_credentials = models.TextField()
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=PIPELINE_KINDS), name='pipeline_kind'),
                       models.UniqueConstraint(fields=['organization', 'code'], name='pipeline_code_once')]


class PipelineRun(Base):
    """One pipeline execution requested from a change work order, followed by the pipeline's status callbacks."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    connector = models.ForeignKey(PipelineConnector, on_delete=models.PROTECT, related_name='runs')
    work_order = models.ForeignKey('ChangeWorkOrder', on_delete=models.PROTECT, related_name='pipeline_runs')
    requested_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    status = models.CharField(max_length=10, default='QUEUED')
    external_url = models.CharField(max_length=500, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=100, blank=True)
    next_attempt_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=PIPELINE_RUN_STATUSES), name='pipeline_run_status')]
        indexes = [models.Index(fields=['organization', 'status', 'next_attempt_at']), models.Index(fields=['work_order', '-created_at'])]


class DiscoveryCollector(Base):
    """A push entry point for a discovery tool (ADR-028): authenticated by its own bearer token (SHA-256 only),
    optionally converting the tool's raw output with a discovery adapter plugin, then reconciled into the CMDB
    as its discovery source with the run-as account's rights."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    source = models.ForeignKey(DiscoverySource, on_delete=models.PROTECT, related_name='collectors')
    adapter = models.CharField(max_length=100, blank=True)  # discovery_adapter plugin id; blank = {"records": [...]}
    run_as = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    rate_limit = models.PositiveIntegerField(default=10)
    calls = models.PositiveIntegerField(default=0)
    window_started = models.DateTimeField(null=True)
    token_hash = models.CharField(max_length=64, blank=True)
    issued = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    last_run = models.ForeignKey('ReconciliationRun', null=True, on_delete=models.PROTECT, related_name='+')
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='discovery_collector_code'),
                       models.CheckConstraint(condition=Q(rate_limit__range=(1, 600)), name='discovery_collector_rate')]


DOCUMENT_LINK_KINDS = ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'CI', 'RELEASE', 'SLA_EVALUATION', 'WORK_ORDER', 'KNOWLEDGE']


class DocumentFolder(Base):
    """Web document box folder (ADR-029). group = only its members (and service managers) see it; portal = employees may read."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    group = models.ForeignKey(Group, null=True, on_delete=models.PROTECT, related_name='+')
    portal = models.BooleanField(default=False)
    system = models.BooleanField(default=False, db_default=False)  # files added on records (ADR-115): not a folder of the box
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'name'], name='document_folder_name'),
                       models.UniqueConstraint(fields=['organization'], condition=Q(system=True), name='document_folder_system')]


class Document(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    number = models.CharField(max_length=40, unique=True)
    folder = models.ForeignKey(DocumentFolder, on_delete=models.PROTECT, related_name='documents')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, default='ACTIVE')
    current = models.ForeignKey('DocumentVersion', null=True, on_delete=models.PROTECT, related_name='+')
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['ACTIVE', 'ARCHIVED']), name='document_status')]
        indexes = [models.Index(fields=['organization', 'folder', 'status', '-updated_at'])]


class DocumentVersion(Base):
    """One uploaded file of a document. Content is kept in the database (size-capped) with its SHA-256."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name='versions')
    number = models.PositiveIntegerField()
    filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    content = models.BinaryField()
    note = models.CharField(max_length=500, blank=True)
    uploaded_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    upload_key = models.CharField(max_length=100)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['document', 'number'], name='document_version_number'),
                       models.UniqueConstraint(fields=['organization', 'upload_key'], name='document_version_upload_key')]


class DocumentLink(Base):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name='links')
    kind = models.CharField(max_length=20)
    object_id = models.UUIDField()
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=DOCUMENT_LINK_KINDS), name='document_link_kind'),
                       models.UniqueConstraint(fields=['document', 'kind', 'object_id'], name='document_link_once')]
        indexes = [models.Index(fields=['organization', 'kind', 'object_id'])]


class PriorityRule(Base):
    """No-code priority matrix (ADR-030): impact x urgency -> priority per process. Missing cells use impact+urgency-1."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    process = models.CharField(max_length=20)
    impact = models.PositiveSmallIntegerField()
    urgency = models.PositiveSmallIntegerField()
    priority = models.PositiveSmallIntegerField()
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(process__in=['INCIDENT', 'SERVICE_REQUEST']), name='priority_rule_process'),
                       models.CheckConstraint(condition=Q(impact__range=(1, 3), urgency__range=(1, 3), priority__range=(1, 5)), name='priority_rule_ranges'),
                       models.UniqueConstraint(fields=['organization', 'process', 'impact', 'urgency'], condition=Q(tenant__isnull=True), name='priority_rule_cell'),
                       models.UniqueConstraint(fields=['tenant', 'process', 'impact', 'urgency'], condition=Q(tenant__isnull=False), name='priority_rule_cell_own')]


class TransferRoute(Base):
    """Allowed stages of one action of a process (ADR-030, ADR-063). target_key is a transfer target (INCIDENT, CHANGE,
    PROBLEM) or another stage action (ASSIGN, KB_SEARCH, KB_REGISTER, BROADCAST; see stage_actions.SPEC)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    source_key = models.CharField(max_length=20)
    target_key = models.CharField(max_length=20)
    active = models.BooleanField(default=True)
    from_statuses = models.JSONField(default=list)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'source_key', 'target_key'], name='transfer_route_once')]


class RecordDecision(Base):
    """Y/N decision on a record whether an occasional action applies (장애 전파 여부, 장애·변경·문제 이관 여부; ADR-063)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    action = models.CharField(max_length=20)
    value = models.BooleanField()
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object_key', 'object_id', 'action'], name='record_decision_once')]


class ProxyRegistration(Base):
    """A service request an agent registered for somebody else (대리 등록, ADR-070); the requester is on the ticket."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='proxy_registration')
    registered_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')


class RecordReturn(Base):
    """A record sent back to an earlier stage (승인 반려·접수 반려, ADR-070). It stays open while the record waits in that stage."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    kind = models.CharField(max_length=10)
    from_status = models.CharField(max_length=30)
    to_status = models.CharField(max_length=30)
    reason = models.TextField()
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    replaced = models.JSONField(default=dict)  # registered values that [다시 등록] corrected
    ended_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=['APPROVAL', 'RECEIVE']), name='record_return_kind'),
                       models.UniqueConstraint(fields=['object_key', 'object_id'], condition=Q(ended_at__isnull=True), name='record_return_open_once')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id'], name='record_return_object')]


class RecordHold(Base):
    """A pause of the processing stage (보류, ADR-070): coded reason, planned resume date and whether the target clock stops."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    reason_code = models.CharField(max_length=20)
    note = models.TextField(blank=True)
    resume_on = models.DateField()
    stops_clock = models.BooleanField()
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    ended_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object_key', 'object_id'], condition=Q(ended_at__isnull=True), name='record_hold_open_once')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id'], name='record_hold_object')]


class KnowledgeLink(Base):
    """A knowledge article a worker linked to a record ("이 건에 연결", ADR-063)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    article = models.ForeignKey(KnowledgeArticle, on_delete=models.PROTECT, related_name='links')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object_key', 'object_id', 'article'], name='knowledge_link_once')]


class DecisionTable(Base):
    """Generic decision table (ADR-036): ordered rows of condition -> outputs, first match wins.
    One active table per organization, object and purpose replaces the fixed rule for that purpose."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=60)
    purpose = models.CharField(max_length=20)  # PRIORITY | ASSIGNMENT | TRANSFER
    rows = models.JSONField(default=list)  # [{label, when: condition or null, then: {...}, active}]
    state = models.JSONField(default=dict)  # round-robin cursors by row index
    active = models.BooleanField(default=False)
    description = models.CharField(max_length=500, blank=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='decision_table_code'),
                       models.UniqueConstraint(fields=['organization', 'object_key', 'purpose'], condition=Q(active=True), name='decision_table_one_active'),
                       models.CheckConstraint(condition=Q(purpose__in=['PRIORITY', 'ASSIGNMENT', 'TRANSFER']), name='decision_table_purpose')]


class ScheduledJob(Base):
    """Platform-wide schedule of one code-registered background job (ADR-037). Not organization scoped:
    each job processes the due work of every organization, so only platform operators change it."""
    code = models.CharField(max_length=40, unique=True)
    active = models.BooleanField(default=True)
    interval_seconds = models.PositiveIntegerField()
    next_run_at = models.DateTimeField(null=True)
    run_requested = models.BooleanField(default=False)  # "run now": the next worker cycle runs it, even when switched off
    lease_owner = models.CharField(max_length=120, blank=True)
    lease_until = models.DateTimeField(null=True)
    last_started_at = models.DateTimeField(null=True)
    last_finished_at = models.DateTimeField(null=True)
    last_success_at = models.DateTimeField(null=True)
    last_status = models.CharField(max_length=10, blank=True)  # OK | ERROR
    last_count = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)
    updated_by = models.CharField(max_length=150, blank=True)  # username of the platform operator
    row_version = models.PositiveIntegerField(default=1)


class ScheduledJobRun(Base):
    """History of job runs that did work, failed, or were started by hand (idle runs are not kept)."""
    job = models.ForeignKey(ScheduledJob, on_delete=models.CASCADE, related_name='runs')
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    status = models.CharField(max_length=10)
    count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    worker = models.CharField(max_length=120)
    trigger = models.CharField(max_length=10)  # SCHEDULE | MANUAL
    class Meta:
        indexes = [models.Index(fields=['job', '-started_at'])]


class WorkerHeartbeat(Base):
    worker = models.CharField(max_length=120, unique=True)
    host = models.CharField(max_length=200)
    pid = models.PositiveIntegerField()
    started_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()


class ObjectStructure(Base):
    """Message shape of one business object for integrations (ADR-038): which attributes and relationship
    fields leave the system. Only listed fields are sent, read with the integration's run-as person's rights."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    object_key = models.CharField(max_length=60)
    fields = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='object_structure_code')]


class PublishChannel(Base):
    """Publishes an object structure to a published outbound integration when the object changes (ADR-038)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    structure = models.ForeignKey(ObjectStructure, on_delete=models.PROTECT, related_name='channels')
    integration = models.ForeignKey(IntegrationDefinition, on_delete=models.PROTECT, related_name='+')
    actions = models.JSONField(default=list)  # audit action codes; empty = every recorded change of the object
    condition = models.JSONField(null=True)
    active = models.BooleanField(default=False)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='publish_channel_code')]


class PublishMessage(Base):
    """One decision of a channel about one recorded change: queued as an integration job, or skipped with a reason."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    channel = models.ForeignKey(PublishChannel, on_delete=models.PROTECT, related_name='messages')
    event_id = models.UUIDField()  # OutboxEvent id
    action = models.CharField(max_length=80)
    object_key = models.CharField(max_length=60)
    object_id = models.UUIDField()
    status = models.CharField(max_length=10)  # QUEUED | SKIPPED
    reason = models.CharField(max_length=200, blank=True)
    job = models.ForeignKey(IntegrationJob, null=True, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel', 'event_id'], name='publish_message_once')]
        indexes = [models.Index(fields=['channel', '-created_at'])]


INBOUND_KINDS = ('API_CLIENT', 'INTAKE', 'DISCOVERY', 'PIPELINE', 'GROUPWARE', 'CHATOPS', 'VULN_FEED')


class ExternalSystem(Base):
    """An external system that calls studio (ADR-039): one switch and one source-network allowlist for every
    machine entry point bound to it (API clients, intake channels, discovery collectors, pipeline and groupware
    callbacks). Endpoint credentials stay on each endpoint."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True)
    allowed_networks = models.JSONField(default=list)  # CIDR strings; empty = any source
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='external_system_code')]


class ExternalSystemEndpoint(Base):
    """Binds one machine entry point to an external system. An endpoint belongs to at most one system."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    system = models.ForeignKey(ExternalSystem, on_delete=models.PROTECT, related_name='endpoints')
    kind = models.CharField(max_length=12)
    endpoint_id = models.UUIDField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['kind', 'endpoint_id'], name='external_endpoint_once'),
                       models.CheckConstraint(condition=Q(kind__in=INBOUND_KINDS), name='external_endpoint_kind')]


class InboundCall(Base):
    """One call to a bound entry point: HTTP status and error code only (never the body or credentials)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    system = models.ForeignKey(ExternalSystem, on_delete=models.PROTECT, related_name='calls')
    kind = models.CharField(max_length=12)
    endpoint_id = models.UUIDField()
    status = models.PositiveSmallIntegerField()
    error_code = models.CharField(max_length=40, blank=True)
    source_ip = models.CharField(max_length=45, blank=True)
    class Meta:
        indexes = [models.Index(fields=['system', '-created_at']), models.Index(fields=['created_at'])]


class StartCenter(Base):
    """A role-based home page (ADR-040): ordered portlets shown as a tab on '/' to people holding one of the roles."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    roles = models.JSONField(default=list)  # built-in role codes, custom role ids, or EVERYONE
    priority = models.PositiveSmallIntegerField(default=100)  # lower first
    portlets = models.JSONField(default=list)
    area = models.CharField(max_length=10, null=True, blank=True)  # HOME (None) or a system page (ADR-060)
    actions = models.JSONField(default=list, null=True, blank=True)  # header buttons (ADR-060)
    active = models.BooleanField(default=False)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='start_center_code')]


class MenuLayout(Base):
    """An organization's own arrangement of one area's left menu (ADR-062); groups None means the shipped default."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    area = models.CharField(max_length=10)
    groups = models.JSONField(null=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'area'], name='menu_layout_area')]


class InstalledPackage(Base):
    """A standard configuration package installed in an organization (ADR-042).

    baseline is the package's component list as last installed: comparing it with the shipped version and with
    the organization's current configuration tells a vendor change from a local customization (three-way compare).
    """
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    version = models.CharField(max_length=20)
    baseline = models.JSONField(default=list)
    installed_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    installed_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='installed_package_code')]


RECOMMENDATION_KINDS = ['SIMILAR', 'KNOWLEDGE', 'ASSIGNEE', 'CATEGORY', 'GROUP', 'DRAFT']
RECOMMENDATION_OUTCOMES = ['ADOPTED', 'DISMISSED']


class RecommendationFeedback(Base):
    """What a worker did with one recommendation on an incident or service request (ADR-051).

    Recommendations themselves are computed when the record is opened and are not stored; a row is written only
    when someone adopts or dismisses one, with the score and the reasons shown at that moment, so adoption rates
    and the basis of each choice can be audited later. Rows are never changed.
    """
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='recommendation_feedback')
    kind = models.CharField(max_length=10)
    target_id = models.CharField(max_length=64)
    target_label = models.CharField(max_length=300)
    outcome = models.CharField(max_length=10)
    score = models.PositiveSmallIntegerField(default=0)
    reasons = models.JSONField(default=list)
    note = models.CharField(max_length=500, blank=True)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=RECOMMENDATION_KINDS), name='recommendation_kind'),
                       models.CheckConstraint(condition=Q(outcome__in=RECOMMENDATION_OUTCOMES), name='recommendation_outcome')]
        indexes = [models.Index(fields=['organization', 'ticket', 'kind']), models.Index(fields=['organization', 'created_at'])]


CHATOPS_KINDS = ['SLACK', 'TEAMS']


class ChatOpsConnector(Base):
    """Two-way messenger link of an organization (COL-01, ADR-052): where Slack slash commands or a Teams outgoing
    webhook post, and the sealed secret that signs them (Slack signing secret, Teams security token)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    kind = models.CharField(max_length=10)
    name = models.CharField(max_length=100)
    encrypted_secret = models.TextField()
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'kind'], name='chatops_connector_kind'),
                       models.CheckConstraint(condition=Q(kind__in=CHATOPS_KINDS), name='chatops_kind')]


class ChatLinkCode(Base):
    """A one-time code a person creates in studio and types in the messenger to link their messenger account."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    code_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)


class ChatAccountLink(Base):
    """A messenger account linked to a person. Commands from that account run as the person, with their rights."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    connector = models.ForeignKey(ChatOpsConnector, on_delete=models.PROTECT, related_name='links')
    external_user = models.CharField(max_length=200)
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    active = models.BooleanField(default=True)
    revoked_at = models.DateTimeField(null=True)
    revoked_reason = models.CharField(max_length=40, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['connector', 'external_user'], condition=Q(active=True), name='chat_link_active_user')]
        indexes = [models.Index(fields=['organization', 'person'])]


class ChatEvent(Base):
    """One received messenger command. The unique event id makes a re-delivered event a no-op."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    connector = models.ForeignKey(ChatOpsConnector, on_delete=models.PROTECT, related_name='events')
    event_id = models.CharField(max_length=200)
    external_user = models.CharField(max_length=200)
    person = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    command = models.CharField(max_length=20)
    status = models.CharField(max_length=10)
    error_code = models.CharField(max_length=40, blank=True)
    reply = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['connector', 'event_id'], name='chat_event_once')]
        indexes = [models.Index(fields=['organization', 'created_at'])]


VULN_SEVERITIES = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW']
VULN_FEED_FORMATS = ['NORMALIZED', 'TRIVY']


class VulnFeed(Base):
    """A vulnerability scanner that pushes findings (SEC-01, ADR-053), authenticated by its own bearer token.
    Findings become records of the vulnerability remediation app (standard package VULN_REMEDIATION_APP)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    format = models.CharField(max_length=12, default='NORMALIZED')
    run_as = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    owner = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    due_days = models.JSONField(default=dict)
    min_severity = models.CharField(max_length=10, default='LOW')
    token_hash = models.CharField(max_length=64, blank=True)
    issued = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='vuln_feed_code'),
                       models.CheckConstraint(condition=Q(format__in=VULN_FEED_FORMATS), name='vuln_feed_format'),
                       models.CheckConstraint(condition=Q(min_severity__in=VULN_SEVERITIES), name='vuln_feed_min_severity')]


class VulnFinding(Base):
    """One vulnerability on one target, deduplicated across scans. `record_id` is the remediation record it opened."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    feed = models.ForeignKey(VulnFeed, on_delete=models.PROTECT, related_name='findings')
    dedupe_key = models.CharField(max_length=64)
    vuln_id = models.CharField(max_length=200)
    cve = models.CharField(max_length=30, blank=True)
    title = models.CharField(max_length=200)
    severity = models.CharField(max_length=10)
    host = models.CharField(max_length=200, blank=True)
    asset = models.ForeignKey(Asset, null=True, on_delete=models.PROTECT, related_name='+')
    ci = models.ForeignKey(ConfigurationItem, null=True, on_delete=models.PROTECT, related_name='+')
    record_id = models.UUIDField(null=True)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    occurrences = models.PositiveIntegerField(default=1)
    reopened = models.PositiveIntegerField(default=0)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'dedupe_key'], name='vuln_finding_once'),
                       models.CheckConstraint(condition=Q(severity__in=VULN_SEVERITIES), name='vuln_finding_severity')]
        indexes = [models.Index(fields=['organization', 'feed', '-last_seen'])]


POLICY_STATUSES = ['DRAFT', 'REVIEW', 'APPROVED', 'APPLIED', 'PAST', 'REJECTED', 'CANCELLED', 'FAILED']


class PolicyValue(Base):
    """One version of an operating policy of an organization (ADR-071). Policies are registered in policies.POLICIES; a
    version that was applied is never edited or deleted, so the value a record started with can always be found."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common value
    key = models.CharField(max_length=60)
    version = models.PositiveIntegerField()
    values = models.JSONField()
    status = models.CharField(max_length=10, default='DRAFT')
    reason = models.CharField(max_length=500)
    starts_at = models.DateTimeField(null=True)
    reverts_to = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    impact = models.JSONField(default=dict)
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True)
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    applied_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=300, blank=True, default='')
    exception = models.ForeignKey('StandardException', null=True, on_delete=models.PROTECT, related_name='applied_values')  # what allows a value outside the range (ADR-101)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'key', 'version'], condition=Q(tenant__isnull=True), name='policy_value_version'),
                       models.UniqueConstraint(fields=['tenant', 'key', 'version'], condition=Q(tenant__isnull=False), name='policy_value_version_own'),
                       models.UniqueConstraint(fields=['organization', 'key'], condition=Q(tenant__isnull=True) & Q(status='APPLIED'), name='policy_value_applied_once'),
                       models.UniqueConstraint(fields=['tenant', 'key'], condition=Q(tenant__isnull=False) & Q(status='APPLIED'), name='policy_value_applied_once_own'),
                       models.UniqueConstraint(fields=['organization', 'key'], condition=Q(tenant__isnull=True) & Q(status__in=['DRAFT', 'REVIEW', 'APPROVED']), name='policy_value_open_once'),
                       models.UniqueConstraint(fields=['tenant', 'key'], condition=Q(tenant__isnull=False) & Q(status__in=['DRAFT', 'REVIEW', 'APPROVED']), name='policy_value_open_once_own'),
                       models.CheckConstraint(condition=Q(status__in=POLICY_STATUSES), name='policy_value_status'),
                       models.CheckConstraint(condition=~Q(status__in=['APPLIED', 'PAST']) | Q(applied_at__isnull=False), name='policy_value_applied_at')]
        indexes = [models.Index(fields=['starts_at'], condition=Q(status='APPROVED'), name='policy_value_due')]


# --- Common procedures of the process standard (ADR-072) ---

class RecordDuplicate(Base):
    """중복 종료: this ticket was closed because `original` already covers the same content; its requester hears the result of the original."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name='duplicate')
    original = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='duplicates')
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    told_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(ticket=models.F('original')), name='record_duplicate_not_self')]


class ReworkCause(Base):
    """Why a ticket came back again (되풀이되는 재처리): written by the group manager for the n-th time."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='rework_causes')
    times = models.PositiveSmallIntegerField()
    cause = models.TextField()
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['ticket', 'times'], name='rework_cause_once')]


class RecordCorrection(Base):
    """관리자 교정: a system administrator asks to correct a wrong step, closing kind or assignee, and another manager decides."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    item = models.CharField(max_length=10)
    before = models.JSONField()
    after = models.JSONField()
    reason = models.TextField()
    requested_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    status = models.CharField(max_length=10, default='REVIEW')
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True)
    decision_reason = models.TextField(blank=True, default='')
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(item__in=['STAGE', 'CLOSE_KIND', 'ASSIGNEE']), name='record_correction_item'),
                       models.CheckConstraint(condition=Q(status__in=['REVIEW', 'APPROVED', 'REJECTED']), name='record_correction_status'),
                       models.CheckConstraint(condition=Q(decided_by__isnull=True) | ~Q(decided_by=models.F('requested_by')), name='record_correction_two_people'),
                       models.UniqueConstraint(fields=['object_key', 'object_id'], condition=Q(status='REVIEW'), name='record_correction_open_once')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id'], name='record_correction_object')]


class RetentionHold(Base):
    """보존 지정 (ADR-078): a record kept beyond its retention period, for a lawsuit or an audit."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    number = models.CharField(max_length=40)
    reason = models.TextField()
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    released_at = models.DateTimeField(null=True)
    released_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    release_reason = models.TextField(blank=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object_key', 'object_id'], condition=Q(released_at__isnull=True), name='retention_hold_once')]


DESTRUCTION_STATUSES = ['LISTED', 'CONFIRMED', 'DONE', 'CANCELLED']
DESTRUCTION_ITEM_STATUSES = ['PENDING', 'RUNNING', 'DONE', 'KEPT']


class DestructionBatch(Base):
    """파기 목록 of a month (ADR-078): two people confirm it, and it is carried out when the waiting time is over."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the default customer
    month = models.DateField()  # first day
    status = models.CharField(max_length=10, default='LISTED')
    before = models.DateTimeField()  # records that ended before this moment
    logs_before = models.DateTimeField()
    logs_listed = models.PositiveIntegerField(default=0)
    logs_done = models.PositiveIntegerField(default=0)
    logs_running = models.BooleanField(default=False)  # true only inside the transaction that deletes the access logs
    grace_days = models.PositiveSmallIntegerField()
    first_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    first_at = models.DateTimeField(null=True)
    second_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    second_at = models.DateTimeField(null=True)
    run_after = models.DateTimeField(null=True)
    done_at = models.DateTimeField(null=True)
    cancel_reason = models.TextField(blank=True)
    error = models.CharField(max_length=300, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'tenant', 'month'], name='destruction_batch_month'),
                       models.CheckConstraint(condition=Q(status__in=DESTRUCTION_STATUSES), name='destruction_batch_status'),
                       models.CheckConstraint(condition=Q(second_by__isnull=True) | Q(first_by__isnull=False) & ~Q(second_by=models.F('first_by')), name='destruction_batch_two_people'),
                       models.CheckConstraint(condition=Q(status__in=['LISTED', 'CANCELLED'], logs_running=False) | Q(second_by__isnull=False, run_after__isnull=False), name='destruction_batch_confirmed')]


class DestructionItem(Base):
    """One record of a 파기 목록. RUNNING exists only inside the transaction that erases it: the append-only tables accept
    the change while the database sees such a row (migration 0088)."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    batch = models.ForeignKey(DestructionBatch, on_delete=models.PROTECT, related_name='items')
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    number = models.CharField(max_length=40)
    ended_at = models.DateTimeField()
    status = models.CharField(max_length=10, default='PENDING')
    files = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=200, blank=True)
    done_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'object_key', 'object_id'], name='destruction_item_once'),
                       models.CheckConstraint(condition=Q(status__in=DESTRUCTION_ITEM_STATUSES), name='destruction_item_status')]
        indexes = [models.Index(fields=['object_key', 'object_id'], name='destruction_item_object')]


class DownloadLog(Base):
    """내려받기 기록 (ADR-078): who took a list or a report out of the product, when, how many rows and from where. Append-only."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    target = models.CharField(max_length=60)
    label = models.CharField(max_length=200)
    count = models.PositiveIntegerField()
    client_ip = models.GenericIPAddressField(null=True)
    class Meta:
        indexes = [models.Index(fields=['organization', '-created_at'], name='download_log_recent')]


class NumberCounter(Base):
    """The last number given for a kind of record in a year (ADR-079). One counter serves every organization, because a
    record number is unique in the whole installation."""
    prefix = models.CharField(max_length=10)
    year = models.PositiveSmallIntegerField(default=0)  # 0: the number has no year
    last = models.PositiveIntegerField(default=0)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['prefix', 'year'], name='number_counter_once')]


class LaunchCheck(Base):
    """운영 시작 전 확인 (ADR-092): an administrator confirmed a setting with this value, or the first record decided it."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    item = models.CharField(max_length=20)
    action = models.CharField(max_length=10)
    value = models.TextField(blank=True, default='')
    reason = models.TextField(blank=True, default='', db_default='')  # why a confirmation was taken back
    actor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')  # empty: automatic work
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(action__in=['CONFIRMED', 'REOPENED', 'STARTED']), name='launch_check_action'),
                       models.UniqueConstraint(fields=['organization', 'item'], condition=Q(action='STARTED'), name='launch_check_started_once')]
        indexes = [models.Index(fields=['organization', 'item', '-created_at'], name='launch_check_latest')]


APPROVAL_ROUND_STATES = ('OPEN', 'APPROVED', 'REJECTED', 'CANCELLED')
APPROVAL_SEAT_STATES = ('WAITING', 'ASKED', 'APPROVED', 'REJECTED', 'TOLD', 'DROPPED')


class ApprovalRound(Base):
    """One run of a record through an approval line (ADR-084): the published version and the people are fixed when it starts."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    object_key = models.CharField(max_length=20)
    object_id = models.UUIDField()
    status = models.CharField(max_length=20)  # the approval stage it belongs to
    version = models.ForeignKey(ProcessVersion, on_delete=models.PROTECT, related_name='+')
    asked_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    state = models.CharField(max_length=10, default='OPEN')
    closed_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['object_key', 'object_id'], condition=Q(state='OPEN'), name='approval_round_open_once'),
                       models.CheckConstraint(condition=Q(state__in=APPROVAL_ROUND_STATES), name='approval_round_state')]
        indexes = [models.Index(fields=['organization', 'object_key', 'object_id'], name='approval_round_object')]


class ApprovalSeat(Base):
    """One person of one step of a round. WAITING: the turn has not come; DROPPED: the step ended without this vote."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    round = models.ForeignKey(ApprovalRound, on_delete=models.PROTECT, related_name='seats')
    step = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=150)
    kind = models.CharField(max_length=10)
    mode = models.CharField(max_length=10)
    refuse = models.CharField(max_length=10)
    source = models.CharField(max_length=12)
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    state = models.CharField(max_length=10, default='WAITING')
    reason = models.TextField(blank=True)
    asked_at = models.DateTimeField(null=True)
    decided_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['round', 'step', 'person'], name='approval_seat_once'),
                       models.CheckConstraint(condition=Q(state__in=APPROVAL_SEAT_STATES), name='approval_seat_state')]
        indexes = [models.Index(fields=['person'], condition=Q(state='ASKED'), name='approval_seat_asked')]


class SettingChange(Base):
    """A settings command that waits for the approval of another person or for its start time (ADR-085). `rows` are the
    settings rows it changes, before and after; a change that was applied is never edited, only undone by another one."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: the common setting
    operation = models.CharField(max_length=40)
    target = models.CharField(max_length=200, blank=True, default='')
    subtarget = models.CharField(max_length=200, blank=True, default='')
    payload = models.JSONField(default=dict)
    title = models.CharField(max_length=200)
    rows = models.JSONField(default=list)
    lines = models.JSONField(default=list)
    impact = models.JSONField(default=dict)
    status = models.CharField(max_length=10, default='DRAFT')
    reason = models.CharField(max_length=500)
    starts_at = models.DateTimeField(null=True)
    reverts_to = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    decided_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True)
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    applied_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=300, blank=True, default='')
    row_version = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=POLICY_STATUSES), name='setting_change_status'),
                       models.CheckConstraint(condition=~Q(status__in=['REVIEW', 'APPLIED']) | Q(decided_by__isnull=True) | ~Q(decided_by=F('created_by')), name='setting_change_other_person')]
        indexes = [models.Index(fields=['organization', 'status', '-created_at'], name='setting_change_list'),
                   models.Index(fields=['starts_at'], condition=Q(status='APPROVED'), name='setting_change_due')]


EXCEPTION_STATUSES = ['DRAFT', 'REVIEW', 'APPROVED', 'APPLIED', 'EXTENDING', 'EXPIRED', 'CLOSED']
EXCEPTION_RESULTS = ['', 'RETURNED', 'REVISED', 'CANCELLED']


class StandardException(Base):
    """An approved deviation from the process standard, for a limited scope and time (표준 예외, ADR-101).

    DRAFT written; REVIEW asked for; APPROVED may be built or set; APPLIED in use; EXTENDING in use, a later end date is asked for;
    EXPIRED past its end date; CLOSED returned to the standard, taken over by it, or cancelled. What happened is in ExceptionLog."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    tenant = models.ForeignKey(Tenant, null=True, on_delete=models.PROTECT, related_name='+')  # empty: every customer
    number = models.CharField(max_length=40, unique=True)
    kind = models.CharField(max_length=3)
    grade = models.CharField(max_length=6)
    status = models.CharField(max_length=10, default='DRAFT')
    standards = models.JSONField(default=list)  # numbers of the standard it leaves
    standard_text = models.TextField()
    applied_text = models.TextField()
    reason = models.TextField()
    alternatives = models.TextField()
    risk = models.TextField()
    scope = models.CharField(max_length=500)
    environments = models.JSONField(default=list)
    starts_on = models.DateField()
    expires_on = models.DateField()
    urgent = models.BooleanField(default=False)
    change = models.ForeignKey(ChangeRequest, null=True, on_delete=models.PROTECT, related_name='+')
    references = models.CharField(max_length=200, blank=True, default='')
    test_result = models.CharField(max_length=500, blank=True, default='')
    policy_key = models.CharField(max_length=60, blank=True, default='')
    policy_values = models.JSONField(null=True)
    before_values = models.JSONField(null=True)
    covers = models.JSONField(default=list)  # deviations found by the automatic comparison
    extensions = models.PositiveSmallIntegerField(default=0)
    extension = models.JSONField(null=True)  # the later end date that is asked for
    created_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    responsible = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    submitted_at = models.DateTimeField(null=True)
    first_applied_at = models.DateTimeField(null=True)  # urgent: used before the approval
    applied_at = models.DateTimeField(null=True)
    closed_on = models.DateField(null=True)
    result = models.CharField(max_length=10, blank=True, default='')
    result_note = models.CharField(max_length=500, blank=True, default='')
    origin = models.JSONField(null=True)  # brought by a configuration package: where it was approved and by whom
    row_version = models.PositiveIntegerField(default=1)

    @property
    def title(self): return f"{', '.join(self.standards)} · {' '.join(self.applied_text.split())}"[:150]

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=EXCEPTION_STATUSES), name='std_exception_status'),
                       models.CheckConstraint(condition=Q(kind__in=['DEV', 'SET']), name='std_exception_kind'),
                       models.CheckConstraint(condition=Q(grade__in=['NORMAL', 'MAJOR']), name='std_exception_grade'),
                       models.CheckConstraint(condition=Q(result__in=EXCEPTION_RESULTS), name='std_exception_result'),
                       models.CheckConstraint(condition=Q(expires_on__gte=F('starts_on')), name='std_exception_dates')]
        indexes = [models.Index(fields=['organization', 'status', 'expires_on'], name='std_exception_due'),
                   models.Index(fields=['organization', 'policy_key'], name='std_exception_policy')]


class ExceptionLog(Base):
    """What was done to a standard exception, append-only."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    exception = models.ForeignKey(StandardException, on_delete=models.PROTECT, related_name='logs')
    action = models.CharField(max_length=20)
    actor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')  # empty: done by the scheduled job
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    note = models.TextField(blank=True, default='')
    class Meta:
        indexes = [models.Index(fields=['exception', 'created_at'], name='exception_log_order')]


class ExceptionDocument(Base):
    """A document that says why the standard was left: which one, its version and where in it."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    exception = models.ForeignKey(StandardException, on_delete=models.PROTECT, related_name='documents')
    kind = models.CharField(max_length=20)
    name = models.CharField(max_length=200)
    version = models.CharField(max_length=40, blank=True, default='')
    place = models.CharField(max_length=200)
    address = models.CharField(max_length=500)
    written_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='+')
    checked_by = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')
    checked_at = models.DateTimeField(null=True)
    row_version = models.PositiveIntegerField(default=1)


class EnvironmentChoice(Base):
    """운영 환경 선택 (ADR-102): the last row says which environment this installation is. An empty value: as the server setting says."""
    value = models.CharField(max_length=12, blank=True, default='')
    before = models.CharField(max_length=12, blank=True, default='')
    reason = models.CharField(max_length=500, blank=True, default='')
    actor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT, related_name='+')  # empty: written by the update
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(value__in=['', 'development', 'staging', 'production']), name='environment_choice_value')]
