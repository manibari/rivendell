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

    def test_random_comments(self):
        rng = random.Random(76009)
        lines = build_body({"背景與目的": "重現步驟：開啟\n預期：顯示\n實際：空白"}).splitlines()
        hidden = lines + ["~~~", "```", "module: test", "待補", "#### 預期"]
        for i in range(600):
            pieces = []
            for line in lines:
                if rng.randrange(5) == 0:
                    continue
                if rng.randrange(2):
                    pieces.append("<!--\n" + "\n".join(rng.choices(hidden, k=rng.randint(1, 5))) + "\n-->")
                pos = rng.randrange(len(line) + 1)
                pieces.append(line[:pos] + "<!--" + rng.choice(hidden) + "-->" + line[pos:])
            if rng.randrange(4) == 0:
                pieces.insert(rng.randrange(len(pieces) + 1), "<!--")
                pieces = pieces[:pieces.index("<!--") + 1] + lines
            body = "\n".join(pieces)
            with self.subTest(case=i):
                self.assertEqual(
                    form.check_ticket(VALID_TITLE, body, kind="bug"),
                    form.check_ticket(VALID_TITLE, remove_comments(body), kind="bug"),
                )
