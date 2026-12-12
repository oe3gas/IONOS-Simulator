"""Test lab behind the API: runs one modem test plan in the background and makes reports.

Results live in named directories under a lab root (default ~/ionos-lab). Names
are restricted to a safe character set, so the API cannot write elsewhere.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

from ..control.models import ConfigError
from ..lab.plan import TestPlan
from ..lab.runner import RESULTS, Runner

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class LabConflict(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def default_root() -> Path:
    return Path.home() / "ionos-lab"


class LabManager:
    def __init__(self, root: Optional[Path] = None, runner_factory=Runner):
        self.root = Path(root) if root else default_root()
        self.runner_factory = runner_factory
        self._lock = threading.Lock()
        self.state = "idle"
        self.name: Optional[str] = None
        self.error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.estimated_s: Optional[float] = None
        self.runner: Optional[Runner] = None
        self.log = deque(maxlen=200)
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ helpers
    def run_dir(self, name: str) -> Path:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ConfigError("name: 1-64 characters, letters, digits, '.', '_' or '-'")
        return self.root / name

    @staticmethod
    def check_plan(plan: dict) -> dict:
        p = TestPlan.from_dict(plan)
        return {"runs": len(p.runs()), "estimated_s": round(p.estimated_duration_s()), "plan": p.to_dict()}

    def list_runs(self) -> list:
        if not self.root.is_dir():
            return []
        out = []
        for d in sorted(self.root.iterdir()):
            f = d / RESULTS
            if d.is_dir() and NAME_RE.match(d.name) and f.exists():
                n = sum(1 for line in f.read_text(encoding="utf-8").splitlines() if line.strip())
                out.append({"name": d.name, "runs": n, "modified": f.stat().st_mtime,
                            "report": (d / "report" / "report.pdf").exists()})
        return out

    # ------------------------------------------------------------ control
    def start(self, plan: dict, name: str) -> None:
        p = TestPlan.from_dict(plan)
        out = self.run_dir(name)
        with self._lock:
            if self.state in ("running", "stopping"):
                raise LabConflict("lab_busy", "a test is already running; stop it first")
            out.mkdir(parents=True, exist_ok=True)
            self.runner = self.runner_factory(p, out, log=self._log)
            self.state, self.name, self.error = "running", name, None
            self.started_at, self.estimated_s = time.time(), p.estimated_duration_s()
            self.log.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="lab")
            self._thread.start()

    def _log(self, line: str) -> None:
        self.log.append(f"{time.strftime('%H:%M:%S')} {line}")

    def _run(self) -> None:
        try:
            self.runner.run()
            state = "stopped" if self.runner.stop_requested else "done"
            self._log("stopped; start again with the same name to resume" if state == "stopped" else "plan complete")
        except Exception as e:   # noqa: BLE001 - shown to the user, the thread must not die silently
            state, self.error = "error", str(e)
            self._log(f"error: {e}")
        with self._lock:
            self.state = state

    def stop(self) -> None:
        with self._lock:
            if self.state == "running" and self.runner:
                self.runner.stop_requested = True
                self.state = "stopping"
                self._log("stop requested; the current run finishes first")

    def wait(self, timeout: float = 10.0) -> None:
        if self._thread:
            self._thread.join(timeout)

    def status(self) -> dict:
        prog = dict(self.runner.progress) if self.runner else {"done": 0, "total": 0, "recorded": 0, "current": None}
        return {"state": self.state, "name": self.name, "error": self.error, "started_at": self.started_at,
                "estimated_s": self.estimated_s, "progress": prog, "log": list(self.log)[-60:],
                "root": str(self.root)}

    # ------------------------------------------------------------ results
    def results(self, name: str) -> dict:
        from ..lab.report import aggregate, load_results, ReportError
        d = self.run_dir(name)
        if not (d / RESULTS).exists():
            raise LabConflict("no_results", f"no results under {name}")
        try:
            agg = aggregate(load_results([d]))
        except ReportError as e:
            raise LabConflict("no_results", str(e)) from None
        out = {}
        for ch, mods in agg["data"].items():
            out[ch] = {m: [{"snr_db_3k": s, "bytes_per_min": round(p["bpm"], 1), "runs": p["runs"],
                            "done": p["done"]} for s, p in sorted(pts.items(), reverse=True)]
                       for m, pts in mods.items()}
        return {"name": name, "modems": agg["meta"]["modems"], "channels": out}

    def report(self, name: str, title: str = "", notes: str = "") -> dict:
        from ..lab.report import render_report
        d = self.run_dir(name)
        files = render_report([d], d / "report", title=title, notes=notes)
        return {"pdf": f"/api/v1/lab/report.pdf?name={name}", "png": [Path(f).name for f in files["png"]]}

    def report_path(self, name: str) -> Path:
        f = self.run_dir(name) / "report" / "report.pdf"
        if not f.exists():
            raise LabConflict("no_report", "no report yet; create it first")
        return f
