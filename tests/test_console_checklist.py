"""El script de la lista de prueba hace los pasos de la app sin mostrar el token."""
import json
import unittest
from datetime import datetime, timezone

import httpx

from scripts.probar_consola import run

TOKEN = "fixture-token-that-must-not-be-printed"
CAREGIVER = "6f1c2a10-8888-4a1b-9c01-000000000001"


class ChecklistScriptTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.seen_events = set()
        self.approved = True
        self.broken = None

    def respond(self, request):
        path = request.url.path.split("integration/")[1]
        body = json.loads(request.content) if request.content else None
        self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
        self.calls.append((request.method, path, body))
        if path == self.broken:
            return httpx.Response(422, json={"error": {"code": "VALIDATION_ERROR", "request_id": "req-77"}})
        if path == "plans":
            return httpx.Response(200, json={"items": [{"code": code} for code in "abcd"]})
        if path == "events":
            new = [e for e in body["events"] if e["event_id"] not in self.seen_events]
            self.seen_events.update(e["event_id"] for e in body["events"])
            return httpx.Response(202, json={"inserted": len(new), "duplicates": len(body["events"]) - len(new),
                                             "rejected": []})
        if path == "marketplace/caregivers":
            status = "approved" if self.approved else "suspended"
            return httpx.Response(200, json={"items": [{"caregiver_id": CAREGIVER, "status": status}]})
        if path == "content":
            return httpx.Response(200, json={"items": [], "next_since": None})
        if path == "legal/current":
            return httpx.Response(200, json={"items": [{"doc_type": "terms", "semver": "1.0.0"}]})
        if path == "tickets":
            return httpx.Response(201, json={"number": 1482, "created": True})
        return httpx.Response(200 if path.endswith("/csat") else 201, json={"created": True})

    def run_script(self, survey=None):
        return run("https://console.invalid/api/v1/admin/integration", TOKEN,
                   transport=httpx.MockTransport(self.respond), survey=survey)

    def results(self, rows):
        return {row["paso"]: row["ok"] for row in rows}

    def test_runs_the_app_steps_in_order_with_the_listed_examples(self):
        rows = self.run_script()
        self.assertEqual(self.results(rows), {step: True for step in (1, 2, 3, 4, 5, 8, 10, 12, 13)})
        events = self.calls[1][2]["events"]
        self.assertEqual([e["feature_key"] for e in events], ["home_traffic_light", "medications", "checkin"])
        for event in events:
            stamp = datetime.fromisoformat(event["occurred_at"])
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
            self.assertTrue(0 < age < 3600)
            self.assertEqual(stamp.utcoffset().total_seconds(), -3 * 3600)
        self.assertEqual(self.calls[1][2], self.calls[2][2])
        self.assertEqual(self.calls[3][2]["ticket_id"], "6f1c2a10-4444-4a1b-9c01-000000000001")
        self.assertNotIn(TOKEN, json.dumps(rows))

    def test_survey_step_runs_only_when_requested(self):
        rows = self.run_script(survey="6f1c2a10-4444-4a1b-9c01-000000000001")
        self.assertEqual(self.results(rows), {7: True})
        self.assertEqual(self.calls, [("POST", "tickets/6f1c2a10-4444-4a1b-9c01-000000000001/csat", {"score": 5})])

    def test_failures_report_status_and_request_id(self):
        self.broken, self.approved = "tickets", False
        rows = {row["paso"]: row for row in self.run_script()}
        self.assertFalse(rows[4]["ok"])
        self.assertEqual((rows[4]["http"], rows[4]["detalle"]), (422, "VALIDATION_ERROR · request_id req-77"))
        self.assertFalse(rows[12]["ok"])
        self.assertIn("paso 11", rows[12]["detalle"])

    def test_refuses_an_insecure_address(self):
        with self.assertRaises(ValueError):
            run("http://console.invalid", TOKEN)


if __name__ == "__main__":
    unittest.main()
