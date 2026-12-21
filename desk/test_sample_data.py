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
        self.assertIn('"retained": false', self.load())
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
        self.assertIn('"retained": true', self.load())
        self.assertEqual(Asset.objects.count(), 80)

    def test_skips_quietly_without_preview_accounts(self):
        out = StringIO()
        call_command('setup_sample_data', operator='nobody', requester='temp-employee', if_present=True, stdout=out)
        self.assertIn('skipped', out.getvalue())
        self.assertEqual(Asset.objects.count(), 0)
