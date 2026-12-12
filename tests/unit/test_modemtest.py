"""Modem test lab: plan, ARDOP host protocol client, fake TNC pair, runner with resume, CLI."""
import json

import pytest

from ionos.cli import main
from ionos.control.models import ConfigError
from ionos.lab.ardop import ArdopClient
from ionos.lab.control import FakeControl, LocalControl, make_control
from ionos.lab.fake import FakeArdopPair, fake_rate_bps
from ionos.lab.plan import TestPlan
from ionos.lab.runner import RESULTS, Runner, payload


def fake_plan(**kw):
    d = {"modems": [{"name": "FAKE", "type": "fake", "time_scale": 500}], "control": {"type": "fake"},
         "channels": ["WGN", "MPP"], "snr_db": [30, -20], "seeds": [1, 2],
         "payload_bytes": {"-20": 256, "30": 4096}, "settle_s": 0.5}
    d.update(kw)
    return TestPlan.from_dict(d)


def test_plan_defaults_and_validation():
    p = TestPlan().validate()
    assert len(p.runs()) == 4 * 9 * 6
    assert p.payload_for(30) == 65536 and p.payload_for(-10) == 256 and p.payload_for(12) == 8192
    cfg = p.channel_config("MPM", 10, 3, peak_dbfs=-6)
    assert cfg.snr_reference == "peak" and cfg.signal_peak_dbfs == -6 and cfg.seed == 3
    with pytest.raises(ConfigError):
        TestPlan.from_dict({"bogus": 1})
    with pytest.raises(ConfigError):     # fake modems need the fake control
        TestPlan.from_dict({"modems": [{"name": "F", "type": "fake"}]})
    with pytest.raises(ConfigError):
        TestPlan.from_dict({"channels": ["XYZ"]})
    with pytest.raises(ConfigError):
        make_control({"type": "http", "a_to_b": "http://127.0.0.1:1", "b_to_a": "http://127.0.0.1:1"})


def test_payload_is_deterministic():
    assert payload(1000, 1) == payload(1000, 1) != payload(1000, 2)
    assert len(payload(70000, 3)) == 70000


def test_fake_rate_falls_with_snr_and_fading():
    assert fake_rate_bps("WGN", 30) > fake_rate_bps("WGN", 0) > fake_rate_bps("WGN", -10)
    assert fake_rate_bps("WGN", 10) > fake_rate_bps("MPP", 10)


def test_ardop_client_against_fake_tnc():
    pair = FakeArdopPair(lambda d: ("WGN", 30.0), time_scale=500)
    a = ArdopClient(pair.a.endpoint.host, pair.a.endpoint.port, pair.a.endpoint.data_port, name="A").open()
    b = ArdopClient(pair.b.endpoint.host, pair.b.endpoint.port, pair.b.endpoint.data_port, name="B").open()
    try:
        assert "FAKE" in a.setup("TEST1", "2000MAX", 120, listen=False)
        b.setup("TEST2", "2000MAX", 120, listen=True)
        a.send("ARQCALL TEST2 3")
        assert a.wait_for("CONNECTED", 5).startswith("CONNECTED TEST2")
        assert a.bandwidth == 2000
        a.send_data(b"hello" * 100)
        for _ in range(200):
            if b.rx_len() >= 500:
                break
            import time
            time.sleep(0.01)
        assert b.take_rx() == b"hello" * 100
        a.send("DISCONNECT")
        assert a.wait_for("DISCONNECTED", 5)
    finally:
        a.close()
        b.close()
        pair.close()


def test_runner_with_fake_modems_and_resume(tmp_path):
    plan = fake_plan()
    lines = []
    assert Runner(plan, tmp_path, log=lines.append).run() == 8
    rows = [json.loads(x) for x in (tmp_path / RESULTS).read_text().splitlines()]
    assert len(rows) == 8
    by = {(r["channel"], r["snr_db"], r["seed"]): r for r in rows}
    ok = by[("WGN", 30, 1)]
    assert ok["outcome"] == "ok" and ok["complete"] and ok["bytes_delivered"] == 4096 and ok["bytes_per_min"] > 0
    assert ok["seed_b_to_a"] == 1001 and ok["snr_reference"] == "peak"
    # >=: on Windows the monotonic clock ticks every ~16 ms, so a fast fake disconnect can take 0 ticks
    assert ok["session_s"] >= ok["transfer_s"] > 0
    bad = by[("MPP", -20, 2)]
    assert bad["outcome"] == "connect_failed" and bad["bytes_per_min"] == 0 and bad["session_s"] > 0
    assert (tmp_path / "calibration.json").exists() and (tmp_path / "plan.json").exists()
    # second start: nothing left to do
    assert Runner(plan, tmp_path, log=lines.append).run() == 0
    # interrupted run resumes where it stopped
    other = tmp_path / "b"
    assert Runner(plan, other, log=lines.append).run(limit=3) == 3
    assert Runner(plan, other, log=lines.append).run() == 5


def test_local_control_with_simulated_devices():
    ctl = LocalControl({"a_to_b": {"input": "simulated", "output": "simulated"},
                        "b_to_a": {"input": "simulated", "output": "simulated"}}).open()
    try:
        cfg = fake_plan().channel_config("MPG", 10, 4, peak_dbfs=-6)
        ctl.configure("a_to_b", cfg)
        assert ctl.sessions["a_to_b"].get_config(0).seed == 4
        st = ctl.status("a_to_b")
        assert st["p_ref_dbfs"] == pytest.approx(-9.01, abs=0.01) and st["calibrated"]
    finally:
        ctl.close()
    assert isinstance(make_control({"type": "fake"}), FakeControl)


def test_cli_init_and_dry_run(tmp_path, capsys):
    f = tmp_path / "plan.json"
    assert main(["modemtest", "--init", str(f)]) == 0
    assert main(["modemtest", "--init", str(f)]) == 2      # no overwrite
    assert main(["modemtest", str(f), "--dry-run"]) == 0
    assert "216 runs" in capsys.readouterr().out
    assert main(["modemtest", str(f), "--out", str(tmp_path / "o")]) == 2   # no simulators running


def test_vara_client_against_fake_tnc():
    import time
    from ionos.lab.vara import VaraClient
    pair = FakeArdopPair(lambda d: ("WGN", 30.0), time_scale=500, protocol="vara")
    a = VaraClient(pair.a.endpoint.host, pair.a.endpoint.port, pair.a.endpoint.data_port, name="A").open()
    b = VaraClient(pair.b.endpoint.host, pair.b.endpoint.port, pair.b.endpoint.data_port, name="B").open()
    try:
        assert "VARA-FAKE" in a.setup("TEST1", 2300, 120, listen=False)
        b.setup("TEST2", 2300, 120, listen=True)
        a.call("TEST1", "TEST2", 3)
        assert a.wait_for("CONNECTED", 5) == "CONNECTED TEST1 TEST2 2300"
        assert a.connected_to == "TEST2" and a.bandwidth == 2300
        a.send_data(b"vara" * 200)
        for _ in range(300):
            if b.rx_len() >= 800:
                break
            time.sleep(0.01)
        assert b.take_rx() == b"vara" * 200
        a.send("DISCONNECT")
        assert a.wait_for("DISCONNECTED", 5)
        with pytest.raises(Exception):
            a.setup("TEST1", 1000, 120, listen=False)      # not a VARA HF bandwidth
    finally:
        a.close()
        b.close()
        pair.close()


def test_runner_with_fake_vara(tmp_path):
    plan = fake_plan(modems=[{"name": "VARA", "type": "fake", "fake_protocol": "vara", "time_scale": 500}],
                     channels=["WGN"], seeds=[1])
    assert Runner(plan, tmp_path, log=lambda s: None).run() == 2
    rows = [json.loads(x) for x in (tmp_path / RESULTS).read_text().splitlines()]
    ok = [r for r in rows if r["snr_db"] == 30][0]
    assert ok["complete"] and ok["modem_bandwidth"] == "2300" and "VARA-FAKE" in ok["modem_version"]
    with pytest.raises(ConfigError):
        TestPlan.from_dict({"modems": [{"name": "V", "type": "vara", "vara_bw": 1000}]})
    assert TestPlan.from_dict({"modems": [{"name": "V", "type": "vara", "a": {"port": 8300},
                                           "b": {"port": 8310}}]}).modems[0].vara_bw == 2300
