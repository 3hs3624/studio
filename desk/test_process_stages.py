"""Process stages (ADR-064): receiving, stage buttons, reopening, and the stage settings of the standard workflow."""
import uuid
from datetime import timedelta
from importlib import import_module

from django.apps import apps
from django.test import TestCase, override_settings
from django.utils import timezone

from . import service_desk as sd, services as s, stage_actions as sa, test_stage_actions as ts
from .models import ChangeHistory, Membership, Problem, ProcessDefinition, StatusHistory, Ticket, WorkAssignment
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class ProcessStageTests(CatalogFixtures, TestCase):
    base = ts.StageActionTests
    setUpTestData = base.__dict__['setUpTestData']
    call, itsm, incident, started_incident, fresh = base.call, base.itsm, base.incident, base.started_incident, base.fresh
    post, operators, teammate, workflow, edit = base.post, base.operators, base.teammate, base.workflow, base.edit

    def screen(self, person, ident, key='INCIDENT'):
        from .app_runtime import detail_page
        return detail_page(person, key, ident, {})

    def buttons(self, person, ident, key='INCIDENT'):
        return {b['action']: b['label'] for b in self.screen(person, ident, key)['stage_buttons']}

    def steps(self, person, ident, key='INCIDENT'):
        return next(t for t in self.screen(person, ident, key)['side_tabs'] if t['key'] == 'progress')['related']['steps']

    def start(self, person, t, code=None, **extra):
        return self.call(person, 'transition', {'action': 'START', 'expected_version': t['version'], **extra}, uuid.UUID(t['id']), code)

    def queued(self):
        """An incident in the group's queue: triaged by the service manager, not received by anyone yet."""
        return self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(self.group.id))

    def problem(self, **extra):
        return self.call(self.agent, 'prb_create', {'title': '반복 장애', 'description': '주 2회', 'group_id': str(self.group.id), **extra})

    def settings(self, key, change):
        """Edits whole STAGE nodes (name and settings) of the standard workflow and publishes them."""
        d = ProcessDefinition.objects.filter(code=sa.CODES[key]).first() or self.workflow(key)
        nodes = {n.get('status') or n['key']: n for n in d.draft['nodes']}
        change(nodes)
        d.save()
        self.assertIsNone(self.edit(d.id, lambda stages: None))
        return ProcessDefinition.objects.get(id=d.id)

    # ---- receiving

    def test_receiving_settles_the_assignee(self):
        self.teammate()
        t = self.start(self.agent, self.queued())
        self.assertEqual((t['status'], t['assignee']['id']), ('IN_PROGRESS', str(self.agent.id)))
        self.assertEqual(WorkAssignment.objects.filter(object_id=t['id']).latest('created_at').kind, 'TAKE')
        # whoever receives the record names the person who handles it (ADR-069)
        t = self.queued()
        self.start(self.manager, t, 'INVALID_ASSIGNEE', assignee_id=str(self.employee.id))
        self.assertIsNone(Ticket.objects.get(id=t['id']).assignee_id)
        t = self.start(self.agent, t, assignee_id=str(self.other_agent.id))
        self.assertEqual(t['assignee']['id'], str(self.other_agent.id))
        self.assertEqual(WorkAssignment.objects.filter(object_id=t['id']).latest('created_at').kind, 'PERSON')

    def test_assigned_record_still_needs_the_button(self):
        self.teammate()
        t = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(self.group.id), assignee_id=str(self.agent.id))
        steps = self.steps(self.agent, t['id'])
        self.assertEqual([(x['label'], x['state']) for x in steps], [('등록', 'done'), ('접수', 'current'), ('처리', 'todo'), ('종료', 'todo')])
        self.assertEqual(self.buttons(self.agent, t['id']), {'START': '접수', 'RETURN': '접수 반려', 'CANCEL': '취소'})
        self.assertEqual(self.buttons(self.other_agent, t['id']), {})  # assigned to a colleague
        self.start(self.other_agent, t, 'FORBIDDEN')
        self.assertEqual(self.start(self.agent, t)['status'], 'IN_PROGRESS')

    def test_dispatch_to_another_group_before_receiving(self):
        t = self.start(self.manager, self.incident())  # the service manager may receive a new one directly
        self.assertEqual(t['assignee']['id'], str(self.manager.id))
        t = self.queued()
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', t, expected='FORBIDDEN', group_id=str(self.other_group.id))
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.other_group.id))
        self.assertEqual(self.buttons(self.other_agent, t['id']), {'START': '접수', 'RETURN': '접수 반려', 'CANCEL': '취소'})

    # ---- finishing and reopening

    def test_buttons_complete_the_stage_and_name_who_did_it(self):
        t = self.started_incident()
        self.assertEqual(self.buttons(self.agent, t['id']), {'WAIT': '보류', 'RESOLVE': '처리완료'})
        t = self.call(self.agent, 'transition', {'action': 'WAIT', 'reason': '부품', 'hold_reason': 'PARTS', 'resume_on': '2099-12-31', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertEqual(self.steps(self.agent, t['id'])[2]['hold'], '보류')
        t = self.call(self.agent, 'transition', {'action': 'RESUME', 'expected_version': t['version']}, uuid.UUID(t['id']))
        t = self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': '교체', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertEqual({x['state'] for x in self.steps(self.agent, t['id'])}, {'done'})
        self.assertEqual(self.buttons(self.employee, t['id']), {'REOPEN': '재처리 요청'})
        self.assertEqual(self.buttons(self.agent, t['id']), {})
        t = self.call(self.employee, 'transition', {'action': 'REOPEN', 'reason': '재발', 'expected_version': t['version']}, uuid.UUID(t['id']))
        steps = self.steps(self.agent, t['id'])
        self.assertEqual([x['state'] for x in steps], ['done', 'done', 'current', 'todo'])
        self.assertIn(self.agent.display_name, steps[1]['who'])  # received by the agent, not by the requester who sent it back

    def test_problem_goes_through_every_stage(self):
        pr = self.problem()
        act = lambda action, code=None, **x: self.call(self.agent, 'prb_action', {'action': action, 'expected_version': pr['version'], **x}, uuid.UUID(pr['id']), code)
        self.assertEqual(self.buttons(self.agent, pr['id'], 'PROBLEM'), {'START': '접수', 'RETURN': '접수 반려'})
        pr = act('START')
        self.assertEqual(self.buttons(self.agent, pr['id'], 'PROBLEM'), {'KNOWN_ERROR': '원인분석완료', 'GIVE_UP': '원인 미확인'})
        act('RESOLVE', 'INVALID_TRANSITION', resolution='x')
        pr = act('KNOWN_ERROR', root_cause='누수', workaround='재시작')
        self.assertEqual([x['label'] for x in self.steps(self.agent, pr['id'], 'PROBLEM')], ['등록', '접수', '원인 분석', '해결', '종료'])
        pr = act('RESOLVE', resolution='패치')
        self.assertEqual(pr['status'], 'CLOSED')
        pr = act('REOPEN', reason='재발')
        self.assertEqual(pr['status'], 'ANALYSIS')

    # ---- workflow settings

    def test_names_buttons_and_period_come_from_the_workflow(self):
        def change(nodes):
            nodes['start']['label'] = '신청'
            nodes['IN_PROGRESS'].update(label='조치', settings={'button': '조치 완료'})
            nodes['CLOSED']['settings'] = {'reopen_days': 7}
        self.settings('INCIDENT', change)
        t = self.started_incident()
        self.assertEqual([x['label'] for x in self.steps(self.agent, t['id'])], ['신청', '접수', '조치', '종료'])
        self.assertEqual(self.buttons(self.agent, t['id'])['RESOLVE'], '조치 완료')
        self.assertEqual(self.screen(self.agent, t['id'])['heading']['badge_label'], '조치')
        t = self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': t['version']}, uuid.UUID(t['id']))
        ticket = Ticket.objects.get(id=t['id'])
        self.assertTrue(sd.reopenable('INCIDENT', ticket, timezone.now() + timedelta(days=6)))
        self.assertFalse(sd.reopenable('INCIDENT', ticket, timezone.now() + timedelta(days=8)))

    def test_period_zero_turns_reopening_off(self):
        self.settings('INCIDENT', lambda nodes: nodes['CLOSED'].update(settings={'reopen_days': 0}))
        t = self.started_incident()
        t = self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertEqual(self.buttons(self.employee, t['id']), {})
        self.call(self.employee, 'transition', {'action': 'REOPEN', 'reason': 'x', 'expected_version': t['version']}, uuid.UUID(t['id']), 'REOPEN_EXPIRED')

    def test_setting_validation(self):
        for status, bad in (('IN_PROGRESS', {'button': ''}), ('IN_PROGRESS', {'reopen_days': 3}), ('CLOSED', {'reopen_days': 91}), ('CLOSED', {'reopen_days': True}), ('PENDING', {'button': 'x'})):
            with self.subTest(status=status, bad=bad), self.assertRaises(s.BusinessError): sa.validate_settings('INCIDENT', status, bad)
        self.assertEqual(sa.validate_settings('INCIDENT', 'IN_PROGRESS', {}), {'button': '처리완료', 'recovery_notice': 'OFF', 'progress_minutes': 0, 'escalate_minutes': 0, 'files': 'ON'})

    def test_draft_of_an_earlier_version_opens_with_the_current_stages(self):
        d = self.workflow('INCIDENT')
        old = {'start': 'start', 'object_key': 'INCIDENT', 'stage_only': True, 'fields': [], 'positions': {'resolved': {'x': 1, 'y': 1}}, 'nodes': [
            dict(key='start', label='시작', type='START', next='in_progress'),
            dict(key='in_progress', label='처리 중', type='STAGE', status='IN_PROGRESS', stage_actions={'CHANGE': sa.standard('CHANGE')}, next='resolved'),
            dict(key='resolved', label='해결', type='STAGE', status='RESOLVED', stage_actions={'PROBLEM': sa.standard('PROBLEM')}, next='closed'),
            dict(key='closed', label='종료', type='STAGE', status='CLOSED', stage_actions={}, next='end'), dict(key='end', label='종료', type='END')]}
        d.draft = old
        shown = {n['key']: n for n in sa.current_draft(d)['nodes']}
        self.assertEqual((list(shown), shown['in_progress']['next'], shown['in_progress']['label'], shown['closed']['settings']),
                         (['start', 'in_progress', 'pending', 'closed', 'end'], 'pending', '처리', {'reopen_days': 3, 'files': 'OFF'}))
        self.assertEqual(sa.current_draft(d)['positions'], {})
        # an untouched copy keeps following the built-in standard
        d.refresh_from_db()
        self.assertTrue(sa.untouched(d.published))
        self.assertEqual([n['key'] for n in sa.current_draft(d)['nodes']], [n['key'] for n in sa.graph(self.org, 'INCIDENT')['nodes']])

    def test_screen_designer_offers_the_stage_buttons(self):
        from .app_dialogs import defaults
        found = defaults('INCIDENT')
        self.assertLessEqual({'START', 'RESOLVE', 'REOPEN'}, set(found['actions']))
        self.assertIn('itsm_dispatch', found['commands'])

    # ---- upgrade

    def test_waiting_records_are_closed_by_the_migration(self):
        t, pr = self.started_incident(), self.problem()
        Ticket.objects.filter(id=t['id']).update(status='RESOLVED', updated_at=timezone.now() - timedelta(days=30))
        StatusHistory.objects.create(organization=self.org, ticket_id=t['id'], from_status='IN_PROGRESS', to_status='RESOLVED', actor=self.agent)
        Problem.objects.filter(id=pr['id']).update(status='RESOLVED')
        import_module('desk.migrations.0068_process_stages').close(apps, None)
        ticket = Ticket.objects.get(id=t['id'])
        self.assertEqual((ticket.status, Problem.objects.get(id=pr['id']).status), ('CLOSED', 'CLOSED'))
        self.assertEqual(ChangeHistory.objects.filter(object_id=pr['id']).order_by('-created_at').first().to_status, 'CLOSED')
        self.assertTrue(sd.reopenable('INCIDENT', ticket))
