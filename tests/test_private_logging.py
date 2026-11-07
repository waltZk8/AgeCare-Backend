import unittest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from app.core.middleware import RequestIDMiddleware
from app.core.exceptions import register_exception_handlers


class PrivateLoggingTests(unittest.TestCase):
    def test_logs_never_include_payload_query_or_exception_message(self):
        app = FastAPI()
        app.add_middleware(RequestIDMiddleware)
        register_exception_handlers(app)
        @app.post('/patients/{patient_id}/private')
        async def fail(patient_id: str, request: Request):
            body = await request.json()
            raise ValueError('sensitive-clinical-'+body['password'])
        with TestClient(app, raise_server_exceptions=False) as client:
            with self.assertLogs('agecare.errors', level='ERROR') as logs:
                result = client.post('/patients/private-identity/private?private-query', json={'password':'private-password'}, headers={'X-Request-ID':'secret-header'})
            self.assertEqual(result.status_code,500)
            emitted='\n'.join(logs.output)
            for private in ('sensitive-clinical','private-password','private-identity','private-query','secret-header'):
                self.assertNotIn(private,emitted)
                self.assertNotIn(private,result.text)
            self.assertIn('ValueError',emitted)
            self.assertNotEqual(result.json()['error']['request_id'],'secret-header')

    def test_request_log_uses_template_and_uuid(self):
        app=FastAPI()
        app.add_middleware(RequestIDMiddleware)
        @app.get('/patients/{patient_id}')
        async def route(patient_id: str): return {'ok':True}
        with TestClient(app) as client:
            with self.assertLogs('agecare.requests',level='INFO') as logs:
                result=client.get('/patients/private-identity?private-query',headers={'X-Request-ID':'malicious-log-content'})
        text='\n'.join(logs.output)
        self.assertIn('/patients/{patient_id}',text)
        self.assertNotIn('private-identity',text)
        self.assertNotIn('private-query',text)
        self.assertNotIn('malicious-log-content',text)
        self.assertEqual(len(result.headers['x-request-id']),36)
