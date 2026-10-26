"""Cifrado real Web Push, transporte simulado: ninguna llamada externa."""
import base64
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from pydantic import SecretStr
from app.features.push import deliver

def encode(raw):return base64.urlsafe_b64encode(raw).decode().rstrip('=')

class PushDeliveryTests(unittest.TestCase):
 def test_webpush_encrypts_generic_payload_and_disables_redirects(self):
  recipient=ec.generate_private_key(ec.SECP256R1())
  public=recipient.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)
  private=ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32,'big')
  settings=SimpleNamespace(push_private_key=SecretStr(encode(private)),push_subject='https://agecarevercelmvp.vercel.app')
  row=SimpleNamespace(endpoint='https://fcm.googleapis.com/fcm/send/synthetic-fixture',p256dh=encode(public),auth=encode(b'local-test-auth16'))
  with patch('app.features.push.get_settings',return_value=settings),patch('requests.sessions.Session.request',return_value=SimpleNamespace(status_code=201,text="",headers={})) as request:
   deliver(row)
  options=request.call_args.kwargs
  self.assertFalse(options['allow_redirects']);self.assertEqual(options['timeout'],5)
  self.assertEqual(options['headers']['content-encoding'],'aes128gcm')
  self.assertIsInstance(options['data'],bytes)
  self.assertNotIn(b'Tienes novedades',options['data'])
  self.assertIn('vapid',options['headers']['authorization'])
