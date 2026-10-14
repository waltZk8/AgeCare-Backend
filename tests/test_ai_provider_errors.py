import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from app.core.exceptions import AppError
from app.features.assistant_router import generate_answer


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def settings(self):
        return SimpleNamespace(ai_model="test-model", nvidia_api_key="secret-test-value", ai_timeout_seconds=60)

    async def invoke(self, response=None, error=None):
        post = AsyncMock(return_value=response, side_effect=error)
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=SimpleNamespace(post=post))
        client.__aexit__ = AsyncMock(return_value=False)
        with patch('app.features.assistant_router.get_settings', return_value=self.settings()), patch('app.features.assistant_router.httpx.AsyncClient', return_value=client):
            return await generate_answer({"notes": "synthetic"}, "Pregunta ficticia")

    async def test_success_returns_final_content(self):
        response = httpx.Response(200, json={"choices": [{"message": {"content": "Respuesta ficticia"}}]}, request=httpx.Request('POST', 'https://example.com'))
        self.assertEqual(await self.invoke(response), "Respuesta ficticia")

    async def test_timeout_is_distinct_and_does_not_log_exception_details(self):
        with self.assertLogs('app.features.assistant_router', level='WARNING') as logs:
            with self.assertRaises(AppError) as caught:
                await self.invoke(error=httpx.ReadTimeout('secret-test-value'))
        self.assertEqual(caught.exception.code, 'AI_TIMEOUT')
        self.assertNotIn('secret-test-value', str(logs.output))

    async def test_http_errors_are_classified_without_body_or_credentials(self):
        cases = {401: 'AI_AUTHENTICATION_FAILED', 403: 'AI_AUTHENTICATION_FAILED', 402: 'AI_QUOTA_OR_RATE_LIMIT', 429: 'AI_QUOTA_OR_RATE_LIMIT', 404: 'AI_INVALID_REQUEST', 422: 'AI_INVALID_REQUEST', 500: 'AI_UNAVAILABLE'}
        for status, expected in cases.items():
            with self.subTest(status=status):
                response = httpx.Response(status, text='secret-test-value', request=httpx.Request('POST', 'https://example.com', headers={'Authorization': 'Bearer secret-test-value'}))
                with self.assertLogs('app.features.assistant_router', level='WARNING') as logs:
                    with self.assertRaises(AppError) as caught:
                        await self.invoke(response)
                self.assertEqual(caught.exception.code, expected)
                self.assertNotIn('secret-test-value', str(logs.output))
                self.assertNotIn('secret-test-value', caught.exception.message)

    async def test_empty_final_content_is_invalid_response(self):
        response = httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}, request=httpx.Request('POST', 'https://example.com'))
        with self.assertRaises(AppError) as caught:
            await self.invoke(response)
        self.assertEqual(caught.exception.code, 'AI_INVALID_RESPONSE')
