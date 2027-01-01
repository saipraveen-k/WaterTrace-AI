"""
The API running against a small stand-in for Supabase and the Anthropic API,
so the real client libraries are used but nothing leaves this machine.
"""

import asyncio
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
import jwt

from app.core import supabase as supabase_module
from app.core.config import Settings, settings
from app.core.geo import read_point
from app.intelligence.classifier import classify_report
from app.main import app

POINT = "0101000020E6100000E17A14AE4791544052B81E85EB913040"  # 16.57 N, 82.27 E, as PostGIS sends it
NOW = datetime.now(timezone.utc).isoformat()
INCIDENT = {
    "id": "i1", "title": "Possible Leakage", "center_location": POINT, "affected_radius_meters": 120,
    "primary_categories": ["LEAKAGE"], "independent_reporter_count": 3, "total_report_count": 3,
    "detection_time": NOW, "evidence_confidence": 0.8, "investigation_priority": 0.7,
    "status": "DETECTED", "is_demo": False, "created_at": NOW, "updated_at": NOW,
}
AI_ANSWER = {"category": "LEAKAGE", "confidence": 0.9, "symptoms": ["burst pipe"], "explanation": "A pipe burst."}


class FakeServer(BaseHTTPRequestHandler):
    tables: dict = {}
    calls: list = []
    ai_status = 200

    def _answer(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        self.calls.append((self.command, name, body))
        status, data = 200, self.tables.get(name, [])
        if name == "messages":
            status = self.ai_status
            data = {
                "id": "m1", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": json.dumps(AI_ANSWER)}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        elif self.command == "POST":
            data = [{"id": "new", **row} for row in (body if isinstance(body, list) else [body])]
        elif "vnd.pgrst.object" in self.headers.get("Accept", ""):
            if data:
                data = data[0]
            else:
                status, data = 406, {"code": "PGRST116", "message": "0 rows", "details": None, "hint": None}
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Range", f"0-0/{len(data)}")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PATCH = _answer

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    FakeServer.tables, FakeServer.calls, FakeServer.ai_status = {}, [], 200
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(settings, "supabase_url", url)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    supabase_module.get_supabase_admin.cache_clear()
    yield FakeServer
    supabase_module.get_supabase_admin.cache_clear()
    httpd.shutdown()
    httpd.server_close()


client = TestClient(app)


def sign_in(server, role):
    server.tables["profiles"] = [{"id": "u1", "role": role, "is_active": True}]
    token = jwt.encode({"sub": "u1"}, settings.supabase_jwt_secret, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("claims, secret", [
    ({"sub": "u1"}, "someone-elses-secret-someone-elses-secret"),
    ({"sub": "u1", "exp": 1}, settings.supabase_jwt_secret),
    ({}, settings.supabase_jwt_secret),
])
def test_forged_expired_and_nameless_tokens_are_refused(server, claims, secret):
    sign_in(server, "admin")
    token = jwt.encode(claims, secret, algorithm="HS256")
    assert client.get("/api/v1/dashboard/summary", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_reads_a_stored_location():
    assert read_point(POINT) == pytest.approx((16.57, 82.27))
    assert read_point(None) is None
    assert read_point("not a location") is None


def test_origins_can_be_separated_by_commas(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:3000,https://your-app.vercel.app")
    assert Settings().allowed_origins == ["http://localhost:3000", "https://your-app.vercel.app"]


def test_the_map_shows_incidents(server):
    server.tables["incidents"] = [dict(INCIDENT)]
    (item,) = client.get("/api/v1/incidents/map").json()
    assert (item["latitude"], item["longitude"]) == pytest.approx((16.57, 82.27))


def test_an_unknown_incident_is_not_found(server):
    assert client.get("/api/v1/incidents/nope").status_code == 404


def test_staff_can_resolve_an_incident(server):
    headers = sign_in(server, "maintenance")
    server.tables["incidents"] = [dict(INCIDENT)]
    change = {"status": "RESOLVED", "notes": "Checked", "resolution_notes": "Valve replaced"}
    assert client.patch("/api/v1/incidents/i1/status", json=change, headers=headers).status_code == 200
    assert ("PATCH", "incidents", {"status": "RESOLVED", "resolution_notes": "Valve replaced"}) in server.calls
    event = next(body for method, name, body in server.calls if name == "incident_events")
    assert (event["from_status"], event["to_status"], event["notes"]) == ("DETECTED", "RESOLVED", "Checked")


def test_a_citizen_cannot_change_an_incident(server):
    headers = sign_in(server, "citizen")
    assert client.patch("/api/v1/incidents/i1/status", json={"status": "RESOLVED"}, headers=headers).status_code == 403


def test_analysis_turns_nearby_reports_into_an_incident(server):
    headers = sign_in(server, "admin")
    server.tables["reports"] = [
        {"id": f"r{n}", "user_id": f"u{n}", "issue_category": "LEAKAGE", "occurrence_time": NOW,
         "location": POINT, "is_demo": False}
        for n in range(3)
    ]
    result = client.post("/api/v1/incidents/analyze", headers=headers).json()
    assert result["incidents_created"] == 1
    links = next(body for method, name, body in server.calls if (method, name) == ("POST", "incident_reports"))
    assert len(links) == 3


def test_ai_classification_and_its_keyword_fallback(server, monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    answer = asyncio.run(classify_report("Water is bursting out of the road"))
    assert (answer["category"], answer["source"]) == ("LEAKAGE", "llm")

    server.ai_status = 400
    answer = asyncio.run(classify_report("No water coming since morning"))
    assert (answer["category"], answer["source"]) == ("NO_SUPPLY", "deterministic")
