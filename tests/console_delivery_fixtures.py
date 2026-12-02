"""Latest delivery columns for synthetic SQLite fixtures; no remote services."""
from sqlalchemy import inspect, text
import httpx

class DeliveryAwareTransport(httpx.ASGITransport):
    """Old wire-contract tests explicitly await detached deliveries after the HTTP response."""
    async def handle_async_request(self, request):
        result = await super().handle_async_request(request)
        from app.integrations.console_delivery import wait_for_deliveries
        await wait_for_deliveries()
        return result

async def delivery_columns(connection):
    tables = await connection.run_sync(lambda c: inspect(c).get_table_names())
    for table in ('support_tickets','support_user_replies','content_reports','feature_usage_events'):
        if table not in tables:
            continue
        names = await connection.run_sync(lambda c: {x['name'] for x in inspect(c).get_columns(table)})
        columns = {'console_state':"TEXT NOT NULL DEFAULT 'pending'",'console_payload':'JSON',
            'console_attempts':'INTEGER NOT NULL DEFAULT 0','console_last_attempt_at':'TIMESTAMP',
            'console_next_attempt_at':'TIMESTAMP','console_error_code':'VARCHAR(64)'}
        if table == 'support_tickets':
            columns['console_closed_at']='TIMESTAMP'
        for name, ddl in columns.items():
            if name not in names:
                await connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}'))
