"""Modem comparison report from `ionos modemtest` results: bytes per minute versus SNR in 3 kHz.

One page per channel: a plot of throughput versus SNR per modem, a table with
B/min, the ratios of the first modem to each other modem and the runs done, and
a footnote with the test conditions. Bytes per minute = all bytes delivered /
all session time at that point, so failed runs count against the modem.
Outputs: report.pdf, one PNG per channel and summary.csv. Needs matplotlib
(extra "report").
"""
from __future__ import annotations

import csv
import json
import textwrap
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ..control.standards import f1487_match
from .plan import CHANNEL_TITLES
from .runner import RESULTS

# categorical slots 1-4 (fixed order) plus line style and marker, so identity is never colour alone
STYLES = [("#257de0", "-", "o", "solid, circles"), ("#f47230", "--", "^", "dashed, triangles"),
          ("#00b894", ":", "s", "dotted, squares"), ("#f2a600", "-.", "D", "dash-dot, diamonds")]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
CHANNEL_ORDER = ["WGN", "MPG", "MPM", "MPP", "MPD"]


class ReportError(RuntimeError):
    pass


def load_results(dirs: Sequence) -> List[dict]:
    """Rows from one or more result directories (or results.jsonl files); later rows win per run."""
    rows: Dict[tuple, dict] = {}
    for d in dirs:
        f = Path(d)
        f = f / RESULTS if f.is_dir() else f
        if not f.exists():
            raise ReportError(f"{f}: no results")
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                rows[(r["modem"], r["channel"], int(r["paths"]), float(r["snr_db"]), int(r["seed"]))] = r
    if not rows:
        raise ReportError("no runs in the results")
    return list(rows.values())


def aggregate(rows: List[dict]) -> dict:
    """{channel: {modem: {snr_3k: {bytes, session_s, runs, done, bpm}}}} plus metadata."""
    data: dict = defaultdict(lambda: defaultdict(dict))
    meta = {"modems": [], "versions": defaultdict(set), "seeds": defaultdict(set), "payloads": {},
            "profiles": set(), "references": set(), "paths": set(), "bandwidths": set()}
    for r in rows:
        snr = round(float(r.get("snr_db_3k", r["snr_db"])), 1)
        p = data[r["channel"]][r["modem"]].setdefault(snr, {"bytes": 0, "session_s": 0.0, "runs": 0, "done": 0})
        p["bytes"] += int(r.get("bytes_delivered", 0))
        p["session_s"] += float(r.get("session_s") or 0.0)
        p["runs"] += 1
        p["done"] += 1 if r.get("complete") else 0
        if r["modem"] not in meta["modems"]:
            meta["modems"].append(r["modem"])
        if r.get("modem_version"):
            meta["versions"][r["modem"]].add(r["modem_version"])
        meta["seeds"][r["modem"]].add(int(r["seed"]))
        meta["payloads"][snr] = int(r["payload_bytes"])
        meta["profiles"].add(r.get("profile", "?"))
        meta["references"].add(r.get("snr_reference", "?"))
        meta["paths"].add(int(r["paths"]))
        meta["bandwidths"].add(int(r.get("bandwidth_hz_sim", 3000)))
    for ch in data.values():
        for pts in ch.values():
            for p in pts.values():
                p["bpm"] = p["bytes"] * 60.0 / p["session_s"] if p["session_s"] > 0 else 0.0
    return {"data": data, "meta": meta}


def _fmt_bytes(n: int) -> str:
    return f"{n // 1024} KB" if n >= 1024 and n % 1024 == 0 else f"{n} B"


def footnote(meta: dict, channel: str, notes: str = "") -> str:
    ref = meta["references"]
    level = ("equal peak power" if ref == {"peak"} else "equal average power" if ref == {"rms"}
             else "mixed SNR references")
    parts = []
    mods = []
    for m in meta["modems"]:
        v = ", ".join(sorted(meta["versions"].get(m, ()))) or "version not reported"
        s = sorted(meta["seeds"][m])
        mods.append(f"{m} ({v}; channel seeds {s[0]}-{s[-1]})" if len(s) > 1 and s == list(range(s[0], s[-1] + 1))
                    else f"{m} ({v}; channel seeds {', '.join(map(str, s))})")
    parts.append("; ".join(mods) + ".")
    paths = sorted(meta["paths"])
    std = f1487_match(channel, paths[0], "scientific") if len(paths) == 1 else {}
    parts.append(f"IONOS-Sim, profile {'/'.join(sorted(meta['profiles']))}, {channel} with "
                 f"{'/'.join(map(str, paths))} paths" + (f" (ITU-R F.1487 {std['itu_r_f1487']})"
                                                       if std.get("itu_r_f1487") else
                                                       " (IONOS-specific, not an ITU-R F.1487 channel)"
                                                       if channel != "WGN" else "") +
                 f", simulator bandwidth {'/'.join(map(str, sorted(meta['bandwidths'])))} Hz. "
                 f"Simulated HF channels at {level}, SNR in 3 kHz.")
    parts.append("Bytes per minute = all bytes delivered / all session time (ARQCALL to DISCONNECTED), "
                 "so failed runs count against the modem. Runs done = complete transfers / runs.")
    pl = sorted(meta["payloads"].items(), reverse=True)
    parts.append("Payloads: " + ", ".join(f"{_fmt_bytes(b)} at {s:g} dB" for s, b in pl) + ".")
    if notes:
        parts.append(notes)
    return " ".join(parts)


def write_csv(agg: dict, path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["channel", "modem", "snr_db_3k", "bytes_per_min", "bytes_delivered", "session_s",
                    "runs", "runs_complete"])
        for ch in _channels(agg):
            for m in agg["meta"]["modems"]:
                for snr, p in sorted(agg["data"][ch].get(m, {}).items(), reverse=True):
                    w.writerow([ch, m, snr, round(p["bpm"], 1), p["bytes"], round(p["session_s"], 1),
                                p["runs"], p["done"]])


def _channels(agg: dict) -> List[str]:
    chs = list(agg["data"])
    return sorted(chs, key=lambda c: CHANNEL_ORDER.index(c) if c in CHANNEL_ORDER else 99)


def table_rows(agg: dict, channel: str, snrs: List[float], labels: Optional[dict] = None) -> List[List[str]]:
    mods = agg["meta"]["modems"]
    lab = labels or {}
    ch = agg["data"][channel]
    rows = []
    for m in mods:
        rows.append([f"{lab.get(m, m)} B/min"] + [f"{ch[m][s]['bpm']:,.0f}" if s in ch.get(m, {}) else "—" for s in snrs])
    first = mods[0]
    for m in mods[1:]:
        cells = []
        for s in snrs:
            a, b = ch.get(first, {}).get(s), ch.get(m, {}).get(s)
            cells.append(f"{a['bpm'] / b['bpm']:.2f}" if a and b and a["bpm"] > 0 and b["bpm"] > 0 else "—")
        rows.append([f"{lab.get(first, first)} / {lab.get(m, m)}"] + cells)
    for m in mods:
        rows.append([f"{lab.get(m, m)} runs done"] + [f"{ch[m][s]['done']}/{ch[m][s]['runs']}" if s in ch.get(m, {}) else "—"
                                          for s in snrs])
    return rows


def render_report(dirs: Sequence, outdir, title: str = "", notes: str = "", labels: Optional[dict] = None) -> dict:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as e:
        raise ReportError("the report needs matplotlib: pip install 'ionos-sim[report]'") from e
    agg = aggregate(load_results(dirs))
    mods = agg["meta"]["modems"]
    if len(mods) > len(STYLES):
        raise ReportError(f"at most {len(STYLES)} modems per report (got {len(mods)})")
    labels = labels or {}
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(agg, out / "summary.csv")
    files = {"pdf": str(out / "report.pdf"), "csv": str(out / "summary.csv"), "png": []}
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8, "axes.edgecolor": TEXT2,
                         "axes.labelcolor": TEXT, "xtick.color": TEXT2, "ytick.color": TEXT2})
    with PdfPages(files["pdf"]) as pdf:
        for chname in _channels(agg):
            ch = agg["data"][chname]
            snrs = sorted({s for m in ch.values() for s in m}, reverse=True)
            fig = plt.figure(figsize=(11.69, 8.27))
            fig.suptitle(f"PERFORMANCE VERSUS SNR: {CHANNEL_TITLES.get(chname, chname)}"
                         + (f"\n{title}" if title else ""), fontsize=14, fontweight="bold", color=TEXT, y=0.975)
            ax = fig.add_axes([0.16, 0.50, 0.80, 0.37])
            ends = []
            for i, m in enumerate(mods):
                pts = sorted(ch.get(m, {}).items(), reverse=True)
                if not pts:
                    continue
                color, ls, mk, desc = STYLES[i]
                xs, ys = [s for s, _ in pts], [p["bpm"] for _, p in pts]
                ax.plot(xs, ys, linestyle=ls, marker=mk, color=color, linewidth=2, markersize=6,
                        markeredgecolor="white", markeredgewidth=1, label=f"{labels.get(m, m)}  ({desc})")
                ends.append((ys[0], xs[0], labels.get(m, m)))
            ax.set_xlim(max(snrs) + 3, min(snrs) - 1)          # high SNR on the left, as usual
            ax.set_xticks(snrs)
            ax.set_xticklabels([f"{s:g}" for s in snrs])
            ax.set_ylim(bottom=0)
            top = ax.get_ylim()[1]
            gap, last = 0.06 * top, None
            for y, x, text in sorted(ends, reverse=True):    # direct labels, kept apart vertically
                ly = y if last is None else min(y, last - gap)
                last = ly
                ax.annotate(text, (x, y), xytext=(x + 0.6, ly), textcoords="data", ha="right", va="center",
                            fontsize=9, fontweight="bold", color=TEXT)
            ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:,.0f}"))
            ax.grid(True, color=GRID, linewidth=0.8)
            ax.set_axisbelow(True)
            for side in ("top", "right"):
                ax.spines[side].set_visible(False)
            ax.set_xlabel("SIGNAL TO NOISE RATIO (dB in 3 kHz)")
            ax.set_ylabel("BYTES PER MINUTE")
            ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2, frameon=False, fontsize=8.5)
            rows = table_rows(agg, chname, snrs, labels)
            tax = fig.add_axes([0.16, 0.16, 0.80, 0.26])
            tax.axis("off")
            tbl = tax.table(cellText=[r[1:] for r in rows], rowLabels=[r[0] for r in rows],
                            colLabels=[f"{s:g} dB" for s in snrs], loc="upper center", cellLoc="right",
                            rowLoc="left", edges="horizontal")
            tbl.auto_set_font_size(False)
            tbl.set_fontsize(7.5)
            tbl.scale(1, 1.25)
            for (r, c), cell in tbl.get_celld().items():
                cell.set_edgecolor(GRID)
                cell.get_text().set_color(TEXT)
                if r == 0:
                    cell.get_text().set_fontweight("bold")
            fig.text(0.04, 0.07, textwrap.fill(footnote(agg["meta"], chname, notes), 230), fontsize=7,
                     color=TEXT2, va="bottom")
            pdf.savefig(fig)
            png = out / f"{chname}.png"
            fig.savefig(png, dpi=150)
            files["png"].append(str(png))
            plt.close(fig)
    return files
