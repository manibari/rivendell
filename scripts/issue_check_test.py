"""Exercise the check command against a local issues API."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from scripts import issue_check, ready_check, tickets
import ticket_gate
import ticket_gate_core
import ticket_gate_io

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


RIV_WEB_FORM_BODY = (
    "### 目的分類\n\n讓開發者透過 GitHub 網頁表單開票。\n\n"
    "### 背景與目的\n\n統一票單格式後，網頁開票沒有舊標頭。\n\n"
    "### 規格說明\n\n由共用函式驗證票單內文。\n"
    "- 資料流：沒碰\n"
    "- 權限：沒碰\n"
    "- 不做：不改既有舊票\n\n"
    "### 相依性\n\n_No response_\n\n"
    "### 驗收標準 (AC)\n\n- [ ] 網頁表單票可通過四項檢查\n"
)


def riv_issue(number, title, body, labels=("module:dev.tickets",)):
    return dict(
        number=number,
        title=title,
        body=body,
        state="OPEN",
        stateReason=None,
        closedAt=None,
        labels=[dict(name=label_name) for label_name in labels],
        author_association="OWNER",
        url=f"https://example.invalid/issues/{number}",
    )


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

    def test_rivendell_web_form_and_title_pattern(self):
        repo_root = Path(tickets.__file__).parents[1]
        riv_profile = json.loads((repo_root / "data/issue-check.json").read_text(encoding="utf-8"))[RIV]
        web_ticket = riv_issue(13, "RIV-003 [BE] 網頁表單開票", RIV_WEB_FORM_BODY)
        result = self.check({RIV: [web_ticket]}, "--repo", RIV, "--json", code=0, profile=None)
        self.assertEqual(json.loads(result.stdout)[RIV], dict(issues=1, with_gap=0, kinds={}, rows=[]))

        title_cases = [
            ("RIV-001 OLD: Legacy note", True, True),
            ("RIV-052 CHECK-2: Check issues", True, True),
            ("RIV-003 [BE] 網頁表單開票", True, True),
            ("RIV-076 [FE+BE] 開票前檢查統一票單格式", True, True),
            ("RIV-077 FIX:  Fix export", False, True),
            ("Old specification", False, False),
            ("RIV-001", False, False),
            ("RIV-001 OLD:", False, False),
            ("RIV-001 OLD:   ", False, True),
            ("RIV-001 [BE]", False, False),
            ("RIV-001 [BE]   ", False, True),
            ("RIV-001 [] 空區域", False, False),
            ("RIV-001 [BE]: 多冒號", False, False),
            ("RIV-001 [BE]缺空白", False, False),
            ("RIV-001 OLD:缺空白", False, False),
            ("RIV-001 old: 小寫代碼", False, False),
            ("RIV-001 缺區域或代碼", False, False),
            ("ERP-001 [BE] 別的專案", False, False),
            ("RIV-001 [BE] 換行\n第二行", False, False),
            ("RIV-001 [BE] 尾端換行\n", False, False),
            ("RIV-001 [BE] 含回車\r第二行", False, True),
        ]
        for title_text, expected_tidy, expected_readable in title_cases:
            with self.subTest(title=title_text):
                tickets_ok = tickets.TITLE.fullmatch(title_text) is not None
                issue_row = riv_issue(99, title_text, RIV_WEB_FORM_BODY)
                check_ok = "title" not in list(issue_check.gaps(issue_row, riv_profile))
                self.assertEqual(check_ok, expected_tidy)
                self.assertEqual(tickets_ok, expected_readable)
                if check_ok:
                    self.assertTrue(tickets_ok)

    def test_rivendell_readability_table_across_export_ready_gate_and_issue_check(self):
        repo_root = Path(tickets.__file__).parents[1]
        ready_profile = json.loads((repo_root / "data/ready-check.json").read_text(encoding="utf-8"))[RIV]
        court = ticket_gate_io.CourtConfig(
            project="rivendell",
            repo=RIV,
            model="test-model",
            max_returns=3,
            passed_label="gate:passed",
            returned_label="gate:returned",
            questions=[],
        )
        cases = [
            ("form_ticket", "RIV-003", riv_issue(13, "RIV-003 [BE] 網頁表單開票", RIV_WEB_FORM_BODY), True),
            ("old_ticket", "RIV-001", riv_issue(11, "RIV-001 OLD: Legacy note", "zh: 舊票\nmodule: dev.tickets\nversion: -\n\n舊票備註"), True),
            ("broken_old_header", "RIV-021", riv_issue(21, "RIV-021 BROKEN: Header", "zh: 測試\nmodule: dev.tickets\nversion: 1.2.3\n" + RIV_WEB_FORM_BODY), False),
            ("form_missing_section", "RIV-022", riv_issue(22, "RIV-022 [BE] 缺章節網頁票", "### 目的分類\n只有一段\n"), False),
        ]
        for case_name, ticket_id, issue_row, expected in cases:
            with self.subTest(case=case_name):
                with (
                    patch.object(tickets, "gh_json", return_value=[issue_row]),
                    patch.object(tickets, "ROOT", self.root),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    try:
                        tickets.export()
                        export_ok = True
                    except tickets.InvalidForm:
                        export_ok = False

                ready_report = ready_check.evaluate(ticket_id, RIV, ready_profile, [issue_row], "fix")
                ready_failed_codes = [item["code"] for item in ready_report["failed"]]
                ready_ok = ready_report["ready"] and "ticket-form" not in ready_failed_codes

                sentinel = ticket_gate_core.ReviewOutcome({"ticket": ticket_id, "verdict": "passed"}, 0)
                with patch.object(ticket_gate_core, "review_one", return_value=sentinel) as review_mock:
                    gate_outcome = ticket_gate.review_ticket(
                        court,
                        issue_row,
                        [issue_row],
                        kind="fix",
                        dry_run=True,
                        json_mode=True,
                        state_records=[],
                        prefetched_comments=[],
                    )
                gate_ok = gate_outcome.result["verdict"] == "passed"
                self.assertEqual(review_mock.called, expected)
                if not expected:
                    self.assertEqual(gate_outcome.result["verdict"], "returned")
                    self.assertEqual(gate_outcome.result.get("model"), "form check")
                    self.assertEqual([item["id"] for item in gate_outcome.result["items"]], ["ticket-form"])

                check_result = self.check(
                    {RIV: [issue_row]}, "--repo", RIV, "--json", code=0 if expected else 1, profile=None
                )
                check_report = json.loads(check_result.stdout)[RIV]
                check_gaps = check_report["rows"][0]["gaps"] if check_report["rows"] else []
                check_ok = "body:format" not in check_gaps and "title" not in check_gaps

                self.assertEqual(export_ok, expected)
                self.assertEqual(ready_ok, expected)
                self.assertEqual(gate_ok, expected)
                self.assertEqual(check_ok, expected)
                if not expected:
                    self.assertEqual(ready_failed_codes, ["ticket-form"])
                    self.assertEqual(check_gaps, ["body:format"])

    def test_untidy_title_is_flagged_by_issue_check_but_read_by_export_number_and_gate(self):
        repo_root = Path(tickets.__file__).parents[1]
        ready_profile = json.loads((repo_root / "data/ready-check.json").read_text(encoding="utf-8"))[RIV]
        court = ticket_gate_io.CourtConfig(
            project="rivendell",
            repo=RIV,
            model="test-model",
            max_returns=3,
            passed_label="gate:passed",
            returned_label="gate:returned",
            questions=[],
        )
        untidy = riv_issue(77, "RIV-077 FIX:  Fix export", RIV_WEB_FORM_BODY)

        with (
            patch.object(tickets, "gh_json", return_value=[untidy]),
            patch.object(tickets, "ROOT", self.root),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rows = tickets.read_tickets()
            self.assertEqual([row["id"] for row in rows], ["RIV-077"])
            self.assertEqual(tickets.next_ticket_number(rows), 78)
            tickets.export(rows)
        self.assertIn("RIV-077 FIX:  Fix export", (self.root / "TODOS.md").read_text(encoding="utf-8"))

        ready_report = ready_check.evaluate("RIV-077", RIV, ready_profile, [untidy], "fix")
        self.assertTrue(ready_report["ready"])

        sentinel = ticket_gate_core.ReviewOutcome({"ticket": "RIV-077", "verdict": "passed"}, 0)
        with patch.object(ticket_gate_core, "review_one", return_value=sentinel) as review_mock:
            gate_outcome = ticket_gate.review_ticket(
                court,
                untidy,
                [untidy],
                kind="fix",
                dry_run=True,
                json_mode=True,
                state_records=[],
                prefetched_comments=[],
            )
        self.assertTrue(review_mock.called)
        self.assertEqual(gate_outcome.result["verdict"], "passed")

        check_result = self.check({RIV: [untidy]}, "--repo", RIV, "--json", code=1, profile=None)
        check_report = json.loads(check_result.stdout)[RIV]
        self.assertEqual(check_report["rows"], [dict(number=77, state="OPEN", gaps=["title"])])

    def test_issue_check_shape_matrix_and_non_list_responses(self):
        missing = object()
        matrix_values = (
            ("missing", missing),
            ("null", None),
            ("number", 1),
            ("text", "text"),
            ("list", []),
            ("object", {}),
            ("true", True),
            ("empty text", ""),
            ("unknown text", "unknown"),
        )
        real = json.loads((Path(tickets.__file__).parents[1] / "data/issue-check.json").read_text(encoding="utf-8"))
        profile_path = self.root / "matrix-profiles.json"
        profile_path.write_text(json.dumps({**real, ERP: BOTH}), encoding="utf-8")

        def run_issue_check(payload):
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, {"SK_ISSUE_PROFILES": str(profile_path)}),
                patch.object(tickets, "gh_json", return_value=payload),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = issue_check.main(["--repo", ERP, "--json"])
            return code, out.getvalue(), err.getvalue()

        for value_name, bad_payload in (
            ("null", None),
            ("number", 1),
            ("text", "text"),
            ("object", {}),
            ("true", True),
            ("empty text", ""),
            ("unknown text", "unknown"),
        ):
            with self.subTest(target="non_list", value=value_name):
                code, _, err = run_issue_check(bad_payload)
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)
            with self.subTest(target="non_object_item", value=value_name):
                code, _, err = run_issue_check([bad_payload])
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)

        code, _, err = run_issue_check([[]])
        self.assertEqual(code, 2)
        self.assertIn("未判讀", err)

        expected_ok = {
            "number": {"number"},
            "title": {"text", "empty text", "unknown text"},
            "body": {"null", "text", "empty text", "unknown text"},
            "state": set(),
            "labels": {"list"},
            "labels[]": set(),
            "labels[].name": {"text", "unknown text"},
            "type": {"null"},
            "type.name": {"text", "unknown text"},
            "issue_field_values": {"list"},
            "issue_field_values[]": set(),
            "issue_field_values[].issue_field_name": {"text", "unknown text"},
            "issue_field_values[].single_select_option": {"missing", "null"},
            "issue_field_values[].single_select_option.name": {"text", "unknown text"},
        }
        for field_name, allowed in expected_ok.items():
            for value_name, value in matrix_values:
                if field_name.endswith("[]") and value is missing:
                    continue
                with self.subTest(field=field_name, value=value_name):
                    row = erp(1)
                    if field_name == "labels[]":
                        row["labels"] = [value]
                    elif field_name == "labels[].name":
                        row["labels"] = [{} if value is missing else {"name": value}]
                    elif field_name == "type.name":
                        row["type"] = {} if value is missing else {"name": value}
                    elif field_name == "issue_field_values[]":
                        row["issue_field_values"] = [value]
                    elif field_name == "issue_field_values[].issue_field_name":
                        entry = {"single_select_option": {"name": "Medium"}}
                        if value is not missing:
                            entry["issue_field_name"] = value
                        row["issue_field_values"] = [entry]
                    elif field_name == "issue_field_values[].single_select_option":
                        entry = {"issue_field_name": "Priority"}
                        if value is not missing:
                            entry["single_select_option"] = value
                        row["issue_field_values"] = [entry]
                    elif field_name == "issue_field_values[].single_select_option.name":
                        option = {} if value is missing else {"name": value}
                        row["issue_field_values"] = [{"issue_field_name": "Priority", "single_select_option": option}]
                    elif value is missing:
                        del row[field_name]
                    else:
                        row[field_name] = value
                    code, out, err = run_issue_check([row])
                    if value_name in allowed:
                        self.assertIn(code, (0, 1))
                        parsed = json.loads(out)[ERP]
                        self.assertEqual(parsed["issues"], 1)
                    else:
                        self.assertEqual(code, 2)
                        self.assertIn("未判讀", err)

        for valid_state in ("open", "OPEN", "closed", "CLOSED"):
            row = erp(1, state=valid_state)
            code, out, _ = run_issue_check([row])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)[ERP]["issues"], 1)

    def test_area_order_bracket_matching_is_linear(self):
        profile = json.loads(issue_check.PROFILES.read_text(encoding="utf-8"))[ERP]
        self.assertIn("area-order", list(issue_check.gaps(erp(1, title="ERP-1 [] [BE+FE] bad order"), profile)))
        self.assertNotIn("area-order", list(issue_check.gaps(erp(1, title="ERP-1 [] [FE+BE] good order"), profile)))
        self.assertNotIn("area-order", list(issue_check.gaps(erp(1, title="ERP-1 [][] empty brackets"), profile)))
        self.assertIn("area-order", list(issue_check.gaps(erp(1, title="ERP-1 [[BE+FE] nested"), profile)))

        hostile = erp(1, title="[" * 60_000)
        started = time.perf_counter()
        result = list(issue_check.gaps(hostile, profile))
        elapsed = time.perf_counter() - started
        self.assertIn("title", result)
        self.assertNotIn("area-order", result)
        self.assertLessEqual(elapsed, 1.0)
