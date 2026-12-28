"""Exercise the check command against a local issues API."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import issue_check, tickets

ERP = "Chimes-AI-Projects/Chimes-ERP"
RIV = "manibari/rivendell"
FAKE = """#!/usr/bin/env python3
import json
from pathlib import Path
import sys

root = Path(__file__).parent
data = json.loads((root / "issues.json").read_text())
with (root / "calls").open("a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
for repo, issues in data.items():
    if sys.argv[1:] == ["api", f"repos/{repo}/issues?state=all&per_page=100", "--paginate"]:
        if issues is None:
            sys.exit(7)
        print(json.dumps(issues))
        sys.exit(0)
sys.exit(9)
"""


# A profile with a label and a field for one value, to test the map. The profile of
# ChimesERP in data/issue-check.json keeps priority and effort in the fields only.
BOTH = {"sep": "：", "title_pattern": "^ERP-\\d+ \\[[^\\]]+\\] \\S", "types": ["Bug", "Feature", "Task"],
        "label_keys": [
            {"key": "狀態", "required_when": "open", "values": ["待做", "進行中", "等驗收", "暫緩"]},
            {"key": "優先", "required_when": "always", "values": ["P0", "P1", "P2", "P3"]},
            {"key": "工作量", "required_when": "always", "values": ["S", "M", "L"]},
            {"key": "來源", "required_when": "always", "values": None},
            {"key": "模組", "required_when": "always", "values": None}],
        "field_map": [
            {"field": "Priority", "label_key": "優先", "map": {"P0": "Urgent", "P1": "High", "P2": "Medium", "P3": "Low"}},
            {"field": "Effort", "label_key": "工作量", "map": {"S": "Low", "M": "Medium", "L": "High"}}],
        "body_sections": ["目的分類", "背景與目的", "規格說明", "驗收標準"],
        "area_order": ["QA", "FE", "BE", "OPS", "DOC"]}


def erp(number, **changes):
    labels = ["狀態：待做", "優先：P2", "工作量：S", "來源：未記錄", "模組：訂單"]
    fields = [dict(issue_field_name=name, single_select_option=dict(name=value))
              for name, value in [("Priority", "Medium"), ("Effort", "Low")]]
    row = dict(number=number, title=f"ERP-{number} [FE+BE] Fix orders", state="open",
               labels=[dict(name=name) for name in labels], type=dict(name="Task"),
               issue_field_values=fields,
               body="## 目的分類\n## 背景與目的\n### 規格說明（第一步）\n## 驗收標準")
    row.update(changes)
    return row


class CheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.binary = self.root / "fake-gh"
        self.binary.write_text(FAKE)
        self.binary.chmod(0o755)

    def check(self, data, *args, code=0, profile=BOTH):
        (self.root / "issues.json").write_text(json.dumps(data))
        extra = {"SK_ISSUE_PROFILES": ""}  # not the value of the caller's shell
        if profile:
            real = json.loads((Path(tickets.__file__).parents[1] / "data/issue-check.json").read_text())
            (self.root / "profiles.json").write_text(json.dumps({**real, ERP: profile}))
            extra["SK_ISSUE_PROFILES"] = str(self.root / "profiles.json")
        result = subprocess.run([sys.executable, issue_check.__file__, *args],
                                env={**os.environ, "SK_GH_BIN": str(self.binary), **extra},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def test_real_profile_keeps_priority_and_effort_in_the_fields_only(self):
        clean = erp(1)
        clean["labels"] = [x for x in clean["labels"] if x["name"][:2] not in ("優先", "工作")]
        copy = erp(2)
        bare = erp(3, issue_field_values=[])
        bare["labels"] = clean["labels"]
        result = self.check({ERP: [clean, copy, bare]}, "--repo", ERP, "--json", code=1, profile=None)
        rows = {r["number"]: r["gaps"] for r in json.loads(result.stdout)[ERP]["rows"]}
        self.assertEqual(rows, {2: ["label-extra:優先", "label-extra:工作量"],
                                3: ["field-missing:Priority", "field-missing:Effort"]})

    def test_gap_codes(self):
        rows = [erp(1), erp(2, title="Old"), erp(3, title="ERP-3 [BE+FE] Fix"),
                erp(4, type=None), erp(5), erp(6), erp(7), erp(8), erp(9), erp(10), erp(11)]
        rows[4]["labels"].pop(0)
        rows[5]["labels"].append(dict(name="工作量：L"))
        rows[6]["labels"][1]["name"] = "優先：P9"
        rows[7]["issue_field_values"].pop()
        rows[8]["issue_field_values"][0]["single_select_option"]["name"] = "High"
        rows[9]["body"] = rows[9]["body"].replace("### ", "#### ")
        rows[10]["labels"].pop(1)
        rows.append(dict(pull_request=None))
        codes = ["title", "area-order", "type", "label-missing:狀態", "label-multi:工作量",
                 "label-value:優先", "field-missing:Effort", "field-differs:Priority",
                 "body:規格說明", "label-missing:優先"]
        result = self.check({ERP: rows}, "--repo", ERP, "--json", "--limit", "1", code=1)
        expected = [dict(number=n, state="open", gaps=[code]) for n, code in enumerate(codes, 2)]
        self.assertEqual(json.loads(result.stdout), {ERP: dict(
            issues=11, with_gap=10, kinds=dict.fromkeys(codes, 1), rows=expected)})

    def test_clean_profiles(self):
        closed = erp(1, state="closed")
        closed["labels"].pop(0)
        with patch.object(tickets, "write_issue", side_effect=lambda **fields: fields):
            row = tickets.create(dict(id="RIV-052", slug="CHECK", title="Check issues",
                                      zh="檢查", module="tickets", version="-", note="", status="open"))
        row.update(number=2, state="open", labels=[dict(name=name) for name in row["labels"]])
        result = self.check({ERP: [closed], RIV: [row]}, "--json")
        clean = dict(issues=1, with_gap=0, kinds={}, rows=[])
        self.assertEqual(json.loads(result.stdout), {ERP: clean, RIV: clean})
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 2)
        row["body"] = None
        result = self.check({RIV: [row]}, "--repo", RIV, "--json", code=1)
        self.assertEqual(json.loads(result.stdout)[RIV]["kinds"], {"body:format": 1})

    def test_text_and_summary(self):
        rows = [erp(1, title="x" * 80, type=None, labels=[]), erp(2, type=None)]
        text = self.check({ERP: rows}, "--repo", ERP, "--limit", "1", code=1).stdout
        self.assertIn("2 issues, 2 with gaps", text)
        self.assertLess(text.index("type\t2"), text.index("title\t1"))
        self.assertIn("#1 ", text)
        self.assertNotIn("#2 ", text)
        self.assertTrue(text.rstrip().endswith(" " + "x" * 60))
        lines = self.check({ERP: rows, RIV: []}, "--summary", code=1).stdout.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[1], "type\t2")
        self.assertIn(RIV, lines[-1])

    def test_unreadable(self):
        result = self.check({ERP: None}, "--repo", ERP, code=2)
        self.assertEqual(result.stderr.strip(), "無法讀取票 / Tickets not readable: api exited 7")
        result = self.check({ERP: None, RIV: []}, "--summary", code=2)
        self.assertIn(ERP, result.stderr)
        self.assertIn(RIV, result.stdout)

    def test_heading_inside_code_block_is_ignored(self):
        in_code = erp(1, body="## 目的分類\n## 背景與目的\n```\n### 規格說明\n```\n## 驗收標準")
        result = self.check({ERP: [in_code]}, "--repo", ERP, "--json", code=1)
        self.assertEqual(json.loads(result.stdout)[ERP]["rows"], [dict(number=1, state="open", gaps=["body:規格說明"])])
