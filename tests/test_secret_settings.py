import unittest
from pydantic import ValidationError
from app.core.config import Settings


class SecretSettingsTests(unittest.TestCase):
    def test_settings_repr_and_validation_exclude_secret_values(self):
        values = dict(database_url='postgresql+asyncpg://fictional:fictional@localhost/qa',
            jwt_secret='private-jwt-value-must-never-be-logged', nvidia_api_key='private-ai-key', _env_file=None)
        settings = Settings(**values)
        for secret in (values['jwt_secret'],values['nvidia_api_key']):
            self.assertNotIn(secret,repr(settings))
        with self.assertRaises(ValidationError) as caught:
            Settings(**values, access_token_expire_minutes='not-a-number')
        for secret in (values['jwt_secret'],values['nvidia_api_key']):
            self.assertNotIn(secret,str(caught.exception))
