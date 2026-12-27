from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.http import HttpResponse
from django.db.models import Q
from .views import context
from . import services as s,process_engine as engine
from .permissions import require,allowed
from .models import (Person,Group,Department,ProcessDefinition,ProcessVersion,ProcessReview,ProcessRun,ProcessTask,ProcessBinding,ProcessRetirement,ProcessVote)
from .access_graph import departments_tree
from .models import IntegrationVersion


def versions(actor,kind):return ProcessVersion.objects.filter(organization=actor.organization,definition__kind=kind,definition__active=True,processretirement__isnull=True).filter(graph__stage_only__isnull=True,graph__use__isnull=True).select_related('definition').order_by('definition__name','-version')

def record_targets(actor,value,kind):
    """People a step can take from the business record: by the object of the workflow, or all roles for an approval line."""
    from .stages import PERSON_LABELS,RECORD_ROLES,record_roles
    if kind=='APPROVAL':return [dict(id=k,name=v) for k,v in {**PERSON_LABELS,**RECORD_ROLES}.items()]
    key=value.draft.get('object_key') if value and kind=='WORKFLOW' else None
    try:return record_roles(actor.organization,key) if key else []
    except s.BusinessError:return []


@login_required
def manage(request,kind='WORKFLOW',id=None,new=False):
    try:
        c=context(request);actor=c['actor'];require(actor,'workflow.manage')
        value=engine.definition(actor,id) if id else None
        if value and value.kind!=kind:s.fail('NOT_FOUND','정의 유형이 다릅니다.',404)
        base={'WORKFLOW':'/console/workflows','APPROVAL':'/console/approval-lines','SCREEN':'/console/screens'}[kind]
        c.update(process_kind=kind,process_base=base,process_title={'WORKFLOW':'워크플로우 관리','SCREEN':'화면 관리','APPROVAL':'결재선 관리'}[kind])
        if not id:
            if new or request.GET.get('new')=='1':
                graph={'fields':[],'read_only':[],'columns':3} if kind=='SCREEN' else {'stages':[]} if kind=='APPROVAL' else {'start':'start','fields':[],'nodes':[{'key':'start','label':'시작','type':'START','next':'end'},{'key':'end','label':'종료','type':'END'}]}
                c['initial_graph']=graph
                if kind=='WORKFLOW':
                    from .stages import drivable
                    c['drivable_objects']=drivable(actor.organization)
                return render(request,'desk/process-create.html',c)
            query=ProcessDefinition.objects.filter(organization=actor.organization,kind=kind).select_related('published','draft_author__profile')
            search=request.GET.get('q','').strip()[:100];state=request.GET.get('state','all')
            if search:query=query.filter(Q(name__icontains=search)|Q(code__icontains=search))
            if state in ('active','inactive'):query=query.filter(active=state=='active')
            else:state='all'
            from django.core.paginator import Paginator
            page=Paginator(query.order_by('name','id'),25).get_page(request.GET.get('page'))
            for definition in page.object_list:
                definition.draft_status='검증 오류' if definition.validation_errors else '미게시 초안' if not definition.published else '게시본과 동일' if engine.digest(definition.draft)==definition.published.digest else '변경된 초안'
            c.update(definition_page=page,search=search,state=state,list_query=request.GET.copy())
            c['list_query'].pop('page',None);c['list_query']=c['list_query'].urlencode()
            if kind=='APPROVAL':
                from .approval_lines import describe
                for definition in page.object_list:definition.applies_to=describe(definition.published.graph if definition.published else definition.draft)
            if kind=='WORKFLOW':
                from .stage_actions import overview
                c['stage_workflows']=overview(actor.organization)
            return render(request,'desk/process-list.html',c)
        tab=request.GET.get('tab','design')
        if tab not in ('design','versions','bindings','runs'):s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
        from .identity_views import tabs
        c.update(**tabs(base+'/'+str(id) if id else base,tab,[('design','설계·초안'),('versions','버전·검토·게시'),('bindings','업무 메뉴 연결'),('runs','실행 현황')]),
            process_kind=kind,process_base=base,process_definition=value,
            process_versions=value.versions.order_by('-version') if value else [],screen_versions=versions(actor,'SCREEN'),approval_versions=versions(actor,'APPROVAL'),workflow_versions=versions(actor,'WORKFLOW'))
        from .organization_views import catalog
        targets={'USER':[{'id':str(p.id),'name':p.display_name+' · '+p.user.username} for p in Person.objects.filter(organization=actor.organization,active=True,user__is_active=True).select_related('profile','user')],
          'ROLE':[{'id':r['key'],'name':r['name']} for r in catalog(actor)],'GROUP':[{'id':str(g.id),'name':g.name} for g in Group.objects.filter(organization=actor.organization,active=True)],
          'RECORD':record_targets(actor,value,kind),
          'DEPARTMENT':[{'id':str(d.id),'name':d.indent+d.name} for d in departments_tree(actor.organization) if d.active]}
        c.update(process_api_options=[dict(id=str(v.id),label=v.definition.name+' · v'+str(v.version)) for v in IntegrationVersion.objects.filter(organization=actor.organization,definition__active=True).select_related('definition')],process_screen_options=[dict(id=str(v.id),label=v.definition.name+' · v'+str(v.version),graph=v.graph) for v in versions(actor,'SCREEN')],process_approval_options=[dict(id=str(v.id),label=v.definition.name+' · v'+str(v.version)) for v in versions(actor,'APPROVAL')],process_workflow_options=[dict(id=str(v.id),label=v.definition.name+' · v'+str(v.version)) for v in versions(actor,'WORKFLOW')],process_targets=targets,process_draft=value.draft if value else {'fields':[],'read_only':[],'columns':3} if kind=='SCREEN' else {'stages':[]} if kind=='APPROVAL' else {'start':'start','fields':[],'nodes':[{'key':'start','label':'시작','type':'START','next':'end'},{'key':'end','label':'종료','type':'END'}]},
          process_reviews=ProcessReview.objects.filter(definition=value).select_related('reviewer').order_by('-created_at')[:20] if value else [],
          binding=ProcessBinding.objects.filter(organization=actor.organization,menu_key='service-request').select_related('version__definition').first(),
          process_runs=ProcessRun.objects.filter(organization=actor.organization,version__definition=value).order_by('-created_at')[:100] if value else ProcessRun.objects.filter(organization=actor.organization).order_by('-created_at')[:100])
        from .data_types import catalogue,SCREEN_TYPES
        if value:
            from .configuration_impact import process_impact
            c['configuration_impact']=process_impact(value)
        if value and value.draft.get('stage_only'):
            from .stage_actions import current_draft,designer
            c['stage_designer']=designer(value.draft['object_key'],c['org']);c['process_draft']=current_draft(value)
        if value and value.draft.get('staged') and value.draft.get('object_key'):
            from .stages import designer as flow_designer
            c['stage_flow']=flow_designer(actor.organization,value.draft['object_key'])
        if kind=='APPROVAL':
            from .approval_lines import designer as line_designer
            c['line_uses']=line_designer(actor.organization)
        c['process_field_types']=[item for item in catalogue() if item['key'] in SCREEN_TYPES]
        return render(request,'desk/process-manage.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)

@login_required
def inbox(request,id=None):
    try:
        c=context(request);actor=c['actor'];require(actor,'workflow.use')
        from .models import Delegation
        from django.utils import timezone as tz
        c['my_delegations']=Delegation.objects.filter(organization=actor.organization,person=actor,active=True,ends_at__gt=tz.now()).select_related('delegate').order_by('starts_at')
        c['delegate_candidates']=Person.objects.filter(organization=actor.organization,active=True,user__is_active=True).exclude(id=actor.id).select_related('profile').order_by('profile__full_name')
        c['available_processes']=[d for d in ProcessDefinition.objects.filter(organization=actor.organization,kind='WORKFLOW',active=True,published__isnull=False,published__processretirement__isnull=True).select_related('published') if not d.published.graph.get('catalog_only') and not d.published.graph.get('stage_only')]
        if id:
            run=engine.run_for(actor,id)
            from .contacts import in_run
            held=in_run(actor,run,run.data);run.title=in_run(actor,run,run.title)
            tasks=list(run.tasks.order_by('created_at','id'))
            for task in tasks:
                task.can_act=task.status=='OPEN' and task.kind in ('TASK','APPROVAL') and str(actor.id) in task.person_ids and actor.id in engine.recipients(actor,task.selector,run) and not (task.kind=='APPROVAL' and actor.id in engine.barred(run)) and not ProcessVote.objects.filter(task=task,actor=actor).exists()
                task.participants=Person.objects.filter(organization=actor.organization,id__in=task.person_ids).select_related('profile')
                task.children=list(ProcessRun.objects.filter(organization=actor.organization,id__in=task.child_ids).select_related('version__definition'))
                for child in task.children:child.title=in_run(actor,child,child.title)
                node=next(n for n in run.graph['nodes'] if n['key']==task.node_key)
                task.output_fields=[{**field,'value':held.get(field['key'],''),'display_json':__import__('json').dumps(held[field['key']],ensure_ascii=False) if field['type'] in ('json','entityset') and field['key'] in held else '', 'required':True,'read_only':False} for field in run.graph.get('fields',[]) if field['key'] in node.get('output_mapping',{})]
                screen=node.get('screen') or run.graph.get('screen') or {}
                task.screen_columns=screen.get('columns',2)
                task.screen_layout_mode=screen.get('layout',{}).get('mode','sections')
                task.fields=engine.task_fields(actor,run,node,task,task.can_act)
                task.complete_label=node.get('complete_label')
                if task.can_act:
                    from .stages import task_inputs
                    task.stage_inputs=task_inputs(run,node,actor=actor)
                from .screen_layout import visible_groups
                task.screen_groups=visible_groups(screen,task.fields)
            parent=run.parent_task.run if run.parent_task_id else None
            if parent:parent.title=in_run(actor,parent,parent.title)
            c.update(process_run=run,run_tasks=tasks,run_events=run.events.select_related('actor').order_by('created_at','id'),can_manage_process=allowed(actor,'workflow.manage'),can_cancel_process=run.started_by_id==actor.id or allowed(actor,'workflow.manage'),reassign_people=Person.objects.filter(organization=actor.organization,active=True,user__is_active=True).select_related('profile'),run_parent=parent)
        else:
            query=ProcessRun.objects.filter(organization=actor.organization).select_related('version__definition','started_by')
            if not allowed(actor,'workflow.manage'):query=query.filter(Q(started_by=actor)|Q(tasks__assignments__person=actor)).distinct()
            from .data_access import restrict
            query=restrict(actor,'workflow-inbox',query,'started_by','tasks__assignments__person_id')
            scope=request.GET.get('scope','all')
            if scope=='assigned':query=query.filter(tasks__assignments__person=actor,tasks__status='OPEN').distinct()
            elif scope=='mine':query=query.filter(started_by=actor)
            from django.core.paginator import Paginator
            c['run_page']=Paginator(query.order_by('-created_at','-id'),25).get_page(request.GET.get('page',1));c['run_scope']=scope
            from .contacts import in_run
            for run in c['run_page']:run.title=in_run(actor,run,run.title)
            start=request.GET.get('start')
            if start:
                value=engine.version(actor,start,'WORKFLOW',True)
                graph=engine.compile_graph(actor,value)
                from .data_types import default_value
                import json
                graph['fields']=[dict(f,value=default_value(f,actor) if ('default' in f or 'default_function' in f) else '',display_json=json.dumps(default_value(f),ensure_ascii=False) if f['type'] in ('json','entityset') and 'default' in f else '') for f in graph.get('fields',[])]
                c.update(start_version=value,start_graph=graph)
        return render(request,'desk/process-inbox.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)
