"""Live audio path without hardware: ring buffer, pipeline, fake backend, session, CLI."""
import io
import json

import numpy as np
import pytest

from ionos.audio.backend import AudioBackendError, FakeBackend
from ionos.audio.live import handle_command, needed_channels, parse_route, run_session
from ionos.audio.pipeline import LivePipeline, Route
from ionos.audio.ringbuffer import RingBuffer
from ionos.cli import main
from ionos.control.models import ChannelConfig, ConfigError


def tone_source(fs, f, amp=0.25, channels=2):
    pos = [0]

    def src(n):
        k = np.arange(pos[0], pos[0] + n)
        pos[0] += n
        x = amp * np.sin(2 * np.pi * f * k / fs)
        return np.repeat(x[:, None], channels, axis=1)
    return src


def drive(pipe, fb, blocks):
    fb.start(pipe.callback)
    for _ in range(blocks):
        fb.tick()
        while pipe.step():
            pass
    return fb.output()


def peak_hz(x, fs):
    n = len(x)
    spec = np.abs(np.fft.rfft(x * np.hanning(n)))
    return np.argmax(spec) * fs / n


# ------------------------------------------------------------------ ring buffer
def test_ringbuffer_wraps_and_keeps_order():
    rb = RingBuffer(10, 2)
    data = np.arange(40, dtype=np.float32).reshape(20, 2)
    out = []
    for i in range(0, 20, 3):
        rb.write(data[i:i + 3])
        out.append(rb.read(2, fill_silence=False))
    out.append(rb.read(rb.available, fill_silence=False))
    np.testing.assert_array_equal(np.concatenate(out), data)
    assert rb.overflow_frames == 0 and rb.underflow_frames == 0


def test_ringbuffer_counts_overflow_and_underflow():
    rb = RingBuffer(8, 1)
    assert rb.write(np.ones(12)) == 8
    assert rb.overflow_frames == 4
    x = rb.read(10)
    assert len(x) == 10 and np.all(x[8:] == 0)
    assert rb.underflow_frames == 2
    assert rb.write(np.zeros(0)) == 0


# ------------------------------------------------------------------ pipeline
@pytest.mark.parametrize("rate", [44100, 48000])
def test_pipeline_passes_tone_at_device_rate(rate):
    cfg = ChannelConfig(channel="WGN", snr_db=30)
    pipe = LivePipeline([Route("L", (0,), cfg)], rate, 2, 2, 256, allow_resample=True)
    pipe.muted = False
    y = drive(pipe, FakeBackend(rate, 2, 2, 256, tone_source(rate, 1000)), 300)
    assert y.shape == (300 * 256, 2)
    tail = y[len(y) // 2:]
    assert abs(peak_hz(tail[:, 0], rate) - 1000) < 3
    assert np.sqrt(np.mean(tail[:, 1] ** 2)) == 0          # unrouted output stays silent
    t = pipe.telemetry()
    assert t.output_underflow_frames == 0 and t.input_overflow_frames == 0
    assert t.routes[0]["route_underrun_frames"] == 0
    assert 20 < t.latency_ms < 80
    json.dumps(t.to_dict())                                # JSON-serialisable


def test_pipeline_starts_muted_but_meters():
    pipe = LivePipeline([Route("L", (0,), ChannelConfig(channel="WGN", snr_db=10))], 48000, 1, 1, 256,
                        allow_resample=True)
    y = drive(pipe, FakeBackend(48000, 1, 1, 256, tone_source(48000, 800, channels=1)), 100)
    assert np.all(y == 0)
    assert pipe.telemetry().output_rms_dbfs[0] is not None


def test_duplex_routes_are_independent():
    base = ChannelConfig(profile="scientific", channel="MPM", snr_db=40)
    routes = [parse_route("L:0", base, 0), parse_route("R:1", base, 1)]
    assert routes[0].config.seed != routes[1].config.seed
    pos = [0]

    def src(n):     # 700 Hz on the left, 1900 Hz on the right
        k = np.arange(pos[0], pos[0] + n)
        pos[0] += n
        return np.stack([0.25 * np.sin(2 * np.pi * 700 * k / 48000),
                         0.25 * np.sin(2 * np.pi * 1900 * k / 48000)], axis=1)
    pipe = LivePipeline(routes, 48000, 2, 2, 256, allow_resample=True)
    pipe.muted = False
    y = drive(pipe, FakeBackend(48000, 2, 2, 256, src), 400)[200 * 256:]
    assert abs(peak_hz(y[:, 0], 48000) - 700) < 5
    assert abs(peak_hz(y[:, 1], 48000) - 1900) < 5
    assert not np.allclose(y[:, 0], 0) and not np.allclose(y[:, 1], 0)


@pytest.mark.parametrize("ppm", [5000, -5000])
def test_drift_control_keeps_buffer_bounded(ppm):
    pipe = LivePipeline([Route("L", (0,), ChannelConfig())], 44100, 1, 1, 256)
    fb = FakeBackend(44100, 1, 1, 256, duplex=False, out_rate_ppm=ppm)
    fb.start(pipe.callback)
    levels = []
    for _ in range(3000):
        fb.tick()
        while pipe.step():
            pass
        levels.append(pipe.out_ring.available)
    t = pipe.telemetry()
    expected = 3000 * 256 * abs(ppm) * 1e-6
    moved = t.drift_inserted_frames if ppm > 0 else t.drift_dropped_frames
    assert 0.5 * expected < moved < 1.5 * expected
    assert max(levels) <= pipe.high_water and t.output_underflow_frames == 0


def test_apply_config_and_commands():
    pipe = LivePipeline([Route("L", (0,), ChannelConfig()), Route("R", (1,), ChannelConfig(seed=7))],
                        48000, 2, 2, 256, allow_resample=True)
    out = io.StringIO()
    assert handle_command("unmute", pipe, out) and not pipe.muted
    handle_command("set snr_db=20 route 1", pipe, out)
    assert pipe.routes[1].config.snr_db == 20 and pipe.routes[0].config.snr_db == 10
    handle_command("set snr_db=12.5", pipe, out)              # Compatibility: integers only
    assert "error" in out.getvalue()
    handle_command("tone 1500", pipe, out)
    assert pipe.test_tone_hz == 1500
    assert handle_command("quit", pipe, out) is False
    drive(pipe, FakeBackend(48000, 2, 2, 256), 20)
    assert pipe.telemetry().routes[1]["applied_generation"] == pipe.telemetry().routes[1]["requested_generation"]


def test_route_parsing_and_validation():
    base = ChannelConfig()
    r = parse_route("LR:0,1", base, 0)
    assert r.inputs == "LR" and tuple(r.outputs) == (0, 1)
    assert needed_channels([r]) == (2, 2)
    for bad in ("L", "L:", "X:0", "L:a"):
        with pytest.raises((ConfigError, ValueError)):
            LivePipeline([parse_route(bad, base, 0)], 48000, 2, 2, allow_resample=True)
    with pytest.raises(ValueError):
        LivePipeline([Route("R", (0,), base)], 48000, 1, 1)   # needs two input channels


def test_route_config_file(tmp_path):
    f = tmp_path / "r.json"
    f.write_text(json.dumps({"channel": "MPD", "snr_db": 6}))
    r = parse_route(f"L:0@{f}", ChannelConfig(), 0)
    assert r.config.channel == "MPD" and r.config.snr_db == 6


def test_run_session_with_fake_backend(tmp_path):
    pipe = LivePipeline([Route("L", (0,), ChannelConfig(channel="WGN", snr_db=20))], 48000, 1, 1, 256,
                        allow_resample=True)
    pipe.test_tone_hz = 1000
    fb = FakeBackend(48000, 1, 1, 256)
    start = fb.start
    fb.start = lambda cb: start(cb, realtime=True)
    js = tmp_path / "status.jsonl"
    out = io.StringIO()
    tel = run_session(pipe, fb, duration_s=1.2, status_interval_s=0.5, status_json=str(js),
                      commands=io.StringIO("unmute\n"), out=out)
    assert tel.blocks_processed > 50 and not tel.running
    lines = js.read_text().splitlines()
    assert lines and "snr_measured_db" in json.loads(lines[-1])["routes"][0]


def test_cli_live_simulated(capsys):
    rc = main(["live", "--simulate", "--duration", "0.6", "--no-commands", "--duplex",
               "--status-interval", "0.3", "--snr", "15"])
    assert rc == 0
    text = capsys.readouterr().out
    assert "route 1: in R -> out 1" in text and "stopped after" in text


def test_cli_devices_without_portaudio(monkeypatch, capsys):
    import ionos.audio.backend as be

    def fail():
        raise AudioBackendError("PortAudio library not found")
    monkeypatch.setattr(be, "_sd", fail)
    assert main(["devices"]) == 2
    assert "PortAudio" in capsys.readouterr().err


def test_live_resampling_is_visible(capsys):
    from ionos.audio.live import format_status
    p48 = LivePipeline([Route("L", (0,), ChannelConfig())], 48000, 1, 1, allow_resample=True)
    p44 = LivePipeline([Route("L", (0,), ChannelConfig())], 44100, 1, 1)
    assert [s["stage"] for s in p48.telemetry().resampling] == ["input", "output"]
    assert p44.telemetry().resampling == []
    assert "RESAMPLED" in format_status(p48.telemetry())
    assert "native" in format_status(p44.telemetry())
    assert main(["live", "--simulate", "--rate", "48000", "--duration", "0.1", "--no-commands"]) == 2
    assert "resampling needed" in capsys.readouterr().err
    with pytest.raises(ValueError, match="resampling needed"):
        LivePipeline([Route("L", (0,), ChannelConfig())], 48000, 1, 1)
