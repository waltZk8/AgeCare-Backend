"""Frontera del contrato HTTP de Spike. Convierte respuestas a datos de AgeCare."""

import hmac
import json
import logging
from asyncio import CancelledError, gather, get_running_loop, timeout_at
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Annotated, Literal

import httpx
import jwt
from pydantic import (
    AliasChoices, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictInt,
    TypeAdapter, ValidationError,
)

from app.core.config import Settings
from app.core.exceptions import AppError
from app.features.routine import SANTIAGO

PROVIDER = "spike"
# VERIFICAR contra docs.spikeapi.com con cuenta real
# Configurar SPIKE_API_BASE_URL con la versión, p. ej. https://app-api.spikeapi.com/v3.
AUTH_PATH = "auth/hmac"
USERINFO_PATH = "userinfo"
TIMESERIES_PATH = "queries/timeseries"
SLEEPS_PATH = "queries/sleeps"
SLEEP_KIND = "sleep_duration"
SLEEP_PHASES = ("deep", "light", "rem", "awake")
SIGNATURE_HEADER = "X-Body-Signature"
WEBHOOK_MAX_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
MAX_SERIES_VALUES = 4096
MAX_SESSION_SECONDS = 15 * 60

# VERIFICAR contra docs.spikeapi.com con cuenta real
# Unidades publicadas. La respuesta puede omitirlas, según el ejemplo de Series.
METRICS = {
    "heartrate": ("heart_rate", "bpm", "bpm", 1_000_000),
    "spo2": ("spo2", "percentage", "%", 100),
    "steps": ("steps", "count", "pasos", 1_000_000),
}
EVENT_CREATED = "provider_integration_created"
EVENT_DELETED = "provider_integration_deleted"
EVENT_CHANGED = "record_change"

OpaqueID = Annotated[str, Field(strict=True, pattern=r"^[a-zA-Z0-9_.-]{1,128}$")]
ProviderSlug = Annotated[str, Field(strict=True, pattern=r"^[a-z0-9_-]{1,64}$")]
SampleValue = Annotated[float, Field(strict=True, ge=0, le=1_000_000, allow_inf_nan=False)]


def datetime_string(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("Se esperaba una fecha ISO 8601.")
    return value


ProviderDateTime = Annotated[AwareDatetime, BeforeValidator(datetime_string)]


class Notification(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    application_user_id: OpaqueID
    timestamp: ProviderDateTime
    event_type: OpaqueID
    provider_slug: ProviderSlug
    event_id: OpaqueID | None = None
    metrics: list[OpaqueID] = Field(default_factory=list, max_length=100)
    earliest_record_start_at: ProviderDateTime | None = None
    latest_record_end_at: ProviderDateTime | None = None

    @property
    def action(self) -> Literal["activate", "revoke", "read", "ignore"]:
        return {
            EVENT_CREATED: "activate", EVENT_DELETED: "revoke", EVENT_CHANGED: "read"
        }.get(self.event_type, "ignore")

    @property
    def provider_user_id(self) -> str:
        return self.application_user_id

    @property
    def key(self) -> str:
        # VERIFICAR contra docs.spikeapi.com con cuenta real
        # El ejemplo público omite event_id. Derivar una clave por evento, independiente del lote.
        if self.event_id is not None:
            return self.event_id
        fields = (
            self.application_user_id, self.timestamp.astimezone(timezone.utc).isoformat(),
            self.event_type, self.provider_slug, sorted(set(self.metrics)),
            self.earliest_record_start_at.astimezone(timezone.utc).isoformat() if self.earliest_record_start_at else None,
            self.latest_record_end_at.astimezone(timezone.utc).isoformat() if self.latest_record_end_at else None,
        )
        return "derived:" + sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


class IntegratedProvider(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    provider_slug: ProviderSlug
    is_integration_broken: StrictBool


class UserInfo(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    integrated_providers: list[IntegratedProvider] | None


class TimeSeriesTooLarge(Exception):
    """La ventana debe dividirse antes de intentar ingestar la respuesta."""


class TimeSeries(BaseModel):
    # VERIFICAR contra docs.spikeapi.com con cuenta real
    # El ejemplo y el esquema difieren en el nombre de la fecha base.
    model_config = ConfigDict(hide_input_in_errors=True)

    metric: OpaqueID
    start: ProviderDateTime | None = Field(
        default=None, validation_alias=AliasChoices("start_at", "from_timestamp"),
    )
    offsets: list[StrictInt] | None = Field(default=None, max_length=MAX_SERIES_VALUES)
    durations: list[StrictInt] | None = Field(default=None, max_length=MAX_SERIES_VALUES)
    values: list[SampleValue] | None = Field(default=None, max_length=MAX_SERIES_VALUES)
    providers: list[ProviderSlug] | None = None
    unit: str | None = None


class Sample(BaseModel):
    kind: str
    unit: str
    value: float
    measured_at: datetime


class SleepSession(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    provider_slug: ProviderSlug
    start_at_timestamp: ProviderDateTime
    end_at_timestamp: ProviderDateTime
    modified_at: ProviderDateTime | None = None
    duration: object = None
    metrics: dict[str, object] | None = None
    stages: list[dict[str, object]] | None = Field(default=None, max_length=1024)
    record_ids: list[OpaqueID] | None = Field(default=None, max_length=100)

    @property
    def key(self) -> str:
        if self.record_ids:
            return "|".join(sorted(set(self.record_ids)))
        return self.start_at_timestamp.astimezone(timezone.utc).isoformat()


class SleepList(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    sleeps: list[object] | None = Field(default=None, max_length=256)


def sleep_minutes(raw: object, *, include_zero=False) -> float | None:
    if (
        type(raw) in (int, float)
        and (0 if include_zero else 1) <= raw <= 24 * 60 * 60 * 1000
    ):
        return raw / 60_000
    return None


_notifications = TypeAdapter(Annotated[list[Notification], Field(min_length=1, max_length=100)])
_spike_http_request = ContextVar("spike_http_request", default=False)
logger = logging.getLogger(__name__)


def _allow_http_log(record: logging.LogRecord) -> bool:
    return not _spike_http_request.get()


# Evita que el logger compartido de HTTPX escriba las ventanas de datos de Spike.
logging.getLogger("httpx").addFilter(_allow_http_log)


def valid_signature(secret: str, supplied: str, raw: bytes) -> bool:
    # VERIFICAR contra docs.spikeapi.com con cuenta real
    if len(secret.strip()) < 32 or len(supplied) != 64 or not supplied.isascii():
        return False
    expected = hmac.digest(secret.encode(), raw, "sha256").hex()
    return hmac.compare_digest(expected, supplied.lower())


def decode_notifications(raw: bytes) -> list[Notification]:
    try:
        events = _notifications.validate_json(raw)
        for event in events:
            # Las fechas deben venir como ISO 8601, con hora válida y zona explícita.
            if not datetime(2000, 1, 1, tzinfo=timezone.utc) <= event.timestamp <= _future_limit():
                raise ValueError
            if event.action == "read" and set(event.metrics) & METRICS.keys():
                start, end = event.earliest_record_start_at, event.latest_record_end_at
                if start is None or end is None or end < start or end > _future_limit():
                    raise ValueError
        return events
    except (ValueError, OverflowError):
        raise AppError(422, "PROVIDER_EVENT_INVALID", "El evento de wearable no es válido.") from None


def _future_limit() -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=5)


def _upstream_error() -> AppError:
    return AppError(502, "PROVIDER_RESPONSE_INVALID", "Spike no entregó una respuesta utilizable.")


def _warn(path: str, status: int | None, error_type: type[BaseException]) -> None:
    if status is None:
        logger.warning("%s %s", path, error_type.__name__)
    else:
        logger.warning("%s %d %s", path, status, error_type.__name__)


def user_signature(settings: Settings, provider_user_id: str) -> str:
    return hmac.digest(
        settings.spike_api_key.get_secret_value().encode(), provider_user_id.encode(), "sha256",
    ).hex()


class SpikeClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self.settings = settings
        self.http = http

    async def _request(self, method: str, path: str, *, split_oversize=False, **kwargs):
        url = f"{self.settings.spike_api_base_url.rstrip('/')}/{path}"
        log_scope = _spike_http_request.set(True)
        status = None
        try:
            async with self.http.stream(method, url, **kwargs) as response:
                status = response.status_code
                if split_oversize and response.status_code == 413:
                    raise TimeSeriesTooLarge
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16 * 1024):
                    if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise TimeSeriesTooLarge
                    content.extend(chunk)
            return json.loads(content), status
        except TimeSeriesTooLarge:
            _warn(path, status, TimeSeriesTooLarge)
            if split_oversize:
                raise
            raise _upstream_error() from None
        except CancelledError:
            _warn(path, status, CancelledError)
            raise
        except (httpx.HTTPError, ValueError, RecursionError) as exc:
            _warn(path, status, type(exc))
            raise _upstream_error() from None
        finally:
            _spike_http_request.reset(log_scope)

    async def _access_token(self, provider_user_id: str) -> tuple[str, int]:
        # VERIFICAR contra docs.spikeapi.com con cuenta real
        # La descripción indica string para application_id y el ejemplo envía un entero.
        result, status = await self._request("POST", AUTH_PATH, json={
            "application_id": self.settings.spike_app_id,
            "application_user_id": provider_user_id,
            "signature": user_signature(self.settings, provider_user_id),
        })
        token = result.get("access_token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token or len(token) > 8192 or token.count(".") != 2:
            _warn(AUTH_PATH, status, ValueError)
            raise _upstream_error()
        return token, status

    async def session_token(self, provider_user_id: str) -> str:
        token, status = await self._access_token(provider_user_id)
        # VERIFICAR contra docs.spikeapi.com con cuenta real
        # Se comprueba la vigencia del token recibido por TLS. Spike lo valida al usarlo.
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
            expires = claims.get("exp")
            ttl = expires - datetime.now(timezone.utc).timestamp() if type(expires) is int else 0
            if claims.get("sub") == provider_user_id and 0 < ttl <= MAX_SESSION_SECONDS:
                return token
        except (jwt.InvalidTokenError, OverflowError) as exc:
            _warn(AUTH_PATH, status, type(exc))
        else:
            _warn(AUTH_PATH, status, ValueError)
        raise AppError(502, "PROVIDER_SHORT_SESSION_UNAVAILABLE", "Spike no entregó una sesión de corta duración.")

    async def samples(self, event: Notification, since: datetime) -> list[Sample]:
        metrics = sorted(set(event.metrics) & METRICS.keys())
        if not metrics:
            return []
        start = max(event.earliest_record_start_at, since)
        # VERIFICAR contra docs.spikeapi.com con cuenta real
        # La consulta excluye el extremo superior, el aviso informa el último registro afectado.
        end = event.latest_record_end_at + timedelta(milliseconds=1)
        if start >= end:
            return []
        token, _ = await self._access_token(event.provider_user_id)
        samples = []
        for metric in metrics:
            data, status = await self._series(token, metric, event.provider_slug, start, end)
            samples.extend(self._normalize_series(
                data, metric, event.provider_slug, start, end, discard_outside=True, status=status,
            ))
        return samples

    async def _series(self, token, metric, provider, start, end, *, split_oversize=False):
        start = start.astimezone(timezone.utc).replace(microsecond=0)
        end = end.astimezone(timezone.utc)
        # Redondea hacia afuera. La validación conserva la ventana original.
        if end.microsecond:
            end = end.replace(microsecond=0) + timedelta(seconds=1)
        return await self._request(
            "GET", TIMESERIES_PATH, headers={"Authorization": f"Bearer {token}"},
            params={
                "metric": metric, "providers": provider,
                "from_timestamp": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to_timestamp": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            split_oversize=split_oversize,
        )

    async def pull_samples(
        self, provider_user_id: str, provider_slug: str | None, start: datetime, end: datetime,
        *, extended_start: datetime | None = None, deadline: float | None = None,
    ) -> tuple[str | None, list[Sample], list[SleepSession]]:
        token, _ = await self._access_token(provider_user_id)
        data, status = await self._request("GET", USERINFO_PATH, headers={"Authorization": f"Bearer {token}"})
        try:
            providers = [
                provider.provider_slug for provider in (UserInfo.model_validate(data).integrated_providers or [])
                if not provider.is_integration_broken
            ]
        except ValidationError as exc:
            _warn(USERINFO_PATH, status, type(exc))
            raise _upstream_error() from None
        selected = provider_slug or next(iter(providers), None)
        if selected not in providers:
            return None, [], []

        samples = await self._pull_metrics(token, ("heartrate", "steps"), selected, start, end)
        sleeps = []
        if extended_start is not None and extended_start < end:
            # Reserva tiempo para validar el consentimiento y escribir las series base.
            loop = get_running_loop()
            stop_at = min(deadline - 3, loop.time() + 4) if deadline is not None else loop.time() + 4
            if stop_at > loop.time():
                oxygen, sleeps = await gather(
                    self._optional(self._pull_metrics(token, ("spo2",), selected, extended_start, end), stop_at),
                    self._optional(self._sleep_series(token, selected, extended_start, end), stop_at),
                )
                samples.extend(oxygen)
        return selected, samples, sleeps

    async def _pull_metrics(self, token, metrics, provider, start, end):
        samples = []
        while start < end:
            stop = min(start.replace(microsecond=0) + timedelta(hours=24), end)
            for metric in metrics:
                samples.extend(await self._pull_series(token, metric, provider, start, stop))
            start = stop
        return samples

    @staticmethod
    async def _optional(query, deadline):
        try:
            async with timeout_at(deadline):
                return await query
        except (AppError, TimeoutError):
            return []

    async def _sleep_series(self, token, provider, start, end) -> list[SleepSession]:
        data, status = await self._request(
            "GET", SLEEPS_PATH, headers={"Authorization": f"Bearer {token}"},
            params={
                "providers": provider,
                "from_date": (start.astimezone(SANTIAGO).date() - timedelta(days=1)).isoformat(),
                "to_date": end.astimezone(SANTIAGO).date().isoformat(),
                "include_stages": "true",
            },
        )
        try:
            rows = SleepList.model_validate(data).sleeps or []
        except ValidationError as exc:
            _warn(SLEEPS_PATH, status, type(exc))
            raise _upstream_error() from None
        sessions = []
        for raw in rows:
            try:
                row = SleepSession.model_validate(raw)
            except ValidationError as exc:
                _warn(SLEEPS_PATH, status, type(exc))
                continue
            if (row.provider_slug == provider and start <= row.end_at_timestamp <= end
                    and row.start_at_timestamp < row.end_at_timestamp):
                sessions.append(row)
        return sessions

    async def _pull_series(self, token, metric, provider, start, end) -> list[Sample]:
        try:
            data, status = await self._series(token, metric, provider, start, end, split_oversize=True)
            if isinstance(data, dict) and any(
                isinstance(data.get(field), list) and len(data[field]) > MAX_SERIES_VALUES
                for field in ("offsets", "durations", "values")
            ):
                _warn(TIMESERIES_PATH, status, TimeSeriesTooLarge)
                raise TimeSeriesTooLarge
        except TimeSeriesTooLarge:
            if end - start <= timedelta(minutes=1):
                raise _upstream_error() from None
            middle = start + (end - start) // 2
            before = await self._pull_series(token, metric, provider, start, middle)
            after = await self._pull_series(token, metric, provider, middle, end)
            return before + after
        return self._normalize_series(data, metric, provider, start, end, discard_outside=True, status=status)

    @staticmethod
    def _normalize_series(data, metric, provider, start, end, *, discard_outside=False, status=None) -> list[Sample]:
        kind, spike_unit, unit, maximum = METRICS[metric]
        try:
            series = TimeSeries.model_validate(data)
            offsets = series.offsets or []
            durations = series.durations or []
            values = series.values or []
            if (
                series.metric != metric
                or series.unit not in (None, spike_unit)
                or (series.providers and set(series.providers) != {provider})
                or len(offsets) != len(values)
                or len(durations) != len(values)
            ):
                raise ValueError
            if not values:
                return []
            if series.start is None:
                raise ValueError
            samples = []
            minimum = (start - series.start) // timedelta(microseconds=1)
            maximum_exclusive = (end - series.start) // timedelta(microseconds=1)
            for offset, duration, value in zip(offsets, durations, values):
                # Compara antes de construir la fecha para descartar también offsets enormes.
                if discard_outside and not minimum <= offset * 1000 < maximum_exclusive:
                    continue
                measured = series.start + timedelta(milliseconds=offset)
                if (
                    offset < 0 or duration < 0 or not start <= measured < end
                    or value > maximum or (kind == "steps" and not value.is_integer())
                ):
                    raise ValueError
                samples.append(Sample(kind=kind, unit=unit, value=value, measured_at=measured))
            return samples
        except (ValidationError, ValueError, OverflowError) as exc:
            _warn(TIMESERIES_PATH, status, type(exc))
            raise _upstream_error() from None
