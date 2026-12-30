"""The records of every process on an installation (ADR-105)."""
from contextlib import ExitStack
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from . import process_records as records
from .models import (Asset, CatalogItem, ChangeRequest, CIRelation, CommonCodeItem, ConfigurationItem, Group, InstalledPackage, KnowledgeArticle, Organization, Person, Problem, Release, RoleGrant, SlaContract,
                     SlaEvaluation, Ticket)


def shorter():
    """Two of what the command makes ten of: every path is walked, in a tenth of the time."""
    stack = ExitStack()
    for name, rows in dict(HARDWARE=[r for r in records.HARDWARE if r[0] in ('HW-SRV-001', 'HW-NB-001')], SOFTWARE=records.SOFTWARE[:1], CIS=[r for r in records.CIS if r[0].endswith('-001')],
                           RELATIONS=records.RELATIONS[:2], REQUESTS=[r for r in records.REQUESTS if r[0] in ('REQ-002', 'REQ-003', 'REQ-006')][:3], INCIDENTS=[records.INCIDENTS[0], ('ERP 조회 화면 지연', 'ERP', 1, 1, 'IN_PROGRESS')],
                           PROBLEMS=records.PROBLEMS[:1], CHANGES=[records.CHANGES[0], records.CHANGES[5]], RELEASES=records.RELEASES[:1], KNOWLEDGE=records.KNOWLEDGE[:2], CONTRACTS=records.CONTRACTS[:1]).items():
        stack.enter_context(mock.patch.object(records, name, rows))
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
        self.assertEqual(ConfigurationItem.objects.get(ci_no='CI-SRV-001').asset.asset_no, 'HW-SRV-001')
        self.assertEqual(CIRelation.objects.count(), 2)
        self.assertEqual(CatalogItem.objects.count(), len(records.CATALOG))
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
        """A role of its own takes a duty from the service managers (ADR-077): releases and SLA to somebody outside the test accounts, knowledge to the usual writer."""
        other = Person.objects.create(organization=self.org, user=get_user_model().objects.create_user('hong'), display_name='홍길동')
        for role in ('RELEASE_MANAGER', 'SERVICE_OWNER'): RoleGrant.objects.create(organization=self.org, person=other, role=role)
        RoleGrant.objects.create(organization=self.org, person=Person.objects.get(user__username='manager'), role='KNOWLEDGE_REVIEWER')
        roles = set(RoleGrant.objects.filter(person=other).values_list('role', flat=True))
        with mock.patch.object(records.Loader, 'incidents'), mock.patch.object(records.Loader, 'requests'), mock.patch.object(records.Loader, 'problem_records'): self.run_it()
        self.assertEqual(Release.objects.get().owner, other)
        self.assertEqual((Release.objects.get().status, SlaContract.objects.get().status, SlaEvaluation.objects.get().status), ('CLOSED', 'ACTIVE', 'CLOSED'))
        self.assertEqual(list(KnowledgeArticle.objects.values_list('status', flat=True)), ['PUBLISHED'] * 2)
        self.assertEqual(set(RoleGrant.objects.filter(person=other).values_list('role', flat=True)), roles)

    @override_settings(STUDIO_ENVIRONMENT='production')
    def test_not_in_production(self):
        with self.assertRaises(CommandError): self.run_it()
        self.assertEqual((Person.objects.count(), Ticket.objects.count(), InstalledPackage.objects.count()), (5, 0, 0))
