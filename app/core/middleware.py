"""
Middleware de trazabilidad: asigna un `request_id` único a cada petición.

Se usa en dos lugares:
  1. Se agrega como header `X-Request-ID` en toda respuesta (facilita
     correlacionar logs del cliente Flutter con logs del backend).
  2. Los manejadores de excepciones (app/core/exceptions.py) lo incluyen en
     `error.request_id`, tal como exige el formato estándar de error
     (sección 2.4 de la Especificación de Endpoints Backend v1).
"""
import uuid
import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"
logger = logging.getLogger('agecare.requests')


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        supplied = request.headers.get(REQUEST_ID_HEADER, '')
        try:
            request_id = str(uuid.UUID(supplied))
        except (ValueError, AttributeError):
            request_id = str(uuid.uuid4())
        # Se guarda en request.state para que cualquier handler/endpoint
        # pueda leerlo sin volver a generarlo.
        request.state.request_id = request_id

        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as exc:
            # Handle here so ASGI servers cannot log a second unsanitized
            # traceback (e.g. an SQL error with clinical bind parameters).
            from app.core.exceptions import safe_internal_error
            response = safe_internal_error(request, exc)
        response.headers[REQUEST_ID_HEADER] = request_id
        # Never log the concrete URL, query, IP, headers, body, or identities.
        route = getattr(request.scope.get('route'), 'path', 'unmatched')
        logger.info('request_completed method=%s route=%s status=%s duration_ms=%s request_id=%s',
            request.method if request.method in {'GET','POST','PATCH','PUT','DELETE','HEAD','OPTIONS'} else 'OTHER',
            route, response.status_code, round((time.monotonic()-started)*1000), request_id)
        return response


def get_request_id(request: Request) -> str:
    """Devuelve el request_id de la petición actual, generando uno si faltara
    (por ejemplo, si la excepción ocurre antes de que el middleware corra)."""
    return getattr(request.state, "request_id", None) or str(uuid.uuid4())
