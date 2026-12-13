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


def test_runner_reports_status_during_calibration_and_runs(tmp_path):
    plan = fake_plan(channels=["WGN"], seeds=[1])
    shown = []
    runner = Runner(plan, tmp_path, log=lambda s: None, live=shown.append)
    assert runner.run() == 2
    texts = [x for x in shown if x]
    assert any(x.startswith("connecting") for x in texts) and any(x.startswith("transfer") for x in texts)
    assert any("%" in x and "[" in x for x in texts)        # progress bar with bytes during the transfer
    assert all("A->B in" in x and "B->A in" in x and "tx A" in x for x in texts)
    assert None in shown                                      # status line ended after each transfer
    assert runner.progress["status"] is None
    rows = [json.loads(x) for x in (tmp_path / RESULTS).read_text().splitlines()]
    ok = [r for r in rows if r["snr_db"] == 30][0]
    assert ok["ptt"]["a"] >= 1 and ok["ptt"]["b"] >= 1
    bad = [r for r in rows if r["snr_db"] == -20][0]
    assert bad["outcome"] == "connect_failed" and "A transmitted" in bad["message"]


def test_status_text_bar():
    from ionos.lab.runner import status_text
    info = {"phase": "transfer", "elapsed_s": 30.0, "limit_s": 300.0, "bytes_rx": 512, "bytes_total": 1024,
            "state_a": "ISS", "state_b": "IRS", "ptt": {"a": 3, "b": 2}}
    text = status_text(info, {"a_to_b": {"in_dbfs": -18.04, "out_dbfs": -20.0}, "b_to_a": {}}, width=10)
    assert "[#####-----]" in text and "512/1024 B  50%" in text and "tx A 3x B 2x" in text
    assert "-18.0" in text and "---" in text
    info.update(phase="connecting", elapsed_s=60.0, limit_s=120.0)
    assert "[#####-----] 60/120 s" in status_text(info, {}, width=10)


def test_runner_refuses_results_of_another_modem_type(tmp_path):
    # results of the fake TNC under the name ARDOP must not count as runs of a real ARDOP plan
    fake = fake_plan(modems=[{"name": "ARDOP", "type": "fake", "time_scale": 500}], channels=["WGN"], seeds=[1])
    assert Runner(fake, tmp_path, log=lambda s: None).run(limit=1) == 1
    real = fake_plan(modems=[{"name": "ARDOP", "type": "ardop"}], channels=["WGN"], seeds=[1],
                     control={"type": "http", "a_to_b": "http://127.0.0.1:1", "b_to_a": "http://127.0.0.1:2"})
    from ionos.lab.ardop import ModemError
    with pytest.raises(ModemError, match="new output directory"):
        Runner(real, tmp_path, control=FakeControl(), log=lambda s: None).run()


def test_calibration_warns_about_hot_modem_levels(tmp_path):
    class HotControl(FakeControl):
        def status(self, direction):
            return {**super().status(direction), "p_ref_dbfs": -3.5}     # modem peak about -0.5 dBFS
    plan = fake_plan(channels=["WGN"], seeds=[1], snr_db=[30])
    lines = []
    assert Runner(plan, tmp_path, control=HotControl(), log=lines.append).run() == 1
    assert any(x.startswith("WARNING: modem drive level too high") for x in lines)
    lines.clear()
    assert Runner(plan, tmp_path / "ok", control=FakeControl(), log=lines.append).run() == 1
    assert not any("WARNING" in x for x in lines)
    row = json.loads((tmp_path / "ok" / RESULTS).read_text().splitlines()[0])
    assert row["clipped_samples"] == {"a_to_b": None, "b_to_a": None}


def test_status_text_shows_clipping():
    from ionos.lab.runner import status_text
    info = {"phase": "transfer", "elapsed_s": 3.0, "limit_s": 30.0, "bytes_rx": 0, "bytes_total": 10,
            "ptt": {}, "clipped": {"a_to_b": 120, "b_to_a": 0}}
    text = status_text(info, {})
    assert "A->B in   ---  out   ---  dBFS CLIP 120" in text and text.count("CLIP") == 1


class _GlitchControl(FakeControl):
    """FakeControl whose dropout counters rise by 7 xruns on every status read of A->B."""
    def __init__(self):
        super().__init__()
        self.xruns = 0

    def levels(self, direction):
        lv = super().levels(direction)
        if direction == "a_to_b":
            self.xruns += 7
            lv["callback_xruns"] = self.xruns
            lv["output_underflow_frames"] = 0
        return lv


def test_runner_records_audio_dropouts_per_run(tmp_path):
    plan = fake_plan(channels=["WGN"], seeds=[1], snr_db=[30])
    lines, shown = [], []
    assert Runner(plan, tmp_path, control=_GlitchControl(), log=lines.append, live=shown.append).run() == 1
    row = json.loads((tmp_path / RESULTS).read_text().splitlines()[0])
    g = row["audio_glitches"]
    assert g["a_to_b"]["callback_xruns"] > 0 and g["a_to_b"]["output_underflow_frames"] == 0
    assert g["b_to_a"]["callback_xruns"] is None
    assert any("audio dropouts" in x and "suspect" in x for x in lines)
    assert any("DROP" in x for x in shown if x)
    cal = json.loads((tmp_path / "calibration.json").read_text())
    assert cal["audio_glitches"]["a_to_b"]["callback_xruns"] > 0
    # without dropouts: no warning
    lines.clear()
    assert Runner(plan, tmp_path / "ok", control=FakeControl(), log=lines.append).run() == 1
    assert not any("dropouts" in x for x in lines)


def test_calibration_fails_when_its_transfer_fails(tmp_path):
    from ionos.lab.ardop import ModemError
    plan = fake_plan(channels=["WGN"], seeds=[1], snr_db=[-20], payload_bytes={"-20": 256})
    with pytest.raises(ModemError, match="did not complete"):
        Runner(plan, tmp_path, log=lambda s: None).run()
    assert not (tmp_path / "calibration.json").exists()
    assert not (tmp_path / RESULTS).exists()


def test_ardop_data_frames_fit_the_tnc_buffer():
    import struct

    class Sock:
        def __init__(self):
            self.frames = []

        def sendall(self, b):
            self.frames.append(b)

    c = ArdopClient("127.0.0.1", 1, 2, name="A")
    c._data = Sock()
    c.send_data(bytes(10000))
    sizes = [struct.unpack(">H", f[:2])[0] for f in c._data.frames]
    assert sizes == [4096, 4096, 1808] and all(len(f) == s + 2 for f, s in zip(c._data.frames, sizes))

    class Broken:
        def sendall(self, b):
            raise ConnectionResetError("reset")
    from ionos.lab.ardop import ModemError
    c._data = Broken()
    with pytest.raises(ModemError, match="restart the TNC"):
        c.send_data(b"x")


def test_local_control_defaults_to_large_blocks():
    dev = {d: {"input": "simulated", "output": "simulated"} for d in ("a_to_b", "b_to_a")}
    desc = make_control({"type": "local", "devices": dev}).describe()
    assert desc["block_size"] == 1024 and desc["latency"] == "high"
    assert make_control({"type": "local", "devices": dev, "block_size": 256,
                         "latency": "low"}).describe()["block_size"] == 256
    with pytest.raises(ConfigError, match="latency"):
        make_control({"type": "local", "devices": dev, "latency": "fast"})
