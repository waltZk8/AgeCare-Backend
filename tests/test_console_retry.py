import asyncio
import unittest
from unittest.mock import patch
from sqlalchemy import text
import httpx
import test_console_contract as shared
from console_delivery_fixtures import delivery_columns
from app.integrations import console_delivery
from app.integrations.console_sync import sync_once

class ConsoleRetryTests(unittest.IsolatedAsyncioTestCase):
    seed = shared.ConsoleContractTests.seed
    headers = shared.ConsoleContractTests.headers
    on = shared.ConsoleContractTests.on
    ticket = shared.ConsoleContractTests.ticket
    async def asyncSetUp(self):
        await shared.ConsoleContractTests.asyncSetUp(self)
        async with self.engine.begin() as c:
            await delivery_columns(c)
    def receive(self, request):
        if request.method == 'GET':
            return httpx.Response(200,json={'items':[]})
        return shared.ConsoleContractTests.receive(self, request)
    async def call(self, *args, **kwargs):
        response = await shared.ConsoleContractTests.call(self,*args,**kwargs)
        if wait := getattr(console_delivery,'wait_for_deliveries',None):
            await wait()
        return response
    async def row(self, table, key):
        async with self.sessions() as db:
            return dict((await db.execute(text(f'SELECT * FROM {table} WHERE id=:id'),{'id':key})).mappings().one())
    async def due(self):
        async with self.sessions() as db:
            for table in ('support_tickets','support_user_replies','content_reports','feature_usage_events'):
                await db.execute(text(f'UPDATE {table} SET console_next_attempt_at=NULL'))
            await db.commit()
    async def test_down_then_recovery_sends_parent_before_reply(self):
        self.on(); self.answers['tickets']=(503,{'error':{'code':'UNAVAILABLE'}})
        ticket=await self.ticket()
        reply=str(shared.uuid4())
        await self.call('POST',f'/support/tickets/{ticket}/replies',json={'reply_id':reply,'body':'Synthetic'})
        self.sent.clear();self.answers.clear();await self.due()
        await sync_once(sessions=self.sessions)
        self.assertEqual([x[1] for x in self.sent],['tickets',f'tickets/{ticket}/replies'])
        self.assertEqual((await self.row('support_tickets',ticket))['console_state'],'sent')
        self.assertEqual((await self.row('support_user_replies',reply))['console_state'],'sent')
    async def test_permanent_validation_is_not_retried(self):
        self.on();self.answers['tickets']=(422,{'error':{'code':'VALIDATION_ERROR','message':'private'}})
        ticket=await self.ticket()
        row=await self.row('support_tickets',ticket)
        self.assertEqual(row['console_state'],'rejected')
        self.assertEqual(row['console_error_code'],'VALIDATION_ERROR')
        self.sent.clear();await self.due();await sync_once(sessions=self.sessions)
        self.assertEqual(self.sent,[])
    async def test_429_has_persistent_bounded_backoff(self):
        self.on();self.answers['tickets']=(429,{'error':{'code':'RATE_LIMITED'}})
        ticket=await self.ticket()
        row=await self.row('support_tickets',ticket)
        self.assertEqual(row['console_attempts'],1)
        self.assertIsNotNone(row['console_last_attempt_at'])
        self.assertIsNotNone(row['console_next_attempt_at'])
        self.sent.clear();await sync_once(sessions=self.sessions);self.assertEqual(self.sent,[])
        await self.due();await sync_once(sessions=self.sessions)
        self.assertEqual((await self.row('support_tickets',ticket))['console_attempts'],2)
    async def test_duplicate_is_success_and_disabled_has_no_attempts(self):
        self.on();self.answers['tickets']=(200,{'created':False,'number':123})
        ticket=await self.ticket()
        self.assertEqual((await self.row('support_tickets',ticket))['console_state'],'sent')
        self.settings.console_integration_enabled=False;self.sent.clear()
        other=await self.ticket();await sync_once(sessions=self.sessions)
        self.assertEqual(self.sent,[])
        self.assertEqual((await self.row('support_tickets',other))['console_attempts'],0)
    async def test_ticket_closed_preserves_reply_and_explains_delivery(self):
        self.on();ticket=await self.ticket();reply=str(shared.uuid4())
        self.answers[f'tickets/{ticket}/replies']=(409,{'error':{'code':'TICKET_CLOSED'}})
        await self.call('POST',f'/support/tickets/{ticket}/replies',json={'reply_id':reply,'body':'Do not discard'})
        listed=(await self.call('GET','/support/tickets')).json()['items'][0]
        self.assertTrue(listed.get('closed'))
        self.assertEqual(listed['replies'][0]['body'],'Do not discard')
        self.assertEqual(listed['replies'][0]['delivery_state'],'rejected')
        self.assertEqual(listed['replies'][0]['delivery_error_code'],'TICKET_CLOSED')
        blocked=await self.call('POST',f'/support/tickets/{ticket}/replies',json={'body':'New reply'})
        self.assertEqual(blocked.status_code,409)
    async def test_user_response_does_not_wait_for_remote_console(self):
        self.on();started=asyncio.Event();release=asyncio.Event()
        async def receive(request):
            started.set();await release.wait()
            return httpx.Response(201,json={'created':True})
        with patch.object(shared.console,'transport',httpx.MockTransport(receive)):
            task=asyncio.create_task(self.http.post('/api/v1/support/tickets',headers=self.headers('family'),json={'subject':'Synthetic','message':'Synthetic'}))
            try:
                response=await asyncio.wait_for(asyncio.shield(task),.5)
                self.assertEqual(response.status_code,201)
                await asyncio.wait_for(started.wait(),.5)
            finally:
                release.set();await asyncio.gather(task,return_exceptions=True)
                if wait:=getattr(console_delivery,'wait_for_deliveries',None):await wait()

    async def test_event_partial_rejection_and_report_recovery(self):
        self.on()
        ids=[str(shared.uuid4()),str(shared.uuid4())]
        self.answers['events']=(202,{'inserted':1,'rejected':[{'index':1,'code':'OUT_OF_WINDOW'}]})
        result=await self.call('POST','/usage/events',json={'events':[{'event_id':ident,'feature':'home','action':'opened'} for ident in ids]})
        self.assertEqual(result.status_code,204)
        async with self.sessions() as db:
            rows=(await db.execute(text('SELECT console_payload,console_state,console_error_code FROM feature_usage_events'))).mappings().all()
        by_id={__import__('json').loads(r['console_payload'])['event_id']:r for r in rows}
        self.assertEqual(by_id[ids[0]]['console_state'],'sent')
        self.assertEqual(by_id[ids[1]]['console_state'],'rejected')
        self.answers['moderation/reports']=(500,{'error':{'code':'TEMPORARY'}})
        result=await self.call('POST','/moderation/reports',json={'content_type':'message','content_ref':str(self.message_id),'reason':'Synthetic'})
        self.assertEqual(result.status_code,201)
        self.answers.clear();self.sent.clear();await self.due()
        await sync_once(sessions=self.sessions)
        self.assertEqual([r[1] for r in self.sent],['moderation/reports'])
        self.assertEqual(self.sent[0][2]['source_entity_id'],str(self.message_id))

    async def test_backoff_is_capped_and_remote_code_is_not_exposed(self):
        self.assertEqual(console_delivery.retry_seconds(1),30)
        self.assertEqual(console_delivery.retry_seconds(10000),3600)
        self.on();self.answers['tickets']=(422,{'error':{'code':'do-not-copy-private-data','message':'private'}})
        ticket=await self.ticket()
        row=await self.row('support_tickets',ticket)
        self.assertEqual(row['console_error_code'],'REMOTE_VALIDATION_ERROR')
