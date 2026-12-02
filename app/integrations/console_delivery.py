"""Durable outbound state on source rows. HTTP never runs inside a DB transaction."""
import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import text
from app.core import database
from app.integrations.console_client import configured, console

log = logging.getLogger(__name__)
SOURCES = {'tickets': ('support_tickets', 'created_at'), 'replies': ('support_user_replies', 'created_at'),
           'reports': ('content_reports', 'created_at'), 'events': ('feature_usage_events', 'received_at')}
SAFE_CODES = {'TICKET_CLOSED', 'VALIDATION_ERROR', 'OUT_OF_WINDOW', 'INVALID_EVENT', 'RATE_LIMITED',
              'UNAUTHORIZED', 'FORBIDDEN', 'NOT_FOUND', 'CONFLICT', 'DUPLICATE', 'INVALID_PAYLOAD'}
_tasks = set()


def retry_seconds(attempt):
    return min(3600, 30 * 2 ** min(max(0, attempt - 1), 7))


def safe_code(value):
    return value if isinstance(value, str) and value in SAFE_CODES else 'REMOTE_VALIDATION_ERROR'


def _identity(db, kind, key, user=None):
    def bind(value):
        if db.get_bind().dialect.name == 'postgresql':
            return UUID(str(value))
        return UUID(str(value)).hex if kind in ('reports', 'events') else str(value)
    clause, params = ('event_id=:key AND user_id=:owner', {'key': bind(key), 'owner': bind(user)}) if kind == 'events' else ('id=:key', {'key': bind(key)})
    return clause, params


async def stage(db, kind, key, payload, user=None):
    table, _ = SOURCES[kind]
    where, params = _identity(db, kind, key, user)
    cast = 'CAST(:payload AS JSON)' if db.get_bind().dialect.name == 'postgresql' else ':payload'
    await db.execute(text(f'UPDATE {table} SET console_payload={cast} WHERE {where}'),
                     {**params, 'payload': json.dumps(payload, ensure_ascii=False)})


async def schedule(kind, keys):
    """BackgroundTasks only schedules; the response never awaits remote HTTP."""
    if not configured() or len(_tasks) >= 16:
        return  # The row is durable; the normal synchronization cycle will recover it.
    task = asyncio.create_task(send_pending(only={kind: keys}))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def wait_for_deliveries():
    """Drain locally scheduled work (tests and graceful application shutdown)."""
    while _tasks:
        await asyncio.gather(*tuple(_tasks), return_exceptions=True)


async def stop_deliveries():
    tasks = tuple(_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _legacy_payload(db, kind, row):
    """Recover pre-migration rows using existing identifiers and available fields."""
    from app.integrations.console_outbound import contact_email, ticket_subject
    from app.models.user import User
    if kind == 'replies':
        ticket = (await db.execute(text('SELECT * FROM support_tickets WHERE id=:id'), {'id': row['ticket_id']})).mappings().one_or_none()
        if not ticket:
            return None
        user = await db.get(User, UUID(str(ticket['user_id'])))
    else:
        owner = row.get('user_id', row.get('reporter_user_id'))
        user = await db.get(User, UUID(str(owner))) if owner else None
    if user is None:
        return None
    if kind == 'tickets':
        result = dict(ticket_id=str(UUID(str(row['id']))), subject=ticket_subject(row['subject']),
                      description=row['message'], user_id=str(user.id), user_name=user.full_name[:120],
                      user_email=contact_email(user), user_role=user.profile_role.value,
                      category=row['category'], priority=row.get('priority', 'medium'), context={})
        if row.get('plan'):
            result['plan'] = row['plan']
        return result
    if kind == 'replies':
        return dict(reply_id=str(UUID(str(row['id']))), user_id=str(user.id), user_name=user.full_name[:120], body=row['body'])
    if kind == 'events':
        stamp = row['received_at']
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return dict(event_id=str(UUID(str(row['event_id']))), occurred_at=stamp.isoformat(), user_id=str(user.id),
                    app_role=user.profile_role.value, feature_key={'home':'home_traffic_light', 'caregiver_register':'checkin'}.get(row['feature'], row['feature']),
                    session_id=str(UUID(str(row['session_id']))))
    if row['content_type'] == 'news':
        return None  # The existing console contract has no news report type.
    from app.features.moderation import ReportInput, visible_target
    payload = ReportInput(content_type=row['content_type'], content_ref=UUID(row['content_ref']), reason=row['reason'])
    target = await visible_target(db, user, payload, True)
    if target is None:
        return None
    return dict(**target, item_type='chat_message' if row['content_type'] == 'message' else row['content_type'],
                source_entity_id=row['content_ref'], reported_by_user_id=str(user.id), reported_by_name=user.full_name[:120],
                report_reason=row['reason'][:300], is_safety_report=False)


async def _claim(sessions, kind, row, now):
    table, _ = SOURCES[kind]
    async with sessions() as db:
        where, params = _identity(db, kind, row.get('id', row.get('event_id')), row.get('user_id'))
        result = await db.execute(text(f'UPDATE {table} SET console_attempts=console_attempts+1, '
            'console_last_attempt_at=:now, console_next_attempt_at=:lease '
            f"WHERE {where} AND console_state='pending' AND (console_next_attempt_at IS NULL OR console_next_attempt_at<=:now) RETURNING *"),
            {**params, 'now': now, 'lease': now + timedelta(seconds=30)})
        claimed = result.mappings().one_or_none()
        if claimed is None:
            return None
        claimed = dict(claimed)
        payload = claimed['console_payload']
        if isinstance(payload, str):
            payload = json.loads(payload)
        if payload is None:
            payload = await _legacy_payload(db, kind, claimed)
            if payload is not None:
                await stage(db, kind, claimed.get('id', claimed.get('event_id')), payload, claimed.get('user_id'))
        await db.commit()
        return claimed, payload


async def _finish(sessions, kind, row, state, code=None, number=None):
    table, _ = SOURCES[kind]
    async with sessions() as db:
        where, params = _identity(db, kind, row.get('id', row.get('event_id')), row.get('user_id'))
        fields = 'console_state=:state, console_error_code=:code, console_next_attempt_at=:next'
        params.update(state=state, code=code, next=(datetime.now(timezone.utc) + timedelta(seconds=retry_seconds(row['console_attempts']))) if state == 'pending' else None,
                      attempt=row['console_attempts'])
        if kind == 'tickets' and type(number) is int and number > 0:
            fields += ', ticket_number=COALESCE(ticket_number,:number)'
            params['number'] = number
        await db.execute(text(f'UPDATE {table} SET {fields} WHERE {where} '
                              "AND console_state='pending' AND console_attempts=:attempt"), params)
        if kind == 'replies' and code == 'TICKET_CLOSED':
            await db.execute(text('UPDATE support_tickets SET console_closed_at=COALESCE(console_closed_at,:now) WHERE id=:id'),
                             {'now': datetime.now(timezone.utc), 'id': row['ticket_id']})
        await db.commit()


def outcome(result):
    if result is None:
        return 'pending', 'REMOTE_UNAVAILABLE'
    status = getattr(result, 'http_status', 200)
    raw = result.get('error', {})
    code = safe_code(raw.get('code')) if isinstance(raw, dict) and raw else None
    if status in (408, 429, 401, 403) or status >= 500 or 300 <= status < 400:
        return 'pending', 'REMOTE_UNAVAILABLE'
    if code == 'DUPLICATE':
        return 'sent', None
    if status >= 400 or code is not None:
        return 'rejected', code or 'REMOTE_VALIDATION_ERROR'
    return 'sent', None


async def _rows(sessions, kind, keys, now):
    table, age = SOURCES[kind]
    params = {'now': now, 'limit': 500 if kind == 'events' else 10}
    conditions = ["s.console_state='pending'", '(s.console_next_attempt_at IS NULL OR s.console_next_attempt_at<=:now)']
    if keys is not None:
        choices = []
        async with sessions() as db:
            for index, key in enumerate(keys):
                ident, owner = key if kind == 'events' else (key, None)
                clause, values = _identity(db, kind, ident, owner)
                clause = re.sub(r'\b(id|user_id|event_id)\b', r's.\1', clause)
                for name in values:
                    clause = clause.replace(':'+name, ':'+name+str(index))
                choices.append('(' + clause + ')')
                params.update({name+str(index): value for name, value in values.items()})
        if not choices:
            return []
        conditions.append('(' + ' OR '.join(choices) + ')')
    join = ''
    if kind == 'replies':
        join = ' JOIN support_tickets t ON t.id=s.ticket_id'
        conditions.append("(t.console_state IN ('sent','rejected') OR t.console_closed_at IS NOT NULL)")
    key_order = 's.event_id,s.user_id' if kind == 'events' else 's.id'
    async with sessions() as db:
        rows = [dict(row) for row in (await db.execute(text(f'SELECT s.* FROM {table} s{join} WHERE '
            + ' AND '.join(conditions) + f' ORDER BY s.{age},{key_order} LIMIT :limit'), params)).mappings()]
    if kind == 'events' and keys is not None:
        # Preserve the producer's arrival order for its immediate batch; SQL does
        # not guarantee RETURNING/IN order, and UUID order is not arrival order.
        order = {(UUID(str(key)), UUID(str(owner))): index for index, (key, owner) in enumerate(keys)}
        rows.sort(key=lambda row: order[(UUID(str(row['event_id'])), UUID(str(row['user_id'])))])
    return rows


async def _send_kind(kind, keys, sessions, client):
    if not configured():
        return
    now = datetime.now(timezone.utc)
    rows = await _rows(sessions, kind, keys, now)
    claimed_events = []
    for row in rows:
        if not configured():
            return
        if kind == 'replies':
            async with sessions() as db:
                parent = (await db.execute(text('SELECT console_state,console_closed_at FROM support_tickets WHERE id=:id'), {'id': row['ticket_id']})).mappings().one()
            if parent['console_closed_at'] is not None or parent['console_state'] == 'rejected':
                await _finish(sessions, kind, row, 'rejected', 'TICKET_CLOSED' if parent['console_closed_at'] else 'PARENT_REJECTED')
                continue
        found = await _claim(sessions, kind, row, now)
        if found is None:
            continue
        claimed, payload = found
        if payload is None:
            await _finish(sessions, kind, claimed, 'rejected', 'SOURCE_UNAVAILABLE')
            continue
        if kind == 'events':
            claimed_events.append((claimed, payload))
            continue
        if kind == 'tickets':
            result = await client.create_ticket(payload)
        elif kind == 'replies':
            result = await client.add_reply(UUID(str(row['ticket_id'])), payload)
        else:
            result = await client.send_report(payload)
        state, code = outcome(result)
        await _finish(sessions, kind, claimed, state, code, (result or {}).get('number'))
    if claimed_events:
        results = await client.send_events([payload for _, payload in claimed_events])
        result = results[0] if results else None
        state, code = outcome(result)
        rejected = result.get('rejected', []) if state == 'sent' else []
        rejected_codes = {}
        ambiguous = False
        for rejection in rejected if isinstance(rejected, list) else [None]:
            if not isinstance(rejection, dict):
                ambiguous = True
                continue
            positions = [i for i, (_, payload) in enumerate(claimed_events)
                         if str(rejection.get('event_id')) == payload['event_id'] or rejection.get('index') == i]
            if len(claimed_events) == 1 and not positions:
                positions = [0]
            if len(positions) != 1:
                ambiguous = True
            else:
                rejected_codes[positions[0]] = safe_code(rejection.get('code'))
        for index, (row, _) in enumerate(claimed_events):
            current_state, current_code = ('pending', 'AMBIGUOUS_EVENT_RESULT') if ambiguous else (state, code)
            if index in rejected_codes:
                current_state, current_code = 'rejected', rejected_codes[index]
            await _finish(sessions, kind, row, current_state, current_code)


async def send_pending(*, sessions=None, client=None, only=None):
    if not configured():
        return
    sessions, client = sessions or database.AsyncSessionLocal, client or console
    try:
        # An immediate reply also gives its parent the chance to be delivered first.
        if only and 'replies' in only:
            async with sessions() as db:
                parents = []
                for key in only['replies']:
                    where, params = _identity(db, 'replies', key)
                    parent = await db.scalar(text('SELECT ticket_id FROM support_user_replies WHERE ' + where), params)
                    if parent:
                        parents.append(parent)
            await _send_kind('tickets', parents, sessions, client)
        for kind in SOURCES:
            if only is None or kind in only:
                await _send_kind(kind, only.get(kind) if only else None, sessions, client)
    except Exception:
        # Never log an exception body, HTTP body, payload, token or SQL parameters.
        log.warning('Console pending delivery cycle failed')
