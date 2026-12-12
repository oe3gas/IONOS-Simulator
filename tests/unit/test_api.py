"""Local API (FastAPI) with the simulated device: config, start/stop, resampling approval, security."""
import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from ionos.api.app import create_app  # noqa: E402
from ionos.api.session import LiveSession, spectrum_dbfs  # noqa: E402
from ionos.control.flow import signal_flow  # noqa: E402
from ionos.control.models import ChannelConfig  # noqa: E402

V1 = "/api/v1"


@pytest.fixture()
def client():
    app = create_app(LiveSession(), allowed_hosts={"testserver", "127.0.0.1", "localhost"})
    with TestClient(app) as c:
        yield c
        c.post(V1 + "/stop")


def test_info_endpoints(client):
    assert client.get(V1 + "/version").json()["engine_rate"] == 44100
    ch = {c["id"]: c for c in client.get(V1 + "/channels").json()}
    assert ch["MPM"]["standard"]["2"]["itu_r_f1487"].startswith("mid-latitude moderate")
    assert ch["MPD"]["standard"]["2"]["itu_r_f1487"] is None
    devs = client.get(V1 + "/devices").json()
    assert devs["devices"][0]["id"] == "simulated"
    r = client.get(V1 + "/rates", params={"rate": 48000}).json()
    assert r["needs_approval"] and len(r["resampling"]) == 2
    assert not client.get(V1 + "/rates").json()["needs_approval"]
    assert client.get("/").status_code == 200 and "IONOS-Sim" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200


def test_config_validation_is_atomic(client):
    r = client.put(V1 + "/config", json={"channel": "MPP", "snr_db": 5})
    assert r.status_code == 200 and r.json()["config"]["channel"] == "MPP"
    gen = r.json()["generation"]
    bad = client.put(V1 + "/config", json={"channel": "MPG", "snr_db": 12.5})   # compat: integer SNR
    assert bad.status_code == 422
    cur = client.get(V1 + "/config").json()
    assert cur["config"]["channel"] == "MPP" and cur["generation"] == gen      # nothing applied
    assert client.put(V1 + "/config", json={"bogus": 1}).status_code == 422
    assert client.put(V1 + "/config?route=5", json={}).status_code == 422
    r = client.put(V1 + "/config?route=1", json={"profile": "scientific", "snr_db": 6.5})
    assert r.json()["config"]["snr_db"] == 6.5 and client.get(V1 + "/config").json()["config"]["profile"] == "compatibility"


def test_start_requires_resampling_approval(client):
    r = client.post(V1 + "/start", json={"rate": 48000})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "resample_not_allowed"
    r = client.post(V1 + "/start", json={"rate": 48000, "allow_resample": True})
    assert r.status_code == 200 and r.json()["state"] == "running"
    assert client.post(V1 + "/start", json={}).status_code == 409             # already running
    time.sleep(0.4)
    st = client.get(V1 + "/status", params={"spectrum": True}).json()
    assert len(st["telemetry"]["resampling"]) == 2 and st["muted"] is True
    assert len(st["spectrum"]["output_dbfs"]) == int(8000 / (44100 / 1024)) + 1
    assert client.post(V1 + "/stop").json()["state"] == "stopped"


def test_live_session_applies_config_and_tone(client):
    assert client.post(V1 + "/start", json={"routing": "duplex"}).status_code == 200
    client.post(V1 + "/tone", json={"hz": 1500})
    client.post(V1 + "/mute", json={"muted": False})
    client.put(V1 + "/config?route=1", json={"snr_db": 20})
    time.sleep(1.5)
    st = client.get(V1 + "/status").json()
    routes = st["telemetry"]["routes"]
    assert len(routes) == 2 and routes[1]["snr_target_db"] == 20
    assert routes[1]["applied_generation"] == routes[1]["requested_generation"]
    assert st["telemetry"]["blocks_processed"] > 10 and not st["muted"]
    assert routes[0]["snr_measured_db"] is not None                           # tone on the left input
    assert client.post(V1 + "/tone", json={"hz": 5}).status_code == 422
    assert client.post(V1 + "/reset").json()["state"] == "running"
    flow = client.get(V1 + "/flow?route=1").json()
    assert flow["blocks"][0]["values"][0].startswith("right input")


def test_websocket_telemetry(client):
    with client.websocket_connect(V1 + "/telemetry") as ws:
        snap = ws.receive_json()
        assert snap["state"] == "stopped" and "configs" in snap


def test_loopback_and_origin_checks():
    c = TestClient(create_app(LiveSession()))          # default: loopback names only
    assert c.get(V1 + "/version").status_code == 403    # Host: testserver
    ok = c.get(V1 + "/version", headers={"host": "127.0.0.1:8765"})
    assert ok.status_code == 200
    assert c.post(V1 + "/stop", headers={"host": "127.0.0.1:8765", "origin": "http://evil.example"}).status_code == 403
    assert c.post(V1 + "/stop", headers={"host": "localhost:8765", "origin": "http://localhost:8765"}).status_code == 200


def test_signal_flow_values():
    f = signal_flow(ChannelConfig(channel="MPM", snr_db=10), 48000)
    names = [b["name"] for b in f["blocks"]]
    assert names[1] == "Resampler in" and names[-1] == "Resampler out"
    fading = next(b for b in f["blocks"] if b["name"] == "Fading paths")
    assert "delay 0 / 1 ms" in fading["values"] and "coef. update 31.25 ms" in fading["values"]
    off = next(b for b in f["blocks"] if b["name"] == "Offset / FM")
    assert not off["active"] and "WGN only" in off["state"]
    assert "Resampler in" not in [b["name"] for b in signal_flow(ChannelConfig(), 44100)["blocks"]]


def test_spectrum_scale():
    import numpy as np
    x = np.sin(2 * np.pi * 43.06640625 * 24 * np.arange(1024) / 44100)   # exactly on bin 24
    s = spectrum_dbfs(x)
    assert abs(s[24]) < 0.1


def test_profile_and_seed_change_while_running(client):
    assert client.post(V1 + "/start", json={}).status_code == 200
    client.post(V1 + "/tone", json={"hz": 1000})
    r = client.put(V1 + "/config", json={"profile": "scientific", "snr_db": 6.5, "seed": 7})
    assert r.status_code == 200
    time.sleep(1.0)
    st = client.get(V1 + "/status").json()
    route = st["telemetry"]["routes"][0]
    assert route["profile"] == "scientific" and route["seed"] == 7
    assert route["applied_generation"] == route["requested_generation"] >= 2
    assert route["p_ref_dbfs"] is not None


def test_fresh_config_restarts_engine(client):
    assert client.post(V1 + "/start", json={}).status_code == 200
    r = client.put(V1 + "/config", params={"fresh": "true"}, json={"snr_db": 10})
    assert r.status_code == 200
    time.sleep(0.5)
    route = client.get(V1 + "/status").json()["telemetry"]["routes"][0]
    assert route["applied_generation"] == route["requested_generation"]


def test_lab_endpoints_with_fake_modem(tmp_path):
    from ionos.api.lab import LabManager
    app = create_app(LiveSession(), allowed_hosts={"testserver"}, lab=LabManager(tmp_path))
    plan = {"modems": [{"name": "FAKE", "type": "fake", "time_scale": 500}], "control": {"type": "fake"},
            "channels": ["WGN"], "snr_db": [30, -20], "seeds": [1], "payload_bytes": {"-20": 256, "30": 2048},
            "settle_s": 0.2}
    with TestClient(app) as c:
        assert c.get(V1 + "/lab/plan/default").json()["snr_reference"] == "peak"
        r = c.post(V1 + "/lab/plan/check", json={"plan": plan}).json()
        assert r["runs"] == 2 and r["estimated_s"] >= 0
        assert c.post(V1 + "/lab/plan/check", json={"plan": {"channels": ["XYZ"]}}).status_code == 422
        assert c.post(V1 + "/lab/start", json={"plan": plan, "name": "../evil"}).status_code == 422
        assert c.post(V1 + "/lab/start", json={"plan": plan, "name": "t1"}).status_code == 200
        assert c.post(V1 + "/lab/start", json={"plan": plan, "name": "t2"}).status_code == 409
        app.state.lab.wait(20)
        st = c.get(V1 + "/lab/status").json()
        assert st["state"] == "done" and st["progress"]["done"] == 2
        assert c.get(V1 + "/lab/runs").json()["runs"][0] == {**c.get(V1 + "/lab/runs").json()["runs"][0],
                                                              "name": "t1", "runs": 2}
        res = c.get(V1 + "/lab/results", params={"name": "t1"}).json()
        pts = res["channels"]["WGN"]["FAKE"]
        assert [p["snr_db_3k"] for p in pts] == [30.0, -20.0] and pts[1]["done"] == 0
        assert c.get(V1 + "/lab/results", params={"name": "none"}).status_code == 404
        assert c.get(V1 + "/lab/report.pdf", params={"name": "t1"}).status_code == 404
        pytest.importorskip("matplotlib")
        assert c.post(V1 + "/lab/report", json={"name": "t1"}).status_code == 200
        pdf = c.get(V1 + "/lab/report.pdf", params={"name": "t1"})
        assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
        assert c.get("/lab").status_code == 200 and "test lab" in c.get("/lab").text


def test_lab_stop_between_runs(tmp_path):
    from ionos.api.lab import LabManager
    lab = LabManager(tmp_path)
    plan = {"modems": [{"name": "FAKE", "type": "fake", "time_scale": 100}], "control": {"type": "fake"},
            "channels": ["WGN"], "snr_db": [30], "seeds": [1, 2, 3, 4, 5, 6], "payload_bytes": {"30": 1024},
            "settle_s": 0.1}
    lab.start(plan, "stopme")
    time.sleep(0.3)
    lab.stop()
    lab.wait(30)
    st = lab.status()
    assert st["state"] == "stopped" and st["progress"]["done"] < 6
