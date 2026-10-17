"""Adaptador Spike v3. No envía nombres/correos ni guarda tokens del proveedor."""
import asyncio
import hashlib
import hmac
import json
import math
from datetime import datetime, timedelta, timezone
import httpx
from app.core.exceptions import AppError

API = 'https://app-api.spikeapi.com/v3'
METRICS = {'heartrate': ('Frecuencia cardíaca', 'bpm', 1000),
           'spo2': ('Oxígeno en sangre', '%', 100),
           'steps': ('Pasos del intervalo', 'pasos', 1000000)}
MAX_POINTS = 2000


def invalid():
    return AppError(502, 'WEARABLE_INVALID_RESPONSE', 'El proveedor devolvió datos incompatibles. No se guardaron lecturas.')


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def parse_instant(value):
    if not isinstance(value, str):
        raise invalid()
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise invalid() from None


def normalize(payload, metric, start, end):
    """Offsets/duraciones en ms según Spike; un lote inválido se rechaza entero."""
    if not isinstance(payload, dict) or payload.get('metric') != metric:
        raise invalid()
    values, offsets, durations = (payload.get(key) for key in ('values', 'offsets', 'durations'))
    if values is None and offsets is None and durations is None:
        return []
    if not all(isinstance(items, list) for items in (values, offsets, durations)):
        raise invalid()
    if len(values) != len(offsets) or len(values) != len(durations) or len(values) > MAX_POINTS:
        raise invalid()
    if not values:
        return []
    anchor = parse_instant(payload.get('from_timestamp') or payload.get('start_at'))
    rows = {}
    for offset, duration, value in zip(offsets, durations, values):
        if type(offset) is not int or type(duration) is not int or not 0 <= offset <= 172800000 or not 0 <= duration <= 90000000:
            raise invalid()
        if type(value) not in (int, float) or not 0 <= value <= METRICS[metric][2] or not math.isfinite(value):
            raise invalid()
        if metric == 'steps' and value != int(value):
            raise invalid()
        try:
            measured = anchor + timedelta(milliseconds=offset)
            interval_end = measured + timedelta(milliseconds=duration)
        except OverflowError:
            raise invalid() from None
        if not start <= measured < end or interval_end > end or measured > datetime.now(timezone.utc):
            raise invalid()
        key = (metric, measured, duration)
        if key in rows and rows[key] != value:
            raise invalid()
        rows[key] = float(value)
    return [(metric, instant, duration, value) for (metric, instant, duration), value in rows.items()]


def simulate(subject, start, end):
    """Fixture determinista, versión 1; mismo círculo/día produce iguales lecturas."""
    seed = int(hashlib.sha256((str(subject) + start.isoformat()).encode()).hexdigest()[:8], 16)
    result = []
    now = datetime.now(timezone.utc)
    for metric in METRICS:
        values = [68 + (seed + index * 3) % 13 if metric == 'heartrate' else
                  96 + (seed + index) % 4 if metric == 'spo2' else
                  40 + (seed + index * 31) % 150 for index in range(6)]
        payload = {'metric': metric, 'from_timestamp': start.isoformat(),
                   'offsets': [index * 300000 for index in range(6) if start + timedelta(minutes=index * 5) <= now],
                   'durations': [], 'values': []}
        payload['durations'] = [0] * len(payload['offsets'])
        payload['values'] = values[:len(payload['offsets'])]
        result.extend(normalize(payload, metric, start, end))
    return result


async def read_json(client, method, path, **kwargs):
    async with client.stream(method, API + path, **kwargs) as response:
        if response.status_code != 200:
            if response.status_code in (401, 403):
                raise AppError(503, 'SPIKE_ACCESS_REJECTED', 'Spike rechazó el acceso configurado. Revisa la configuración del servicio.')
            if response.status_code == 429:
                raise AppError(503, 'SPIKE_RATE_LIMIT', 'Spike limitó las consultas. Espera antes de reintentar.')
            raise AppError(502, 'SPIKE_UNAVAILABLE', 'Spike no pudo completar la consulta. No se guardaron lecturas.')
        content = bytearray()
        async for chunk in response.aiter_bytes():
            content.extend(chunk)
            if len(content) > 1048576:
                raise invalid()
        try:
            return json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise invalid() from None


async def fetch_spike(settings, subject, start, end):
    if not settings.wearable_spike_enabled or not settings.spike_application_id or not settings.spike_hmac_key.get_secret_value():
        raise AppError(503, 'SPIKE_NOT_CONFIGURED', 'La conexión a Spike todavía no está habilitada.')
    signature = hmac.new(settings.spike_hmac_key.get_secret_value().encode(), subject.encode(), hashlib.sha256).hexdigest()
    try:
        async with asyncio.timeout(30), httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            auth = await read_json(client, 'POST', '/auth/hmac', json={
                'application_id': settings.spike_application_id,
                'application_user_id': subject, 'signature': signature})
            token = auth.get('access_token') if isinstance(auth, dict) else None
            if not isinstance(token, str) or not token or not token.isascii() or len(token) > 16384 or any(ord(c) <= 32 or ord(c) == 127 for c in token):
                raise invalid()
            result = []
            for metric in METRICS:
                payload = await read_json(client, 'GET', '/queries/timeseries',
                    headers={'Authorization': 'Bearer ' + token},
                    params={'metric': metric, 'from_timestamp': start.isoformat(), 'to_timestamp': end.isoformat()})
                result.extend(normalize(payload, metric, start, end))
                if len(result) > MAX_POINTS:
                    raise invalid()
            return result
    except (httpx.HTTPError, TimeoutError):
        raise AppError(503, 'SPIKE_CONNECTION_FAILED', 'No se pudo consultar Spike a tiempo. No se guardaron lecturas.') from None
