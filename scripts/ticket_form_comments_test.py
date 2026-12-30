"""Comment visibility in ticket forms."""

import random
import re
import unittest

from scripts import ticket_form as form
from scripts.ticket_form_test import VALID_TITLE, build_body


def remove_comments(body: str) -> str:
    # Generated comments are outside code. Keep the physical line breaks.
    return re.sub(r"<!--.*?(?:-->|\Z)", lambda m: "\n" * m[0].count("\n"), body, flags=re.S)


class CommentTests(unittest.TestCase):
    def test_visibility(self):
        def passes(body):
            return not form.check_ticket(VALID_TITLE, body, kind="feature")

        def flow(body):
            text = build_body({"規格說明": "調整畫面\n" + body})
            return not any(f.code == "flow-data" for f in form.check_ticket(VALID_TITLE, text))

        cases = [
            ("heading", "### 規格說明", form.has_form_sections),
            ("form", build_body(), passes),
            ("flow", "- 資料流：沒碰", flow),
            ("non-goal", "不做：匯出", form.has_non_goal),
            ("checkbox", "- [ ] 通過", lambda s: form.count_criteria("### 驗收標準\n" + s)),
            ("bug", "重現步驟：開啟列表", lambda s: "重現步驟" not in form.missing_bug_fields(s)),
            ("fence", "```\n開啟列表\n```", lambda s: "重現步驟" not in form.missing_bug_fields("重現步驟：\n" + s)),
            ("header", "module: test", form.looks_like_rivendell_header),
            ("placeholder", "實際內容", lambda s: not form.is_placeholder_value(s)),
        ]
        for name, content, counts in cases:
            with self.subTest(name=name):
                self.assertFalse(counts(f"<!--\n{content}\n-->"))
                self.assertTrue(counts(content))

    def test_lines(self):
        cases = [
            ("前<!--中-->後<!--尾-->", ["前後"]),
            ("前<!--\n~~~\n### 標題\n-->後", ["前", "", "", "後"]),
            ("前<!--\n### 標題\n內容", ["前", "", ""]),
            ("<!--\n<!-- -->後", ["", "後"]),
            ("~~~\n<!--\n~~~\n後", [None, None, None, "後"]),
            ("`<!--`後", ["`<!--`後"]),
            ("``a`<!--``<!--隱藏-->後", ["``a`<!--``後"]),
            ("-->後", ["-->後"]),
        ]
        for body, lines in cases:
            with self.subTest(body=body):
                expected = [(i, line) for i, line in enumerate(lines, 1) if line is not None]
                self.assertEqual(list(form.iter_non_code_lines(body)), expected)

    def test_comment_from_header(self):
        body = "zh: 說明\nmodule: test\nversion: -<!--\n\n" + build_body()
        self.assertTrue(form.has_errors(form.check_ticket(VALID_TITLE, body, kind="feature")))

    def test_random_comments_in_values_and_between_blocks(self):
        rng = random.Random(76009)
        hidden = build_body().splitlines() + ["~~~", "```", "module: test", "待補"]
        for i in range(600):
            steps = rng.choice(["開啟列表", "待補", "TODO"])
            criterion = rng.choice(["顯示列表", "待補", "N/A"])
            lines = build_body({
                "背景與目的": f"重現步驟：{steps}\n預期：顯示列表\n實際：畫面空白",
                "驗收標準": f"- [ ] {criterion}",
            }).splitlines()
            # Use blank lines between sections, outside lists and paragraphs.
            # Removing the block keeps its line breaks and the section boundary.
            gap = rng.choice([j for j, line in enumerate(lines) if not line])
            lines[gap] = "<!--\n" + "\n".join(rng.choices(hidden, k=rng.randint(1, 5))) + "\n-->"
            for j, line in enumerate(lines):
                if line.startswith(("重現步驟：", "預期：", "實際：", "- 不做：", "- [ ] ")):
                    start = len("- [ ] ") if line.startswith("- [ ] ") else line.index("：") + 1
                    pos = rng.randrange(start + 1, len(line))
                    lines[j] = line[:pos] + "<!--" + rng.choice(hidden) + "-->" + line[pos:]
                elif line.startswith(("- 資料流：", "- 權限：")):
                    lines[j] += "<!--" + rng.choice(hidden) + "-->"
            body = "\n".join(lines)
            with self.subTest(case=i):
                self.assertEqual(
                    form.check_ticket(VALID_TITLE, body, kind="bug"),
                    form.check_ticket(VALID_TITLE, remove_comments(body), kind="bug"),
                )

        # Control: moving the same comment into the label must break the field.
        self.assertNotIn("實際", form.missing_bug_fields("實際：畫面<!--待補-->空白"))
        self.assertIn("實際", form.missing_bug_fields("實<!--待補-->際：畫面空白"))

    def test_random_comments_never_make_body_valid(self):
        rng = random.Random(76009)
        base = build_body({"背景與目的": "重現步驟：開啟\n預期：顯示\n實際：空白"})
        hidden = base.splitlines() + ["~~~", "```", "module: test", "待補"]
        accepted = refused = 0
        for i in range(600):
            body = base.replace("實際：空白", "實際：待補") if i % 20 == 0 else base
            positions = rng.sample(range(len(body) + 1), rng.randint(1, 5))
            for pos in sorted(positions, reverse=True):
                body = body[:pos] + "<!--" + rng.choice(hidden) + "-->" + body[pos:]
            if form.has_errors(form.check_ticket(VALID_TITLE, body, kind="bug")):
                refused += 1
                continue
            accepted += 1
            with self.subTest(case=i, positions=positions):
                findings = form.check_ticket(VALID_TITLE, remove_comments(body), kind="bug")
                self.assertFalse(form.has_errors(findings), findings)
        self.assertGreaterEqual(accepted, 50)
        self.assertGreaterEqual(refused, 50)
