"""Rules that hold for each combination of station label, team label and up to two runs."""
from __future__ import annotations

import copy
import itertools
import unittest

from test_fixtures import DEFAULT_COURT
from console.stations import DEFAULT_STATIONS, label_key, place_card

RUNS = tuple(itertools.product(("codex", "gemini", "claude"), ("finished", "live", "dead")))


def place(station: str | None, team_labels: list[str], combo: tuple) -> tuple[dict, list[dict], list[dict]]:
    teams = copy.deepcopy(DEFAULT_COURT["teams"])
    for team in teams:
        for role in ("dev", "qa"):
            team[role].update(cards=[], session=None)
    runs = [
        {"executor": executor, "model": executor, "finished": kind == "finished", "live": kind == "live",
         "started_at": str(index), "started_ts": float(index), "session_id": f"{executor}-{index}", "started_by": "x"}
        for index, (executor, kind) in enumerate(combo)
    ]
    labels = team_labels + ([DEFAULT_STATIONS[station]] if station else [])
    issue = {"id": "RIV-1", "number": 1, "title": "", "zh": "", "url": "", "labels": labels,
             "label_keys": [label_key(label) for label in labels]}
    card, _ = place_card(issue, dict(DEFAULT_STATIONS), teams, DEFAULT_COURT["censors"], runs, None, 9.0, {}, lambda *_: 1)
    return card, teams, [run for run in runs if run["live"]]


class PlacementRulesTest(unittest.TestCase):
    def test_a_finished_run_of_another_team_does_not_hide_the_labeled_developer(self) -> None:
        card, _, _ = place("work", ["team:1"], (("gemini", "finished"), ("codex", "live")))
        self.assertEqual((card["state"], card["session_id"], card["person"]), ("working", "codex-1", "codex-1"))

    def test_rules_for_all_combinations(self) -> None:
        combos = [combo for size in range(3) for combo in itertools.product(RUNS, repeat=size)]
        for station, team_labels, combo in itertools.product((*DEFAULT_STATIONS, None), ([], ["team:1"], ["team:2"]), combos):
            card, teams, live = place(station, team_labels, combo)
            case = (station, team_labels, combo, card)
            for team, role in itertools.product(teams, ("dev", "qa")):
                if team[role]["session"]:
                    self.assertEqual(team[role]["session"]["model"], team[role]["executor"], case)
            if card["state"] == "working":
                self.assertIn(card["session_id"], [run["session_id"] for run in live], case)
            if not team_labels:
                continue
            self.assertEqual(card["team"], team_labels[0].replace(":", "-"), case)
            team = next(team for team in teams if team["id"] == card["team"])
            if station == "work" and any(run["executor"] != team["qa"]["executor"] for run in live):
                self.assertEqual(card["state"], "working", case)
            writes = [run["session_id"] for run in live if run["executor"] == team["dev"]["executor"]]
            if station == "work" and writes:
                self.assertIn(card["session_id"], writes, case)
                self.assertEqual(team["dev"]["session"]["session_id"], card["session_id"], case)
            checks = [run["session_id"] for run in live if run["executor"] == team["qa"]["executor"]]
            if station == "check" and checks:
                self.assertIn(card["session_id"], checks, case)
                self.assertEqual(team["qa"]["session"]["session_id"], card["session_id"], case)


if __name__ == "__main__":
    unittest.main()
