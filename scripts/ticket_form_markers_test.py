"""Run as a module with the Markdown environment for the GFM comparison."""

import re
import unittest

from scripts import ticket_form as form
from scripts.ticket_form_test import VALID_TITLE, build_body


def variants(line):
    for pos in range(1, len(line)):
        for comment in ("<!--x-->", "<!---->", "<!--x\ny-->"):
            yield line[:pos] + comment + line[pos:]


class MarkerTests(unittest.TestCase):
    def test_split_keys(self):
        for key, reader in (
            ("### 規格說明", form.has_form_sections),
            ("zh:", form.looks_like_rivendell_header),
            ("module:", form.looks_like_rivendell_header),
            ("version:", form.looks_like_rivendell_header),
            ("預期結果：", lambda s: "預期" not in form.missing_bug_fields(s)),
            ("#### 重現步驟", lambda s: "重現步驟" not in form.missing_bug_fields(s + "\n內容")),
        ):
            for line in variants(key):
                with self.subTest(line=line):
                    self.assertFalse(reader(line + " 說明"))

    def test_visible_values(self):
        body = "zh: 說<!--x-->明\nmodule: te<!--x-->st\nversion: -\n\n內容"
        self.assertEqual(form.parse_rivendell_body(body), ("說明", "test", "-", "內容"))
        self.assertTrue(form.is_placeholder_section("<!--x--><!--y-->"))
        self.assertTrue(form.is_placeholder_value("待<!--x-->補"))
        self.assertEqual(form.parse_sections("### 規格說明 a<!--x-->b")[0].heading, "規格說明 ab")
        self.assertFalse(form.has_non_goal("不做：\ue000"))


def compare():
    from markdown_it import MarkdownIt
    from mdit_py_plugins.tasklists import tasklists_plugin

    md = MarkdownIt("gfm-like", {"linkify": False}).use(tasklists_plugin)
    ticket = build_body({
        "背景與目的": "重現步驟：開啟\n預期：顯示\n實際：空白",
        "規格說明": "- 資料流：碰到\n- 權限：沒碰\n- 不做：下載",
        "驗收標準": "- [ ] 結果",
    })
    failures = []
    total = accepted = 0
    for line in ticket.splitlines():
        if not line.startswith(("###", "-", *form.BUG_FIELDS)):
            continue
        for variant in variants(line):
            total += 1
            body = ticket.replace(line, variant)
            if form.has_errors(form.check_ticket(VALID_TITLE, body, kind="bug")):
                continue
            accepted += 1
            html = re.sub(r"<!--.*?-->", "", md.render(body), flags=re.S)
            if ('type="checkbox"' not in html or html.count("<h3>") < 4
                    or not all(key in html for key in ("資料流：碰到", "權限：沒碰", "不做：下載",
                                                       "重現步驟：", "預期：", "實際："))):
                failures.append(variant)

    for line in ("1. [x] 完成", "1) [X] 完成", "* [ ] 完成", "+ [ ] 完成"):
        for variant in variants(line):
            total += 1
            if form.count_criteria("### 驗收標準\n" + variant):
                accepted += 1
                if 'type="checkbox"' not in md.render(variant):
                    failures.append(variant)

    header = "zh: 說明\nmodule: test\nversion: -"
    for line in header.splitlines():
        for variant in variants(line):
            total += 1
            body = header.replace(line, variant)
            if form._split_rivendell_body(body).header is not None:
                accepted += 1
                html = re.sub(r"<!--.*?-->", "", md.render(body), flags=re.S)
                if not all(key in html for key in ("zh:", "module:", "version:")):
                    failures.append(variant)

    # Compare block markers directly with parser tokens.
    for prefix, line, kind, token in (
        ("", "~~~", "fence", "fence"),
        ("", "```", "fence", "fence"),
        ("", "---", "rule", "hr"),
        ("標題\n", "===", "underline", "heading_open"),
        ("標題\n", "---", "underline", "heading_open"),
        ("| a | b |\n", "| --- | :---: |", "rule", "table_open"),
    ):
        for variant in variants(line):
            total += 1
            body = prefix + variant
            if any(k == kind for k, _ in form._iter_section_tokens(body)):
                accepted += 1
                if not any(t.type == token for t in md.parse(body)):
                    failures.append(body)
    print(f"共 {total} 例，接受 {accepted} 例，解析器未顯示 {len(failures)} 例")
    if failures:
        raise AssertionError(failures)


if __name__ == "__main__":
    compare()
