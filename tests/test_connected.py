import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from uuid import uuid4
from fastapi.testclient import TestClient
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.rate_limit import _hits
from app.core.exceptions import forbidden
from app.main import app
from app.models.enums import RoleType

class ConnectedTests(unittest.TestCase):
    def setUp(self):
        _hits.clear()
        self.user=SimpleNamespace(id=uuid4(),full_name='Familia de prueba',email='familia@example.com')
        self.patient=SimpleNamespace(id=uuid4(),full_name='Paciente ficticio',birth_date=date(1948,1,1),conditions=['Condición de ejemplo'],notes='Nota ficticia',sex=None,members=[SimpleNamespace(user_id=self.user.id,role=RoleType.FAMILY,is_owner=True)])
        self.db=SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda:[(self.patient,RoleType.FAMILY,True)])),scalars=AsyncMock(return_value=[]))
        async def db():yield self.db
        app.dependency_overrides[get_db]=db
        self.client=TestClient(app)
    def tearDown(self):
        self.client.close();app.dependency_overrides.clear();_hits.clear()
    def authorize(self):app.dependency_overrides[get_current_user]=lambda:self.user
    def test_private_account_requires_token(self):
        self.assertEqual(self.client.get('/api/v1/users/me').status_code,401)
        self.assertEqual(self.client.get('/api/v1/patients').status_code,401)
    def test_public_registration_options_list_profiles_without_secrets(self):
        response=self.client.get('/api/v1/auth/options');self.assertEqual(response.status_code,200)
        self.assertEqual(set(response.json()),{'profiles','invitation_required'})
        self.assertEqual(set(response.json()['profiles']),{'family','caregiver','doctor','elder'})
    def test_account_does_not_return_password_or_tokens(self):
        self.authorize();data=self.client.get('/api/v1/users/me').json()
        self.assertEqual(set(data),{'user_id','full_name','email','profile_role','email_verified'})
    def test_patient_list_uses_authenticated_membership_and_pagination(self):
        self.authorize();r=self.client.get('/api/v1/patients?page=2&page_size=10')
        self.assertEqual(r.status_code,200);self.assertEqual(r.json()['items'][0]['patient_id'],str(self.patient.id))
        statement=self.db.execute.await_args.args[0]
        self.assertIn(self.user.id,statement.compile().params.values())
        self.assertEqual(self.client.get('/api/v1/patients?page_size=101').status_code,422)
    def test_unauthorized_patient_never_calls_ai_provider(self):
        self.authorize()
        with patch('app.features.assistant_router.get_patient_for_member',new=AsyncMock(side_effect=forbidden())),patch('app.features.assistant_router.generate_answer',new=AsyncMock()) as provider:
            r=self.client.post(f'/api/v1/patients/{self.patient.id}/assistant/messages',json={'text':'Explica brevemente la información disponible'})
            self.assertEqual(r.status_code,403);provider.assert_not_awaited()
    def test_ai_is_disabled_until_configured(self):
        self.authorize()
        with patch('app.features.assistant_router.get_patient_for_member',new=AsyncMock(return_value=self.patient)):
            r=self.client.post(f'/api/v1/patients/{self.patient.id}/assistant/messages',json={'text':'Explica brevemente la información disponible'})
            self.assertEqual(r.status_code,503);self.assertEqual(r.json()['error']['code'],'AI_NOT_CONFIGURED')
    def test_ai_context_omits_direct_identifiers_and_returns_sources(self):
        self.authorize();settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='test-only',ai_model='test-model')
        with patch('app.features.assistant_router.get_settings',return_value=settings),patch('app.features.assistant_router.get_patient_for_member',new=AsyncMock(return_value=self.patient)),patch('app.features.assistant_router.generate_answer',new=AsyncMock(return_value='Resumen basado en la ficha.')) as provider:
            from sqlalchemy.engine import Result
            from unittest.mock import MagicMock
            rows = MagicMock(spec=Result)
            rows.first.return_value = None
            self.db.execute.return_value = rows
            self.db.scalar = AsyncMock(return_value=None)
            self.db.add, self.db.flush, self.db.commit = MagicMock(), AsyncMock(), AsyncMock()
            r=self.client.post(f'/api/v1/patients/{self.patient.id}/assistant/messages',json={'text':'Explica brevemente la información disponible'})
            self.assertEqual(r.status_code,200);self.assertTrue(r.json()['sources'])
            context=provider.await_args.args[0];self.assertIn('rutina_registrada', context)
            self.assertNotIn(self.patient.full_name,str(context));self.assertNotIn(self.user.email,str(context))
