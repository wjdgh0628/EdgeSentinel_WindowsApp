#!/usr/bin/env python3
"""Verify replay summary.json against expected counts/ranges in a YAML file."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml


def _check_val(actual: int, expected: Any) -> Tuple[bool, str]:
    if isinstance(expected, dict):
        lo = expected.get("min")
        hi = expected.get("max")
        ok = True
        if lo is not None and actual < int(lo):
            ok = False
        if hi is not None and actual > int(hi):
            ok = False
        return ok, f"[{lo if lo is not None else '-inf'}..{hi if hi is not None else '+inf'}]"
    return actual == int(expected), str(int(expected))


def evaluate_expect(summary: Dict[str, Any], expect: Dict[str, Any]) -> Tuple[bool, List[Tuple[str, int, str, bool]]]:
    rows: List[Tuple[str, int, str, bool]] = []
    all_ok = True

    for lid, dirs in (expect.get("lines") or {}).items():
        s_ln = (summary.get("lines") or {}).get(lid) or {}
        for dkey, exp_v in (dirs or {}).items():
            act = int(s_ln.get(dkey, 0))
            ok, exp_s = _check_val(act, exp_v)
            rows.append((f"lines.{lid}.{dkey}", act, exp_s, ok))
            if not ok:
                all_ok = False

    for zid, kinds in (expect.get("zones") or {}).items():
        s_z = (summary.get("zones") or {}).get(zid) or {}
        for kkey, exp_v in (kinds or {}).items():
            act = int(s_z.get(kkey, 0))
            ok, exp_s = _check_val(act, exp_v)
            rows.append((f"zones.{zid}.{kkey}", act, exp_s, ok))
            if not ok:
                all_ok = False

    for etype, exp_v in (expect.get("events") or {}).items():
        act = int((summary.get("events") or {}).get(etype, 0))
        ok, exp_s = _check_val(act, exp_v)
        rows.append((f"events.{etype}", act, exp_s, ok))
        if not ok:
            all_ok = False

    return all_ok, rows


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check replay summary.json against expect YAML.")
    parser.add_argument("--summary", required=True, help="Path to summary.json")
    parser.add_argument("--expect", required=True, help="Path to expect YAML")
    args = parser.parse_args(argv)

    summary = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    expect = yaml.safe_load(Path(args.expect).read_text(encoding="utf-8")) or {}

    ok, rows = evaluate_expect(summary, expect)
    print(f"{'METRIC':<32} {'ACTUAL':>8} {'EXPECTED':>14} {'RESULT':>8}")
    print("-" * 66)
    for name, act, exp_s, passed in rows:
        print(f"{name:<32} {act:>8} {exp_s:>14} {'PASS' if passed else 'FAIL':>8}")
    print("-" * 66)
    print("OVERALL:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
