"""The records of every process on an installation (ADR-105)."""
from contextlib import ExitStack
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import process_history as history
from . import process_records as records
from . import scenario_data
from .models import (Asset, AuditEvent, CatalogItem, ChangeRequest, CIRelation, CommonCodeItem, ConfigurationItem, Group, InstalledPackage, KnowledgeArticle, Organization, Person, Problem, ProcessLink, Release, RoleGrant,
                     SLAInstance, SlaContract, SlaEvaluation, StatusHistory, Ticket)


def shorter():
    """Two of what the command makes ten of: every path is walked, in a tenth of the time."""
    stack = ExitStack()
    for name, rows in dict(HARDWARE=[r for r in records.HARDWARE if r[0] in ('HW-SRV-001', 'HW-NB-001')], SOFTWARE=records.SOFTWARE[:1], CIS=[r for r in records.CIS if r[0].endswith('-001')],
                           RELATIONS=records.RELATIONS[:2], REQUESTS=[r for r in records.REQUESTS if r[0] in ('REQ-002', 'REQ-003', 'REQ-006')][:3], INCIDENTS=[records.INCIDENTS[0], ('ERP 조회 화면 지연', 'ERP', 1, 1, 'IN_PROGRESS')],
                           PROBLEMS=records.PROBLEMS[:1], CHANGES=[records.CHANGES[0], records.CHANGES[5]], RELEASES=records.RELEASES[:1], KNOWLEDGE=records.KNOWLEDGE[:2], CONTRACTS=records.CONTRACTS[:1]).items():
        stack.enter_context(mock.patch.object(records, name, rows))
    stack.enter_context(mock.patch.object(history.History, 'run'))
    return stack


def shorter_history():
    """One or two of each kind that desk/process_history.py adds, in every stage it leaves records in."""
    stack, first = ExitStack(), lambda rows: list({r[0]: r for r in reversed(rows)}.values())
    for name, rows in dict(SYMPTOMS=history.SYMPTOMS[:1], OPEN_INCIDENTS=[*first(history.OPEN_INCIDENTS), *(r for r in history.OPEN_INCIDENTS if r[1] in (.9, 1.5))], WISHES=history.WISHES[-1:] + history.WISHES[:1],
                           TEAMS=history.TEAMS[:1], OPEN_REQUESTS=first(history.OPEN_REQUESTS), OPEN_PROBLEMS=first(history.OPEN_PROBLEMS), MORE_CHANGES=[r for r in first(history.MORE_CHANGES) if r[0] != 'CLOSED'] + [history.MORE_CHANGES[3]],
                           MORE_RELEASES=first(history.MORE_RELEASES), MORE_KNOWLEDGE=first(history.MORE_KNOWLEDGE)).items():
        stack.enter_context(mock.patch.object(history, name, rows))
    return stack


@override_settings(STUDIO_ENVIRONMENT='development')
class ProcessRecordsTest(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='시험 조직', code='TEST')
        Group.objects.create(organization=self.org, code='IT_SERVICE_DESK', name='IT 서비스 데스크', triage=True)
        for name in ('admin', 'manager', 'employee', 'assets', 'buyer'):
            person = Person.objects.create(organization=self.org, user=get_user_model().objects.create_user(name), display_name=name)
            if name == 'admin': RoleGrant.objects.create(organization=self.org, person=person, role='ORG_ADMIN')

    def run_it(self):
        out = StringIO()
        with shorter(): call_command('setup_process_records', stdout=out)
        return out.getvalue()

    def counts(self): return {m.__name__: m.objects.count() for m in (Asset, CatalogItem, ChangeRequest, CIRelation, ConfigurationItem, Group, KnowledgeArticle, Person, Problem, Release, SlaContract, SlaEvaluation, Ticket)}

    def test_every_process_from_registration_to_the_end(self):
        text = self.run_it()
        self.assertIn('시험 데이터가 모두 준비됐습니다.', text)
        self.assertTrue(InstalledPackage.objects.filter(code='ITSM_PROCESS_STD').exists())
        self.assertEqual(sorted(Ticket.objects.values_list('type', 'status')), [('INCIDENT', 'CLOSED'), ('INCIDENT', 'IN_PROGRESS')] + [('SERVICE_REQUEST', 'CLOSED')] * 3)
        # three articles: the known error of the problem is one
        for model, status, count in ((Problem, 'CLOSED', 1), (Release, 'CLOSED', 1), (KnowledgeArticle, 'PUBLISHED', 3), (SlaContract, 'ACTIVE', 1), (SlaEvaluation, 'CLOSED', 1), (ChangeRequest, 'CLOSED', 4)):
            with self.subTest(model.__name__): self.assertEqual(list(model.objects.values_list('status', flat=True)), [status] * count)
        self.assertEqual(Asset.objects.count(), 3)
        self.assertTrue(CommonCodeItem.objects.filter(group__code='STD_ASSET_TYPE', code='SOFTWARE').exists())
        self.assertEqual(ConfigurationItem.objects.get(name='ERP 운영 WAS 서버').asset.asset_no, 'HW-SRV-001')
        self.assertEqual(CIRelation.objects.count(), 2)
        self.assertEqual(CatalogItem.objects.count(), len(records.CATALOG) + len(scenario_data.CATALOG) + 1)  # and the items of the scenarios (ADR-109)
        # a second run changes nothing
        before = self.counts()
        self.assertIn('만든 것 0건, 이미 있던 것 2건', self.run_it())
        self.assertEqual(self.counts(), before)

    def test_a_refused_record_is_rolled_back_alone(self):
        real = records.Walker.call

        def refuse(walker, who, op, data, target=None):
            if op == 'prb_action': records.s.fail('NO', '거절했습니다.', 409)
            return real(walker, who, op, data, target)
        with mock.patch.object(records.Walker, 'call', refuse), self.assertRaises(CommandError): self.run_it()
        self.assertEqual((Problem.objects.count(), KnowledgeArticle.objects.count(), SlaEvaluation.objects.count()), (0, 2, 1))

    def test_duties_that_belong_to_other_people(self):
        """A role of its own takes a duty from the service managers (ADR-077): SLA to somebody outside the test accounts, knowledge to the usual writer."""
        other = Person.objects.create(organization=self.org, user=get_user_model().objects.create_user('hong'), display_name='홍길동')
        ConfigurationItem.objects.create(organization=self.org, ci_no='SVC-001', name='VPN 서비스', type='SERVICE')  # a number that somebody has used
        for role in ('RELEASE_MANAGER', 'SERVICE_OWNER'): RoleGrant.objects.create(organization=self.org, person=other, role=role)
        RoleGrant.objects.create(organization=self.org, person=Person.objects.get(user__username='manager'), role='KNOWLEDGE_REVIEWER')
        roles = set(RoleGrant.objects.filter(person=other).values_list('role', flat=True))
        with mock.patch.object(records.Loader, 'incidents'), mock.patch.object(records.Loader, 'requests'), mock.patch.object(records.Loader, 'problem_records'): self.run_it()
        self.assertEqual(Release.objects.get().owner.user.username, 'manager')  # the test accounts give manager the release role beside the other person (ADR-109)
        self.assertEqual(ConfigurationItem.objects.get(name='ERP 서비스').ci_no, 'SVC-101')
        self.assertEqual(ConfigurationItem.objects.get(ci_no='SVC-001').name, 'VPN 서비스')
        self.assertEqual((Release.objects.get().status, SlaContract.objects.get().status, SlaEvaluation.objects.get().status), ('CLOSED', 'ACTIVE', 'CLOSED'))
        self.assertEqual(list(KnowledgeArticle.objects.values_list('status', flat=True)), ['PUBLISHED'] * 2)
        self.assertEqual(set(RoleGrant.objects.filter(person=other).values_list('role', flat=True)), roles)

    def test_records_in_every_stage_over_four_months(self):
        real, cis, out = history.History.run, records.CIS, StringIO()
        with shorter(), shorter_history(), mock.patch.object(history.History, 'run', real), mock.patch.object(records, 'CIS', cis), mock.patch.object(records.Loader, 'incidents'), mock.patch.object(records.Loader, 'requests'), \
                mock.patch.object(records.Loader, 'problem_records'), mock.patch.object(records.Loader, 'changes'), mock.patch.object(records.Loader, 'releases'), mock.patch.object(records.Loader, 'knowledge'), mock.patch.object(records.Loader, 'contracts'):
            before = timezone.now
            try: call_command('setup_process_records', stdout=out)
            except CommandError: self.fail(out.getvalue()[-6000:])
        self.assertIs(timezone.now, before)  # the clock of the process runs normally again
        incidents = Ticket.objects.filter(type='INCIDENT')
        self.assertLessEqual({'NEW', 'IN_PROGRESS', 'PENDING', 'CLOSED', 'CANCELLED'}, set(incidents.values_list('status', flat=True)))
        self.assertLessEqual({'PENDING_APPROVAL', 'APPROVED', 'IN_PROGRESS', 'PENDING', 'FULFILLED', 'CLOSED', 'CANCELLED'}, set(Ticket.objects.filter(type='SERVICE_REQUEST').values_list('status', flat=True)))
        self.assertLessEqual({'NEW', 'ANALYSIS', 'KNOWN_ERROR', 'CLOSED'}, set(Problem.objects.values_list('status', flat=True)))
        self.assertLessEqual({'DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW', 'CLOSED', 'CANCELLED'}, set(ChangeRequest.objects.values_list('status', flat=True)))
        self.assertEqual(set(Release.objects.values_list('status', flat=True)), {'PLANNING', 'BUILD'})
        self.assertLessEqual({'DRAFT', 'REVIEW', 'PUBLISHED'}, set(KnowledgeArticle.objects.values_list('status', flat=True)))
        self.assertEqual(sorted(SlaEvaluation.objects.order_by('month').values_list('status', flat=True)), ['CLOSED', 'CLOSED', 'EVALUATE'])
        self.assertEqual(set(ProcessLink.objects.values_list('source_key', 'target_key')), {('INCIDENT', 'PROBLEM'), ('PROBLEM', 'CHANGE')})
        self.assertGreater(len({f'{x:%Y-%m}' for x in Ticket.objects.values_list('created_at', flat=True)}), 1)
        self.assertFalse(AuditEvent.objects.filter(created_at__gt=timezone.now()).exists())
        late = SLAInstance.objects.get(ticket__title='ERP 재고 수량 불일치')
        self.assertLess(late.resolution_due_at, timezone.now())
        self.assertGreater(SLAInstance.objects.get(ticket__status='NEW').resolution_due_at, timezone.now())
        for ticket in Ticket.objects.all():
            steps = list(StatusHistory.objects.filter(ticket=ticket).order_by('created_at').values_list('from_status', 'to_status'))
            with self.subTest(ticket.title): self.assertTrue(all(a[1] == b[0] for a, b in zip(steps, steps[1:])), steps)

    @override_settings(STUDIO_ENVIRONMENT='production')
    def test_not_in_production(self):
        with self.assertRaises(CommandError): self.run_it()
        self.assertEqual((Person.objects.count(), Ticket.objects.count(), InstalledPackage.objects.count()), (5, 0, 0))
