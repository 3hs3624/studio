import uuid
from django.test import TestCase,override_settings
from .tests import Fixtures
from .models import (Department,Person,ProcessDefinition,ProcessVersion,ProcessRun,ProcessTask,ProcessAssignment,ProcessVote,RoleDataPolicy,Ticket,RequestApproval,RoleGrant)

@override_settings(SECURE_SSL_REDIRECT=False)
class DashboardTaskTests(Fixtures,TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        cls.dept=Department.objects.create(organization=cls.org,code='REQUEST',name='요청부서')
        cls.other_dept=Department.objects.create(organization=cls.org,code='OTHER',name='다른부서')
        Person.objects.filter(id__in=[cls.admin.id,cls.agent.id,cls.employee.id]).update(department=cls.dept)
        Person.objects.filter(id=cls.manager.id).update(department=cls.other_dept)
        definition=ProcessDefinition.objects.create(organization=cls.org,kind='WORKFLOW',code='DASH',name='검증 프로세스',draft_author=cls.admin,draft={})
        version=ProcessVersion.objects.create(organization=cls.org,definition=definition,version=1,graph={},digest='test',published_by=cls.admin,reviewed_by=cls.peer,reason='검증')
        cls.workflow_run=ProcessRun.objects.create(organization=cls.org,version=version,started_by=cls.employee,title='조회 가능한 할 일',graph={},data={})
        cls.tasks={}
        for key,people in [('mine',[cls.admin]),('dept',[cls.agent]),('other',[cls.manager]),('multi',[cls.admin,cls.agent])]:
            task=ProcessTask.objects.create(organization=cls.org,run=cls.workflow_run,node_key=key,label=key,kind='TASK',selector={'kind':'USER','ids':[str(p.id) for p in people]},person_ids=[str(p.id) for p in people],due_at=None)
            ProcessAssignment.objects.bulk_create([ProcessAssignment(organization=cls.org,task=task,person=p) for p in people]);cls.tasks[key]=task
        ProcessVote.objects.create(organization=cls.org,task=cls.tasks['multi'],actor=cls.admin,decision='COMPLETE')
        done=ProcessTask.objects.create(organization=cls.org,run=cls.workflow_run,node_key='done',label='완료 작업',kind='TASK',status='COMPLETED',due_at=None)
        ProcessAssignment.objects.create(organization=cls.org,task=done,person=cls.admin)
    def setUp(self):self.client.force_login(self.admin.user)
    def test_scope_counts_deduplicate_assignments_and_exclude_own_vote(self):
        for scope,count in [('all',4),('department',3),('mine',1)]:
            with self.subTest(scope=scope):
                response=self.client.get('/?todo_scope='+scope);self.assertEqual(response.status_code,200)
                self.assertEqual(response.context['todo_total'],count);self.assertEqual(len(response.context['todo_rows']),count)
        self.assertEqual(self.client.get('/').context['todo_scope'],'mine')
        self.assertEqual(self.client.get('/?todo_scope=invalid').context['todo_scope'],'mine')
    def test_without_a_department_the_department_scope_shows_my_own_work(self):
        from django.utils import timezone
        from .models import ChangeApproval,ChangeRequest,Problem
        now=timezone.now()
        problem=Problem.objects.create(organization=self.org,number='PRB-DASH-9',title='부서 없는 사람의 문제',status='ANALYSIS',created_by=self.employee,assignee=self.admin,group=self.group)
        change=ChangeRequest.objects.create(organization=self.org,number='CHG-DASH-9',title='부서 없는 사람의 결재',status='APPROVAL',requested_by=self.employee,group=self.group,planned_start=now,planned_end=now+timezone.timedelta(hours=1))
        ChangeApproval.objects.create(organization=self.org,change=change,approver=self.admin)
        Person.objects.filter(pk=self.admin.id).update(department=None)
        RoleGrant.objects.get_or_create(organization=self.org,person=self.admin,role='SERVICE_MANAGER')
        from .access_cache import clear
        clear()
        self.client.force_login(self.admin.user)
        mine=self.client.get('/').context['todo_counts'];response=self.client.get('/?todo_scope=department')
        self.assertGreaterEqual(mine['work'],2);self.assertGreaterEqual(mine['approvals'],1)
        self.assertEqual(response.context['todo_counts'],mine)
        self.assertContains(response,problem.title);self.assertContains(response,change.title);self.assertContains(response,'소속 부서가 등록되지 않아 내 할 일만 표시합니다')
    def test_all_never_bypasses_existing_run_read_policy(self):
        private=ProcessRun.objects.create(organization=self.org,version=self.workflow_run.version,started_by=self.peer,title='비공개 워크플로우',graph={},data={})
        task=ProcessTask.objects.create(organization=self.org,run=private,node_key='private',label='비공개 단계',kind='TASK',due_at=None)
        ProcessAssignment.objects.create(organization=self.org,task=task,person=self.manager)
        self.client.force_login(self.agent.user)
        response=self.client.get('/?todo_scope=all');self.assertNotContains(response,'비공개 워크플로우')
        RoleDataPolicy.objects.create(organization=self.org,role_key='AGENT',menu_key='workflow-inbox',read_scope='NONE',write_scope='NONE')
        from .access_cache import clear
        clear();self.client.force_login(self.agent.user);response=self.client.get('/?todo_scope=all');self.assertEqual(response.status_code,200);self.assertEqual(response.context['todo_total'],0)
    def test_legacy_requests_and_incidents_use_same_scope(self):
        pending=Ticket.objects.create(organization=self.org,type='SERVICE_REQUEST',number='SR-DASH-1',title='기존 결재',status='PENDING_APPROVAL',requested_by=self.employee,group=self.group)
        RequestApproval.objects.create(organization=self.org,ticket=pending,approver=self.agent,status='PENDING')
        response=self.client.get('/?todo_scope=department');self.assertEqual(response.context['todo_counts']['approvals'],1)
        self.assertEqual(self.client.get('/?todo_scope=mine').context['todo_counts']['approvals'],0)
        Ticket.objects.create(organization=self.org,number='INC-DASH-1',title='내 장애 처리',status='ASSIGNED',requested_by=self.admin,assignee=self.admin,group=self.group)
        self.assertEqual(self.client.get('/?todo_scope=mine').context['todo_counts']['work'],2)
    def test_widget_on_portal_and_service_dashboard_and_tenant_isolation(self):
        foreign_definition=ProcessDefinition.objects.create(organization=self.other_org,kind='WORKFLOW',code='FOREIGN_DASH',name='외부 프로세스',draft_author=self.foreign,draft={})
        foreign_version=ProcessVersion.objects.create(organization=self.other_org,definition=foreign_definition,version=1,graph={},digest='foreign',published_by=self.foreign,reviewed_by=self.foreign,reason='검증')
        foreign_run=ProcessRun.objects.create(organization=self.other_org,version=foreign_version,started_by=self.foreign,title='외부 조직 할 일',graph={},data={})
        foreign_task=ProcessTask.objects.create(organization=self.other_org,run=foreign_run,node_key='foreign',label='foreign',kind='TASK',due_at=None)
        ProcessAssignment.objects.create(organization=self.other_org,task=foreign_task,person=self.foreign)
        for path in ['/?todo_scope=all','/systems/service?todo_scope=all']:
            response=self.client.get(path);self.assertEqual(response.status_code,200);self.assertContains(response,'aria-label="할 일 조회 범위"');self.assertContains(response,'todo_scope=department');self.assertNotContains(response,'외부 조직 할 일')

    def test_linked_request_is_not_counted_twice_and_self_approval_excluded(self):
        ticket=Ticket.objects.create(organization=self.org,type='SERVICE_REQUEST',number='SR-LINKED',title='연결된 요청',status='IN_PROGRESS',requested_by=self.employee,assignee=self.admin,group=self.group)
        linked=ProcessRun.objects.create(organization=self.org,version=self.workflow_run.version,started_by=self.employee,title='연결 요청 태스크',graph={},data={},ticket=ticket)
        linked_task=ProcessTask.objects.create(organization=self.org,run=linked,node_key='linked',label='연결 업무',kind='TASK',due_at=None)
        ProcessAssignment.objects.create(organization=self.org,task=linked_task,person=self.admin)
        response=self.client.get('/?todo_scope=all');self.assertEqual(response.context['todo_counts'],dict(work=5,approvals=0));self.assertContains(response,'연결된 요청');self.assertNotContains(response,'연결 업무')
        own=ProcessRun.objects.create(organization=self.org,version=self.workflow_run.version,started_by=self.admin,title='본인 신청 결재',graph={},data={})
        task=ProcessTask.objects.create(organization=self.org,run=own,node_key='approval',label='자가 결재',kind='APPROVAL',due_at=None)
        ProcessAssignment.objects.create(organization=self.org,task=task,person=self.admin)
        self.assertNotContains(self.client.get('/?todo_scope=mine'),'본인 신청 결재')

    def test_block_is_the_sum_of_the_two_menu_entries(self):
        """나의 처리현황 + 결재함 = 내가 할 일, with work the block did not count before: a problem and a change to approve (ADR-112)."""
        from .models import ChangeApproval,ChangeRequest,Problem
        from .my_work import count
        from django.utils import timezone
        before=self.client.get('/').context
        Problem.objects.create(organization=self.org,number='PB-DASH-1',title='내 문제',created_by=self.peer,assignee=self.admin,group=self.group,status='ANALYSIS')
        RoleGrant.objects.get_or_create(organization=self.org,person=self.admin,role='SERVICE_MANAGER')
        from .access_cache import clear
        clear()
        now=timezone.now()
        change=ChangeRequest.objects.create(organization=self.org,number='CH-DASH-1',title='결재할 변경',requested_by=self.peer,assignee=self.agent,group=self.group,status='APPROVAL',planned_start=now,planned_end=now+timezone.timedelta(hours=1))
        ChangeApproval.objects.create(organization=self.org,change=change,approver=self.admin)
        self.client.force_login(self.admin.user)
        response=self.client.get('/');mine=response.context
        self.assertEqual(mine['todo_counts'],dict(work=count(self.admin,'work'),approvals=count(self.admin,'approvals')))
        self.assertEqual((mine['todo_counts']['work'],mine['todo_counts']['approvals']),(before['todo_counts']['work']+1,before['todo_counts']['approvals']+1))
        self.assertEqual(mine['todo_total'],sum(mine['todo_counts'].values()))
        self.assertContains(response,'결재할 변경');self.assertContains(response,'내 문제')
        totals=[self.client.get('/?todo_scope='+scope).context['todo_total'] for scope in ('mine','department','all')]
        self.assertEqual(totals,sorted(totals))
        self.assertGreater(totals[1],totals[0])  # the agent of the same department handles the change

    def test_records_of_my_group_wait_in_my_work_until_somebody_takes_them(self):
        """U-10: what nobody took yet stands in 나의 처리현황 of the group, by the nearest date, and leaves it when one takes it."""
        from .models import AdminAccess,Membership
        from .my_work import count,page
        from .access_cache import clear
        before=count(self.agent,'work'),count(self.admin,'work')
        ticket=Ticket.objects.create(organization=self.org,number='INC-QUEUE-1',title='담당자를 기다리는 장애',status='ASSIGNED',requested_by=self.employee,group=self.group)
        self.assertEqual(count(self.agent,'work'),before[0]+1)
        view=page(self.agent,'work',{})
        self.assertIn('담당자를 기다리는 장애',[row['title'] for row in view['rows']])
        self.assertTrue(view['dated'])
        self.assertFalse(page(self.agent,'work',{'scope':'ALL'})['dated'])
        self.assertEqual(count(self.admin,'work'),before[1])  # not of this group
        # a group the installation gave to the administrator does not fill the list; one given by a person does
        RoleGrant.objects.get_or_create(organization=self.org,person=self.admin,role='AGENT')
        Membership.objects.create(organization=self.org,group=self.group,person=self.admin)
        given=AdminAccess.objects.create(organization=self.org,person=self.admin,group=self.group)
        clear();self.assertEqual(count(self.admin,'work'),before[1])
        given.delete()
        clear();self.assertEqual(count(self.admin,'work'),before[1]+1)
        Ticket.objects.filter(pk=ticket.pk).update(assignee=self.admin,status='IN_PROGRESS')
        self.assertEqual((count(self.agent,'work'),count(self.admin,'work')),(before[0],before[1]+1))
