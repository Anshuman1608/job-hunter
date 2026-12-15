"""The local web app's server: key and host checks, and the routes the React app uses."""
from __future__ import annotations

import base64
import http.client
import json
import threading
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def server(data_dir, tmp_path):
    import web

    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    srv, url = web.serve(0, token="test-key", static=static)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, key="test-key", host=None, kind="application/json"):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if key is not None:
        headers["X-Job-Hunter-Key"] = key
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers["Content-Type"] = kind
    conn.request(method, path, body=data, headers=headers)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    try:
        return res.status, json.loads(raw) if raw else None, res
    except ValueError:
        return res.status, raw.decode(), res


def _run_tracker(argv):
    import web

    return web.run_tracker(*argv)


def test_needs_the_key(server):
    status, body, _ = call(server, "GET", "/api/overview", key=None)
    assert status == 401 and "key" in body["error"].lower()
    status, _, _ = call(server, "GET", "/api/overview", key="wrong")
    assert status == 401


def test_refuses_other_hosts(server):
    status, _, _ = call(server, "GET", "/api/overview", host="evil.example:80")
    assert status == 421
    status, _, _ = call(server, "GET", "/", host="attacker.test")
    assert status == 421


def test_localhost_name_is_allowed(server):
    status, _, _ = call(server, "GET", "/api/overview", host=f"localhost:{server.server_address[1]}")
    assert status == 200


def test_post_needs_json(server):
    status, _, _ = call(server, "POST", "/api/setup/site", b"site=linkedin", kind="text/plain")
    assert status == 415
    status, _, _ = call(server, "POST", "/api/setup/site", b"[1]")
    assert status == 400


def test_static_page_has_security_headers(server):
    status, text, res = call(server, "GET", "/jobs/anything", key=None)
    assert status == 200 and "root" in text
    assert "frame-ancestors 'none'" in res.getheader("Content-Security-Policy")
    assert res.getheader("X-Frame-Options") == "DENY"


def test_empty_overview_before_setup(server):
    status, body, _ = call(server, "GET", "/api/overview")
    assert status == 200
    assert body["setup"]["ready"] is False
    assert body["jobs"]["by_decision"] == {}
    status, body, _ = call(server, "GET", "/api/settings")
    assert status == 200 and body["preferences_saved"] is False
    assert body["sites"]["naukri"]["countries"] == ["india"]


def test_setup_through_the_app(server):
    resume = FIXTURES / "resumes" / "nurse_canada.txt"
    payload = {"filename": "nurse.txt", "content": base64.b64encode(resume.read_bytes()).decode()}
    status, body, _ = call(server, "POST", "/api/setup/resume", payload)
    assert status == 200 and body["words"] > 50

    status, body, _ = call(server, "POST", "/api/setup/resume", {"filename": "x.exe", "content": "AAAA"})
    assert status == 400

    prefs = {"country": "India", "cities": "Bengaluru, Pune", "remote": "last", "currency": "inr",
             "expected_salary": "2500000", "sites": {"linkedin": "assisted", "naukri": "approve"}}
    status, body, _ = call(server, "POST", "/api/setup/preferences", prefs)
    assert status == 200, body
    assert body["tiers"] == ["1. Bengaluru", "2. Pune", "3. Remote"]

    status, body, _ = call(server, "GET", "/api/settings")
    assert body["preferences_saved"] is True
    assert body["preferences"]["sites"] == {"linkedin": "assisted", "naukri": "approve"}
    assert body["preferences"]["salary"]["currency"] == "INR"

    status, body, _ = call(server, "POST", "/api/setup/site", {"site": "linkedin", "mode": "off"})
    assert status == 200 and body["sites"]["linkedin"] == "off"
    status, body, _ = call(server, "POST", "/api/setup/site", {"site": "linkedin", "mode": "auto"})
    assert status == 400


def test_preferences_need_a_country(server):
    status, body, _ = call(server, "POST", "/api/setup/preferences", {"cities": "Pune"})
    assert status == 400 and "country" in body["error"]


def test_job_decisions(server):
    job = _run_tracker(["add-job", "--company", "Acme", "--title", "Data Engineer", "--location", "Bengaluru",
                        "--source", "naukri", "--url",
                        "https://www.naukri.com/job-listings-data-engineer-acme-bengaluru-5-to-8-years-121224001234",
                        "--description", "Build pipelines with Spark and Airflow.", "--score", "81"])
    job_id = job["job_id"]

    status, body, _ = call(server, "GET", "/api/jobs?decision=new,review&source=naukri")
    assert status == 200 and [j["job_id"] for j in body] == [job_id]

    status, body, _ = call(server, "POST", f"/api/jobs/{job_id}/decision", {"decision": "approved"})
    assert status == 200 and body["decision"] == "approved"
    status, body, _ = call(server, "GET", "/api/jobs?decision=approved")
    assert [j["job_id"] for j in body] == [job_id]
    status, body, _ = call(server, "GET", "/api/overview")
    assert body["jobs"]["by_decision"] == {"approved": 1}

    # Only Claude Code records an application, after the user said yes to the submission.
    status, body, _ = call(server, "POST", f"/api/jobs/{job_id}/decision", {"decision": "applied"})
    assert status == 400

    status, body, _ = call(server, "POST", f"/api/jobs/{job_id}/decision", {"decision": "skipped"})
    assert status == 200
    status, body, _ = call(server, "GET", f"/api/jobs/{job_id}")
    assert body["decision"] == "skipped" and body["skip_reason"]
    assert "Spark" in body["description"]

    status, body, _ = call(server, "GET", "/api/jobs/9999")
    assert status in (400, 404)


def test_application_updates(server):
    job = _run_tracker(["add-job", "--company", "Beta", "--title", "Nurse", "--location", "Toronto",
                        "--source", "manual", "--url", "https://example.com/jobs/1",
                        "--description", "Ward nurse.", "--score", "75"])
    app = _run_tracker(["apply", "--job-id", job["job_id"], "--method", "manual"])
    app_id = app["app_id"]

    status, body, _ = call(server, "GET", "/api/applications")
    assert status == 200 and body[0]["app_id"] == app_id

    status, body, _ = call(server, "POST", f"/api/applications/{app_id}/status",
                           {"status": "interview", "reason": "recruiter called"})
    assert status == 200, body
    status, body, _ = call(server, "POST", f"/api/applications/{app_id}/status", {"status": "nonsense"})
    assert status == 400
    status, body, _ = call(server, "POST", f"/api/applications/{app_id}/next",
                           {"action": "send thank-you note", "due": "2030-01-05"})
    assert status == 200, body
    status, body, _ = call(server, "POST", f"/api/applications/{app_id}/note", {"text": "  "})
    assert status == 400
    status, body, _ = call(server, "GET", f"/api/applications/{app_id}")
    assert body["status"] == "interview" and body["next_action"] == "send thank-you note"
    assert [h["new_status"] for h in body["history"]][-1] == "interview"


def test_unknown_endpoint(server):
    status, body, _ = call(server, "GET", "/api/nothing")
    assert status == 404
