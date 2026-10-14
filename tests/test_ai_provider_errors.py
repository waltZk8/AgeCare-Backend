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
        self.last_post = post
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

    async def test_nemotron_disables_extended_thinking(self):
        settings = self.settings()
        settings.ai_model = 'nvidia/nemotron-3.5-lightning-30b-a3b'
        response = httpx.Response(200, json={"choices": [{"message": {"content": "Respuesta breve"}, "finish_reason": "stop"}]}, request=httpx.Request('POST', 'https://example.com'))
        with patch.object(self, 'settings', return_value=settings):
            await self.invoke(response)
        payload = self.last_post.await_args.kwargs['json']
        self.assertEqual(payload['chat_template_kwargs'], {'enable_thinking': False})
        self.assertEqual(payload['max_tokens'], 600)

    async def test_other_models_do_not_receive_nemotron_options(self):
        response = httpx.Response(200, json={"choices": [{"message": {"content": "Respuesta"}}]}, request=httpx.Request('POST', 'https://example.com'))
        await self.invoke(response)
        self.assertNotIn('chat_template_kwargs', self.last_post.await_args.kwargs['json'])

    async def test_truncated_content_is_not_returned_as_complete_answer(self):
        response = httpx.Response(200, json={"choices": [{"message": {"content": "Respuesta incompleta"}, "finish_reason": "length"}]}, request=httpx.Request('POST', 'https://example.com'))
        with self.assertRaises(AppError) as caught:
            await self.invoke(response)
        self.assertEqual(caught.exception.code, 'AI_OUTPUT_TRUNCATED')

    async def test_pending_response_is_classified_without_parsing_result(self):
        response = httpx.Response(202, json={"pending": True}, request=httpx.Request('POST', 'https://example.com'))
        with self.assertRaises(AppError) as caught:
            await self.invoke(response)
        self.assertEqual(caught.exception.code, 'AI_PROVIDER_PENDING')
