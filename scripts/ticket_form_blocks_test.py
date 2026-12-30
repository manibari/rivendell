"""Regression cases from the Markdown comparison."""

import unittest

from scripts import ticket_form as form
from scripts.ticket_form_test import VALID_TITLE, build_body


class MarkdownBlockTests(unittest.TestCase):
    def test_comparison_cases(self):
        # Body suffix, task count, data flow, permission, non-goal.
        cases = [
            (" - parent\n   > - [ ] ok\n        <!--\n        hidden\n        -->\n===\n    ~~~\n     資料流：沒碰", 0, False, False, False),
            ("> quote\n     # title\n  -->\n        > ~~~\n    資料流：沒碰", 0, False, False, False),
            ("> quote\n        <!-- hide -->\n -->\n       ~~~\n      > ~~~\n\t資料流：沒碰", 0, False, False, False),
            ("* [x] ok", 1, False, False, False),
            ("1. [ ] ok", 1, False, False, False),
            ("   * [x] ok", 1, False, False, False),
            ("  1. [ ] ok", 1, False, False, False),
            (" - parent\n   - child\n\t> - [ ] ok\n-->\n    ~~~\n     - parent\n       - child\n        title\n        ===\n        - 權限：碰到", 0, False, False, False),
            (" > quote\n ===\n       > - [ ] ok\n        > ~~~\n\t- 不做：下載", 0, False, False, False),
            ("text\n2. [ ] ok", 0, False, False, False),
            ("| A | B |\n| --- | --- |\n| c | d |\n    資料流：沒碰", 0, False, False, False),
            ("> - [ ] ok", 0, False, False, False),
            ("- [ ] ok\n-->\n    ---", 0, False, False, False),
            (" * [x] ok\ntext\n     ===", 0, False, False, False),
            ("- [ ] ok\n資料流：沒碰\n     ---", 0, True, False, False),
            ("- parent\n text\n\t~~~\n  不做：匯出", 0, False, False, False),
            ("- 權限：碰到\n -->\n\t```\n     資料流：沒碰", 0, False, True, False),
            ("- parent\n\n    - [ ] ok", 1, False, False, False),
            ("- parent\n\n      - [ ] ok", 0, False, False, False),
            ("text\n    - [ ] ok", 0, False, False, False),
            ("    ~~~\n- [ ] ok", 1, False, False, False),
            ("~~~\n    ~~~\n- [ ] ok", 0, False, False, False),
        ]
        for indent in ("    ", "     ", "      ", "       ", "        ", "\t"):
            for content in ("- [ ] ok", "資料流：沒碰", "- 權限：碰到", "不做：匯出", "- 不做：下載"):
                cases.append((indent + content, 0, False, False, False))
        for suffix, boxes, data, permission, goal in cases:
            body = "### 驗收標準\n\n" + suffix
            with self.subTest(body=body):
                self.assertEqual(form.count_criteria(body), boxes)
                lines = [line for kind, line in form._iter_section_tokens(body) if kind == "text"]
                self.assertEqual(form._match_flow_answer(lines, "資料流"), data)
                self.assertEqual(form._match_flow_answer(lines, "權限"), permission)
                self.assertEqual(form.has_non_goal(body), goal)
                ticket = build_body({"驗收標準": "\n" + suffix})
                errors = form.check_ticket(VALID_TITLE, ticket, kind="feature")
                self.assertEqual(form.has_errors(errors), not boxes)

    def test_raw_readers(self):
        body = "### 驗收標準\n\n    - [ ] ok\n    資料流：沒碰"
        self.assertTrue(form.has_criteria(body))
        self.assertTrue(form.has_flow_answer(body, "資料流"))
        self.assertEqual(form.count_criteria(body), 0)
