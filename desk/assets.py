"""Asset ownership lifecycle; all commands run inside services.execute's transaction."""
from django.db.models import Q
from django.utils import timezone
from . import resource_rules as rules, resource_steps as steps, services as s
from .models import Asset, AssetCustody, AssetHistory, TicketResource

def manager(p):
    return 'ASSET_MANAGER' in s.roles(p)

def full_reader(p):
    return s.has_permission(p,'asset.read') or manager(p)

def require_manager(p):
    if not manager(p):
        s.fail('FORBIDDEN','자산 관리자 권한이 필요합니다.',403)

def query(p):
    qs=Asset.objects.filter(organization=p.organization).select_related('custodian','department','stock_record')
    from .object_security import row_filter
    qs=row_filter(p,'ASSET',qs)
    from .data_access import restrict
    return restrict(p,'assets',qs if full_reader(p) else qs.filter(Q(portal_visible=True)|Q(custodian=p)|Q(department_id=p.department_id,department__isnull=False)),'custodian')

def get_asset(p,ident,lock=False):
    qs=Asset.objects.filter(organization=p.organization)
    if lock:
        qs=qs.select_for_update()
    obj=qs.filter(id=ident).first()
    if not obj or not query(p).filter(id=ident).exists():
        s.fail('NOT_FOUND','자산을 찾을 수 없습니다.',404)
    return obj

def actions(a):
    return rules.asset_actions(a)

def data(a,p=None):
    detail=bool(p and (full_reader(p) or a.custodian_id==p.id or (a.department_id and a.department_id==p.department_id)))
    result={'id':str(a.id),'asset_no':a.asset_no,'name':a.name,'model':a.model,'location':a.location,
            'status':a.status,'version':a.row_version}
    if detail:
        result.update(manufacturer=a.manufacturer,serial_number=a.serial_number,
            custodian=s.person_data(a.custodian) if a.custodian else None,
            department={'id':str(a.department_id),'name':a.department.name} if a.department_id else None,
            lost_at=a.lost_at.isoformat() if a.lost_at and a.status=='IN_USE' else None,lost_note=a.lost_note)
        custody=steps.custody_of(a) if a.custodian_id or a.department_id else None
        if custody: result.update(return_due=custody.return_due.isoformat() if custody.return_due else None,waits_accept=custody.accept_asked and not custody.accepted_at)
        if not manager(p) and steps.holds(p,a): result['allowed_actions']=[x for x in actions(a) if x in steps.holder_actions(a)]
    if p and manager(p):
        from .statemachine import disabled
        off=disabled(a.organization,'ASSET')
        from .resource_rules import identity_locked
        result['model_locked'],result['identity_locked']=identity_locked(a)
        result.update(portal_visible=a.portal_visible,allowed_actions=[x for x in actions(a) if x not in off and (x!='ACCEPT' or steps.holds(p,a))],
            can_update=a.status not in ('RETIRED','CANCELLED'))
        from .models import StockAsset
        try: row=a.stock_record
        except StockAsset.DoesNotExist: row=None
        if row:
            result['warehouse_managed']=True
            if 'STOCK_MANAGER' not in s.roles(p):
                result['allowed_actions']=[x for x in result['allowed_actions'] if x not in ['ISSUE','RETURN','RETIRE'] or x=='RETIRE' and a.lost_at]
            if a.status=='RETURNED' and not row.stockroom_id:  # given back by its user: the check puts it on stock
                result['needs_room']=True
                if 'STOCK_MANAGER' in s.roles(p): result['allowed_actions'].append('RETIRE') if 'RETIRE' not in result['allowed_actions'] else None
                else: result['allowed_actions']=[x for x in result['allowed_actions'] if x!='CHECK']
            if row.stockroom_id:
                result['allowed_actions']=[x for x in result['allowed_actions'] if x!='MOVE']
    return result

def snapshot(a):
    return {'id':str(a.id),'asset_no':a.asset_no,'name':a.name,'manufacturer':a.manufacturer,'model':a.model,
        'serial_number':a.serial_number,'location':a.location,'status':a.status,
        'custodian':s.person_data(a.custodian) if a.custodian else None,
        'department':{'id':str(a.department_id),'name':a.department.name} if a.department_id else None,'portal_visible':a.portal_visible,'version':a.row_version}

def history_query(p,ident=None,personal=False):
    qs=AssetHistory.objects.filter(organization=p.organization).select_related('asset','actor','custody','request')
    if ident:
        qs=qs.filter(asset_id=ident)
    if personal or not full_reader(p):
        qs=qs.filter(custody__person=p,kind__in=['ISSUE','RETURN','REASSIGN'])
    return qs

def history_data(h,p,personal=False):
    result={'id':str(h.id),'asset_id':str(h.asset_id),'asset_no':h.after_data['asset_no'],
            'asset_name':h.after_data['name'],'kind':h.kind,'created_at':h.created_at.isoformat()}
    if full_reader(p) and not personal:
        result.update(actor=s.person_data(h.actor),reason=h.reason,before=h.before_data,after=h.after_data)
    if h.request_id:
        from .catalog import request_query
        if request_query(p).filter(id=h.request_id).exists():
            result['request']={'id':str(h.request_id),'number':h.request.number,'title':h.request.title}
    return result

def authorize(p,op,target):
    if op=='asset_action' and not manager(p) and steps.holds(p,get_asset(p,target)): return  # mutate() lets a holder confirm or report only
    require_manager(p)
    if op!='asset_create':
        obj=get_asset(p,target,True)
        from .data_access import can_write
        if not can_write(p,'assets',obj,'custodian'):s.fail('FORBIDDEN','이 자산의 변경 범위를 벗어났습니다.',403)

def replay(p,op,payload,result):
    if payload.get('action')=='RETURN' and not manager(p) and not query(p).filter(id=s.identifier(result['id'])).exists(): return dict(result,allowed_actions=[],can_update=False)
    a=get_asset(p,s.identifier(result['id']))
    current=data(a,p)
    result.update(allowed_actions=current.get('allowed_actions',[]),can_update=manager(p) and a.status not in ('RETIRED','CANCELLED'))
    if payload.get('service_request_id'):
        from .catalog import get_request
        get_request(p,s.identifier(payload['service_request_id']))
    return result

def related_request(p,raw,custody,expected=None):
    person,department=custody
    if not raw:
        return None
    from .catalog import asset_step,get_request,request_staff
    t=get_request(p,s.identifier(raw),True)
    if not request_staff(p,t) and not asset_step(p,t):
        s.fail('FORBIDDEN','연결할 서비스 요청의 처리 권한이 필요합니다.',403)
    if t.status!='IN_PROGRESS' or not (person and t.requested_by_id==person.id or department and t.requested_by.department_id==department.id):
        s.fail('INVALID_ASSET_REQUEST','처리 중인 서비스 요청의 신청자와 자산 수령자(또는 신청자의 부서)가 일치해야 합니다.')
    s.version(t,{'expected_version':expected})
    return t

def log(p,a,kind,reason,request_id,before=None,custody=None,ticket=None,extra=None):
    after={**snapshot(a),**(extra or {})}
    event=AssetHistory.objects.create(organization=p.organization,asset=a,actor=p,kind=kind,reason=reason,
        before_data=before or {},after_data=after,custody=custody,request=ticket)
    s.record(p,a,'ASSET_'+kind,request_id,before or {},after)
    return event

def unused(p,asset_no,manufacturer,serial,own=None):
    """Name the value that is already registered; the database constraints still settle two saves at the same moment."""
    others=Asset.objects.filter(organization=p.organization).exclude(status='CANCELLED').exclude(pk=own)
    if asset_no and others.filter(asset_no=asset_no).exists():s.fail('DUPLICATE_ASSET_NO',f'자산번호 {asset_no}은(는) 이미 등록되어 있습니다. 다른 번호를 입력하십시오.',409)
    if serial and others.filter(manufacturer=manufacturer,serial_number=serial).exists():s.fail('DUPLICATE_SERIAL',f'제조사 {manufacturer}의 일련번호 {serial}은(는) 이미 등록되어 있습니다.',409)

def validate_identity(manufacturer,serial):
    if serial and not manufacturer:
        s.fail('INVALID_SERIAL','일련번호를 입력할 때는 제조사도 입력하십시오.')

def mutate(p,op,payload,request_id,target):
    if op=='asset_create':
        checked=rules.checked(p.organization)
        allowed=['asset_no','name','manufacturer','model','serial_number','location','portal_visible','reason']
        s.check_fields(payload,allowed,['asset_no','name','model','portal_visible','reason',*([] if checked else ['location'])])
        if type(payload['portal_visible']) is not bool:
            s.fail('INVALID_VISIBILITY','공개 여부는 boolean이어야 합니다.')
        manufacturer=s.text(payload,'manufacturer',200,False)
        serial=s.text(payload,'serial_number',200,False)
        validate_identity(manufacturer,serial)
        unused(p,s.text(payload,'asset_no',80),manufacturer,serial)
        a=Asset.objects.create(organization=p.organization,asset_no=s.text(payload,'asset_no',80),name=s.text(payload,'name',200),
            manufacturer=manufacturer,model=s.text(payload,'model',200,rules.model_needed(p.organization)),serial_number=serial,
            location=s.text(payload,'location',200,not checked),portal_visible=payload['portal_visible'],
            status='UNVERIFIED' if checked else 'STOCK')
        log(p,a,'REGISTER',s.text(payload,'reason'),request_id)
        from .objects import created
        created(p,'ASSET',a)
        return data(a,p),201

    a=get_asset(p,target,True)
    before=snapshot(a)
    if op=='asset_update':
        allowed=['name','manufacturer','model','serial_number','portal_visible','reason','expected_version']
        # model/manufacturer/serial may be omitted (e.g. hidden from this editor by a data restriction): kept as stored
        s.check_fields(payload,allowed,['name','portal_visible','reason','expected_version'])
        payload={**{key:getattr(a,key) for key in ('manufacturer','model','serial_number')},**payload}
        s.version(a,payload)
        if a.status in ('RETIRED','CANCELLED'):
            s.fail('INVALID_STATE','폐기하거나 입고를 취소한 자산은 수정할 수 없습니다.',409)
        if type(payload['portal_visible']) is not bool:
            s.fail('INVALID_VISIBILITY','공개 여부는 boolean이어야 합니다.')
        manufacturer=s.text(payload,'manufacturer',200,False)
        serial=s.text(payload,'serial_number',200,False)
        validate_identity(manufacturer,serial)
        from .resource_rules import identity_locked
        model_locked,locked=identity_locked(a)
        if model_locked and (manufacturer!=a.manufacturer or serial!=a.serial_number or s.text(payload,'model',200,False)!=a.model):
            s.fail('IDENTITY_LOCKED','모델·제조사·일련번호는 입고 단계에서만 고칩니다.',409)
        if locked and (manufacturer!=a.manufacturer or serial!=a.serial_number):
            s.fail('IDENTITY_LOCKED','제조사·일련번호 정정은 반납 후에 진행하십시오.',409)
        unused(p,'',manufacturer,serial,a.id)
        a.name=s.text(payload,'name',200);a.model=s.text(payload,'model',200,False)
        a.manufacturer=manufacturer;a.serial_number=serial;a.portal_visible=payload['portal_visible']
        s.bump(a)
        log(p,a,'UPDATE',s.text(payload,'reason'),request_id,before)
        return data(a,p),200

    if payload.get('action')=='ACCEPT': payload={'reason':'',**payload}
    s.check_fields(payload,['action','person_id','department_id','location','reason','expected_version','service_request_id','expected_request_version','stockroom_id','condition','vendor','cost','return_due','lost_at'],
                   ['action','reason','expected_version'])
    s.version(a,payload)
    action=payload['action']
    if not isinstance(action,str) or action not in ['VERIFY','ISSUE','RETURN','MOVE','RETIRE','REPAIR','REPAIRED','CHECK','CANCEL','REASSIGN','ACCEPT','LOSE','FOUND']:
        s.fail('INVALID_ACTION','지원하지 않는 자산 동작입니다.')
    if action not in actions(a):
        s.fail('INVALID_STATE','현재 자산 상태에서 실행할 수 없습니다.',409)
    if not manager(p) and action not in steps.holder_actions(a): require_manager(p)
    by_holder=action=='RETURN' and not manager(p)
    extra={'ISSUE':['person_id','department_id','location','service_request_id','expected_request_version','return_due'],
           'RETURN':['location','service_request_id','expected_request_version','stockroom_id'],
           'MOVE':['location'],'VERIFY':['location'],'RETIRE':[],
           'REPAIR':['vendor'],'REPAIRED':['vendor','cost'],'CHECK':['location','condition','stockroom_id'],'CANCEL':[],
           'REASSIGN':['person_id','department_id','location','return_due'],'ACCEPT':[],'LOSE':['lost_at'],'FOUND':[]}[action]
    s.check_fields(payload,['action','reason','expected_version']+([] if by_holder else extra))
    if payload.get('service_request_id') is not None:
        s.identifier(payload['service_request_id'])
    if 'expected_request_version' in payload and not payload.get('service_request_id'):
        s.fail('INVALID_INPUT','서비스 요청 없이 요청 버전을 지정할 수 없습니다.')
    active_custody=AssetCustody.objects.select_for_update().filter(asset=a,returned_at__isnull=True).first()
    held=bool(a.custodian_id or a.department_id)
    if held!=bool(active_custody) or active_custody and (active_custody.person_id,active_custody.department_id)!=(a.custodian_id,a.department_id):
        s.fail('INVALID_CUSTODY','자산 상태와 현재 지급 기록이 일치하지 않습니다.',409)
    reason=s.text(payload,'reason',10000,action!='ACCEPT') or '인수 확인'
    old=a.status
    custody=None;ticket=None;extra=None
    if action=='ISSUE':
        person,department=steps.recipient(p,a,payload)
        if active_custody:
            s.fail('ASSET_ALREADY_ISSUED','이미 지급된 자산입니다.',409)
        ticket=related_request(p,payload.get('service_request_id'),(person,department),payload.get('expected_request_version'))
        a.location=s.text(payload,'location',200)
        a.status='IN_USE';a.custodian=person;a.department=department
        custody=AssetCustody.objects.create(organization=p.organization,asset=a,person=person,department=department,issued_by=p,
            issue_request=ticket,issue_location=a.location,issue_reason=reason,return_due=steps.return_date(payload.get('return_due')))
        if ticket:
            TicketResource.objects.get_or_create(organization=p.organization,ticket=ticket,asset=a)
    elif action=='RETURN':
        custody=active_custody
        ticket=related_request(p,payload.get('service_request_id'),(custody.person,custody.department),payload.get('expected_request_version')) if payload.get('service_request_id') else custody.issue_request
        if not by_holder: a.location=s.text(payload,'location',200)
        moment=timezone.now()
        if moment<custody.created_at:
            s.fail('INVALID_CUSTODY_TIME','반납 시각은 지급 시각보다 이전일 수 없습니다.',409)
        custody.returned_at=moment;custody.returned_by=p
        custody.return_location=a.location;custody.return_reason=reason
        a.status=rules.returned_status(a);a.custodian=None;a.department=None
    elif action in ('MOVE','VERIFY'):
        if payload.get('person_id') or payload.get('service_request_id'):
            s.fail('INVALID_INPUT','이 동작에는 수령자·서비스 요청을 지정할 수 없습니다.')
        a.location=s.text(payload,'location',200)
        if action=='VERIFY':
            a.status='STOCK'
    elif action=='RETIRE':
        if payload.get('person_id') or payload.get('service_request_id'):
            s.fail('INVALID_INPUT','이 동작에는 수령자·서비스 요청을 지정할 수 없습니다.')
        rules.disposable(a)
        if active_custody:  # lost: nobody can hand it back
            custody=active_custody
            steps.close_custody(p,a,custody,'분실 폐기: '+reason)
            a.custodian=None;a.department=None
        a.status='RETIRED'
    elif action=='CANCEL':
        a.status='CANCELLED'
    elif action=='REASSIGN': custody=steps.reassign(p,a,active_custody,payload,reason)
    elif action=='ACCEPT': custody=active_custody;steps.accept(p,a,custody)
    elif action=='LOSE': custody=active_custody;steps.lose(a,payload)
    elif action=='FOUND': custody=active_custody;steps.found(a)
    elif action=='REPAIR':
        extra={'vendor':s.text(payload,'vendor',200,False)}  # the reason is the symptom
        a.status='IN_REPAIR'
    elif action=='REPAIRED':
        extra={'vendor':s.text(payload,'vendor',200,False),'cost':cost(payload.get('cost'))}  # the reason is the result
        a.status='IN_USE' if held else 'STOCK'
    elif action=='CHECK':
        if payload.get('condition') not in rules.CONDITIONS: s.fail('INVALID_FIELD','확인한 상태를 고르십시오.')
        extra={'condition':payload['condition']}
        if 'location' in payload and not hasattr(a,'stock_record'): a.location=s.text(payload,'location',200)
        a.status='STOCK'
        custody=a.custodies.filter(returned_at__isnull=False).order_by('-returned_at').first()
    from .stage_actions import leaving
    leaving('ASSET',a,old)
    from .procurement import synchronize_asset
    synchronize_asset(p,a,action,payload,ticket,old,by_holder)
    if action=='RETURN':
        custody.return_location=a.location
        custody.save()
    s.bump(a)
    if payload.get('service_request_id'):
        TicketResource.objects.get_or_create(organization=p.organization,ticket=ticket,asset=a)
        previous_version=ticket.row_version
        s.bump(ticket)
        s.record(p,ticket,'ASSET_'+action+'_LINKED',request_id,{'version':previous_version},
                 {'version':ticket.row_version,'asset_id':str(a.id)})
    log(p,a,action,reason,request_id,before,custody,ticket,extra)
    announce(p,a,action,custody,reason)
    return data(a,p),200

def cost(raw):
    if raw in (None,''): return None
    from decimal import Decimal,InvalidOperation
    try: value=Decimal(str(raw))
    except InvalidOperation: value=Decimal(-1)
    if not value.is_finite() or not 0<=value<10**12: s.fail('INVALID_FIELD','수리 비용은 0 이상의 금액입니다.')
    return str(value)

def announce(p,a,action,custody,reason):
    """The holder learns that the repair ended or that the returned asset was checked."""
    from .process_marks import tell
    steps.announce(p,a,action,custody,reason)
    if action=='REPAIRED' and a.custodian_id: tell('ASSET',a,[a.custodian],'자산 수리 완료','수리 결과: '+reason,skip=p.id)
    if action=='CHECK' and custody and custody.person_id: tell('ASSET',a,[custody.person],'자산 반납 확인','반납한 자산을 확인했습니다.',skip=p.id)

def request_asset_events(p,t):
    events=AssetHistory.objects.filter(organization=p.organization,request=t,kind__in=['ISSUE','RETURN']).order_by('created_at')
    visible=query(p)
    return [{'asset_id':str(h.asset_id),'asset_no':h.after_data['asset_no'],'name':h.after_data['name'],
             'action':h.kind,'created_at':h.created_at.isoformat(),'can_view':visible.filter(id=h.asset_id).exists()} for h in events]
