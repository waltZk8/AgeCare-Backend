import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from pydantic import SecretStr
from app.core.config import Settings
from app.features.email_confirmation import issue_confirmation, log_email_configuration


class EmailConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def settings(self, **overrides):
        values = dict(email_enabled=True, brevo_api_key=SecretStr('private-fixture-key'),
                      email_from='private-sender@example.com')
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_render_environment_names_are_loaded(self):
        environment = {
            'DATABASE_URL': 'postgresql+asyncpg://fixture:fixture@localhost/fixture',
            'JWT_SECRET': 'synthetic-fixture-secret-not-for-live-use',
            'EMAIL_ENABLED': 'true', 'BREVO_API_KEY': 'private-fixture-key',
            'EMAIL_FROM': 'private-sender@example.com',
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)
        self.assertTrue(settings.email_enabled)
        with self.assertLogs('agecare.email', level='INFO') as logs:
            self.assertEqual(log_email_configuration(settings, 'startup'), [])
        self.assertIn('configuration_ready source=startup', ' '.join(logs.output))
        self.assertNotIn('private-fixture-key', ' '.join(logs.output))
        self.assertNotIn('private-sender@example.com', ' '.join(logs.output))

    def test_old_public_url_environment_setting_is_ignored(self):
        with patch.dict(os.environ, {'APP_PUBLIC_URL': 'unused-from-an-older-deployment'}, clear=True):
            settings = Settings(
                _env_file=None,
                database_url='postgresql+asyncpg://fixture:fixture@localhost/fixture',
                jwt_secret='synthetic-fixture-secret-not-for-live-use',
            )
        self.assertNotIn('app_public_url', settings.model_dump())
        self.assertEqual(settings.push_subject, '')

    def test_each_missing_setting_is_identified_without_values(self):
        for name, override in [
            ('EMAIL_ENABLED', {'email_enabled': False}),
            ('BREVO_API_KEY', {'brevo_api_key': SecretStr('')}),
            ('BREVO_API_KEY', {'brevo_api_key': SecretStr('  ')}),
            ('EMAIL_FROM', {'email_from': None}),
        ]:
            with self.subTest(name=name), self.assertLogs('agecare.email', level='WARNING') as logs:
                self.assertEqual(log_email_configuration(self.settings(**override)), [name])
            output = ' '.join(logs.output)
            self.assertIn('missing=' + name, output)
            for private in ['private-fixture-key', 'private-sender@example.com']:
                self.assertNotIn(private, output)

    async def test_unconfigured_request_does_not_write_or_contact_provider(self):
        database = AsyncMock()
        with patch('app.features.email_confirmation.get_settings', return_value=self.settings(email_from=None)), \
             patch('app.features.email_confirmation.send_confirmation_message', new_callable=AsyncMock) as send, \
             self.assertLogs('agecare.email', level='WARNING') as logs:
            result = await issue_confirmation(database, SimpleNamespace(email_verified=False))
        self.assertEqual(result, 'not_configured')
        self.assertIn('source=request missing=EMAIL_FROM', ' '.join(logs.output))
        database.scalar.assert_not_awaited()
        database.commit.assert_not_awaited()
        send.assert_not_awaited()

    async def test_verified_user_does_not_require_mail_service(self):
        with patch('app.features.email_confirmation.get_settings', return_value=self.settings(email_enabled=False)), \
             patch('app.features.email_confirmation.log_email_configuration') as diagnostic:
            result = await issue_confirmation(AsyncMock(), SimpleNamespace(email_verified=True))
        self.assertEqual(result, 'verified')
        diagnostic.assert_not_called()
