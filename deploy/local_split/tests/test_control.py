import argparse
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'control.py'
spec = importlib.util.spec_from_file_location('local_control', SOURCE)
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class LocalConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for name in ('build-ca.pem', 'init-db.sql', 'Caddyfile'):
            (self.root / name).write_text('')
        self.root_patch = patch.object(control, 'ROOT', self.root)
        self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop()
        self.directory.cleanup()

    def configure(self, **overrides):
        with patch('builtins.print'):
            control.configure(self.arguments(**overrides))

    @staticmethod
    def arguments(**overrides):
        args = dict(name='isolated-test', hostname='localhost', bind=None, http_port=None, https_port=None,
                    build_ca=None, tls_cert=None, tls_key=None, tls_ca=None, environment='development')
        args.update(overrides)
        return argparse.Namespace(**args)

    def test_configuration_is_private_and_preserves_existing_credentials(self):
        self.configure()
        ap = control.read_values('ap')
        db = control.read_values('db')
        self.assertNotEqual(ap['DB_PASSWORD'], ap['MIGRATION_PASSWORD'])
        self.assertNotIn(db['DB_OWNER_PASSWORD'], ap.values())
        self.assertEqual(ap['DB_PASSWORD'], db['DB_PASSWORD'])
        self.assertEqual(ap['MIGRATION_PASSWORD'], db['MIGRATION_PASSWORD'])
        self.assertGreater(int(ap['APP_UID']), 0)
        self.assertGreater(int(ap['APP_GID']), 0)
        if os.name == 'posix':
            self.assertEqual((self.root / '.env.ap').stat().st_mode & 0o777, 0o600)
            self.assertEqual((self.root / '.env.db').stat().st_mode & 0o777, 0o600)
        original = (self.root / '.env.ap').read_bytes()
        with self.assertRaises(SystemExit):
            self.configure()
        self.assertEqual((self.root / '.env.ap').read_bytes(), original)

    def test_invalid_values_do_not_write_partial_configuration(self):
        for values in ({'http_port': 18443}, {'https_port': 80}, {'name': '../other'},
                       {'hostname': 'https://studio.example'}, {'hostname': 'a b'}, {'hostname': 'x\nDEBUG=1'},
                       {'bind': '0.0.0.0'}, {'hostname': 'studio.example', 'bind': 'everywhere'},  # nosec B104 - must be refused
                       {'tls_cert': 'only.crt'}, {'tls_cert': 'missing.crt', 'tls_key': 'missing.key'}):
            with self.assertRaises(SystemExit):
                self.configure(**values)
            self.assertFalse((self.root / '.env.ap').exists())
            self.assertFalse((self.root / '.env.db').exists())

    def test_local_installation_is_not_reachable_from_other_computers(self):
        self.configure()
        ap = control.read_values('ap')
        self.assertEqual((ap['BIND_ADDRESS'], ap['PUBLIC_ORIGIN']), ('127.0.0.1', 'https://localhost:18443'))

    def test_access_changes_the_address_and_keeps_every_password(self):
        self.configure()
        before = control.read_values('ap')
        with patch('builtins.print'):
            control.change_access(self.arguments(hostname='studio.example'))
        after = control.read_values('ap')
        self.assertEqual(after['PUBLIC_ORIGIN'], 'https://studio.example')
        self.assertEqual((after['BIND_ADDRESS'], after['HTTP_PORT'], after['HTTPS_PORT']), ('0.0.0.0', '80', '443'))  # nosec B104 - expected value, nothing is bound
        for name in ('SECRET_KEY', 'DB_PASSWORD', 'MIGRATION_PASSWORD', 'STACK_NAME'):
            self.assertEqual(after[name], before[name])
        if os.name == 'posix':
            self.assertEqual((self.root / '.env.ap').stat().st_mode & 0o777, 0o600)

    def test_two_servers_share_only_the_application_passwords(self):
        db_args = argparse.Namespace(name='two', db_host='10.0.0.12', ap_address=['10.0.0.11'], db_port=5432, bind=None)
        with patch('builtins.print'):
            control.configure_db(db_args)
        db = control.read_values('db')
        self.assertEqual((db['DB_BIND'], db['AP_ADDRESSES']), ('10.0.0.12', '10.0.0.11/32'))
        self.assertIn(str(self.root / 'db.remote.yaml'), control.compose('db', 'ps'))
        self.assertEqual(control.installed(), ['db'])
        with patch('builtins.print'), patch.object(control, 'run') as run:
            run.return_value.stdout = b'CA'
            control.write_connection()
        text = (self.root / 'db-connection.json').read_text()
        self.assertIn(db['DB_PASSWORD'], text)
        self.assertNotIn(db['DB_OWNER_PASSWORD'], text)
        (self.root / '.env.db').unlink()
        with self.assertRaises(SystemExit):  # 'CA' is not a certificate
            control.configure_ap(self.arguments(name=None, connection=str(self.root / 'db-connection.json')))
        self.assertEqual(control.installed(), [])

    def test_invalid_db_server_values_are_refused(self):
        valid = dict(name='two', db_host='10.0.0.12', ap_address=['10.0.0.11'], db_port=5432, bind=None)
        for values in ({'db_host': 'localhost'}, {'db_host': 'db.example'}, {'ap_address': ['ap.example']},
                       {'ap_address': ['10.0.0.11 trust']}, {'db_port': 0}, {'name': 'Two'}):
            with self.assertRaises(SystemExit):
                control.configure_db(argparse.Namespace(**{**valid, **values}))
            self.assertEqual(control.installed(), [])

    def test_environment_is_kept_and_optional_settings_come_only_from_the_file(self):
        self.configure(environment='production')
        with patch('builtins.print'):
            control.change_access(self.arguments(hostname='studio.example'))
        self.assertEqual(control.read_values('ap')['STUDIO_ENVIRONMENT'], 'production')
        with patch.dict(os.environ, {'EMAIL_HOST': 'other.example', 'STUDIO_ENVIRONMENT': 'staging'}):
            environment = control.docker_env()
        self.assertNotIn('EMAIL_HOST', environment)
        self.assertNotIn('STUDIO_ENVIRONMENT', environment)
        compose = (SOURCE.parent / 'ap.compose.yaml').read_text(encoding='utf-8')
        for name in control.OPTIONAL_SETTINGS:
            self.assertIn('${' + name + ':-', compose)

    def test_missing_image_is_reported_instead_of_built(self):
        self.configure()
        with patch.object(control, 'run') as run, patch.object(control.subprocess, 'run') as inspect:
            inspect.return_value.returncode = 1
            with self.assertRaises(SystemExit):
                control.start_ap(build=False)
        run.assert_not_called()

    def test_unrelated_host_settings_cannot_override_local_secrets(self):
        self.configure()
        with patch.dict(os.environ, {
                'DB_PASSWORD': 'unrelated-secret', 'STACK_NAME': 'hosted',
                'PATH': os.environ.get('PATH', '')}):
            environment = control.docker_env()
        self.assertNotIn('DB_PASSWORD', environment)
        self.assertNotIn('STACK_NAME', environment)
        self.assertIn('PATH', environment)


if __name__ == '__main__':
    unittest.main()
