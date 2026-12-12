import json

import numpy as np
import pytest

from conftest import FS, tone
from ionos.cli import main
from ionos.control.models import ChannelConfig
from ionos.dsp.resample import Resampler, resample
from ionos.offline.runner import RenderError, parse_range, render, sweep
from ionos.offline.wav import WavError, read_wav, write_wav


# --- WAV ------------------------------------------------------------------------------
@pytest.mark.parametrize("fmt,tol", [("float32", 1e-7), ("pcm16", 1 / 32768), ("pcm24", 1 / 2 ** 23)])
@pytest.mark.parametrize("channels", [1, 2])
def test_wav_roundtrip(tmp_path, fmt, tol, channels):
    x = np.random.default_rng(1).uniform(-0.9, 0.9, (1001, channels))
    write_wav(tmp_path / "a.wav", x, 48000, fmt)
    y, info = read_wav(tmp_path / "a.wav")
    assert info.sample_rate == 48000 and info.channels == channels and info.frames == 1001
    assert np.max(np.abs(y - x)) <= tol


def test_wav_pcm_clipping_counted(tmp_path):
    clipped = write_wav(tmp_path / "c.wav", np.array([0.5, 1.5, -2.0]), 8000, "pcm16")
    y, _ = read_wav(tmp_path / "c.wav")
    assert clipped == 2 and y[1, 0] == 32767 / 32768 and y[2, 0] == -1.0


def test_wav_rejects_garbage(tmp_path):
    (tmp_path / "x.wav").write_bytes(b"not a wav file at all")
    with pytest.raises(WavError):
        read_wav(tmp_path / "x.wav")


# --- resampler ------------------------------------------------------------------------
@pytest.mark.parametrize("fi,fo", [(48000, 44100), (44100, 48000), (8000, 44100)])
def test_resample_accuracy(fi, fo):
    t = np.arange(fi) / fi
    y = resample(0.5 * np.sin(2 * np.pi * 1000 * t + 0.3), fi, fo)
    ref = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(len(y)) / fo + 0.3)
    assert len(y) == fo
    assert 20 * np.log10(np.max(np.abs(y - ref)[200:-200]) / 0.5) < -90


def test_resampler_is_block_size_independent():
    x = np.random.default_rng(2).standard_normal(20000)
    a = Resampler(48000, 44100)
    ref = np.concatenate([a.process(x), a.flush()])
    for bs in (1, 97, 4096):
        r = Resampler(48000, 44100)
        y = np.concatenate([r.process(x[i:i + bs]) for i in range(0, len(x), bs)] + [r.flush()])
        assert np.allclose(y[:len(ref)], ref, atol=1e-12)


def test_parse_range():
    assert parse_range("-10:30:10") == [-10, 0, 10, 20, 30]
    assert parse_range("0,5,7.5") == [0, 5, 7.5]
    with pytest.raises(RenderError):
        parse_range("0:10:0")


# --- render / sweep ----------------------------------------------------------------------
@pytest.fixture
def wav48(tmp_path):
    p = tmp_path / "in48.wav"
    t = np.arange(48000 * 3) / 48000
    write_wav(p, 0.3 * np.sin(2 * np.pi * 1500 * t), 48000, "pcm16")
    return p


def test_render_report_and_resampling(tmp_path, wav48):
    rep = render(ChannelConfig(channel="WGN", snr_db=40, noise_enabled=False), wav48, tmp_path / "o.wav", allow_resample=True,
                 report_path=tmp_path / "o.json", tail_s=0.1)
    y, info = read_wav(tmp_path / "o.wav")
    assert info.sample_rate == 48000 and info.encoding == "float"
    assert abs(len(y) - (3.1 * 48000)) <= 2
    saved = json.loads((tmp_path / "o.json").read_text())
    assert saved["input"]["sha256"] == rep["input"]["sha256"] and len(rep["input"]["sha256"]) == 64
    assert saved["engine"]["latency_samples"] == 630.5
    assert saved["config"]["channel"] == "WGN" and saved["software"]["version"]
    # tone survives with the expected WGN gain (0.5 * 0.8498 * Gs at 40 dB)
    rms = np.sqrt(np.mean(y[48000:2 * 48000, 0] ** 2)) * np.sqrt(2)
    assert abs(rms / (0.3 * 0.5 * 0.8498 * 0.99) - 1) < 0.02


def test_render_latency_compensation(tmp_path):
    p = tmp_path / "imp.wav"
    x = np.zeros(44100)
    x[1000] = 0.5
    write_wav(p, x, 44100)
    cfg = ChannelConfig(channel="WGN", noise_enabled=False)
    render(cfg, p, tmp_path / "a.wav", compensate_latency=True, tail_s=0)
    y, _ = read_wav(tmp_path / "a.wav")
    assert abs(int(np.argmax(np.abs(y[:, 0]))) - 1000) <= 1


def test_render_scientific_measures_snr(tmp_path, wav48):
    cfg = ChannelConfig(profile="scientific", channel="WGN", snr_db=6.0, signal_rms_dbfs=-13.47)
    rep = render(cfg, wav48, tmp_path / "s.wav", allow_resample=True)
    assert abs(rep["snr"]["measured_db"] - 6.0) < 0.3 and rep["snr"]["calibrated"]


def test_render_requires_input_map_for_stereo(tmp_path):
    p = tmp_path / "st.wav"
    write_wav(p, np.zeros((1000, 2)), 44100)
    with pytest.raises(RenderError):
        render(ChannelConfig(), p, tmp_path / "o.wav")
    render(ChannelConfig(), p, tmp_path / "o.wav", input_map="right", out_channels=2)
    _, info = read_wav(tmp_path / "o.wav")
    assert info.channels == 2


def test_sweep_writes_summary(tmp_path, wav48):
    rows = sweep(ChannelConfig(), wav48, tmp_path / "sw", allow_resample=True, snrs=[0, 10], channels=["WGN", "MPG"],
                 paths=[2, 4], bandwidths=[3000], seeds=[1], keep_audio=False, log=lambda m: None)
    assert len(rows) == 2 + 4  # WGN is not repeated per path count
    assert (tmp_path / "sw" / "summary.csv").exists()
    assert not list((tmp_path / "sw").glob("*.wav"))
    wgn = [r for r in rows if r["channel"] == "WGN"]
    assert abs((wgn[1]["snr_measured_db"] - wgn[0]["snr_measured_db"]) - 10) < 0.3


# --- CLI -------------------------------------------------------------------------------------
def test_cli_render_and_errors(tmp_path, wav48, capsys):
    out = tmp_path / "c.wav"
    assert main(["render", "--allow-resample", "--input", str(wav48), "--output", str(out), "--channel", "MPP",
                 "--snr", "12", "--set", "fade_depth_db=6", "--set", "fade_rate_hz=1"]) == 0
    rep = json.loads(out.with_suffix(".json").read_text())
    assert rep["config"]["fade_depth_db"] == 6 and rep["config"]["channel"] == "MPP"
    assert main(["render", "--input", str(wav48), "--output", str(out), "--snr", "99"]) == 2
    assert "snr_db" in capsys.readouterr().err


def test_cli_config_file(tmp_path, wav48):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"profile": "scientific", "channel": "CUSTOM", "snr_db": 3.5,
                               "custom_paths": [{"delay_ms": 0, "power_db": 0, "spread_hz": 0.5},
                                                {"delay_ms": 3, "power_db": -6, "spread_hz": 0.5}]}))
    assert main(["render", "--allow-resample", "--config", str(cfg), "--input", str(wav48),
                 "--output", str(tmp_path / "x.wav")]) == 0


# ------------------------------------------------------------------ visible resampling
def test_resampling_is_reported_and_can_be_refused(tmp_path):
    from ionos.offline.runner import RenderError, render
    from ionos.offline.wav import write_wav
    fs = 48000
    src = tmp_path / "in48.wav"
    write_wav(src, 0.3 * np.sin(2 * np.pi * 1000 * np.arange(fs // 2) / fs), fs, "pcm16")
    rep = render(ChannelConfig(), src, tmp_path / "o.wav", allow_resample=True)
    rs = rep["resampling"]
    assert rs["applied"] and [s["stage"] for s in rs["steps"]] == ["input", "output"]
    assert rs["steps"][0]["from_hz"] == 48000 and rs["steps"][0]["to_hz"] == 44100
    assert "RESAMPLED" in rs["summary"]
    with pytest.raises(RenderError, match="resampling needed"):
        render(ChannelConfig(), src, tmp_path / "o2.wav")              # default: not allowed
    assert main(["render", "--input", str(src), "--output", str(tmp_path / "o4.wav")]) == 2
    native = tmp_path / "in44.wav"
    write_wav(native, np.zeros(4410), 44100, "pcm16")
    rep = render(ChannelConfig(), native, tmp_path / "o3.wav")
    assert rep["resampling"] == {"applied": False, "steps": [],
                                 "summary": rep["resampling"]["summary"]}
    assert "no resampling" in rep["resampling"]["summary"]


def test_f1487_and_3khz_reference(tmp_path):
    from ionos.control.standards import f1487_match, snr_ref_3khz
    assert f1487_match("MPM", 2)["itu_r_f1487"].startswith("mid-latitude moderate")
    assert f1487_match("MPM", 4)["itu_r_f1487"] is None
    assert f1487_match("MPD", 2)["itu_r_f1487"] is None
    assert abs(snr_ref_3khz(10, 6000) - 13.0103) < 1e-3 and snr_ref_3khz(10, 3000) == 10
    src = tmp_path / "in.wav"
    write_wav(src, 0.3 * np.sin(2 * np.pi * 1000 * np.arange(22050) / 44100), 44100, "pcm16")
    rep = render(ChannelConfig(channel="MPP", bandwidth_hz=6000), src, tmp_path / "o.wav")
    assert rep["standard"]["itu_r_f1487"].startswith("mid-latitude disturbed")
    assert abs(rep["snr"]["target_db_3khz"] - (10 + 3.0103)) < 1e-3
