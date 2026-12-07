"""How well the trigger words pick tool groups, measured on fixtures/tool-routing.

A call carries the core groups, plus each group whose trigger words appear in the latest user messages
(`agent/context.py`: `TRIGGERS`, `select_groups`). A needed group that is missed costs a round trip, because the
model has to ask for it with `more_tools`; a group added for nothing costs its tool schemas on every call.

`fixtures/tool-routing/messages.csv` holds invented messages in English, Arabic, Spanish and French, each labelled
with the groups it needs beyond the core. This test routes every message, prints recall and precision per group,
and fails if any figure falls below the one recorded in `fixtures/tool-routing/baseline.json`. A change that raises
a figure should record the new one there and in docs/COSTS.md, so the next change is held to it.

    cd engine && python -m unittest tests.test_tool_routing -v

See fixtures/tool-routing/README.md for how a message is labelled.
"""

from __future__ import annotations

import csv
import json
import unittest
from pathlib import Path

from desk_engine.agent.context import CORE, GROUP_HELP, select_groups
from desk_engine.llm.base import ChatMessage

FOLDER = Path(__file__).resolve().parents[2] / "fixtures" / "tool-routing"
LANGUAGES = ("en", "ar", "es", "fr")
GROUPS = sorted(GROUP_HELP)


def labelled() -> list[dict]:
    with (FOLDER / "messages.csv").open(encoding="utf-8", newline="") as fh:
        return [{"id": r["id"], "language": r["language"], "message": r["message"], "groups": set(r["groups"].split())}
                for r in csv.DictReader(fh)]


def routed(message: str) -> set[str]:
    """The groups the trigger words add to a first message, beyond the core."""
    return select_groups([ChatMessage("user", message)], {}, has_datasets=False) - CORE


def ratio(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def score(rows: list[dict]) -> dict:
    counts = {g: {"tp": 0, "fp": 0, "fn": 0} for g in GROUPS}
    missing = dict.fromkeys(LANGUAGES, 0)
    for row in rows:
        got = routed(row["message"])
        for g in GROUPS:
            if g in got and g in row["groups"]:
                counts[g]["tp"] += 1
            elif g in got:
                counts[g]["fp"] += 1
            elif g in row["groups"]:
                counts[g]["fn"] += 1
        missing[row["language"]] += bool(row["groups"] - got)
    groups = {g: {"needed": c["tp"] + c["fn"], "recall": ratio(c["tp"], c["tp"] + c["fn"]),
                  "precision": ratio(c["tp"], c["tp"] + c["fp"])} for g, c in counts.items()}
    return {"messages": len(rows), "messages_missing_a_group": sum(missing.values()),
            "missing_by_language": missing, "groups": groups}


def table(scores: dict) -> str:
    def cell(v: float | None) -> str:
        return "—" if v is None else f"{v:.3f}"
    lines = ["| group | needed | recall | precision |", "|---|---:|---:|---:|"]
    lines += [f"| {g} | {s['needed']} | {cell(s['recall'])} | {cell(s['precision'])} |"
              for g, s in scores["groups"].items()]
    by_language = ", ".join(f"{lang} {n}" for lang, n in scores["missing_by_language"].items())
    lines.append(f"\n{scores['messages_missing_a_group']} of {scores['messages']} messages miss a group they need "
                 f"({by_language}).")
    return "\n".join(lines)


class ToolRouting(unittest.TestCase):
    def test_every_message_is_labelled_with_groups_the_router_can_add(self) -> None:
        rows = labelled()
        self.assertEqual(len({r["id"] for r in rows}), len(rows), "message ids are unique")
        for row in rows:
            with self.subTest(id=row["id"]):
                self.assertIn(row["language"], LANGUAGES)
                self.assertTrue(row["message"].strip())
                self.assertLessEqual(row["groups"], set(GROUPS), "labels name groups outside the core only")
        for lang in LANGUAGES:
            mine = [r for r in rows if r["language"] == lang]
            self.assertTrue(any(not r["groups"] for r in mine), f"{lang}: a message that needs no group")
            self.assertTrue(any(len(r["groups"]) > 1 for r in mine), f"{lang}: a message that needs two groups")
        for g in GROUPS:
            self.assertGreaterEqual(sum(g in r["groups"] for r in rows), 8, f"too few messages need {g}")

    def test_recall_and_precision_do_not_fall_below_the_baseline(self) -> None:
        scores = score(labelled())
        print(f"\nTool routing on fixtures/tool-routing/messages.csv\n{table(scores)}")
        baseline = json.loads((FOLDER / "baseline.json").read_text(encoding="utf-8"))
        for g, floor in baseline["groups"].items():
            for measure in ("recall", "precision"):
                now, then = scores["groups"][g][measure], floor[measure]
                if then is None:
                    continue
                with self.subTest(group=g, measure=measure):
                    self.assertIsNotNone(now, f"{g}: no {measure} any more")
                    self.assertGreaterEqual(now, then, f"{g}: {measure} fell from {then} to {now}")
        self.assertLessEqual(scores["messages_missing_a_group"], baseline["messages_missing_a_group"],
                             "more messages miss a group they need")


if __name__ == "__main__":
    unittest.main()
