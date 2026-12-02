"""Pasos de la app en la «Lista de prueba de la integración» v1.1.

Hace los pasos 1 a 5, 8, 10, 12 y 13 con los ejemplos de la lista. El paso 7 se
pide aparte, cuando el equipo de la consola ya resolvió el ticket (paso 6).

Variables de entorno (el token no se escribe en archivos ni se muestra):
  CONSOLE_BASE_URL         origen HTTPS de la consola
  ADMIN_INTEGRATION_TOKEN  token de integración

Uso, desde la carpeta del backend:
  python -m scripts.probar_consola
  python -m scripts.probar_consola --encuesta 6f1c2a10-4444-4a1b-9c01-000000000001
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

import httpx

PREFIX = "/api/v1/admin/integration"
USER = "6f1c2a10-2222-4a1b-9c01-000000000001"
TICKET = "6f1c2a10-4444-4a1b-9c01-000000000001"
CAREGIVER = "6f1c2a10-8888-4a1b-9c01-000000000001"


def example_events():
    now = datetime.now(timezone(timedelta(hours=-3))).replace(microsecond=0)
    features = ("home_traffic_light", "medications", "checkin")
    return {"events": [
        {"event_id": f"6f1c2a10-1111-4a1b-9c01-00000000000{number}",
         "occurred_at": (now - timedelta(minutes=10 - number)).isoformat(),
         "user_id": USER, "app_role": "family", "feature_key": feature,
         "session_id": "6f1c2a10-3333-4a1b-9c01-000000000001", "platform": "android", "app_version": "1.0.0"}
        for number, feature in enumerate(features, start=1)]}


TICKET_BODY = {
    "ticket_id": TICKET, "subject": "Prueba de integración: el reloj no sincroniza",
    "description": "Ticket de prueba enviado por el backend de la app.", "user_id": USER,
    "user_name": "Usuaria de prueba", "user_email": "usuaria.prueba@example.com", "user_role": "family",
    "plan": "gold", "category": "wearable_sync", "priority": "medium",
    "context": {"app_version": "1.0.0", "platform": "android"}}
REPLY_BODY = {
    "reply_id": "6f1c2a10-5555-4a1b-9c01-000000000001", "user_id": USER, "user_name": "Usuaria de prueba",
    "body": "Sigue sin sincronizar después de reiniciarlo."}
REPORT_BODY = {
    "item_type": "review", "source_entity_id": "6f1c2a10-6666-4a1b-9c01-000000000001",
    "content_snapshot": {"text": "Reseña de prueba con lenguaje ofensivo", "rating": 1},
    "author_user_id": "6f1c2a10-7777-4a1b-9c01-000000000001", "author_name": "Autor de prueba",
    "author_role": "family", "reported_by_user_id": USER, "reported_by_name": "Usuaria de prueba",
    "report_reason": "Lenguaje ofensivo", "is_safety_report": False}
CAREGIVER_BODY = {
    "caregiver_id": CAREGIVER, "display_name": "Cuidadora de prueba", "email": "cuidadora.prueba@example.com",
    "zone": "Providencia", "specialties": ["Adulto mayor"], "languages": ["es"], "certifications_count": 2,
    "certifications_verified_count": 1, "rating_avg": 4.5, "reviews_count": 3}


def _detail(response):
    try:
        error = response.json()["error"]
        return f"{error.get('code')} · request_id {error.get('request_id')}"
    except (ValueError, KeyError, TypeError, AttributeError):
        return "respuesta sin formato de error"


def _step(client, number, method, path, expected, body=None, judge=None):
    try:
        response = client.request(method, path, json=body)
    except httpx.HTTPError as error:
        return {"paso": number, "ok": False, "http": None, "detalle": type(error).__name__}
    if response.status_code not in expected:
        return {"paso": number, "ok": False, "http": response.status_code, "detalle": _detail(response)}
    ok, detail = True, ""
    if judge is not None:
        try:
            ok, detail = judge(response.json())
        except (ValueError, KeyError, TypeError, AttributeError):
            ok, detail = False, "el cuerpo no tiene la forma esperada"
    return {"paso": number, "ok": ok, "http": response.status_code, "detalle": detail}


def _plans(body):
    count = len(body["items"])
    return count == 4, f"{count} planes"


def _first_events(body):
    # Al repetir la prueba ya existen: también vale (apartado 1 de la lista).
    inserted, duplicates = body["inserted"], body["duplicates"]
    return inserted + duplicates == 3 and not body["rejected"], f"inserted {inserted}, duplicates {duplicates}"


def _repeated_events(body):
    return body["duplicates"] == 3, f"duplicates {body['duplicates']}"


def _ticket(body):
    return isinstance(body["number"], int), f"number {body['number']}"


def _caregiver(body):
    status = next((item["status"] for item in body["items"] if item["caregiver_id"] == CAREGIVER), None)
    if status == "approved":
        return True, "approved"
    return False, f"estado {status}: falta que la consola apruebe (paso 11)"


def run(base_url, token, transport=None, survey=None):
    if not base_url.startswith("https://"):
        raise ValueError("La dirección de la consola debe ser HTTPS.")
    base = base_url.rstrip("/")
    if not base.endswith(PREFIX):
        base += PREFIX
    with httpx.Client(base_url=base + "/", transport=transport, timeout=30, trust_env=False,
                      follow_redirects=False, headers={"Authorization": "Bearer " + token}) as client:
        if survey:
            return [_step(client, 7, "POST", f"tickets/{survey}/csat", (200,), {"score": 5})]
        events = example_events()
        rows = [
            _step(client, 1, "GET", "plans", (200,), judge=_plans),
            _step(client, 2, "POST", "events", (202,), events, _first_events),
            _step(client, 3, "POST", "events", (202,), events, _repeated_events),
            _step(client, 4, "POST", "tickets", (200, 201), TICKET_BODY, _ticket),
            _step(client, 5, "POST", f"tickets/{TICKET}/replies", (200, 201), REPLY_BODY),
            _step(client, 8, "POST", "moderation/reports", (200, 201), REPORT_BODY),
            _step(client, 10, "PUT", f"marketplace/caregivers/{CAREGIVER}", (200, 201), CAREGIVER_BODY),
            _step(client, 12, "GET", "marketplace/caregivers", (200,), judge=_caregiver),
        ]
        content = _step(client, 13, "GET", "content", (200,),
                        judge=lambda body: (True, f"{len(body['items'])} publicaciones"))
        if content["ok"]:
            legal = _step(client, 13, "GET", "legal/current", (200,),
                          judge=lambda body: (bool(body["items"]), f"{len(body['items'])} legales"))
            legal["detalle"] = f"{content['detalle']}, {legal['detalle']}"
            content = legal
        return rows + [content]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pasos de la app en la lista de prueba de la integración.")
    parser.add_argument("--encuesta", metavar="TICKET_ID", help="hace solo el paso 7 sobre ese ticket")
    options = parser.parse_args(argv)
    base = os.environ.get("CONSOLE_BASE_URL", "").strip()
    token = os.environ.get("ADMIN_INTEGRATION_TOKEN", "").strip()
    if not base or not token:
        print("Define CONSOLE_BASE_URL y ADMIN_INTEGRATION_TOKEN en esta terminal.", file=sys.stderr)
        return 2
    try:
        rows = run(base, token, survey=options.encuesta)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    print(f"Fecha: {datetime.now():%d-%m-%Y %H:%M}")
    for row in rows:
        print(f"Paso {row['paso']:>2} | {'OK   ' if row['ok'] else 'FALLA'} | HTTP {row['http']} | {row['detalle']}")
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
