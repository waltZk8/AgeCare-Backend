import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,MagicMock,patch
import httpx
from pydantic import SecretStr
from app.features.email_confirmation import send_confirmation_message, confirmation_email
from app.features.invitation_delivery import send_invitation

class EmailProviderTests(unittest.IsolatedAsyncioTestCase):
    def assert_mobile_email(self, payload, displayed_code):
        for part in ("htmlContent", "textContent"):
            with self.subTest(part=part):
                self.assertIn(displayed_code, payload[part])
                self.assertNotIn("/conectado", payload[part])
                self.assertNotIn("versión web", payload[part].casefold())

    async def delivery(self,response):
        client=MagicMock();client.__aenter__=AsyncMock(return_value=client);client.__aexit__=AsyncMock(return_value=False);client.post=AsyncMock()
        if isinstance(response,Exception):client.post.side_effect=response
        else:client.post.return_value=response
        settings=SimpleNamespace(brevo_api_key=SecretStr('fixture-not-live'),email_from='agecare@example.com')
        with patch('app.features.email_confirmation.get_settings',return_value=settings),patch('app.features.email_confirmation.httpx.AsyncClient',return_value=client) as factory:
            result=await send_confirmation_message(SimpleNamespace(full_name='Persona ficticia',email='person@example.com'),'fixture_ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789')
        return result,client,factory

    async def test_brevo_contract_and_bounded_request(self):
        result,client,factory=await self.delivery(httpx.Response(201))
        self.assertTrue(result);self.assertEqual(client.post.call_args.args[0],'https://api.brevo.com/v3/smtp/email')
        payload=client.post.call_args.kwargs['json'];self.assertEqual(payload['sender']['name'],'AgeCare');self.assertEqual(len(payload['to']),1);self.assertIn('Confirmar correo',payload['htmlContent'])
        self.assert_mobile_email(payload, 'fixture_ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789')
        self.assertEqual(factory.call_args.kwargs['timeout'],10);self.assertFalse(factory.call_args.kwargs['follow_redirects'])

    def test_mobile_confirmation_email_has_numeric_code_and_no_web_link(self):
        html,plain=confirmation_email('<Nombre>', '123456789012')
        self.assert_mobile_email({'htmlContent': html, 'textContent': plain}, '1234 5678 9012')
        self.assertIn('&lt;Nombre&gt;',html)

    async def test_rejection_does_not_log_provider_body(self):
        with self.assertLogs('agecare.email',level='WARNING') as logs:
            result,_,_=await self.delivery(httpx.Response(403,text='private-fixture-response'))
        self.assertFalse(result);self.assertNotIn('private-fixture-response',' '.join(logs.output))

    async def test_transport_failure_is_controlled(self):
        with self.assertLogs('agecare.email',level='WARNING') as logs:
            result,_,_=await self.delivery(httpx.ConnectError('private-fixture-error'))
        self.assertFalse(result);self.assertNotIn('private-fixture-error',' '.join(logs.output))

    async def test_long_invitation_email_keeps_full_code_without_web_link(self):
        client=MagicMock()
        client.__aenter__=AsyncMock(return_value=client)
        client.__aexit__=AsyncMock(return_value=False)
        client.post=AsyncMock(return_value=httpx.Response(201))
        settings=SimpleNamespace(email_enabled=True,brevo_api_key=SecretStr('fixture-not-live'),email_from='agecare@example.com')
        with patch('app.features.invitation_delivery.get_settings',return_value=settings),patch('app.features.invitation_delivery.httpx.AsyncClient',return_value=client):
            result=await send_invitation('person@example.com','<Persona>', 'caregiver','fixture_ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789')
        self.assertEqual(result,'sent')
        payload=client.post.call_args.kwargs['json']
        self.assert_mobile_email(payload, 'fixture_ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789')
        self.assertIn('&lt;Persona&gt;',payload['htmlContent'])

    async def test_numeric_invitation_email_has_no_web_link(self):
        client=MagicMock();client.__aenter__=AsyncMock(return_value=client);client.__aexit__=AsyncMock(return_value=False);client.post=AsyncMock(return_value=httpx.Response(201))
        settings=SimpleNamespace(email_enabled=True,brevo_api_key=SecretStr('fixture-not-live'),email_from='agecare@example.com')
        with patch('app.features.invitation_delivery.get_settings',return_value=settings),patch('app.features.invitation_delivery.httpx.AsyncClient',return_value=client):
            result=await send_invitation('person@example.com','<Persona>','caregiver','123456789012')
        self.assertEqual(result,'sent')
        payload=client.post.call_args.kwargs['json']
        self.assert_mobile_email(payload, '1234 5678 9012')
