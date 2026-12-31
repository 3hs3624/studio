"""One transaction boundary for all supported business commands."""
import hashlib
import json
import uuid
from django.core import signing
from django.db import transaction
from django.db.models import Q
from .contacts import hides_contacts
from .models import (Organization, Person, Group, Membership, RoleGrant, Asset, ConfigurationItem,
                     Ticket, Incident, TicketResource, Comment, StatusHistory, AuditEvent,
                     OutboxEvent, IdempotencyRecord, ROLES)

class BusinessError(Exception):
    def __init__(self, code, message, status=422, details=None):
        self.code, self.message, self.status, self.details = code, message, status, details  # details: what a program needs to act on it

def fail(code='INVALID_INPUT', message='입력값을 확인하십시오.', status=422, details=None):
    raise BusinessError(code, message, status, details)

def current(expected, row, message):
    """The version a definition was read at. A new entry (0) under a code that is taken is a different mistake from a stale page."""
    if row and type(expected) is int and expected == 0:
        fail('DUPLICATE_CODE', '이미 등록된 항목입니다. 다른 코드를 쓰거나 목록에서 기존 항목을 수정하십시오.', 409)
    if type(expected) is not int or expected != (row.row_version if row else 0): fail('VERSION_CONFLICT', message, 409)

def actor_for(user):
    if not user.is_authenticated:
        fail('UNAUTHENTICATED', '로그인이 필요합니다.', 401)
    p = Person.objects.filter(user=user, active=True, organization__active=True, user__is_active=True).first()
    if not p:
        fail('FORBIDDEN', '활성 조직 계정이 필요합니다.', 403)
    return p

def roles(p):
    from .permissions import effective,ALIASES,BUILTIN
    from .access_graph import role_rows
    result={row['key'] for row in role_rows(p) if row['key'] in BUILTIN and row['key']!='EVERYONE'}
    result.update(ALIASES[key] for key in effective(p) if key in ALIASES)
    return result


def has_permission(p,key):
    from .permissions import allowed
    return allowed(p,key)

def manager(p):
    return 'SERVICE_MANAGER' in roles(p)

def can_console(p):
    from .permissions import allowed
    return allowed(p,'console.access')


def require_console(p):
    if not can_console(p):
        fail('FORBIDDEN', '개발자·솔루션 운영자·시스템 관리자 권한이 필요합니다.', 403)


def require_admin(p):
    from .permissions import require
    require(p,'iam.manage')

def group_ids(p):
    if 'AGENT' not in roles(p):return []
    from .access_graph import group_ids as inherited_groups
    return inherited_groups(p)


def in_group(p, obj):
    return Membership.objects.filter(organization_id=p.organization_id,group_id=obj.group_id,person=p).exists()


def receives_new(p):
    """접수 담당 (ADR-069): sees and receives the new incidents of their own groups; other members see them once dispatched."""
    return has_permission(p,'service.receive')


def staff(p, t):
    from .secret_incidents import cleared
    if not cleared(p,t): return False
    if manager(p) or ((t.status != 'NEW' or receives_new(p)) and t.group_id in group_ids(p)): return True
    from .delegations import standing_for
    return t.status != 'NEW' and t.assignee_id is not None and t.assignee_id in standing_for(p,'INCIDENT')  # delegation (대결)

def offered(p):
    """Incidents whose workflow has an open step for this person: a group may read what it is asked to receive."""
    from .models import ProcessAssignment
    return ProcessAssignment.objects.filter(person=p,task__status='OPEN',task__run__status__in=['ACTIVE','BLOCKED'],
                                            task__run__object_key='INCIDENT').values('task__run__object_id')

def ticket_query(p, queue=False):
    q = Ticket.objects.filter(organization=p.organization,type='INCIDENT').select_related('incident','requested_by__profile','group','assignee__profile','sla_instance')
    from .data_access import restrict
    q=restrict(p,'incidents',q,'requested_by','assignee_id')
    from .object_security import row_filter
    q=row_filter(p,'INCIDENT',q)
    if manager(p):
        return q if queue else q.filter(requested_by=p)
    from .delegations import standing_for
    permitted = (Q(group_id__in=group_ids(p)) | Q(assignee_id__in=standing_for(p,'INCIDENT'))) & ~Q(status='NEW')
    if receives_new(p): permitted |= Q(group_id__in=group_ids(p))
    if queue:
        return q.filter(permitted | Q(status='NEW',group_id__in=group_ids(p),id__in=offered(p)))
    return q.filter(requested_by=p)

def get_ticket(p, ident, lock=False):
    q = Ticket.objects.filter(organization=p.organization,type='INCIDENT')
    if lock:
        q = q.select_for_update(of=('self',))  # row filters may join other tables
        from .stages import engine_moves
        if engine_moves('INCIDENT',ident):  # the workflow moves the record for whoever completed its step
            return q.get(id=ident)
    from .data_access import restrict
    q=restrict(p,'incidents',q,'requested_by','assignee_id')
    from .object_security import row_filter
    q=row_filter(p,'INCIDENT',q)
    t = q.filter(id=ident).first()
    if not t or not (t.requested_by_id == p.id or staff(p, t) or not lock and t.group_id in group_ids(p) and offered(p).filter(task__run__object_id=t.id).exists()):
        fail('NOT_FOUND', '대상을 찾을 수 없습니다.', 404)
    return t

def check_fields(data, allowed, required=()):
    if not isinstance(data, dict) or set(data)-set(allowed) or set(required)-set(data):
        given = set(data) if isinstance(data, dict) else set()
        parts = [f'{word}: {", ".join(sorted(map(str, keys))[:5])}' for word, keys in (('빠진 항목', set(required)-given), ('받지 않는 항목', given-set(allowed))) if keys]
        fail('INVALID_SCHEMA', '필수 항목과 허용된 필드를 확인하십시오.' + (f' ({" / ".join(parts)})' if parts else ''), 400)

def text(data, key, maximum=10000, required=True):
    value = data.get(key, '')
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        fail('INVALID_FIELD', f'{key} 입력값을 확인하십시오.')
    return value.strip()

def identifier(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        fail('INVALID_ID', '식별자가 올바르지 않습니다.')

def version(obj, data):
    value = data.get('expected_version')
    if type(value) is not int or value < 1:
        fail('INVALID_VERSION', 'expected_version은 양의 정수여야 합니다.')
    if obj.row_version != value:
        from .record_rules import who_changed
        fail('VERSION_CONFLICT', '최신 내용을 다시 확인하십시오.' + who_changed(obj), 409)

def bump(obj):
    obj.row_version += 1
    obj.save()

def resources_query(p, model):
    if model is Asset:
        from .assets import query
        return query(p)
    q = model.objects.filter(organization=p.organization)
    if model is ConfigurationItem:
        from .object_security import row_filter
        q=row_filter(p,'CI',q)
    return q if has_permission(p,'resource.read') else q.filter(portal_visible=True)

def resource_data(obj,p=None):
    if isinstance(obj,Asset):
        from .assets import data
        return data(obj,p)
    fields = ['id','asset_no','name','model','location'] if isinstance(obj, Asset) else ['id','ci_no','name','type','status']
    return {f: str(getattr(obj, f)) for f in fields}

def person_data(p):
    return {'id': str(p.id), 'display_name': p.display_name}

TRANSITIONS = {
    'START': (('NEW','ASSIGNED'),'IN_PROGRESS'), 'WAIT': (('IN_PROGRESS',),'PENDING'),
    'RESUME': (('PENDING',),'IN_PROGRESS'), 'RESOLVE': (('IN_PROGRESS',),'CLOSED'),
    # CLOSE only finishes a record an earlier version left in RESOLVED (ADR-064)
    'CLOSE': (('RESOLVED',),'CLOSED'), 'REOPEN': (('CLOSED',),'IN_PROGRESS'),
    # 접수 반려 goes back to the requester, who registers again or cancels (ADR-070)
    'RETURN': (('NEW','ASSIGNED'),'RETURNED'), 'RESUBMIT': (('RETURNED',),'NEW'), 'CANCEL': (('NEW','ASSIGNED','RETURNED'),'CANCELLED')}

def can_transition(p, t, action):
    expected = TRANSITIONS.get(action)
    if not expected or t.status not in expected[0]:
        return False
    from .statemachine import disabled
    if action in disabled(p.organization, 'INCIDENT'):
        return False
    from .stages import blocked, engine_moves
    if engine_moves('INCIDENT',t.id): return True
    if action in blocked(p,'INCIDENT',t): return False
    if action in ('CLOSE','REOPEN'):
        if not (t.requested_by_id == p.id or manager(p)): return False
        from .service_desk import reopenable
        return action=='CLOSE' or reopenable('INCIDENT',t)
    from .itsm_flow import acts_for, can_receive
    if action=='START': return staff(p,t) and can_receive(p,'INCIDENT',t)
    if action in ('RETURN','RESUBMIT','CANCEL'):
        from .process_marks import can_resubmit, can_return
        if action=='RESUBMIT': return can_resubmit(p,'INCIDENT',t)
        if action=='RETURN': return staff(p,t) and can_return(p,'INCIDENT',t)
        return t.requested_by_id==p.id or staff(p,t) and can_receive(p,'INCIDENT',t)
    return staff(p,t) and (acts_for(p, t) or manager(p))

@hides_contacts
def ticket_data(p, t, detail=True):
    from .sla import summary
    inc = t.incident
    d = {'id':str(t.id), 'number':t.number, 'title':t.title, 'status':t.status,
         'priority':f'P{inc.priority}', 'group':{'id':str(t.group_id),'name':t.group.name},
         'assignee':person_data(t.assignee) if t.assignee else None,
         'created_at':t.created_at.isoformat(), 'updated_at':t.updated_at.isoformat(), 'version':t.row_version,
         'sla':summary(t)}
    from .incident_rules import levels_pending
    if levels_pending('INCIDENT',t): d['levels_pending'] = True  # impact and urgency are settled by [접수]
    if not detail:
        return d
    links = []
    for link in t.resources.select_related('asset','ci'):
        obj, model = (link.asset,Asset) if link.asset_id else (link.ci,ConfigurationItem)
        if resources_query(p,model).filter(id=obj.id).exists():
            links.append({'link_id':str(link.id), 'resource_type':'ASSET' if link.asset_id else 'CI',
                          'resource_id':str(obj.id), 'name':obj.name})
    actions = [a for a in TRANSITIONS if can_transition(p,t,a)]
    from .itsm_flow import can_assign, can_take
    if can_assign(p,'INCIDENT',t) or can_take(p,'INCIDENT',t):
        actions.append('ASSIGN')
    d.update(description=t.description, impact=inc.impact, urgency=inc.urgency,
             requested_by=person_data(t.requested_by), resolution=inc.resolution or None,
             resources=links, allowed_actions=actions)
    if staff(p,t):
        d['pending_reason'] = inc.pending_reason
    from .process_marks import data as marks
    d.update(marks('INCIDENT',t))
    return d

def comment_data(c):
    return {'id':str(c.id),'body':c.body,'visibility':c.visibility,
            'author':person_data(c.author),'created_at':c.created_at.isoformat()}

def record(p, obj, action, request_id, before=None, after=None):
    event = AuditEvent.objects.create(organization=p.organization,actor=p,action=action,
                             entity_type=obj.__class__.__name__,entity_id=obj.id,
                             before_data=before or {},after_data=after or {},request_id=request_id)
    OutboxEvent.objects.create(organization=p.organization,event_type=action,entity_id=obj.id,
                               payload={'request_id':str(request_id),'entity_type':obj.__class__.__name__})
    return event

def history(p, t, old, reason=''):
    from .stage_actions import leaving
    leaving(t.type, t, old)  # required actions of the stage it leaves (ADR-063)
    StatusHistory.objects.create(organization=p.organization,ticket=t,actor=p,
                                 from_status=old,to_status=t.status,reason=reason)
    from .record_notices import ticket_moved
    ticket_moved(p,t,old,reason)

def attach(p, t, data):
    check_fields(data,['resource_type','resource_id'],['resource_type','resource_id'])
    kind = data['resource_type']
    if kind not in ('ASSET','CI'):
        fail('INVALID_RESOURCE', '자산 또는 CI를 선택하십시오.')
    model = Asset if kind == 'ASSET' else ConfigurationItem
    obj = resources_query(p,model).filter(id=identifier(data['resource_id'])).first()
    if not obj:
        fail('NOT_FOUND','대상을 찾을 수 없습니다.',404)
    kwargs = {'asset':obj} if kind=='ASSET' else {'ci':obj}
    if TicketResource.objects.filter(ticket=t,**kwargs).exists():
        fail('DUPLICATE_RESOURCE','이미 연결된 대상입니다.',409)
    return TicketResource.objects.create(organization=p.organization,ticket=t,**kwargs)

def authorize_command(p, operation, target):
    if operation.startswith(('sam_','rpt_','hr_')):
        from importlib import import_module
        import_module({'sam_':'desk.sam','rpt_':'desk.reports','hr_':'desk.hr_sync'}[operation[:operation.index('_')+1]]).authorize(p,operation,target);return
    if operation.startswith('gw_'):
        from .groupware import authorize as gw_authorize
        gw_authorize(p,operation,target);return
    if operation.startswith('pl_'):
        from .pipelines import authorize as pl_authorize
        pl_authorize(p,operation,target);return
    if operation.startswith('dc_'):
        from .discovery import authorize as dc_authorize
        dc_authorize(p,operation,target);return
    if operation.startswith('doc_'):
        from .documents import authorize as doc_authorize
        doc_authorize(p,operation,target);return
    if operation.startswith('ih_'):
        from .integration_health import authorize as ih_authorize
        ih_authorize(p,operation,target);return
    if operation.startswith('rule_'):
        from .itsm_rules import authorize as rule_authorize
        rule_authorize(p,operation,target);return
    if operation.startswith('dt_'):
        from .decision_tables import authorize as dt_authorize
        dt_authorize(p,operation,target);return
    if operation.startswith('sj_'):
        from .scheduler import authorize as sj_authorize
        sj_authorize(p,operation,target);return
    if operation.startswith('pub_'):
        from .publishing import authorize as pub_authorize
        pub_authorize(p,operation,target);return
    if operation.startswith('xs_'):
        from .inbound import authorize as xs_authorize
        xs_authorize(p,operation,target);return
    if operation.startswith('nav_'):
        from .menu_layout import authorize as nav_authorize
        nav_authorize(p,operation,target);return
    if operation.startswith('sc_'):
        from .start_centers import authorize as sc_authorize
        sc_authorize(p,operation,target);return
    if operation.startswith('rec_'):
        from .recommend import authorize as rec_authorize
        rec_authorize(p,operation,target);return
    if operation.startswith('cx_'):
        from .chatops import authorize as cx_authorize
        cx_authorize(p,operation,target);return
    if operation.startswith('vf_'):
        from .vuln_feeds import authorize as vf_authorize
        vf_authorize(p,operation,target);return
    if operation.startswith('in_'):
        from .intake import authorize as in_authorize
        in_authorize(p,operation,target);return
    if operation.startswith(('sd_','fb_')):
        from .service_desk import authorize as sd_authorize
        sd_authorize(p,operation,target);return
    if operation.startswith('slm_'):
        from .slm import authorize as slm_authorize
        slm_authorize(p,operation,target);return
    if operation.startswith(('kb_','brd_')):
        from .knowledge import authorize as kb_authorize
        kb_authorize(p,operation,target);return
    if operation.startswith('cmt_'):
        from .record_comments import authorize
        authorize(p,operation,target)
        return
    if operation.startswith(('wo_','vrt_')):
        from .change_work import authorize as work_authorize
        work_authorize(p,operation,target);return
    if operation.startswith('itsm_'):
        from .itsm_flow import authorize as itsm_authorize
        itsm_authorize(p,operation,target);return
    if operation.startswith('cmdb_'):
        from .cmdb import authorize as cmdb_authorize
        cmdb_authorize(p,operation,target);return
    if operation.startswith(('prb_','chg_','rel_')):
        from .change_control import authorize
        authorize(p,operation,target);return
    if operation.startswith('ntf_'):
        from .notification_delivery import authorize
        authorize(p,operation,target);return
    if operation.startswith('sso_'):
        from .sso import authorize
        authorize(p,operation,target);return
    if operation.startswith('int_'):
        from .integrations.service import authorize
        authorize(p,operation,target);return
    if operation.startswith('kpi_'):
        from .timeliness import authorize
        authorize(p,operation,target);return
    if operation.startswith('flow_'):
        from .process_engine import authorize
        authorize(p,operation,target);return
    if operation.startswith('obj_'):
        from .objects import authorize
        authorize(p,operation,target);return
    if operation.startswith('cond_'):
        from .conditions import authorize
        authorize(p,operation,target);return
    if operation.startswith('meta_'):
        from .metadata import authorize
        authorize(p,operation,target);return
    if operation == 'env_choose':
        from .environments import authorize
        authorize(p,operation,target);return
    if operation.startswith('launch_'):
        from .launch_checks import authorize
        authorize(p,operation,target);return
    if operation.startswith('cus_'):
        from .customers import authorize
        authorize(p,operation,target);return
    if operation.startswith('ret_'):
        from .retention import authorize
        authorize(p,operation,target);return
    if operation.startswith('notice_'):
        from .notices import authorize
        authorize(p,operation,target);return
    if operation.startswith('stc_'):
        from .setting_changes import authorize
        authorize(p,operation,target);return
    if operation.startswith('exc_'):
        from .standard_exceptions import authorize
        authorize(p,operation,target);return
    if operation.startswith('pol_'):
        from .policies import authorize
        authorize(p,operation,target);return
    if operation.startswith('pkg_'):
        from .packages import authorize
        authorize(p,operation,target);return
    if operation.startswith('app_'):
        from .applications import authorize
        authorize(p,operation,target);return
    if operation.startswith('auto_'):
        from .automation import authorize
        authorize(p,operation,target);return
    if operation.startswith('dlg_'):
        from .automation import delegation_authorize
        delegation_authorize(p,operation,target);return
    if operation=='own_contacts':
        from .phone_numbers import authorize_own
        authorize_own(p);return
    if operation.startswith('manage_'):
        from .identity_management import authorize
        authorize(p,operation,target)
        return
    if operation.startswith('code_'):
        from .common_codes import authorize
        authorize(p, operation, target)
        return
    if operation.startswith('entity_'):
        from .entity_service import authorize
        authorize(p, operation, target)
        return
    if operation.startswith('plugin_'):
        from .plugin_service import authorize
        authorize(p, operation, target)
        return
    if operation.startswith(('buy_','stock_')):
        from .procurement import authorize
        authorize(p,operation,target)
    elif operation.startswith('asset_'):
        from .assets import authorize
        authorize(p,operation,target)
    elif operation in ('catalog_publish','catalog_decide') or operation.startswith('req_'):
        from .catalog import authorize
        authorize(p,operation,target)
    elif operation in ('sla_calendar','sla_policy'):
        from .sla import require_manager
        require_manager(p)
    elif operation=='notification_read':
        from .sla import visible_notifications
        if not visible_notifications(p).filter(id=target).exists():
            fail('NOT_FOUND','알림을 찾을 수 없습니다.',404)
    elif operation=='notification_read_all':pass  # the reader's own notices
    elif operation.startswith('admin_'):
        from .permissions import require
        require(p, 'users.manage' if operation in ('admin_account','admin_revoke_sessions','admin_handover') else 'iam.manage')
        if operation!='admin_members' and RoleGrant.objects.filter(person_id=target,role='ORG_ADMIN').exists() and not RoleGrant.objects.filter(person=p,role='ORG_ADMIN').exists():
            fail('PRIVILEGED_ACCOUNT','시스템 관리자 계정은 시스템 관리자만 변경할 수 있습니다.',403)
        model = Group if operation=='admin_members' else Person
        if not model.objects.filter(id=target,organization=p.organization).exists():
            fail('NOT_FOUND','대상을 찾을 수 없습니다.',404)
    elif operation != 'create':
        t = get_ticket(p,target,lock=True)
        from .data_access import can_write
        if not can_write(p,'incidents',t,'requested_by','assignee_id'):fail('FORBIDDEN','이 장애의 변경 범위를 벗어났습니다.',403)
        if operation in ('assign','attach','detach') and not (staff(p,t) or manager(p)):
            fail('FORBIDDEN','처리 권한이 없습니다.',403)
    # Replay checks visibility and command class permissions, then regenerates redacted responses.

def execute(p, operation, data, key, request_id, target=None, subtarget=None):
    if not isinstance(key,str) or not 1 <= len(key) <= 128:
        fail('IDEMPOTENCY_REQUIRED','Idempotency-Key가 필요합니다.',400)
    op_key = f'{operation}:{target or ""}:{subtarget or ""}'
    hash_data=dict(data)
    from django.utils.crypto import salted_hmac
    if operation.startswith('manage_user_') or operation=='own_contacts':
        for personal in ('full_name','given_name','family_name','email','phone','mobile_phone','office_phone','employee_id'):
            if isinstance(hash_data.get(personal),str):hash_data[personal]=salted_hmac('command-personal',hash_data[personal],algorithm='sha256').hexdigest()
    if operation.startswith(('ntf_','sso_')):
        for secret in ('config','client_secret'):
            if secret in hash_data:hash_data[secret]=salted_hmac('channel-command',json.dumps(hash_data[secret],sort_keys=True),algorithm='sha256').hexdigest()
    if operation.startswith('int_'):
        for secret in ('secret','inputs','settings'):
            if secret in hash_data:hash_data[secret]=salted_hmac('integration-command',json.dumps(hash_data[secret],sort_keys=True),algorithm='sha256').hexdigest()
    for secret in ('password','temporary_password'):
        if isinstance(hash_data.get(secret),str):hash_data[secret]=salted_hmac('command-secret',hash_data[secret],algorithm='sha256').hexdigest()
    digest = hashlib.sha256(json.dumps(hash_data,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    session_binding=getattr(p,'_session_binding',None)
    recent_auth=getattr(p,'_recent_auth',0)
    request_context=getattr(p,'_request_context',None)
    proxy_unverified=getattr(p,'_proxy_unverified',False)
    with transaction.atomic():
        # Coarse per-organization lock prioritizes correctness in the first release.
        Organization.objects.select_for_update().get(id=p.organization_id)
        p = Person.objects.select_for_update().get(id=p.id)
        from .access_cache import clear
        clear()
        p._recent_auth=recent_auth
        p._request_context=request_context
        p._proxy_unverified=proxy_unverified
        from .security_policy import expired
        if not p.active or not p.user.is_active or not p.organization.active or expired(p):
            fail('FORBIDDEN','활성 계정이 필요합니다.',403)
        if session_binding is not None:
            from .security import binding
            from django.utils.crypto import constant_time_compare
            if not constant_time_compare(session_binding,binding(p)):
                fail('SESSION_REVOKED','다시 로그인하십시오.',403)
        authorize_command(p,operation,target)
        from .contacts import restore
        data=restore(p,target,data)  # a hidden contact comes back as it was shown (ADR-078)
        from .object_security import command_signature
        command_signature(p,operation,data,target)
        from .statemachine import guard, COMMANDS as STATUS_COMMANDS
        guard(p,operation,data,target)
        from .stage_fields import take
        data,stage_fields=take(p,operation,data)  # attributes the workflow asks for in this stage (ADR-070)
        status_detail=None
        if operation in STATUS_COMMANDS and isinstance(data,dict) and 'status_detail' in data:
            # detail status chosen in a status action dialog (R3, ADR-057): not part of the business command
            data=dict(data); status_detail=data.pop('status_detail')
        previous = IdempotencyRecord.objects.filter(organization=p.organization,actor=p,operation=op_key,key=key).first()
        if previous:
            if previous.request_hash != digest:
                fail('IDEMPOTENCY_CONFLICT','같은 키에 다른 요청을 사용할 수 없습니다.',409)
            if operation=='transition':
                current=get_ticket(p,target)
                action=data.get('action')
                from .itsm_flow import acts_for
                permitted=(current.requested_by_id==p.id or manager(p)) if action in ('CLOSE','REOPEN','RESUBMIT','CANCEL') else (staff(p,current) and (acts_for(p, current) or manager(p)))
                if not permitted:
                    fail('FORBIDDEN','현재 상태 변경 권한이 없습니다.',403)
            if 'setting_change' in previous.response_body:
                return dict(previous.response_body),previous.response_code
            from .privacy import restore_value
            result = restore_value(dict(previous.response_body),p)
            if operation.startswith('cmdb_'):
                from .cmdb import replay as cmdb_replay
                result=cmdb_replay(p,operation,data,result,target)
            if operation.startswith(('prb_','chg_','rel_')):
                from .change_control import replay as change_replay
                result=change_replay(p,operation,data,result,target)
            if operation.startswith(('buy_','stock_')):
                from .procurement import replay
                result=replay(p,operation,data,result)
            if operation.startswith('asset_'):
                from .assets import replay
                result=replay(p,operation,data,result)
            if operation.startswith('itsm_'):
                from .itsm_flow import replay as itsm_replay
                result=itsm_replay(p,operation,data,result,target)
            if operation.startswith('gw_'):
                from .groupware import replay as gw_replay
                result=gw_replay(p,operation,data,result,target)
            if operation.startswith('pl_'):
                from .pipelines import replay as pl_replay
                result=pl_replay(p,operation,data,result,target)
            if operation.startswith('dc_'):
                from .discovery import replay as dc_replay
                result=dc_replay(p,operation,data,result,target)
            if operation.startswith('doc_'):
                from .documents import replay as doc_replay
                result=doc_replay(p,operation,data,result,target)
            if operation.startswith('ih_'):
                from .integration_health import replay as ih_replay
                result=ih_replay(p,operation,data,result,target)
            if operation.startswith('rule_'):
                from .itsm_rules import replay as rule_replay
                result=rule_replay(p,operation,data,result,target)
            if operation.startswith('dt_'):
                from .decision_tables import replay as dt_replay
                result=dt_replay(p,operation,data,result,target)
            if operation.startswith('sj_'):
                from .scheduler import replay as sj_replay
                result=sj_replay(p,operation,data,result,target)
            if operation.startswith('pub_'):
                from .publishing import replay as pub_replay
                result=pub_replay(p,operation,data,result,target)
            if operation.startswith('xs_'):
                from .inbound import replay as xs_replay
                result=xs_replay(p,operation,data,result,target)
            if operation.startswith('nav_'):
                from .menu_layout import replay as nav_replay
                result=nav_replay(p,operation,data,result,target)
            if operation.startswith('sc_'):
                from .start_centers import replay as sc_replay
                result=sc_replay(p,operation,data,result,target)
            if operation.startswith('rec_'):
                from .recommend import replay as rec_replay
                result=rec_replay(p,operation,data,result,target)
            if operation.startswith('cx_'):
                from .chatops import replay as cx_replay
                result=cx_replay(p,operation,data,result,target)
            if operation.startswith('vf_'):
                from .vuln_feeds import replay as vf_replay
                result=vf_replay(p,operation,data,result,target)
            if operation.startswith('in_'):
                from .intake import replay as in_replay
                result=in_replay(p,operation,data,result,target)
            if operation.startswith(('sd_','fb_')):
                from .service_desk import replay as sd_replay
                result=sd_replay(p,operation,data,result,target)
            if operation.startswith('slm_'):
                from .slm import replay as slm_replay
                result=slm_replay(p,operation,data,result,target)
            if operation.startswith(('kb_','brd_')):
                from .knowledge import replay as kb_replay
                result=kb_replay(p,operation,data,result,target)
            if operation.startswith('cmt_'):
                from .record_comments import replay as comment_replay
                result=comment_replay(p,operation,data,result,target)
            if operation.startswith(('wo_','vrt_')):
                from .change_work import replay as work_replay
                result=work_replay(p,operation,data,result,target)
            if operation in ('catalog_publish','catalog_decide') or operation.startswith('req_'):
                from .catalog import replay
                result=replay(p,operation,data,result,target)
            if operation in ('create','assign','transition','attach'):
                current = get_ticket(p,identifier(result['id']))
                if not staff(p,current):
                    result.pop('pending_reason',None)
                result['allowed_actions'] = [a for a in TRANSITIONS if can_transition(p,current,a)]
                from .itsm_flow import can_assign, can_take
                if can_assign(p,'INCIDENT',current) or can_take(p,'INCIDENT',current):
                    result['allowed_actions'].append('ASSIGN')
                visible = {r['resource_id'] for r in ticket_data(p,current)['resources']}
                result['resources'] = [r for r in result['resources'] if r['resource_id'] in visible]
            elif operation == 'comment':
                c = Comment.objects.get(id=identifier(result['id']))
                if c.visibility == 'INTERNAL' and not staff(p,c.ticket):
                    fail('FORBIDDEN','현재 댓글 접근 권한이 없습니다.',403)
            return result, previous.response_code
        from . import identity_check
        from .code_rules import guard as code_guard
        code_guard(p,operation,data,target)  # new codes (C-45, ADR-094)
        checked=identity_check.before(p,operation,target)  # who is at the keyboard (C-47, ADR-094)
        from .stage_fields import CREATES, created as stage_created, save as save_fields
        from .setting_changes import held, request as ask_approval
        def run():
            if held(p,operation,target,data):  # a settings change that another person approves first (ADR-085)
                return ask_approval(p,operation,data,request_id,target,subtarget)
            if stage_fields is not None and target:
                save_fields(p,operation,data,target,stage_fields,request_id)
            from .standard_checks import watch
            with watch(p.organization,'SAVE',operation):return mutate(p,operation,data,request_id,target,subtarget)  # C-53
        if operation in STATUS_COMMANDS and target:
            try:
                with transaction.atomic():result,status=run()
            except BusinessError as refused:
                from .stage_conditions import explain
                raise explain(p,operation,data,target,stage_fields,refused) from None
        else:result,status=run()
        if operation in CREATES:
            stage_created(p,operation,result['id'],stage_fields,request_id)
        if status_detail is not None:
            from .status_detail import after_command
            after_command(p,operation,status_detail,target,request_id)
        from .stages import after_command as follow_workflow
        follow_workflow(p,target)
        from .privacy import cache_value
        IdempotencyRecord.objects.create(organization=p.organization,actor=p,operation=op_key,key=key,
                                         request_hash=digest,response_code=status,response_body=cache_value(result,p))
        if checked:identity_check.used(p)
        return result,status

def mutate(p, op, data, request_id, target, subtarget):
    if op.startswith(('sam_','rpt_','hr_')):
        from importlib import import_module
        return import_module({'sam_':'desk.sam','rpt_':'desk.reports','hr_':'desk.hr_sync'}[op[:op.index('_')+1]]).mutate(p,op,data,request_id,target)
    if op.startswith('gw_'):
        from .groupware import mutate as gw_mutate
        return gw_mutate(p,op,data,request_id,target)
    if op.startswith('pl_'):
        from .pipelines import mutate as pl_mutate
        return pl_mutate(p,op,data,request_id,target)
    if op.startswith('dc_'):
        from .discovery import mutate as dc_mutate
        return dc_mutate(p,op,data,request_id,target)
    if op.startswith('doc_'):
        from .documents import mutate as doc_mutate
        return doc_mutate(p,op,data,request_id,target)
    if op.startswith('ih_'):
        from .integration_health import mutate as ih_mutate
        return ih_mutate(p,op,data,request_id,target)
    if op.startswith('rule_'):
        from .itsm_rules import mutate as rule_mutate
        return rule_mutate(p,op,data,request_id,target)
    if op.startswith('dt_'):
        from .decision_tables import mutate as dt_mutate
        return dt_mutate(p,op,data,request_id,target)
    if op.startswith('sj_'):
        from .scheduler import mutate as sj_mutate
        return sj_mutate(p,op,data,request_id,target)
    if op.startswith('pub_'):
        from .publishing import mutate as pub_mutate
        return pub_mutate(p,op,data,request_id,target)
    if op.startswith('xs_'):
        from .inbound import mutate as xs_mutate
        return xs_mutate(p,op,data,request_id,target)
    if op.startswith('nav_'):
        from .menu_layout import mutate as nav_mutate
        return nav_mutate(p,op,data,request_id,target)
    if op.startswith('sc_'):
        from .start_centers import mutate as sc_mutate
        return sc_mutate(p,op,data,request_id,target)
    if op.startswith('rec_'):
        from .recommend import mutate as rec_mutate
        return rec_mutate(p,op,data,request_id,target)
    if op.startswith('cx_'):
        from .chatops import mutate as cx_mutate
        return cx_mutate(p,op,data,request_id,target)
    if op.startswith('vf_'):
        from .vuln_feeds import mutate as vf_mutate
        return vf_mutate(p,op,data,request_id,target)
    if op.startswith('in_'):
        from .intake import mutate as in_mutate
        return in_mutate(p,op,data,request_id,target)
    if op.startswith(('sd_','fb_')):
        from .service_desk import mutate as sd_mutate
        return sd_mutate(p,op,data,request_id,target)
    if op.startswith('slm_'):
        from .slm import mutate as slm_mutate
        return slm_mutate(p,op,data,request_id,target)
    if op.startswith(('kb_','brd_')):
        from .knowledge import mutate as kb_mutate
        return kb_mutate(p,op,data,request_id,target)
    if op.startswith(('wo_','vrt_')):
        from .change_work import mutate as work_mutate
        return work_mutate(p,op,data,request_id,target)
    if op.startswith('cmt_'):
        from .record_comments import mutate as comment_mutate
        return comment_mutate(p,op,data,request_id,target)
    if op.startswith('itsm_'):
        from .itsm_flow import mutate as itsm_mutate
        return itsm_mutate(p,op,data,request_id,target)
    if op.startswith('cmdb_'):
        from .cmdb import mutate as cmdb_mutate
        return cmdb_mutate(p,op,data,request_id,target)
    if op.startswith(('prb_','chg_','rel_')):
        from .change_control import mutate as change_mutate
        return change_mutate(p,op,data,request_id,target)
    if op.startswith('ntf_'):
        from .notification_delivery import mutate as notification_mutate
        return notification_mutate(p,op,data,request_id,target)
    if op.startswith('sso_'):
        from .sso import mutate as sso_mutate
        return sso_mutate(p,op,data,request_id,target)
    if op.startswith('int_'):
        from .integrations.service import mutate as integration_mutate
        return integration_mutate(p,op,data,request_id,target)
    if op.startswith('kpi_'):
        from .timeliness import mutate as kpi_mutate
        return kpi_mutate(p,op,data,request_id,target)
    if op.startswith('flow_'):
        from .process_engine import mutate as process_mutate
        return process_mutate(p,op,data,request_id,target)
    if op.startswith('obj_'):
        from .objects import mutate as object_mutate
        return object_mutate(p,op,data,request_id,target)
    if op.startswith('cond_'):
        from .conditions import mutate as condition_mutate
        return condition_mutate(p,op,data,request_id,target)
    if op.startswith('meta_'):
        from .metadata import mutate as metadata_mutate
        return metadata_mutate(p,op,data,request_id,target)
    if op == 'env_choose':
        from .environments import mutate as environment_mutate
        return environment_mutate(p,op,data,request_id,target)
    if op.startswith('launch_'):
        from .launch_checks import mutate as launch_mutate
        return launch_mutate(p,op,data,request_id,target)
    if op.startswith('cus_'):
        from .customers import mutate as customer_mutate
        return customer_mutate(p,op,data,request_id,target)
    if op.startswith('ret_'):
        from .retention import mutate as retention_mutate
        return retention_mutate(p,op,data,request_id,target)
    if op.startswith('notice_'):
        from .notices import mutate as notice_mutate
        return notice_mutate(p,op,data,request_id,target)
    if op.startswith('stc_'):
        from .setting_changes import mutate as setting_mutate
        return setting_mutate(p,op,data,request_id,target)
    if op.startswith('exc_'):
        from .standard_exceptions import mutate as exception_mutate
        return exception_mutate(p,op,data,request_id,target)
    if op.startswith('pol_'):
        from .policies import mutate as policy_mutate
        return policy_mutate(p,op,data,request_id,target)
    if op.startswith('pkg_'):
        from .packages import mutate as package_mutate
        return package_mutate(p,op,data,request_id,target)
    if op.startswith('app_'):
        from .applications import mutate as application_mutate
        return application_mutate(p,op,data,request_id,target)
    if op.startswith('auto_'):
        from .automation import mutate as automation_mutate
        return automation_mutate(p,op,data,request_id,target)
    if op.startswith('dlg_'):
        from .automation import delegation_mutate
        return delegation_mutate(p,op,data,request_id,target)
    if op=='own_contacts':
        from .phone_numbers import save_own
        return save_own(p,data,request_id)
    if op.startswith('manage_'):
        from .identity_management import mutate as manage_mutate
        return manage_mutate(p,op,data,request_id,target)
    if op.startswith('code_'):
        from .common_codes import mutate as code_mutate
        return code_mutate(p, op, data, request_id, target)
    if op.startswith('entity_'):
        from .entity_service import mutate as entity_mutate
        return entity_mutate(p, op, data, request_id, target)
    if op.startswith('plugin_'):
        from .plugin_service import mutate as plugin_mutate
        return plugin_mutate(p, op, data, request_id, target)
    if op.startswith(('buy_','stock_')):
        from .procurement import mutate as mutate_procurement
        return mutate_procurement(p,op,data,request_id,target)
    if op.startswith('asset_'):
        from .assets import mutate as mutate_asset
        return mutate_asset(p,op,data,request_id,target)
    if op in ('catalog_publish','catalog_decide') or op.startswith('req_'):
        from .catalog import mutate as mutate_request
        return mutate_request(p,op,data,request_id,target)
    if op in ('sla_calendar','sla_policy'):
        from .sla import publish
        return publish(p,op,data,request_id)
    if op=='notification_read':
        from .sla import visible_notifications
        from django.utils import timezone
        check_fields(data,[])
        n=visible_notifications(p).select_for_update(of=('self',)).get(id=target)
        if n.read_at is None:
            n.read_at=timezone.now()
            n.save(update_fields=['read_at'])
        return {'id':str(n.id),'read_at':n.read_at.isoformat()},200
    if op=='notification_read_all':
        from .sla import visible_notifications
        from django.utils import timezone
        check_fields(data,[])
        waiting=list(visible_notifications(p).filter(read_at__isnull=True).values_list('id',flat=True))
        from .models import Notification
        return {'count':Notification.objects.filter(id__in=waiting,read_at__isnull=True).update(read_at=timezone.now())},200
    if op == 'create':
        check_fields(data,['title','description','impact','urgency','resources','channel'],['title','description'])
        from .incident_rules import registered_levels, registered_channel
        channel = registered_channel(p,data)
        title, description = text(data,'title',200), text(data,'description')
        impact, urgency = registered_levels(p.organization,data)
        if type(impact) is not int or type(urgency) is not int or impact not in (1,2,3) or urgency not in (1,2,3):
            fail('INVALID_PRIORITY','영향도와 긴급도는 1~3입니다.')
        links = data.get('resources',[])
        if not isinstance(links,list) or len(links)>20:
            fail('INVALID_RESOURCE','연결 대상은 최대 20개입니다.')
        group = Group.objects.filter(organization=p.organization,active=True,triage=True).first()
        if not group:
            fail('TRIAGE_UNCONFIGURED','기본 접수 그룹이 설정되지 않았습니다.')
        from .numbers import new as new_number
        t = Ticket.objects.create(organization=p.organization,number=new_number(p.organization,'INC',32),
                                  title=title,description=description,requested_by=p,group=group)
        from .itsm_rules import priority as rule_priority  # no-code priority matrix (ADR-030)
        Incident.objects.create(ticket=t,channel=channel,impact=impact,urgency=urgency,priority=rule_priority(p.organization,'INCIDENT',impact,urgency,t))
        for item in links:
            attach(p,t,item)
        history(p,t,'')
        record(p,t,'INCIDENT_CREATED',request_id,after={'status':t.status,'version':1})
        from .sla import apply_to_new_ticket
        apply_to_new_ticket(t,p)
        from .service_desk import auto_assign
        auto_assign(p,'INCIDENT',t,request_id)
        from .objects import created
        created(p,'INCIDENT',t)
        return ticket_data(p,t),201

    if op.startswith('admin_'):
        return admin_mutate(p,op,data,request_id,target,subtarget)

    t = get_ticket(p,target,lock=True)
    if op == 'assign':
        check_fields(data,['group_id','assignee_id','expected_version'],['group_id','assignee_id','expected_version'])
        version(t,data)
        if t.status in ('CLOSED','CANCELLED'):
            fail('INVALID_STATE','종료된 장애는 배정할 수 없습니다.',409)
        group = Group.objects.filter(id=identifier(data['group_id']),organization=p.organization).filter(Q(active=True)|Q(id=t.group_id)).first()
        assignee = Person.objects.filter(id=identifier(data['assignee_id']),organization=p.organization,
                                         active=True,user__is_active=True).first()
        if not group or not assignee or not Membership.objects.filter(group=group,person=assignee).exists() or 'AGENT' not in roles(assignee):
            fail('INVALID_ASSIGNEE','활성 그룹에 소속된 담당자를 선택하십시오.')
        if not manager(p) and group.id != t.group_id:
            fail('FORBIDDEN','다른 그룹 배정은 관리자만 할 수 있습니다.',403)
        from .itsm_flow import check_reassign, notify_reassigned
        from .secret_incidents import check_group
        check_group(t,group)
        check_reassign(p,'INCIDENT',t,group,assignee)
        old,owner = t.status,(t.group_id,t.assignee_id)
        before = {'group_id':str(t.group_id),'assignee_id':str(t.assignee_id) if t.assignee_id else None}
        t.group,t.assignee = group,assignee
        if t.status=='NEW':
            t.status='ASSIGNED'
            history(p,t,old)
        bump(t)
        record(p,t,'INCIDENT_ASSIGNED',request_id,before,{'group_id':str(group.id),'assignee_id':str(assignee.id)})
        notify_reassigned(p,t,owner)
        return ticket_data(p,t),200

    if op == 'transition':
        check_fields(data,['action','reason','resolution','group_id','assignee_id','register_knowledge','hold_reason','resume_on','title','description','impact','urgency',
                          'broadcast','broadcast_message','broadcast_reason','broadcast_groups','broadcast_people','expected_version'],['action','expected_version'])
        version(t,data)
        from .knowledge import wants
        register = wants(data,t)
        action = data['action']
        if not isinstance(action,str) or action not in TRANSITIONS:
            fail('INVALID_ACTION','지원하지 않는 동작입니다.')
        if t.status not in TRANSITIONS[action][0]:
            fail('INVALID_STATE','현재 상태에서 실행할 수 없습니다.',409)
        from . import process_marks as marks
        if action=='RETURN': marks.check_return('INCIDENT',t)
        if action=='REOPEN':
            from .service_desk import reopen_days, reopenable
            if (t.requested_by_id==p.id or manager(p)) and not reopenable('INCIDENT',t):
                fail('REOPEN_EXPIRED',f'재처리는 종료 후 {reopen_days(t,"INCIDENT")}일 안에만 요청할 수 있습니다. 새 장애로 등록하십시오.',409)
        if not can_transition(p,t,action):
            fail('FORBIDDEN','상태 변경 권한이 없습니다.',403)
        reason = text(data,'reason',required=action in ('REOPEN','RETURN','CANCEL'))
        resolution = text(data,'resolution',required=action=='RESOLVE')
        old = t.status
        if action=='RESOLVE':
            from .record_rules import check_cause
            check_cause(t)
        if action=='START':
            from .itsm_flow import receive
            from .incident_rules import answer_broadcast, settle
            settle(p,'INCIDENT',t,data)
            receive(p,'INCIDENT',t,data,request_id)
        t.status=marks.resubmitted_status('INCIDENT',t) if action=='RESUBMIT' else TRANSITIONS[action][1]
        inc = t.incident
        if action=='WAIT':
            held=marks.hold(p,'INCIDENT',t,data)
            inc.pending_reason=reason=marks.hold_text(held)
        if action=='RESUBMIT': marks.edit_registration('INCIDENT',t,data)
        if action in ('RESUME','REOPEN'):
            inc.pending_reason=''
        if action=='RESOLVE':
            inc.resolution=resolution
        if action=='REOPEN':
            inc.resolution=''
            from .work_groups import restore_owner
            restore_owner(p,'INCIDENT',t,request_id)
        inc.save()
        bump(t)
        from .itsm_flow import note, status_changed
        history(p,t,old,note(p,t,reason or resolution))
        status_changed(p,'INCIDENT',t)
        record(p,t,'INCIDENT_'+action,request_id,{'status':old},{'status':t.status,'version':t.row_version})
        marks.after(p,'INCIDENT',t,action,old,reason)
        if register and action=='RESOLVE':
            from .knowledge import from_record
            from_record(p,'INCIDENT',t,request_id)
        from .sla import transition
        transition(t,action,p,stops=action!='WAIT' or held.stops_clock)
        if action=='START': answer_broadcast(p,t,data,request_id)
        if action=='RESOLVE':
            from .incident_rules import announce_recovery, finish_children
            announce_recovery(p,t,request_id)
            finish_children(p,t,request_id)
        if action=='RESUBMIT':
            marks.restart_flow(p,'INCIDENT',t);t.refresh_from_db()
        return ticket_data(p,t),200

    if op == 'comment':
        check_fields(data,['body','visibility','expected_version'],['body','visibility','expected_version'])
        from .record_comments import check_open
        check_open('INCIDENT',t)
        version(t,data)
        visibility=data['visibility']
        if visibility not in ('PUBLIC','INTERNAL'):
            fail('INVALID_VISIBILITY','댓글 공개 범위를 확인하십시오.')
        if visibility=='INTERNAL' and not staff(p,t):
            fail('FORBIDDEN','내부 댓글 작성 권한이 없습니다.',403)
        c=Comment.objects.create(organization=p.organization,ticket=t,author=p,visibility=visibility,body=text(data,'body'))
        bump(t)
        record(p,t,'COMMENT_ADDED',request_id,after={'comment_id':str(c.id),'visibility':visibility})
        from .process_marks import answered
        answered(p,t,visibility)
        from .record_notices import commented
        commented(p,t,visibility)
        return {**comment_data(c),'ticket_version':t.row_version},201

    if op in ('attach','detach'):
        check_fields(data,['resource_type','resource_id','expected_version'] if op=='attach' else ['expected_version'],
                     ['resource_type','resource_id','expected_version'] if op=='attach' else ['expected_version'])
        version(t,data)
        if t.status in ('CLOSED','CANCELLED'):
            fail('INVALID_STATE','종료된 장애는 변경할 수 없습니다.',409)
        if op=='attach':
            link=attach(p,t,{k:v for k,v in data.items() if k!='expected_version'})
        else:
            link=TicketResource.objects.filter(id=subtarget,ticket=t).first()
            if not link:
                fail('NOT_FOUND','연결을 찾을 수 없습니다.',404)
            model,ident=(Asset,link.asset_id) if link.asset_id else (ConfigurationItem,link.ci_id)
            if not resources_query(p,model).filter(id=ident).exists():
                fail('NOT_FOUND','대상을 찾을 수 없습니다.',404)
        link_id=str(link.id)
        if op=='detach':
            link.delete()
        bump(t)
        record(p,t,'RESOURCE_'+op.upper(),request_id,after={'link_id':link_id})
        return (ticket_data(p,t),200) if op=='attach' else ({},204)
    fail('INVALID_OPERATION','지원하지 않는 동작입니다.',400)

def admin_mutate(p,op,data,request_id,target,subtarget):
    require_admin(p)
    if op in ('admin_account','admin_revoke_sessions'):
        fields=['expected_version','reason'] + (['active'] if op=='admin_account' else [])
        check_fields(data,fields,fields)
        member=Person.objects.select_for_update().get(id=target,organization=p.organization)
        version(member,data)
        reason=text(data,'reason')
        before={'active':member.active}
        if op=='admin_account':
            if type(data['active']) is not bool:
                fail('INVALID_ACCOUNT','active는 boolean이어야 합니다.')
            if not data['active']:
                if member.id==p.id:
                    fail('ADMIN_PROTECTED','본인 계정을 중지할 수 없습니다.',409)
                if 'ORG_ADMIN' in roles(member) and not RoleGrant.objects.filter(organization=p.organization,role='ORG_ADMIN',person__active=True,person__user__is_active=True).exclude(person=member).exists():
                    fail('ADMIN_PROTECTED','마지막 활성 관리자를 중지할 수 없습니다.',409)
                from .handover import check_free
                check_free(member)
            member.active=data['active']
        member.session_epoch=uuid.uuid4()
        bump(member)
        # bump persists all fields; no session or token value enters the audit payload.
        record(p,member,'ACCOUNT_CHANGED' if op=='admin_account' else 'SESSIONS_REVOKED',request_id,
            before,{'active':member.active,'reason':reason})
        return {'person_version':member.row_version,'active':member.active},200
    if op=='admin_handover':
        from .handover import command as hand_over
        return hand_over(p,Person.objects.select_for_update().get(id=target,organization=p.organization),data,request_id)
    if op=='admin_members':
        check_fields(data,['active','manager','expected_version','reason'],['active','expected_version'])
        if 'manager' in data and type(data['manager']) is not bool:
            fail('INVALID_MEMBER','manager는 boolean이어야 합니다.')
        reason=text(data,'reason',500,required=False)
        group=Group.objects.get(id=target,organization=p.organization,deleted_at__isnull=True)
        version(group,data)
        from .organization_management import group_delegation
        group_delegation(p,group)
        member=Person.objects.filter(id=subtarget,organization=p.organization).first()
        if member and data['active'] and (not member.active or not member.user.is_active):member=None
        if not member or (data['active'] and not group.active):
            fail('INVALID_MEMBER','활성 그룹과 사용자가 필요합니다.')
        if type(data['active']) is not bool:
            fail('INVALID_MEMBER','active는 boolean이어야 합니다.')
        if data['active']:
            row,_=Membership.objects.get_or_create(organization=p.organization,group=group,person=member)
            if 'manager' in data and bool(row.manager)!=data['manager']:
                row.manager=data['manager'];row.save(update_fields=['manager'])
        else:
            from .work_groups import assigned_work
            if assigned_work(group,[member.id]):
                fail('OPEN_ASSIGNMENTS','열린 배정 건을 먼저 재배정하십시오.',409)
            Membership.objects.filter(group=group,person=member).delete()
        member.session_epoch=uuid.uuid4()
        bump(member)
        bump(group)
        record(p,group,'MEMBERSHIP_CHANGED',request_id,after={'person_id':str(member.id),'active':data['active'],**({'manager':data['active'] and data['manager']} if 'manager' in data else {}),'reason':reason})
        return {'group_version':group.row_version},200
    check_fields(data,['roles','expected_version','reason'],['roles','expected_version'])
    reason=text(data,'reason',500,required=False)
    member=Person.objects.get(id=target,organization=p.organization)
    version(member,data)
    desired=data['roles']
    if not isinstance(desired,list) or not all(isinstance(x,str) for x in desired) or set(desired)-set(ROLES) or len(set(desired))!=len(desired):
        fail('INVALID_ROLES','허용된 역할을 중복 없이 지정하십시오.')
    from .permissions import BUILTIN, effective
    if 'ORG_ADMIN' not in set(RoleGrant.objects.filter(person=p).values_list('role',flat=True)):
        if 'ORG_ADMIN' in desired or any(not BUILTIN.get(role,set()) <= effective(p) for role in desired):
            fail('CANNOT_DELEGATE','자신에게 없는 권한이나 시스템 관리자 역할을 배정할 수 없습니다.',403)
    old=set(RoleGrant.objects.filter(person=member).values_list('role',flat=True))
    if 'ORG_ADMIN' in old and 'ORG_ADMIN' not in desired:
        others=RoleGrant.objects.filter(organization=p.organization,role='ORG_ADMIN',person__active=True,
                                         person__user__is_active=True).exclude(person=member)
        if member.id==p.id or not others.exists():
            fail('ADMIN_PROTECTED','자기 관리자 권한 또는 마지막 관리자는 제거할 수 없습니다.',409)
    if 'AGENT' in old and 'AGENT' not in desired and Ticket.objects.filter(assignee=member).exclude(status__in=['CLOSED','REJECTED','CANCELLED','TRANSFERRED']).exists():
        fail('OPEN_ASSIGNMENTS','열린 배정 건을 먼저 재배정하십시오.',409)
    RoleGrant.objects.filter(person=member).delete()
    for role in desired:
        RoleGrant.objects.create(organization=p.organization,person=member,role=role)
    if old != set(desired):
        member.session_epoch=uuid.uuid4()
    bump(member)
    record(p,member,'ROLES_CHANGED',request_id,{'roles':sorted(old)},{'roles':sorted(desired),'reason':reason})
    return {'person_version':member.row_version},200

def page(p, qs, params, serialize, scope=''):
    try:
        limit=int(params.get('limit',25))
        if limit<1 or limit>100:
            raise ValueError()
    except (ValueError,TypeError):
        fail('INVALID_LIMIT','limit은 1~100입니다.',400)
    fingerprint=hashlib.sha256(json.dumps({'person':str(p.id),'org':str(p.organization_id),
        'roles':sorted(roles(p)),'groups':sorted(str(x) for x in group_ids(p)),
        'memberships':sorted(str(x) for x in Membership.objects.filter(person=p,organization=p.organization,group__active=True).values_list('group_id',flat=True)),
        'endpoint':scope, 'query':{k:v for k,v in params.items() if k not in ('cursor','limit') and v},
        'limit':limit},sort_keys=True).encode()).hexdigest()
    cursor=params.get('cursor')
    if cursor:
        try:
            value=signing.loads(cursor,salt='desk.cursor',max_age=3600)
            if value['scope']!=fingerprint:
                raise ValueError()
            from django.utils.dateparse import parse_datetime
            stamp=parse_datetime(value['created_at'])
            if stamp is None:
                raise ValueError()
            ident=uuid.UUID(value['id'])
            qs=qs.filter(Q(created_at__lt=stamp)|Q(created_at=stamp,id__lt=ident))
        except (signing.BadSignature,ValueError,KeyError,TypeError):
            fail('INVALID_CURSOR','현재 조회 범위에 맞는 커서가 아닙니다.',400)
    rows=list(qs.order_by('-created_at','-id')[:limit+1])
    next_cursor=None
    if len(rows)>limit:
        last=rows[limit-1]
        next_cursor=signing.dumps({'scope':fingerprint,'created_at':last.created_at.isoformat(),'id':str(last.id)},salt='desk.cursor')
    return {'items':[serialize(x) for x in rows[:limit]],'next_cursor':next_cursor}
