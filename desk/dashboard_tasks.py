"""Dashboard task scopes narrow existing read access; they never grant access."""
from django.db.models import Q,Exists,OuterRef,F
from .permissions import allowed
from .menu_access import path_allowed
from .models import ProcessRun,ProcessTask,ProcessAssignment,ProcessVote

SCOPES=(('all','전체'),('department','부서'),('mine','나'))


def visible_runs(actor):
    query=ProcessRun.objects.filter(organization=actor.organization)
    if not allowed(actor,'workflow.manage'):
        query=query.filter(Q(started_by=actor)|Q(tasks__assignments__person=actor)).distinct()
    from .data_access import restrict
    return restrict(actor,'workflow-inbox',query,'started_by','tasks__assignments__person_id')


def scoped_people(query,actor,scope,path):
    own=Q(**{path+'_id':actor.id})
    if scope=='mine' or scope=='department' and not actor.department_id:return query.filter(own)
    if scope=='department':return query.filter(own|Q(**{path+'__department_id':actor.department_id}))  # mine always belong to it
    return query


def workflow_tasks(actor,scope):
    if not allowed(actor,'workflow.use') or not path_allowed(actor,'/processes'):return ProcessTask.objects.none()
    pending=ProcessAssignment.objects.filter(organization=actor.organization,person__organization=actor.organization,person__active=True,person__user__is_active=True)
    votes=ProcessVote.objects.filter(task_id=OuterRef('task_id'),actor_id=OuterRef('person_id'),organization=actor.organization)
    pending=pending.annotate(_voted=Exists(votes)).filter(_voted=False)
    from .delegations import own_allowed,standing_in
    own=Q(task__kind='APPROVAL',task__run__started_by_id=F('person_id'))  # 본인 승인 금지; as somebody's delegate it is a choice (ADR-120)
    pending=pending.annotate(_deputy=Exists(standing_in(OuterRef('person_id')))).exclude(own&Q(_deputy=False)) if own_allowed(actor) else pending.exclude(own)
    pending=scoped_people(pending,actor,scope,'person')
    query=ProcessTask.objects.filter(organization=actor.organization,status='OPEN',kind__in=['TASK','APPROVAL'],run_id__in=visible_runs(actor).filter(status__in=['ACTIVE','BLOCKED']).values('id'))
    query=query.annotate(_pending=Exists(pending.filter(task_id=OuterRef('pk'))))
    if scope=='all':return query.filter(Q(_pending=True)|Q(assignments__isnull=True)).distinct()
    return query.filter(_pending=True)


def in_workflow(actor):
    """Records whose stages a workflow moves: their open step represents them, once, for those who see workflow steps."""
    if not allowed(actor,'workflow.use') or not path_allowed(actor,'/processes'):return ProcessRun.objects.none().values('object_id')
    return ProcessRun.objects.filter(organization=actor.organization,object_id__isnull=False,status__in=['ACTIVE','BLOCKED'],graph__staged=True).values('object_id')


def dashboard(actor,request):
    scope=request.GET.get('todo_scope','mine')
    if scope not in dict(SCOPES):scope='mine'
    query=request.GET.copy();query.pop('todo_scope',None);query.pop('todo_page',None)
    tabs=[]
    for key,label in SCOPES:
        params=query.copy();params['todo_scope']=key
        tabs.append(dict(key=key,label=label,url='?'+params.urlencode()+'#dashboard-tasks'))
    from .menu_layout import title_of
    from .my_work import VIEWS,home_tasks,newest
    parts=home_tasks(actor,scope)
    counts={key:sum(rows.count() for rows,_ in part) for key,part in parts.items()}
    # The two menu entries whose numbers the block adds up, by the names the menu gives them.
    links=[dict(label=title_of(actor.organization,'/tasks/'+key,VIEWS[key]['title']),count=counts[key],url='/tasks/'+key) for key in counts] if scope=='mine' else []
    return dict(todo_scope=scope,todo_tabs=tabs,todo_total=sum(counts.values()),todo_counts=counts,todo_links=links,todo_rows=newest([x for part in parts.values() for x in part],10),todo_department_missing=scope=='department' and not actor.department_id)
