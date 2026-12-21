import os
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from desk.models import (Asset, ChangeRequest, ConfigurationItem, KnowledgeArticle, Person, Problem, Release, SoftwareProduct,
                         Ticket)

PASSWORDS = {f'STUDIO_LOCAL_TEMP_{k}_PASSWORD': f'Sample-{k}-pw-7Q!x' for k in ('ADMIN', 'MANAGER', 'EMPLOYEE', 'ASSETS', 'BUYER')}


class SampleDataTests(TestCase):
    def setUp(self):
        with mock.patch.dict(os.environ, PASSWORDS):
            call_command('bootstrap_local_access', password_prefix='STUDIO_LOCAL_', stdout=StringIO())

    def load(self):
        out = StringIO()
        call_command('setup_sample_data', operator='temp-manager', requester='temp-employee', stdout=out)
        return out.getvalue()

    def test_loads_every_process_and_asset_type_once(self):
        self.assertIn('"errors": []', self.load())
        self.assertEqual(Ticket.objects.filter(type='INCIDENT').count(), 10)
        self.assertEqual(Ticket.objects.exclude(type='INCIDENT').count(), 10)
        for model in (Problem, ChangeRequest, Release, KnowledgeArticle):
            self.assertEqual(model.objects.count(), 10, model.__name__)
        self.assertEqual(Asset.objects.count(), 80)
        self.assertEqual(SoftwareProduct.objects.count(), 20)
        for kind in ('SERVER', 'NETWORK', 'STORAGE', 'SECURITY', 'SOFTWARE', 'MIDDLEWARE', 'DATABASE'):
            self.assertEqual(ConfigurationItem.objects.filter(type=kind).count(), 20, kind)
        # several states, not just "new"
        self.assertGreater(len(set(Ticket.objects.filter(type='INCIDENT').values_list('status', flat=True))), 3)
        self.assertGreater(len(set(ChangeRequest.objects.values_list('status', flat=True))), 2)
        loader = Person.objects.get(user__username='sample-loader')
        self.assertFalse(loader.user.has_usable_password())
        # second run changes nothing
        self.assertIn('"skipped": ["hardware", "software", "middleware", "database", "itsm", "knowledge", "requests"]', self.load())
        self.assertEqual(Asset.objects.count(), 80)

    def test_skips_quietly_without_preview_accounts(self):
        out = StringIO()
        call_command('setup_sample_data', operator='nobody', requester='temp-employee', if_present=True, stdout=out)
        self.assertIn('skipped', out.getvalue())
        self.assertEqual(Asset.objects.count(), 0)


class SampleDataWithServiceRequestWorkflowTests(TestCase):
    """The hosted preview binds service requests to the SR standard workflow (setup_service_request_demo)."""

    def setUp(self):
        import uuid
        from desk.models import Organization
        from desk.service_request_demo import ACCOUNTS, configure
        with mock.patch.dict(os.environ, PASSWORDS):
            call_command('bootstrap_local_access', password_prefix='STUDIO_LOCAL_', stdout=StringIO())
        configure(Organization.objects.get().id, {n: 'A1!' + uuid.uuid4().hex + 'zX' for n in ACCOUNTS})

    def test_requests_use_the_bound_workflow_and_sections_are_independent(self):
        from desk.models import ProcessBinding
        self.assertTrue(ProcessBinding.objects.filter(menu_key='service-request').exists())
        out = StringIO()
        call_command('setup_sample_data', operator='temp-manager', requester='temp-employee', stdout=out)
        self.assertIn('"errors": []', out.getvalue())
        self.assertEqual(Ticket.objects.filter(title__startswith='[예시]').count(), 10)
        self.assertEqual(Asset.objects.count(), 80)
        # a failing section is reported and rolled back alone; a rerun fills only what is missing
        Ticket.objects.filter(title__startswith='[예시]').update(title='renamed')
        with mock.patch('desk.sample_data.Loader.requests', side_effect=__import__('desk.services', fromlist=['x']).BusinessError('BOOM', 'x')):
            out = StringIO()
            call_command('setup_sample_data', operator='temp-manager', requester='temp-employee', stdout=out)
        self.assertIn('BOOM', out.getvalue())
        self.assertEqual(Asset.objects.count(), 80)
