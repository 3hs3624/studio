"""고객사 (Tenant, C-40, ADR-081): every record and every setting names the customer it belongs to.

An organization runs the installation for one or more customers. Each has a default customer, and as long as it is the
only one nothing on the screens differs and nothing is filtered. From the second customer on, a person sees and changes
only what belongs to the customers the person handles (Person.tenant and TenantMember).

The filter sits in the manager of every model, not in the screens: `Model.objects` leaves out the rows of the other
customers while a request of a person is being answered (SCOPE). A new screen, report or API is covered without doing
anything. Every model is in exactly one of these lists, and a test fails for a model that is in none:

  OWN      has a `tenant`; the value says where a new row takes it from
  SETTING  has a `tenant` that may be empty: a common value or common row, for every customer without one of its own
  THROUGH  belongs to the customer of the record it points to
  REACHED  read only through a record that has been checked already (it names the record by object_key and object_id)
  SHARED   roles, screens, workflows, stock and logs of the installation

People are shared too, but lists of people (담당자, 승인자, 수신자) hold only those who handle a customer in question.

A row without a customer in OWN counts as one of the default customer (rows written by the previous version while an
upgrade is running). Work without a person (worker, commands) sees everything; what it does for one customer runs
inside only().
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import models

SCOPE = ContextVar('tenant_scope', default=None)  # who is asking; None is system work
SOURCE = ContextVar('tenant_source', default=None)  # the customer of the record that new records are made from

OWN = {
    'Ticket': ['requested_by'], 'Problem': ['created_by'], 'ChangeRequest': ['problem', 'requested_by'], 'Release': ['owner'], 'ChangeWorkOrder': ['change', 'release', 'ticket'],
    'ConfigurationItem': ['asset'], 'Asset': [], 'KnowledgeArticle': ['revises', 'created_by'], 'SlaContract': ['previous', 'created_by'], 'Contract': [], 'Feedback': ['created_by'], 'Document': ['created_by'],
    'PurchaseRequisition': ['source_request', 'requester'], 'EntityRecord': ['junction_left', 'created_by'], 'ProcessRun': ['ticket', 'object', 'root_run', 'started_by'], 'RecordCorrection': ['object'],
    'RetentionHold': ['object'], 'DestructionBatch': [], 'CIBaseline': [], 'Entitlement': ['contract'], 'ReportRun': ['actor'],
}
SETTING = ['PolicyValue', 'PriorityRule', 'SLAPolicy', 'TimelinessPolicy', 'CabMember', 'ChangeFreeze', 'CatalogItem', 'ServiceNotice', 'IntakeChannel', 'DiscoverySource', 'SettingChange', 'StandardException']
THROUGH = {
    **dict.fromkeys(['Incident', 'TicketResource', 'Comment', 'StatusHistory', 'SLAInstance', 'ServiceRequest', 'RequestApproval', 'TimelinessTarget', 'IncidentBroadcast', 'SecurityIncident', 'MajorIncident', 'RequestPriority',
                     'RequestSurvey', 'ProxyRegistration', 'RecommendationFeedback', 'RecordDuplicate', 'ReworkCause', 'IntakeMessage'], 'ticket'),
    'DiscoveryCollector': 'source', 'SLAClockEvent': 'instance', 'SLAAlert': 'instance', 'ApprovalDecision': 'approval', 'TimelinessEvent': 'target', 'IncidentParent': 'parent', 'ProblemIncident': 'problem',
    'AssetCustody': 'asset', 'AssetHistory': 'asset', 'StockAsset': 'asset', 'AssetContractLink': 'asset', 'PurchaseDecision': 'requisition', 'PurchaseOrder': 'requisition', 'GoodsReceipt': 'order', 'SupplierReturn': 'order',
    'EntityRecordLink': 'source', 'ProcessTask': 'run', 'ProcessVote': 'task', 'ProcessArrival': 'run', 'ProcessEvent': 'run', 'ProcessAssignment': 'task', 'IntegrationDataLink': 'record', 'IntegrationDataRevision': 'record',
    'ChangeCI': 'change', 'ChangeApproval': 'change', 'ChangeCIUpdate': 'change', 'CIRelation': 'source', 'ReconciliationRun': 'source', 'CICheck': 'ci', 'SoftwareInstall': 'ci', 'LicenseAssignment': 'entitlement',
    'ContractRenewal': 'contract', 'WorkOrderPredecessor': 'work_order', 'PipelineRun': 'work_order', 'KnowledgeAudience': 'article', 'KnowledgeRating': 'article', 'KnowledgeLink': 'article',
    'SlaServiceNode': 'contract', 'SlaContractKpi': 'contract', 'SlaKpiResult': 'contract_kpi', 'SlaEvaluation': 'contract', 'SlaReport': 'evaluation', 'SlaImprovement': 'evaluation',
    'GroupwareApproval': ('ticket', 'change'), 'ReconciliationConflict': ('ci', 'source'), 'VulnFinding': ('ci', 'asset'), 'StockMovement': ('request', 'asset'),  # the first one that is filled in
    'DocumentVersion': 'document', 'DocumentLink': 'document', 'DestructionItem': 'batch', 'ExceptionLog': 'exception', 'ExceptionDocument': 'exception', 'CatalogVersion': 'item', 'CatalogAudience': 'catalog_version',
}
REACHED = ['ChangeHistory', 'RecordComment', 'WorkAssignment', 'RecordReturn', 'RecordHold', 'RecordDecision', 'ApprovalRound', 'ApprovalSeat', 'RecordStatusDetail', 'ObjectExtension', 'ObjectAttributeIndex', 'EscalationLog', 'PublishMessage', 'ProcessLink', 'IntegrationJob', 'IntegrationEvent', 'AuditEvent', 'OutboxEvent', 'Notification', 'NotificationDelivery']

SHARED = [
    'Organization', 'Tenant', 'TenantMember', 'Group', 'Membership', 'RoleGrant', 'IdempotencyRecord', 'BusinessCalendar', 'Supplier', 'Stockroom', 'StockItem', 'StockBalance',
    'SecurityEvent', 'PluginBinding', 'PluginRun', 'EntityDefinition', 'EntitySchemaVersion', 'CommonCodeGroup', 'CommonCodeItem', 'NumberSequence', 'NumberIssue', 'PluginFailure',
    'UserProfile', 'PrivacyAccessEvent', 'RoleDefinition', 'CustomRoleGrant', 'SecurityPolicy', 'CredentialState', 'PasswordHistory', 'LoginThrottle', 'LoginSession', 'DeliveryRecord',
    'DeliveryImport', 'Department', 'GroupDepartment', 'ScopedRoleGrant', 'RoleMenuPolicy', 'ProcessDefinition', 'ProcessReview', 'ProcessVersion', 'ProcessRetirement', 'ProcessBinding',
    'RoleDataPolicy', 'TimelinessReport', 'IntegrationNetworkPolicy', 'IntegrationCredential', 'IntegrationDefinition', 'IntegrationVersion', 'IntegrationClient', 'NotificationChannel',
    'IdentityProvider', 'ExternalIdentity', 'ObjectAttribute', 'ObjectScreen', 'ObjectProcessBinding', 'ConditionDefinition', 'CommTemplate', 'ActionDefinition', 'Escalation', 'Delegation',
    'ObjectSignature', 'DataRestriction', 'ObjectList', 'ObjectRelationship', 'ObjectImport', 'PreApprovedChange', 'CIReview', 'StockCount', 'StockCountLine', 'SoftwareProduct',
    'SoftwareRule', 'ReportDefinition', 'HRLink', 'HRSyncRun', 'MetaObject', 'MetaDomain', 'MetaDomainValue', 'MetaAttribute', 'MetaRelationship', 'MetaCatalogState', 'SystemProperty',
    'ConfigApplyRun', 'MetaStatusTransition', 'MetaStage', 'MetaStageAction', 'MetaApp', 'PackageReview', 'PackageRelease', 'ProcessVariant', 'WorkTemplate', 'CatalogProposal',
    'SlaKpiDefinition', 'AssignmentRule', 'CiTypeAttribute', 'GroupwareConnector', 'PipelineConnector', 'DocumentFolder', 'TransferRoute', 'DecisionTable', 'ScheduledJob', 'ScheduledJobRun',
    'WorkerHeartbeat', 'ObjectStructure', 'PublishChannel', 'ExternalSystem', 'ExternalSystemEndpoint', 'InboundCall', 'StartCenter', 'MenuLayout', 'InstalledPackage', 'ChatOpsConnector',
    'ChatLinkCode', 'ChatAccountLink', 'ChatEvent', 'VulnFeed', 'DownloadLog', 'NumberCounter', 'LaunchCheck', 'EnvironmentChoice', 'AdminAccess',
]


class Scope:
    """The customers one person handles, looked up once per request. `ids` is None while there is only one customer."""
    def __init__(self, person, picked=None, given=None):
        self.person, self.picked, self._given = person, picked, given

    def _load(self):
        if hasattr(self, '_ids'): return
        from .models import Tenant, TenantMember
        self._ids, self.default, self.handled = None, None, []
        if self._given is not None:
            self._ids = frozenset(self._given)
            self.default = Tenant.objects.filter(id__in=self._ids, is_default=True).values_list('id', flat=True).first()
            return
        rows = list(Tenant.objects.filter(organization_id=self.person.organization_id).order_by('-is_default', 'name'))
        self.many = len(rows) > 1
        if not self.many: return
        default = next((t.id for t in rows if t.is_default), None)
        mine = {self.person.tenant_id or default, *TenantMember.objects.filter(person=self.person).values_list('tenant_id', flat=True)}
        self.handled = [t for t in rows if t.id in mine and t.active]
        if self.picked and str(self.picked) not in {str(t.id) for t in self.handled}: self.picked = None
        self._ids = frozenset([next(t.id for t in self.handled if str(t.id) == str(self.picked))]) if self.picked else frozenset(t.id for t in self.handled)
        self.default = default if default in self._ids else None

    @property
    def ids(self):
        self._load()
        return self._ids

    @property
    def tenants(self):
        """The customers to choose from; empty while there is only one."""
        self._load()
        return self.handled

    @property
    def includes_default(self):
        self._load()
        return self.default is not None


@contextmanager
def _set(var, value):
    token = var.set(value)
    try: yield value
    finally: var.reset(token)


def acting(person, picked=None):
    """What runs inside sees what this person sees."""
    return _set(SCOPE, Scope(person, picked))


def only(tenant):
    """Work for one customer, whoever asked for it: its reports, its retention periods, its channel. None changes nothing."""
    return _set(SCOPE, Scope(None, given=[getattr(tenant, 'id', tenant)]) if tenant else SCOPE.get())


def everything():
    """For counts and checks that must not miss the records of another customer. Nothing found here is shown."""
    return _set(SCOPE, None)


def made_from(record):
    """New records made inside belong to the customer of this one (이관, 전환)."""
    return _set(SOURCE, of(record))


def ids():
    scope = SCOPE.get()
    return scope.ids if scope else None


def current():
    """The one customer the request is about: the chosen one, or the only one the person handles. None: several."""
    found = ids()
    return next(iter(found)) if found and len(found) == 1 else None


def choices():
    scope = SCOPE.get()
    return scope.tenants if scope and scope.person else []


def picked():
    scope = SCOPE.get()
    return str(scope.picked) if scope and scope.ids and scope.picked else ''


def default_id(organization_id):
    from .models import Tenant
    return Tenant.objects.filter(organization_id=organization_id, is_default=True).values_list('id', flat=True).first()


def _parents(name): return THROUGH[name] if isinstance(THROUGH[name], tuple) else (THROUGH[name],)


def of(record):
    """The customer id of a record of any kind, through the record it belongs to where it has none of its own."""
    if record is None: return None
    name = type(record).__name__
    if name in THROUGH: return next((of(getattr(record, f)) for f in _parents(name) if getattr(record, f + '_id')), None)
    return getattr(record, 'tenant_id', None) or (default_id(record.organization_id) if name in OWN or name == 'Person' else None)


def name_of(record):
    """For screens and lists: empty while there is only one customer."""
    from .models import Tenant
    if not several(record.organization_id): return ''
    return Tenant.objects.filter(id=of(record)).values_list('name', flat=True).first() or ''


def several(organization_id):
    scope = SCOPE.get()
    if scope and scope.person and scope.person.organization_id == organization_id:
        scope._load()
        return scope.many
    from .models import Tenant
    return Tenant.objects.filter(organization_id=organization_id, is_default=False).exists()


def handles(person, tenant_id): return bool(handling([person], tenant_id))


def covers(person, other):
    """Whether a person handles every customer that `other` handles: may read what was gathered with the eyes of `other`."""
    if person.id == other.id or not several(other.organization_id): return True
    return handled_ids(other) <= handled_ids(person)


def handled_ids(person):
    from .models import Tenant, TenantMember
    mine = {person.tenant_id or default_id(person.organization_id), *TenantMember.objects.filter(person=person).values_list('tenant_id', flat=True)}
    return set(Tenant.objects.filter(id__in=mine, active=True).values_list('id', flat=True))


def members(rows, record):
    """Members of a work group who may be put in charge of a record."""
    from .models import TenantMember
    tenant_id = of(record) if several(record.organization_id) else None
    if not tenant_id: return rows
    q = models.Q(person__tenant_id=tenant_id) | models.Q(person_id__in=TenantMember.objects.filter(tenant_id=tenant_id).values('person_id'))
    return rows.filter(q | models.Q(person__tenant_id__isnull=True) if tenant_id == default_id(record.organization_id) else q)


def handling(people, tenant_id):
    """Those of a list of people who may see the records of a customer, whatever they have chosen on the screen."""
    from .models import Tenant, TenantMember
    people = [x for x in people if x]
    if not tenant_id: return people
    found = Tenant.objects.filter(id=tenant_id, active=True).first()
    if not found: return []
    members = set(TenantMember.objects.filter(tenant_id=tenant_id, person__in=people).values_list('person_id', flat=True))
    return [x for x in people if x.id in members or x.tenant_id == tenant_id or not x.tenant_id and found.is_default]


def handlers(people, record):
    """Those of a list of people who may see a record: nobody hears of a customer they do not handle."""
    if not several(record.organization_id): return [x for x in people if x]
    return handling(people, of(record))


# ---------------------------------------------------------------- the filter

def visible(model):
    """The condition on rows of a model for the present request, or None."""
    scope = SCOPE.get()
    name = model.__name__
    if scope is None or model._meta.abstract or name not in FILTERED or scope.ids is None: return None
    if name == 'Person':
        from .models import TenantMember
        q = models.Q(tenant_id__in=scope.ids) | models.Q(id__in=TenantMember.objects.filter(tenant_id__in=scope.ids).values('person_id'))
        if scope.person: q |= models.Q(id=scope.person.id)
        return q | models.Q(tenant_id__isnull=True) if scope.includes_default else q
    if name in THROUGH:
        found, empty = models.Q(pk__in=[]), models.Q()
        for field in _parents(name):
            found |= empty & models.Q(**{f'{field}__in': model._meta.get_field(field).related_model.objects.values('pk')})
            empty &= models.Q(**{f'{field}__isnull': True})
        return found | empty if scope.includes_default and model._meta.get_field(field).null else found
    q = models.Q(tenant_id__in=scope.ids)
    return q | models.Q(tenant_id__isnull=True) if name in SETTING or scope.includes_default else q


FILTERED = {*OWN, *SETTING, *THROUGH, 'Person'}


class TenantQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for obj in objs: fill(obj)
        return super().bulk_create(objs, *args, **kwargs)


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):
    def get_queryset(self):
        found, q = super().get_queryset(), visible(self.model)
        return found if q is None else found.filter(q)


def calendar(source):
    """The working calendar of the customer of a record or person, None when it has none of its own."""
    from .models import Organization, Tenant
    tenant_id = current() if isinstance(source, Organization) else of(source)
    found = Tenant.objects.filter(id=tenant_id, calendar__isnull=False).select_related('calendar').first() if tenant_id else None
    return found.calendar if found else None


def own(rows, tenant_id):
    """Settings: the rows of the customer when it has any, otherwise the common ones."""
    if tenant_id:
        found = rows.filter(tenant_id=tenant_id)
        if found.exists(): return found
    return rows.filter(tenant_id__isnull=True)


# ---------------------------------------------------------------- new and changed rows

def _derive(obj):
    from .models import Person
    chosen, source = current(), SOURCE.get()
    if source: return source
    for name in OWN[type(obj).__name__]:
        if name == 'object':
            if not obj.object_id or not obj.object_key: continue
            from .objects import OBJECTS
            known = OBJECTS.get(obj.object_key)
            parent = known['model']._base_manager.filter(id=obj.object_id).first() if known else None
            if known is None:
                from .models import EntityRecord
                parent = EntityRecord._base_manager.filter(id=obj.object_id).first()
        else: parent = getattr(obj, name, None)
        if parent is None: continue
        if isinstance(parent, Person):
            # someone who chose a customer works for that one; a requester registers for the own one
            scope = SCOPE.get()
            asking = scope.person if scope else None
            if chosen and (asking is None or asking.id == parent.id): return chosen
            return parent.tenant_id or default_id(obj.organization_id)
        return of(parent)
    return chosen or default_id(obj.organization_id)


def fill(obj):
    if type(obj).__name__ in SETTING and obj._state.adding and not obj.tenant_id: obj.tenant_id = current()  # made for the chosen customer
    if type(obj).__name__ not in OWN or not obj._state.adding: return
    if not obj.tenant_id: obj.tenant_id = _derive(obj)
    if not obj.tenant_id or not several(obj.organization_id): return
    from . import services as s
    from .models import Tenant
    if ids() is not None and obj.tenant_id not in ids(): s.fail('TENANT_NOT_CHOSEN', '이 자료의 고객사를 맡고 있지 않거나 화면 위에서 다른 고객사를 골랐습니다. 고객사를 다시 고른 뒤 등록하십시오.', 409)
    if not Tenant.objects.filter(id=obj.tenant_id, active=True).exists(): s.fail('TENANT_INACTIVE', '사용을 중지한 고객사입니다.', 409)


def check(obj):
    """Records of different customers are never joined, and nobody is put in charge of what they may not see."""
    name, scope = type(obj).__name__, SCOPE.get()
    if name in SETTING and not obj._state.adding and not obj.tenant_id and scope and scope.person and current():
        from . import services as s
        s.fail('COMMON_VALUE', '모든 고객사가 함께 쓰는 값입니다. 화면 위의 고객사를 "모든 고객사"로 바꾼 뒤 고치십시오.', 409)
    if name not in OWN and name not in THROUGH: return
    organization_id = getattr(obj, 'organization_id', None) or getattr(obj, _parents(name)[0]).organization_id
    if not several(organization_id): return
    from . import services as s
    mine = of(obj)
    if not mine: return
    for f in obj._meta.concrete_fields:
        if not f.is_relation or f.name in ('organization', 'tenant') or not getattr(obj, f.attname): continue
        target = f.related_model.__name__
        if target in OWN or target in THROUGH:
            if of(getattr(obj, f.name)) not in (None, mine): s.fail('TENANT_MIXED', '다른 고객사의 자료는 연결할 수 없습니다.', 409)
        elif f.name in ('assignee', 'approver', 'owner') and target == 'Person' and not handles(getattr(obj, f.name), mine) and _changed(obj, f):
            s.fail('NOT_HANDLED', '이 고객사를 맡지 않은 사람입니다. 고객사 관리에서 먼저 맡기십시오.', 409)


def _changed(obj, field):
    return obj._state.adding or type(obj)._base_manager.filter(pk=obj.pk).values_list(field.attname, flat=True).first() != getattr(obj, field.attname)


class Middleware:
    """Answers a request inside the scope of the person who sent it."""
    def __init__(self, get_response): self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated: return self.get_response(request)
        from .models import Person, Tenant
        person = Person.objects.filter(user=user).first()
        if not person: return self.get_response(request)
        chosen = request.session.get('tenant')
        code = request.headers.get('X-Tenant')
        if code:
            found = Tenant.objects.filter(organization_id=person.organization_id, code=code).first()
            if not found or not handles(person, found.id):
                from .api import error
                return error(request, 'NOT_FOUND', '고객사를 찾을 수 없습니다.', 404)
            chosen = str(found.id)
        from . import clock
        with acting(person, chosen):
            clock.activate(current())
            try: return self.get_response(request)
            finally: clock.activate(None)
