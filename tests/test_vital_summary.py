"""Resumen diario y semanal de signos y sueño del asistente."""
import unittest
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import update

import test_asistente as asis
import test_product_workflows as base
from app.features.routine import SANTIAGO
from app.models.enums import RoleType
from app.models.patient_member import PatientMember
from app.models.vital import VitalReading
from app.models.vital_threshold import VitalThreshold


class VitalSummaryTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = base.ProductWorkflowTests.__dict__['setUpClass']
    asyncTearDown = base.ProductWorkflowTests.asyncTearDown
    headers = base.ProductWorkflowTests.headers
    asyncSetUp = asis.AssistantTests.__dict__['asyncSetUp']
    seed = asis.AssistantTests.__dict__['seed']
    mark = asis.AssistantTests.__dict__['mark']
    ask = asis.AssistantTests.__dict__['ask']

    async def add(self, kind, value, days_ago=0, hour=0, minute=1, meta=None, source='wearable'):
        at = datetime.combine(self.today - timedelta(days=days_ago), time(hour, minute), tzinfo=SANTIAGO)
        async with self.sessions() as session:
            row = VitalReading(
                id=uuid4(), patient_id=self.patients['a'].id, author_id=self.users['a'].id, client_id=uuid4(),
                type=kind, value=value, unit='min', measured_at=at.astimezone(timezone.utc), source=source)
            row.meta = meta
            session.add(row)
            await session.commit()
            return row.id

    async def answer(self, question):
        reply = (await self.ask('a', question)).json()
        self.assertEqual(reply['answer_kind'], 'records', reply)
        return reply['answer']

    def test_sleep_label_edges(self):
        from app.features.vital_summary import sleep_label
        self.assertEqual(
            [sleep_label(m) for m in (359, 360, 419, 420, 540, 541)],
            ['poco descanso', 'descanso regular', 'descanso regular', 'buen descanso', 'buen descanso',
             'más de lo habitual'])

    async def test_daily_summary_has_the_four_signs_and_the_longest_sleep(self):
        await self.add('heart_rate', 62)
        await self.add('heart_rate', 88, minute=2)
        await self.add('steps', 475)
        await self.add('sleep_duration', 40, minute=3)
        await self.add('sleep_duration', 450, meta={'sleep_stages': {'deep': 90, 'awake': 30}})
        text = await self.answer('Resumen de signos de hoy')
        for part in ('entre 62 y 88', 'Saturación de oxígeno: sin datos', '7 h 30 min', 'buen descanso',
                     'profundo 1 h 30 min', '475', 'No es un diagnóstico'):
            self.assertIn(part, text)
        self.assertNotIn('40 min', text)
        self.assertNotIn('rango', text)
        self.assertIn('Son registros sin validación clínica. Ante dudas, consulta al médico.', text)

    async def test_weekly_sleep_counts_nights_and_never_invents(self):
        await self.add('sleep_duration', 450)
        await self.add('sleep_duration', 390, days_ago=1)
        await self.add('sleep_duration', 300, days_ago=2)
        text = await self.answer('¿Ha dormido bien esta semana?')
        for part in ('3 noches con datos', 'promedio 6 h 20 min', '1 de buen descanso', '1 regular',
                     '1 de poco descanso', 'entre 5 h y 7 h 30 min'):
            self.assertIn(part, text)
        self.assertNotIn('no registra', text)
        self.assertNotIn('0 de más de lo habitual', text)
        self.assertIn(self.mark('OBSERVACION', 'a'), text)

    async def test_last_night_is_the_session_that_ended_today(self):
        await self.add('sleep_duration', 480)
        await self.add('sleep_duration', 200, days_ago=1)
        text = await self.answer('¿Cómo durmió anoche?')
        self.assertIn('8 h', text)
        self.assertNotIn('3 h 20 min', text)

    async def test_today_matches_the_panel_when_utc_is_already_tomorrow(self):
        await self.add('steps', 200, hour=22, source='wearable')
        await self.add('steps', 75, hour=23, source='wearable')
        await self.add('steps', 901, hour=23, source='manual')
        await self.add('sleep_duration', 470, hour=23)
        at = datetime.combine(self.today, time(23, 55), tzinfo=SANTIAGO)
        self.assertNotEqual(at.astimezone(timezone.utc).date(), at.date())
        with patch('app.features.assistant_router.datetime', wraps=datetime) as assistant_clock, \
                patch('app.features.vitals.datetime', wraps=datetime) as panel_clock:
            assistant_clock.now.side_effect = lambda zone: at.astimezone(zone)
            panel_clock.now.side_effect = lambda zone: at.astimezone(zone)
            reply = (await self.ask('a', 'Resumen de hoy')).json()
            panel = (await self.client.get(
                f'/api/v1/patients/{self.patients["a"].id}/vitals/summary?days=1', headers=self.headers('a'),
            )).json()['summary']
        self.assertEqual(reply['reference_date'], self.today.isoformat())
        self.assertEqual(panel['steps']['days'][0]['total'], 275)
        self.assertEqual(panel['sleep']['days'][0]['total'], 470)
        self.assertIn('275 pasos', reply['answer'])
        self.assertIn('7 h 50 min', reply['answer'])
        self.assertNotIn('901', reply['answer'])

    async def test_without_data_it_says_so(self):
        text = await self.answer('¿Cómo durmió anoche?')
        self.assertIn('No hay registros de sueño', text)
        self.assertNotIn('0 min', text)
        self.assertNotIn('Referencia orientativa', text)

    async def test_signs_warning_with_and_without_sleep_and_in_second_person(self):
        for question in ('Resumen de signos de hoy', 'Resume cómo estuvo esta semana'):
            text = await self.answer(question)
            self.assertIn('Son registros sin validación clínica. Ante dudas, consulta al médico.', text)
            self.assertNotIn('Referencia orientativa', text)
        response = await self.ask('elder', 'Resumen de hoy')
        self.assertIn('Tus registros no tienen validación clínica. Si tienes dudas, consulta a tu médico.',
                      response.json()['answer'])

    async def test_configured_thresholds_are_reported(self):
        async with self.sessions() as session:
            session.add(VitalThreshold(patient_id=self.patients['a'].id, updated_by=self.users['a'].id,
                                       heart_min=55, heart_max=95, spo2_min=94, spo2_max=100))
            await session.commit()
        await self.add('heart_rate', 120)
        text = await self.answer('¿Cómo están sus signos hoy?')
        self.assertIn('Fuera de rango (55–95 lpm)', text)

    async def test_elder_is_addressed_directly_and_general_summary_includes_sleep(self):
        await self.add('sleep_duration', 450)
        self.assertIn('buen descanso', await self.answer('Resume cómo estuvo esta semana'))
        async with self.sessions() as session:
            await session.execute(update(PatientMember).where(PatientMember.user_id == self.users['a'].id)
                                  .values(role=RoleType.ELDER, is_owner=False))
            await session.commit()
        self.assertIn('Dormiste', await self.answer('¿Cómo dormí anoche?'))

    async def test_reference_and_later_model_turn_keep_sleep_private(self):
        identifier = await self.add('sleep_duration', 517)
        reference = {'kind': 'vital', 'id': str(identifier)}
        response = await self.ask('a', 'Explica esto', context_ref=reference)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn('8 h 37 min', body['answer'])
        self.assertEqual(body['answer_kind'], 'records')
        denied = await self.ask('b', 'Explica esto', circle='b', context_ref=reference)
        self.assertEqual(denied.status_code, 404)
        self.provider.assert_not_awaited()
        await self.ask('a', 'Explica brevemente la información disponible',
                       conversation_id=body['conversation_id'])
        context, _, history = self.provider.await_args.args
        self.assertNotIn('signos', context)
        self.assertNotIn('8 h 37 min', str(history))

    async def test_short_summaries_work_without_the_model(self):
        with patch('app.features.assistant_router.get_settings',
                   return_value=SimpleNamespace(ai_enabled=False, nvidia_api_key=None, ai_model=None)):
            for question in ('Resumen de hoy', 'Resumen de la semana', 'Resumen de sueño',
                             'Resumen de signos', '¿Cómo están sus signos hoy?'):
                response = await self.ask('a', question)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['answer_kind'], 'records')
        self.provider.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
