#!/usr/bin/env python3
"""Runs the judge (`bridge/custom/judge.py`) over the labeled eval set (`tests/eval/judge_cases.jsonl`)
against the real auxiliary model and prints how often it agrees with the labels.

    python3 scripts/fork-eval.py [--min 0.8] [--budget 5]

"wanted" cards should ring; "unwanted" ones go quiet. Nothing is sent or kept (uses a throwaway home).
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES = ROOT / "tests" / "eval" / "judge_cases.jsonl"
LABELS = ("wanted", "unwanted")


def cases(path: Path = CASES) -> list[dict]:
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        case = json.loads(line)
        if case.get("label") not in LABELS or not case.get("id") or not case.get("title"):
            raise ValueError(f"{path.name}:{n}: a case needs id, title and a label in {LABELS}")
        out.append(case)
    return out


def run(judge_mod, home: Path, rows: list[dict], budget: int, call=None) -> dict:
    agree, misses, failed = 0, [], 0
    for case in rows:
        made = {"k": "ideas", "y": [{"t": case["title"], "w": case.get("why", ""), "r": case["title"]}]}
        verdict = judge_mod.ask(home, made, budget, call=call)
        if verdict is None:
            failed += 1
            misses.append(f"{case['id']}: no verdict")
            continue
        if verdict["rings"] == (case["label"] == "wanted"):
            agree += 1
        else:
            misses.append(f"{case['id']}: {case['label']} but {'rang' if verdict['rings'] else 'quiet'} "
                          f"{verdict['cards'][0]}")
    return {
        "cases": len(rows),
        "agree": agree,
        "no_verdict": failed,
        "share": round(agree / len(rows), 3) if rows else 0.0,
        "misses": misses,
    }


def load_judge():
    from bridge.custom import judge
    return judge


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--min", type=float, default=0.8)
    parser.add_argument("--budget", type=int, default=5)
    args = parser.parse_args()
    report = run(load_judge(), Path(tempfile.mkdtemp()), cases(), args.budget)
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0 if report["share"] >= args.min else 1


if __name__ == "__main__":
    sys.exit(main())
