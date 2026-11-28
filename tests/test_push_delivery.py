"""Cifrado real Web Push, transporte simulado: ninguna llamada externa."""
import base64
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from pydantic import SecretStr
from fastapi import Response
from app.core.exceptions import AppError
from app.features import push

def encode(raw):return base64.urlsafe_b64encode(raw).decode().rstrip('=')

class PushDeliveryTests(unittest.TestCase):
 def test_webpush_encrypts_generic_payload_and_disables_redirects(self):
  recipient=ec.generate_private_key(ec.SECP256R1())
  public=recipient.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)
  private=ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32,'big')
  settings=SimpleNamespace(push_private_key=SecretStr(encode(private)),push_subject='mailto:push@example.invalid')
  row=SimpleNamespace(endpoint='https://fcm.googleapis.com/fcm/send/synthetic-fixture',p256dh=encode(public),auth=encode(b'local-test-auth16'))
  with patch('app.features.push.get_settings',return_value=settings),patch('requests.sessions.Session.request',return_value=SimpleNamespace(status_code=201,text="",headers={})) as request:
   push.deliver(row)
  options=request.call_args.kwargs
  self.assertFalse(options['allow_redirects']);self.assertEqual(options['timeout'],5)
  self.assertEqual(options['headers']['content-encoding'],'aes128gcm')
  self.assertIsInstance(options['data'],bytes)
  self.assertNotIn(b'Tienes novedades',options['data'])
  self.assertIn('vapid',options['headers']['authorization'])


class PushConfigurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_subject_disables_web_push_without_blocking_fcm(self):
        for subject in ('', '   '):
            with self.subTest(subject=subject):
                settings = SimpleNamespace(
                    push_enabled=True,
                    push_public_key='synthetic-public-key',
                    push_private_key=SecretStr('synthetic-private-key'),
                    push_subject=subject,
                )
                session = AsyncMock()
                sessions = MagicMock()
                sessions.return_value.__aenter__ = AsyncMock(return_value=session)
                sessions.return_value.__aexit__ = AsyncMock(return_value=False)
                user_id = 'synthetic-user'
                with (
                    patch.object(push, 'get_settings', return_value=settings),
                    patch.object(push, 'get_sender', return_value=object()),
                    patch.object(push, 'AsyncSessionLocal', sessions),
                    patch.object(push, 'deliver_mobile', new_callable=AsyncMock) as mobile,
                    patch.object(push, 'deliver') as web,
                ):
                    result = await push.config(Response(), user=None)
                    self.assertFalse(result['enabled'])
                    self.assertTrue(result['mobile_enabled'])
                    with self.assertRaises(AppError) as error:
                        await push.subscribe(None, None, db=session, user=None)
                    self.assertEqual(error.exception.code, 'PUSH_NOT_CONFIGURED')
                    await push.notify_user(user_id)
                mobile.assert_awaited_once_with(session, [user_id], 'update')
                sessions.assert_called_once_with()
                session.scalars.assert_not_awaited()
                web.assert_not_called()
