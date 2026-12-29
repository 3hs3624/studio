import io
import os, signal
import secrets
import subprocess
import sys
from unittest.mock import patch
from django.conf import settings
from django.test import TestCase, SimpleTestCase
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.exceptions import ImproperlyConfigured
from .deployment import postgres_url, render_host
from .models import Person, Organization
from django.contrib.auth import get_user_model

class HostingConfigTests(SimpleTestCase):
    def test_postgres_url_decodes_credentials_and_requires_tls(self):
        result=postgres_url('postgresql://app:p%40ss@db.internal:5433/studio?sslmode=require')
        self.assertEqual(result['PASSWORD'],'p@ss');self.assertEqual(result['PORT'],5433)
        self.assertEqual(result['OPTIONS']['sslmode'],'require')
        for value in ['sqlite://db','postgres://u:p@db/test?sslmode=disable','postgres://u:p@db/test?unknown=x','postgres://u:p@db:bad/test']:
            with self.assertRaises(ImproperlyConfigured) as err:postgres_url(value)
            self.assertNotIn('p@ss',str(err.exception))

    def test_neon_url_preserves_tls_and_channel_binding(self):
        result=postgres_url('postgresql://app:p%40ss@ep-example-pooler.region.neon.tech/studio?sslmode=require&channel_binding=require')
        self.assertEqual(result['HOST'],'ep-example-pooler.region.neon.tech')
        self.assertEqual(result['OPTIONS'],{'sslmode':'require','channel_binding':'require'})
        for tail in ['channel_binding=disable','channel_binding=require&channel_binding=prefer','sslmode=disable&channel_binding=require']:
            with self.assertRaises(ImproperlyConfigured):postgres_url('postgresql://app:secret@db/studio?'+tail)

    def test_render_host_is_not_an_unvalidated_header(self):
        self.assertEqual(render_host('studio-abc.onrender.com'),'studio-abc.onrender.com')
        for value in ['*','https://evil.example','evil.example','a.onrender.com/evil']:
            with self.assertRaises(ImproperlyConfigured):render_host(value)

class LocalHttpTests(SimpleTestCase):
    """STUDIO_LOCAL_HTTP (docker-compose.yml, ADR-066) drops HTTPS only for loopback hosts."""
    def settings_of(self,**env):
        names=['SESSION_COOKIE_SECURE','CSRF_COOKIE_SECURE','SECURE_SSL_REDIRECT','SECURE_HSTS_SECONDS']
        base={k:v for k,v in os.environ.items() if k in ('PATH','SYSTEMROOT','VIRTUAL_ENV','PYTHONPATH')}
        base.update(SECRET_KEY='x'*50,DB_ENGINE='postgresql',DB_NAME='x',DB_USER='x',**env)
        return subprocess.run([sys.executable,'-c','import config.settings as c;print([getattr(c,n) for n in %r])'%names],
                              cwd=settings.BASE_DIR,env=base,capture_output=True,text=True)

    def test_https_stays_the_default_and_only_loopback_may_drop_it(self):
        self.assertEqual(self.settings_of(ALLOWED_HOSTS='itsm.example.com').stdout.strip(),'[True, True, True, 31536000]')
        self.assertEqual(self.settings_of(ALLOWED_HOSTS='localhost,127.0.0.1',STUDIO_LOCAL_HTTP='1').stdout.strip(),'[False, False, False, 0]')
        for hosts in ('localhost,itsm.example.com','*',''):
            result=self.settings_of(ALLOWED_HOSTS=hosts,STUDIO_LOCAL_HTTP='1')
            self.assertNotEqual(result.returncode,0);self.assertIn('STUDIO_LOCAL_HTTP',result.stderr)

class HostedProvisionTests(TestCase):
    def values(self):
        return {'TEST_'+u+'_PASSWORD':secrets.token_urlsafe(24) for u in ['TEMP_ADMIN','TEMP_MANAGER','TEMP_EMPLOYEE','TEMP_ASSETS','TEMP_BUYER']}

    def test_ephemeral_filesystem_restart_does_not_reset_passwords(self):
        values=self.values();output=io.StringIO()
        with patch.dict(os.environ,values):
            call_command('bootstrap_local_access',password_prefix='TEST_',stdout=output)
        self.assertEqual(Person.objects.count(),5)
        password=get_user_model().objects.get(username='temp-admin').password
        with patch.dict(os.environ,self.values()):
            call_command('bootstrap_local_access',password_prefix='TEST_',stdout=output)
        self.assertEqual(get_user_model().objects.get(username='temp-admin').password,password)
        for v in values.values():self.assertNotIn(v,output.getvalue())

    def test_missing_or_reused_passwords_do_not_partially_provision(self):
        with patch.dict(os.environ,{'MISSING_TEMP_ADMIN_PASSWORD':secrets.token_urlsafe(24)}):
            with self.assertRaises(CommandError):call_command('bootstrap_local_access',password_prefix='MISSING_',stdout=io.StringIO())
        self.assertFalse(Organization.objects.exists())
        values={key:'unique-required-long-password' for key in self.values()}
        with patch.dict(os.environ,values):
            with self.assertRaises(CommandError):call_command('bootstrap_local_access',password_prefix='TEST_',stdout=io.StringIO())
        self.assertFalse(Person.objects.exists())


class RenderEntrypointTests(SimpleTestCase):
    def test_entrypoint_executes_ordered_steps_without_nested_shell_quoting(self):
        import subprocess
        import tempfile
        from pathlib import Path
        root=Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);log=folder/'steps'
            for executable in ['python','gunicorn']:
                stub=folder/executable
                stub.write_text('#!/bin/sh\nprintf "%s\\n" "'+executable+' $*" >> "$STEP_LOG"\n')
                stub.chmod(0o755)
            result=subprocess.run(['sh',str(root/'deploy/start-render')],env={**os.environ,'VERIFY_HOSTED_ACCESS':'0','NEON_MIGRATION_TARGET_URL':'','PATH':str(folder)+':'+os.environ['PATH'],'STEP_LOG':str(log),'PORT':'10000'},capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            lines=log.read_text().splitlines()
            self.assertEqual(lines[0],'python manage.py migrate --noinput')
            self.assertIn('bootstrap_local_access',lines[1])
            self.assertEqual(lines[2],'python manage.py setup_test_accounts --start')
            self.assertEqual(lines[3],'python manage.py install_standard_package --code DASHBOARD_STD --actor temp-admin --if-present')
            self.assertEqual(lines[4],'python manage.py setup_sample_data --operator temp-manager --requester temp-employee --if-present')
            self.assertEqual(lines[5],'python deploy/run_services.py')
            self.assertEqual(len(lines),6)

    def test_migration_failure_prevents_server_and_bootstrap(self):
        import subprocess
        import tempfile
        from pathlib import Path
        root=Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);log=folder/'steps'
            stub=folder/'python'
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$STEP_LOG"\nexit 1\n')
            stub.chmod(0o755)
            result=subprocess.run(['sh',str(root/'deploy/start-render')],env={**os.environ,'PATH':str(folder)+':'+os.environ['PATH'],'STEP_LOG':str(log),'NEON_MIGRATION_TARGET_URL':'not-logged'},capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(log.read_text().splitlines(),['deploy/migrate_postgres.py'])

    def test_sigterm_drains_before_stopping_gunicorn(self):
        import tempfile
        from deploy.run_services import main
        from unittest.mock import MagicMock
        handlers={};events=[]
        with tempfile.TemporaryDirectory() as d:
            flag=os.path.join(d,'draining')
            web=MagicMock();web.poll.return_value=None
            web.terminate.side_effect=lambda:events.append(('terminate',os.path.exists(flag)))
            def fake_sleep(seconds):
                if not handlers.get('fired'):handlers['fired']=True;handlers[signal.SIGTERM]()
            env={'PORT':'10000','STUDIO_RUN_WORKER':'0','DRAIN_FILE':flag,'DRAIN_SECONDS':'1','GRACEFUL_TIMEOUT':'3'}
            with patch('deploy.run_services.subprocess.Popen',side_effect=[web]) as spawn,\
                 patch('deploy.run_services.signal.signal',side_effect=lambda sig,fn:handlers.__setitem__(sig,fn)),\
                 patch('deploy.run_services.time.sleep',side_effect=fake_sleep),patch.dict(os.environ,env):
                self.assertEqual(main(),0)
            self.assertEqual(spawn.call_count,1)
            self.assertIn('--graceful-timeout',spawn.call_args.args[0])
            self.assertEqual(events,[('terminate',True)])
            self.assertFalse(os.path.exists(flag))
            web.wait.assert_called_with(timeout=8)

    def test_worker_failure_stops_web_and_propagates_error(self):
        from deploy.run_services import main
        from unittest.mock import MagicMock
        worker=MagicMock();worker.poll.return_value=7
        web=MagicMock();web.poll.return_value=None
        with patch('deploy.run_services.subprocess.Popen',side_effect=[worker,web]) as spawn,patch('deploy.run_services.signal.signal'),patch.dict(os.environ,{'PORT':'10000'}):
            self.assertEqual(main(),7)
            self.assertIn('run_platform_worker',spawn.call_args_list[0].args[0]);self.assertIn('0.0.0.0:10000',spawn.call_args_list[1].args[0]);web.terminate.assert_called()
