"""List columns and filters, the record head and the stage records of the process screens; when a new workflow version
applies (ADR-070)."""
from datetime import timedelta

from django.utils import timezone

from . import process_lists as pl, stage_actions as sa, standard_process
from .models import MetaApp, Problem, ProblemIncident, ProcessVersion, RoleGrant, Ticket
from .test_standard_process import StandardProcessTests as Std
from .test_incident_problem_standard import Base


class ProcessListTests(Base):
    def new(self, title='메일 안 됨', expected=201, **data): return super().new(title, expected, **dict(dict(impact=2, urgency=2), **data))

    def page(self, actor, path):
        self.client.force_login(actor.user)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.content.decode()[:300])
        return response

    def place(self, key, *columns):
        from .metadata import ensure
        ensure(self.org)
        MetaApp.objects.filter(organization=self.org, code=key).update(list_columns=list(columns))

    def test_columns_of_the_standard_can_be_placed(self):
        t = self.dispatched(impact=1, urgency=1)
        self.act(self.agent, t, 'START')
        self.place('INCIDENT', 'number', 'stage', 'progress', 'title', 'priority', 'remaining', 'group', 'assignee', 'registrar', 'created_at')
        page = self.page(self.agent, '/work/incidents')
        for label in ('번호', '단계', '진행', '제목', '우선순위', '남은 시간', '담당 그룹', '담당자', '등록자'): self.assertContains(page, f'data-label="{label}"')
        self.assertContains(page, '진행 중'); self.assertContains(page, self.employee.display_name)
        self.assertEqual((pl.stage_name('INCIDENT', t), pl.progress('INCIDENT', t)), ('처리', '진행 중'))

    def test_every_process_list_shows_its_columns(self):
        self.dispatched()
        for key, (_, name, owners, own) in standard_process.COLUMNS.items():
            self.place(key, 'number', 'stage', 'progress', name, *[c for c in own if c not in ('service', 'target_date')], *owners, 'registrar', 'created_at')
        for path in ('/work/incidents', '/work/requests', '/work/problems', '/work/changes', '/work/releases', '/work/change-tasks'):
            self.assertContains(self.page(self.manager, path), '<th>진행</th>')

    def test_progress_says_how_a_record_stands(self):
        t = self.dispatched()
        self.act(self.agent, t, 'START')
        self.act(self.agent, t, 'WAIT', hold_reason='REQUESTER', resume_on=(timezone.localdate() + timedelta(days=3)).isoformat(), reason='답변 대기')
        self.assertEqual((pl.stage_name('INCIDENT', t), pl.progress('INCIDENT', t)), ('처리', '진행 중 · 보류'))
        self.assertContains(self.page(self.manager, '/work/incidents?mark=PENDING'), t.number)
        self.assertNotContains(self.page(self.manager, '/work/incidents?mark=RETURNED'), t.number)
        self.assertContains(self.page(self.manager, f'/work/incidents?group={self.group.id}'), t.number)
        head = self.page(self.agent, f'/work/incidents/{t.id}')
        self.assertContains(head, '<dt>진행</dt><dd>진행 중 · 보류</dd>')
        other = self.dispatched('두 번째')
        self.act(self.manager, other, 'CANCEL', reason='중복 접수')
        self.assertEqual((pl.stage_name('INCIDENT', other), pl.progress('INCIDENT', other)), ('종료', '완료 · 취소'))

    def test_a_hidden_attribute_hides_the_column_read_from_it(self):
        from unittest import mock
        self.dispatched()
        self.place('INCIDENT', 'title', 'registrar')
        with mock.patch('desk.objects.hidden_keys', return_value={'requested_by'}):
            self.assertNotContains(self.page(self.agent, '/work/incidents'), f'<td data-label="등록자">{self.employee.display_name}')

    def test_problem_counts_its_incidents(self):
        t = self.dispatched()
        problem = Problem.objects.create(organization=self.org, number='PRB-9', title='반복', description='x', priority=2, group=self.group, created_by=self.manager)
        ProblemIncident.objects.create(organization=self.org, problem=problem, ticket=t)
        self.assertEqual(pl.columns('PROBLEM')['incident_count'][1]({}, problem), 1)


class StageRecordTests(Base):
    """With the standard package installed."""
    setUpTestData = classmethod(Std.setUpTestData.__func__)
    install, move = Std.install, Std.move

    def new(self, title='메일 안 됨', expected=201, **data): return super().new(title, expected, **dict(dict(impact=2, urgency=2), **data))

    def test_present_stage_first_and_earlier_stages_folded(self):
        self.install()
        t = self.dispatched(fields={'service': '메일 서비스'})
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/incidents/{t.id}')
        self.assertContains(page, '이번 단계 입력'); self.assertContains(page, '앞 단계 기록'); self.assertContains(page, '<dt>대상 서비스</dt><dd>메일 서비스</dd>')
        self.move(self.agent, t, 'START', impact=2, urgency=2, fields={'category': 'ERROR'})
        page = self.client.get(f'/work/incidents/{t.id}')
        self.assertContains(page, '단순 오류'); self.assertContains(page, '해결 코드')
        listing = self.client.get('/work/incidents')
        self.assertContains(listing, '<th>대상 서비스</th>'); self.assertContains(listing, '<th>남은 시간</th>')

    def test_a_new_version_applies_to_new_records_only(self):
        self.install()
        old = self.dispatched(fields={'service': '메일 서비스'})
        version = sa.workflow(self.org, 'INCIDENT')
        graph = {**version.graph, 'nodes': [dict(n) for n in version.graph['nodes']]}
        for n in graph['nodes']:
            if n.get('status') == 'CLOSED': n['settings'] = {**n['settings'], 'reopen_days': 1}

        def publish(applies):
            graph['nodes'][0]['settings'] = {**graph['nodes'][0]['settings'], 'applies_to': applies}
            d = version.definition
            d.published = ProcessVersion.objects.create(**{f.name: getattr(version, f.name) for f in ProcessVersion._meta.fields if f.name not in ('id', 'created_at', 'version', 'graph')},
                                                        version=ProcessVersion.objects.filter(definition=d).count() + 1, graph=graph)
            d.save(update_fields=['published'])
        publish('NEW')
        old = Ticket.objects.get(id=old.id)
        new = self.dispatched('새 장애', fields={'service': '메일 서비스'})
        self.assertEqual((sa.profile(old, 'INCIDENT')['reopen_days'], sa.profile(new, 'INCIDENT')['reopen_days']), (7, 1))
        publish('ALL')
        self.assertEqual(sa.profile(old, 'INCIDENT')['reopen_days'], 1)
