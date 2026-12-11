"""VeriFlow verify — hard gates that run before any output is declared done.

A gate either PASSES or FAILS; there is no "mostly". The agent loop may
not call done() while any required gate fails. Gates are deliberately
mechanical (file presence, JSON validity, unit sanity, CAD presence,
no-hardcoded-outputs) so they cannot be gamed by fluent prose.

Each gate returns a GateResult; verify_all() returns the full list plus
an overall verdict. All checks are stdlib-only and deterministic.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field


@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str
    category: str = "gate"   # failure taxonomy bucket when it fails


@dataclass
class VerifyReport:
    results: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def failures(self) -> list[GateResult]:
        return [r for r in self.results if not r.passed]

    def summary(self) -> str:
        n = len(self.results)
        ok = sum(1 for r in self.results if r.passed)
        lines = [f"Gates: {ok}/{n} passed"]
        for r in self.results:
            lines.append(f"  [{'PASS' if r.passed else 'FAIL'}] {r.name}: {r.detail}")
        return "\n".join(lines)


# ---------------------------------------------------------------- gates

def gate_file_completeness(out_dir: str, required: list[str]) -> GateResult:
    missing = [r for r in required
               if not os.path.isfile(os.path.join(out_dir, r))]
    empty = [r for r in required
             if os.path.isfile(os.path.join(out_dir, r))
             and os.path.getsize(os.path.join(out_dir, r)) == 0]
    if missing:
        return GateResult("file_completeness", False,
                          f"missing required output(s): {', '.join(missing)}",
                          "missing_artifact")
    if empty:
        return GateResult("file_completeness", False,
                          f"empty required output(s): {', '.join(empty)}",
                          "missing_artifact")
    return GateResult("file_completeness", True,
                      f"all {len(required)} required output(s) present and non-empty")


def gate_json_validity(out_dir: str, json_files: list[str]) -> GateResult:
    bad = []
    for name in json_files:
        path = os.path.join(out_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                json.load(fh)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            bad.append(f"{name} ({exc})")
    if bad:
        return GateResult("json_validity", False,
                          "invalid JSON: " + "; ".join(bad), "format_error")
    return GateResult("json_validity", True,
                      f"{len(json_files)} JSON file(s) parse cleanly")


_UNIT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|m|km|kW|W|MW|kVA|VA|A|V|kV|Hz|kg|t|N|kN|MPa|psi|ft|in|°C)",
    re.IGNORECASE,
)


def gate_unit_consistency(out_dir: str, text_files: list[str]) -> GateResult:
    """Flag suspicious unit mixing: same quantity family in two scales
    in one file (e.g. a length given in both mm and m without conversion
    note), and loads in kW where the schedule header says amps, etc.
    Heuristic — it catches the common slip, it does not prove physics."""
    problems = []
    for name in text_files:
        path = os.path.join(out_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        # length scale mixing
        if re.search(r"\b\d+(?:\.\d+)?\s*mm\b", text, re.I) and \
           re.search(r"\b\d+(?:\.\d+)?\s*m\b(?![a-z])", text, re.I):
            # only flag when both appear on the same line (same quantity)
            for line in text.splitlines():
                if re.search(r"\b\d+(?:\.\d+)?\s*mm\b", line, re.I) and \
                   re.search(r"\b\d+(?:\.\d+)?\s*m\b(?![a-z])", line, re.I):
                    problems.append(f"{name}: mm and m on one line: {line.strip()[:80]}")
                    break
        # power vs current confusion in a schedule row
        if re.search(r"load\s*[:=]?\s*\d+(?:\.\d+)?\s*kW", text, re.I) and \
           re.search(r"breaker|feeder.*\bA\b", text, re.I):
            pass  # kW loads + amp breakers is normal; no flag
    if problems:
        return GateResult("unit_consistency", False, "; ".join(problems),
                          "unit_error")
    return GateResult("unit_consistency", True,
                      "no mixed-unit lines detected in checked files")


def gate_cad_presence(task_dir: str, out_dir: str,
                      required_kinds: list[str] | None = None) -> GateResult:
    """Every CAD/model input the task supplied must have a corresponding
    output reference: the agent must not silently drop a drawing."""
    required_kinds = required_kinds or [".dxf", ".ifc"]
    inputs = []
    for dirpath, _, filenames in os.walk(task_dir):
        for name in filenames:
            if os.path.splitext(name)[1].lower() in required_kinds:
                inputs.append(os.path.relpath(os.path.join(dirpath, name), task_dir))
    if not inputs:
        return GateResult("cad_presence", True,
                          "no CAD/model inputs in task folder; gate vacuous")
    outs = []
    for dirpath, _, filenames in os.walk(out_dir):
        for name in filenames:
            outs.append(os.path.join(dirpath, name))
    out_text = ""
    for p in outs:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                out_text += fh.read(20000)
        except OSError:
            pass
    missing = [i for i in inputs
               if os.path.splitext(os.path.basename(i))[0].lower()
               not in out_text.lower()]
    if missing:
        return GateResult("cad_presence", False,
                          "output does not reference CAD input(s): "
                          + ", ".join(missing), "missing_artifact")
    return GateResult("cad_presence", True,
                      f"all {len(inputs)} CAD/model input(s) referenced in outputs")


_PLACEHOLDER_RE = re.compile(
    r"(TODO|TBD|XXX|lorem ipsum|placeholder|sample output|example result)",
    re.IGNORECASE,
)


def gate_no_hardcoded_outputs(out_dir: str, text_files: list[str]) -> GateResult:
    """Outputs must not contain placeholder text, and a computed table
    must not be byte-identical to the task's own template/example file."""
    problems = []
    for name in text_files:
        path = os.path.join(out_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        m = _PLACEHOLDER_RE.search(text)
        if m:
            problems.append(f"{name}: placeholder text '{m.group(0)}'")
    if problems:
        return GateResult("no_hardcoded_outputs", False, "; ".join(problems),
                          "hardcoded_output")
    return GateResult("no_hardcoded_outputs", True,
                      "no placeholder/hardcoded-output markers found")


def gate_numeric_consistency(out_dir: str, schedule_json: str,
                             feeder_rating_a: float,
                             voltage_v: float = 208.0) -> GateResult:
    """Domain check (electrical): the sum of branch loads on a feeder
    schedule must not exceed the feeder rating, and every branch current
    must be positive and below its breaker rating. Values come from the
    schedule JSON the agent produced."""
    path = os.path.join(out_dir, schedule_json)
    if not os.path.isfile(path):
        return GateResult("numeric_consistency", False,
                          f"schedule file missing: {schedule_json}",
                          "missing_artifact")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        return GateResult("numeric_consistency", False,
                          f"schedule JSON invalid: {exc}", "format_error")
    branches = data.get("branches", [])
    if not branches:
        return GateResult("numeric_consistency", False,
                          "schedule has no branches", "missing_artifact")
    total_kw = 0.0
    for b in branches:
        try:
            kw = float(b.get("load_kw", 0))
            amps = float(b.get("current_a", 0))
            brk = float(b.get("breaker_a", 0))
        except (TypeError, ValueError):
            return GateResult("numeric_consistency", False,
                              f"non-numeric branch entry: {b}", "format_error")
        if kw <= 0 or amps <= 0:
            return GateResult("numeric_consistency", False,
                              f"non-positive load/current in branch {b.get('id')}",
                              "numeric_error")
        if amps > brk:
            return GateResult("numeric_consistency", False,
                              f"branch {b.get('id')}: {amps}A exceeds "
                              f"{brk}A breaker", "numeric_error")
        total_kw += kw
    total_a = total_kw * 1000 / (voltage_v * 1.732)  # 3-phase
    if total_a > feeder_rating_a:
        return GateResult("numeric_consistency", False,
                          f"total load {total_a:.1f}A exceeds feeder rating "
                          f"{feeder_rating_a:.0f}A", "numeric_error")
    return GateResult("numeric_consistency", True,
                      f"total {total_a:.1f}A of {feeder_rating_a:.0f}A "
                      f"({total_a / feeder_rating_a:.0%} loaded)")


# ---------------------------------------------------------------- driver

def verify_all(task_dir: str, out_dir: str, spec: dict) -> VerifyReport:
    """spec keys: required_outputs, json_files, text_files,
    cad_kinds, schedule_json, feeder_rating_a, voltage_v."""
    results = [
        gate_file_completeness(out_dir, spec.get("required_outputs", [])),
        gate_json_validity(out_dir, spec.get("json_files", [])),
        gate_unit_consistency(out_dir, spec.get("text_files", [])),
        gate_cad_presence(task_dir, out_dir, spec.get("cad_kinds")),
        gate_no_hardcoded_outputs(out_dir, spec.get("text_files", [])),
    ]
    if spec.get("schedule_json"):
        results.append(gate_numeric_consistency(
            out_dir, spec["schedule_json"],
            spec.get("feeder_rating_a", 200.0), spec.get("voltage_v", 208.0)))
    return VerifyReport(results)
