"""
Limitador de tasa (rate limiting) mínimo, en memoria, por IP.

Objetivo de este MVP: demostrar que el error 429 responde con el formato
estándar (requerimiento 4), aplicado a un endpoint público sensible a abuso
(`POST /auth/register`).

*** Importante — NO usar tal cual en producción ***
Esta implementación guarda contadores en un diccionario del proceso, por lo
que:
  * No sirve con más de una instancia/réplica del backend (cada una tendría
    su propio contador).
  * Se reinicia si el proceso se reinicia.
Para producción, la Especificación de Endpoints (2.5, error RATE_LIMITED)
asume un limitador real: Azure API Management, o `slowapi`/`fastapi-limiter`
respaldado por Redis, compartido entre instancias.
"""
import time
from collections import defaultdict

from fastapi import Request

from app.core.exceptions import rate_limited

# Método + ruta parametrizada + IP: cada endpoint conserva su propia ventana.
# La ruta parametrizada evita evadir el límite cambiando el ID del paciente.
_hits: dict[tuple[str, ...], list[float]] = defaultdict(list)

_expirations: dict[tuple[str, ...], float] = {}
_next_cleanup = 0.0


def simple_rate_limit(max_requests: int = 5, window_seconds: int = 60):
    """
    Devuelve una dependencia de FastAPI que permite como máximo
    `max_requests` peticiones cada `window_seconds` por IP de origen.
    """

    async def _dependency(request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        route_path = getattr(request.scope.get("route"), "path", request.url.path)
        bucket = (request.method, route_path, client_ip)
        check_rate_limit(bucket, max_requests, window_seconds)

    return _dependency


def check_rate_limit(bucket: tuple[str, ...], max_requests: int, window_seconds: int) -> None:
    """Consume a process-local bucket; callers supply only opaque IDs or IPs."""
    global _next_cleanup
    now = time.monotonic()
    if now >= _next_cleanup:
        for expired in [key for key, end in _expirations.items() if end <= now]:
            _hits.pop(expired, None)
            del _expirations[expired]
        _next_cleanup = now + 60
    recent = [t for t in _hits[bucket] if t > now - window_seconds]
    if len(recent) >= max_requests:
        raise rate_limited()
    recent.append(now)
    _hits[bucket] = recent
    _expirations[bucket] = now + window_seconds
