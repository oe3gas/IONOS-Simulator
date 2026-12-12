"""Modem comparison report: aggregation (failed runs count against the modem), table, outputs."""
import json

import pytest

from ionos.cli import main
from ionos.lab.report import aggregate, footnote, load_results, render_report, table_rows


def row(modem, snr, seed, delivered, session, complete, channel="MPG", payload=2048):
    return {"modem": modem, "channel": channel, "paths": 2, "snr_db": snr, "snr_db_3k": snr, "seed": seed,
            "payload_bytes": payload, "bytes_delivered": delivered, "session_s": session, "complete": complete,
            "profile": "scientific", "snr_reference": "peak", "bandwidth_hz_sim": 3000,
            "modem_version": "1.0"}


@pytest.fixture()
def results(tmp_path):
    rows = [row("A", 10, 1, 2048, 60, True), row("A", 10, 2, 0, 120, False),        # one failed run
            row("B", 10, 1, 2048, 120, True), row("B", 10, 2, 2048, 120, True),
            row("A", 0, 1, 256, 60, True, payload=256), row("B", 0, 1, 0, 60, False, payload=256)]
    d = tmp_path / "res"
    d.mkdir()
    (d / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return d


def test_aggregate_counts_failed_runs(results):
    agg = aggregate(load_results([results]))
    a = agg["data"]["MPG"]["A"][10.0]
    assert a["runs"] == 2 and a["done"] == 1
    assert a["bpm"] == pytest.approx(2048 * 60 / 180)       # failed run adds its time
    rows = table_rows(agg, "MPG", [10.0, 0.0], labels={"A": "Modem A"})
    assert rows[0] == ["Modem A B/min", "683", "256"]
    assert rows[2][0] == "Modem A / B" and rows[2][1] == "0.67" and rows[2][2] == "—"   # B = 0 at 0 dB
    assert rows[3][1:] == ["1/2", "1/1"]
    text = footnote(agg["meta"], "MPG")
    assert "equal peak power" in text and "ITU-R F.1487 mid-latitude quiet" in text and "2 KB at 10 dB" in text


def test_later_results_replace_earlier_runs(results, tmp_path):
    again = tmp_path / "again.jsonl"
    again.write_text(json.dumps(row("A", 10, 2, 2048, 60, True)) + "\n")
    agg = aggregate(load_results([results, again]))
    assert agg["data"]["MPG"]["A"][10.0]["done"] == 2


def test_render_outputs(results, tmp_path):
    pytest.importorskip("matplotlib")
    files = render_report([results], tmp_path / "rep", title="t")
    assert (tmp_path / "rep" / "report.pdf").read_bytes()[:4] == b"%PDF"
    assert files["png"] == [str(tmp_path / "rep" / "MPG.png")]
    csv = (tmp_path / "rep" / "summary.csv").read_text().splitlines()
    assert csv[0].startswith("channel,modem,snr_db_3k,bytes_per_min") and len(csv) == 5
    assert main(["report", str(results), "--out", str(tmp_path / "r2"), "--label", "A=Modem A"]) == 0
    assert main(["report", str(tmp_path / "nothing")]) == 2
