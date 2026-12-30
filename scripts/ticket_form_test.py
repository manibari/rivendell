"""Table-driven unit tests for scripts/ticket_form.py and .github/ISSUE_TEMPLATE/*."""

from __future__ import annotations

from pathlib import Path
import json
import random
import re
import time
import unittest

import yaml

from scripts import issue_check, ready_check, ticket_form, tickets, tickets_check

ROOT = Path(__file__).resolve().parents[1]
VALID_TITLE = "RIV-076 [BE] 開票前檢查統一票單格式"
VALID_SECTIONS = {
    "目的分類": "讓開發者與審查者在開票前就有統一格式，避免缺漏進看板。",
    "背景與目的": "老闆 2026-12-26 要求先定義清楚票的格式，全專案統一。",
    "規格說明": (
        "新增 ticket_form.py 並在開票前檢查。\n"
        "- 資料流：碰到（票單內文格式改為統一章節）\n"
        "- 權限：沒碰\n"
        "- 不做：不改 ChimesERP 現有票單內容"
    ),
    "驗收標準": "- [ ] 缺章節時開票拒絕且不呼叫寫入 API",
}


def build_body(overrides: dict[str, str | None] | None = None, *, extra: str = "", header: bool = False) -> str:
    data = dict(VALID_SECTIONS)
    if overrides:
        data.update(overrides)
    blocks: list[str] = []
    for spec in ticket_form.SECTIONS:
        if spec.key not in data or data[spec.key] is None:
            continue
        blocks.append(f"### {spec.label}\n{data[spec.key]}")
    body = "\n\n".join(blocks)
    if extra:
        body = f"{body}\n\n{extra}"
    if header:
        return f"zh: 票單格式檢查\nmodule: dev.tickets\nversion: -\n\n{body}"
    return body


def commented_header_cases():
    for index in range(5):
        lines = build_body(header=True).split("\n")
        lines[index] += "<!--作者註解-->"
        yield index + 1, "\n".join(lines), "\n".join(lines[4:])


BROKEN_PREAMBLE_KINDS: frozenset[str] = frozenset({
    "wrong_order_module_first",
    "wrong_order_version_first",
    "missing_zh",
    "missing_module",
    "missing_version",
    "no_blank_line",
    "spaces_blank_line",
    "empty_line_before_header",
    "many_empty_lines_before_header",
    "text_before_header",
    "quote_before_header",
    "rule_before_header",
    "fenced_heading_before_header",
    "tilde_fenced_heading_before_header",
})


def generate_agreement_bodies(seed: int = 76006, count: int = 800) -> list[tuple[str, str]]:
    rng = random.Random(seed)
    preambles: list[tuple[str, str]] = [
        ("none", ""),
        ("none", ""),
        ("none", ""),
        ("valid_header", "zh: 票單格式檢查\nmodule: dev.tickets\nversion: -\n\n"),
        ("valid_header_version", "zh: 票單格式檢查\nmodule: dev.tickets\nversion: 2.0.0\n\n"),
        ("wrong_order_module_first", "module: dev.tickets\nzh: 票單格式檢查\nversion: 2\n\n"),
        ("wrong_order_version_first", "version: 2\nzh: 票單格式檢查\nmodule: dev.tickets\n\n"),
        ("missing_zh", "module: dev.tickets\nversion: 2\n\n"),
        ("missing_module", "zh: 票單格式檢查\nversion: 2\n\n"),
        ("missing_version", "zh: 票單格式檢查\nmodule: dev.tickets\n\n"),
        ("no_blank_line", "zh: 票單格式檢查\nmodule: dev.tickets\nversion: 2\n"),
        ("spaces_blank_line", "zh: 票單格式檢查\nmodule: dev.tickets\nversion: 2\n   \n"),
        ("empty_line_before_header", "\nzh: 票單格式檢查\nmodule: dev.tickets\nversion: 2\n\n"),
        ("many_empty_lines_before_header", "\n\n\n\n\n\nversion: 2\n\n"),
        ("text_before_header", "前置說明\nzh: 票單格式檢查\nmodule: dev.tickets\nversion: 2\n\n"),
        ("quote_before_header", "> quote\nmodule: x\n\n"),
        ("rule_before_header", "---\nzh: x\n\n"),
        ("fenced_heading_before_header", "```markdown\n### 目的分類\n```\nversion: 2\n\n"),
        ("tilde_fenced_heading_before_header", "~~~\n# text\n~~~\nmodule: x\n\n"),
        ("fenced_header_before_sections", "```yaml\nzh: x\nmodule: x\nversion: 2\n```\n\n"),
        ("h1_before_header_line", "# text\nzh: x\nmodule: x\nversion: 2\n\n"),
        ("indented_heading_before_sections", "  ### 目的分類\n縮排文字\n\n"),
        ("plain_preamble", "> quote\n---\n| col | val |\n| --- | --- |\n| version | 2 |\n\n"),
        ("leading_spaces_line", "   \n"),
    ]
    extra_snippets: tuple[str, ...] = (
        "zh: x",
        "module: x",
        "version: 2",
        "version: 2.0 is visible to users",
        "# text",
        "#### subheading",
        "> quote",
        "```markdown\n### 目的分類\n# fenced heading\n```",
        "~~~\n### 規格說明\n~~~",
        "```yaml\nzh: x\nmodule: x\nversion: 2\n```",
        "| key | value |\n| --- | --- |\n| version | 2 |",
        "---",
        "#### 預期",
        "預期：",
        "<!-- comment -->",
        "<!--\ncomment\n-->",
        "<!--",
        "```\n```",
        "```\nstep 1\n```",
        "1. 待補",
        "1) 待補",
        "",
    )
    section_keys = ("目的分類", "背景與目的", "規格說明", "驗收標準")
    trailing_endings = ("", "\n", "\n\n", "   ", "   \n", "\n   ")
    generated: list[tuple[str, str]] = []

    for index in range(count):
        preamble_kind, preamble_text = rng.choice(preambles)
        heading_prefix = rng.choice(("###", "##"))
        sections_data = dict(VALID_SECTIONS)
        if rng.random() < 0.35:
            sections_data["相依性"] = rng.choice(("_No response_", "需要先完成票單驗證。"))

        active_keys = list(section_keys) + (["相依性"] if "相依性" in sections_data else [])
        inject_count = rng.randint(1, 4)
        for _ in range(inject_count):
            target_key = rng.choice(active_keys)
            snippet = rng.choice(extra_snippets)
            position = rng.choice(("start", "middle", "end"))
            lines = sections_data[target_key].split("\n")
            if position == "start":
                lines.insert(0, snippet)
            elif position == "end":
                lines.append(snippet)
            else:
                lines.insert(len(lines) // 2, snippet)
            sections_data[target_key] = "\n".join(lines)

        blocks: list[str] = []
        for spec in ticket_form.SECTIONS:
            if spec.key not in sections_data:
                continue
            blocks.append(f"{heading_prefix} {spec.label}\n{sections_data[spec.key]}")
        body = preamble_text + "\n\n".join(blocks)

        if rng.random() < 0.4:
            body_lines = body.split("\n")
            mutated: list[str] = []
            for line_index, line in enumerate(body_lines):
                if preamble_kind.startswith("valid_header") and line_index == 3:
                    mutated.append(line)
                elif rng.random() < 0.35:
                    mutated.append(line + rng.choice((" ", "   ")))
                else:
                    mutated.append(line)
            body = "\n".join(mutated)

        body += rng.choice(trailing_endings)
        if rng.random() < 0.4:
            body = body.replace("\n", "\r\n")

        generated.append((f"case_{index}_{preamble_kind}", body))
    return generated


class TicketFormTests(unittest.TestCase):
    def test_valid_feature_and_rivendell_header(self) -> None:
        for with_header in (False, True):
            findings = ticket_form.check_ticket(
                VALID_TITLE, build_body(header=with_header), issue_type="Feature"
            )
            self.assertEqual(findings, [])

    def test_optional_dependency_with_no_response_passes(self) -> None:
        body = build_body(extra="### 相依性\n\n_No response_")
        findings = ticket_form.check_ticket(VALID_TITLE, body, issue_type="Feature")
        self.assertEqual(findings, [])

    def test_required_sections_missing_empty_placeholder_and_code_block(self) -> None:
        required_keys = [spec.key for spec in ticket_form.SECTIONS if spec.required]
        for key in required_keys:
            label = next(spec.label for spec in ticket_form.SECTIONS if spec.key == key)
            with self.subTest(case="missing", section=key):
                findings = ticket_form.check_ticket(VALID_TITLE, build_body({key: None}), issue_type="Feature")
                self.assertIn(("section-missing", label, "error"), [(item.code, item.section, item.severity) for item in findings])
            with self.subTest(case="empty", section=key):
                findings = ticket_form.check_ticket(VALID_TITLE, build_body({key: "   \n  "}), issue_type="Feature")
                self.assertIn(("section-empty", label, "error"), [(item.code, item.section, item.severity) for item in findings])
            for sample in ("_No response_", "N/A", "待補", "「待補」"):
                with self.subTest(case="placeholder", section=key, sample=sample):
                    findings = ticket_form.check_ticket(VALID_TITLE, build_body({key: sample}), issue_type="Feature")
                    self.assertIn(("section-empty", label, "error"), [(item.code, item.section, item.severity) for item in findings])
            for fence in ("```markdown", "~~~"):
                with self.subTest(case="in-code-block", section=key, fence=fence):
                    code_block = f"{fence}\n### {label}\n{VALID_SECTIONS[key]}\n{fence[:3]}"
                    findings = ticket_form.check_ticket(
                        VALID_TITLE, build_body({key: None}, extra=code_block), issue_type="Feature"
                    )
                    self.assertIn(("section-missing", label, "error"), [(item.code, item.section, item.severity) for item in findings])

    def test_empty_form_itself_is_rejected_on_all_required_sections(self) -> None:
        findings = ticket_form.check_ticket(VALID_TITLE, ticket_form.empty_form(), issue_type="Feature")
        empty_sections = {item.section for item in findings if item.code == "section-empty"}
        self.assertEqual(empty_sections, {"目的分類", "背景與目的", "規格說明", "驗收標準 (AC)"})

    def test_empty_form_puts_dependencies_before_acceptance_criteria(self) -> None:
        form = ticket_form.empty_form()
        self.assertLess(form.index("### 相依性"), form.index("### 驗收標準 (AC)"))

    def test_wrong_order_and_duplicate_sections(self) -> None:
        reordered = (
            f"### 背景與目的\n{VALID_SECTIONS['背景與目的']}\n\n"
            f"### 目的分類\n{VALID_SECTIONS['目的分類']}\n\n"
            f"### 規格說明\n{VALID_SECTIONS['規格說明']}\n\n"
            f"### 驗收標準 (AC)\n{VALID_SECTIONS['驗收標準']}\n"
        )
        order_findings = ticket_form.check_ticket(VALID_TITLE, reordered, issue_type="Feature")
        self.assertEqual(
            [(item.code, item.section, item.severity) for item in order_findings],
            [("section-order", "目的分類", "warning")],
        )
        self.assertFalse(ticket_form.has_errors(order_findings))

        ac_before_spec = (
            f"### 目的分類\n{VALID_SECTIONS['目的分類']}\n\n"
            f"### 背景與目的\n{VALID_SECTIONS['背景與目的']}\n\n"
            "### 相依性\n需等前一張設計定案。\n\n"
            f"### 驗收標準 (AC)\n{VALID_SECTIONS['驗收標準']}\n\n"
            f"### 規格說明\n{VALID_SECTIONS['規格說明']}\n"
        )
        ac_order_findings = ticket_form.check_ticket(VALID_TITLE, ac_before_spec, issue_type="Feature")
        self.assertEqual(
            [(item.code, item.section, item.severity) for item in ac_order_findings],
            [("section-order", "規格說明", "warning")],
        )
        self.assertFalse(ticket_form.has_errors(ac_order_findings))

        base_blocks = [
            f"### 目的分類\n{VALID_SECTIONS['目的分類']}",
            f"### 背景與目的\n{VALID_SECTIONS['背景與目的']}",
            f"### 規格說明\n{VALID_SECTIONS['規格說明']}",
            f"### 驗收標準 (AC)\n{VALID_SECTIONS['驗收標準']}",
        ]
        dep_block = "### 相依性\n需等前一張設計定案。"
        for insert_at in range(len(base_blocks) + 1):
            with self.subTest(dependencies_index=insert_at):
                blocks = list(base_blocks)
                blocks.insert(insert_at, dep_block)
                dep_findings = ticket_form.check_ticket(VALID_TITLE, "\n\n".join(blocks), issue_type="Feature")
                self.assertEqual(dep_findings, [])

        duplicated = build_body() + "\n\n### 規格說明\n重複的一段\n"
        dup_findings = ticket_form.check_ticket(VALID_TITLE, duplicated, issue_type="Feature")
        self.assertIn(("section-duplicate", "規格說明", "error"), [(item.code, item.section, item.severity) for item in dup_findings])

    def test_chimes_erp_like_body_with_dependencies_before_ac_has_no_error(self) -> None:
        chimes_body = (
            "### 目的分類\n"
            "讓採購人員可以在採購單列表直接依廠商代碼篩選資料。\n\n"
            "### 背景與目的\n"
            "使用者反映目前採購單過多，只能逐頁尋找特定廠商單據。\n\n"
            "### 規格說明\n"
            "於採購單查詢 API 與前端篩選列新增 vendorCode 條件。\n"
            "- 資料流：碰到（查詢 API 新增 vendorCode 篩選參數並傳入查詢層）\n"
            "- 權限：沒碰\n"
            "- 不做：不調整既有 Excel 匯出欄位與排序邏輯\n\n"
            "### 相依性\n"
            "無，可獨立實作。\n\n"
            "### 驗收標準 (AC)\n"
            "- [ ] 輸入存在的廠商代碼時，列表僅顯示該廠商採購單\n"
            "- [ ] 清空廠商代碼時，列表恢復顯示全部採購單\n"
            "- [ ] 後端查詢單元測試通過\n"
        )
        title = "ERP-412 [BE] 採購單查詢新增廠商代碼篩選"
        self.assertEqual(ticket_form.check_ticket(title, chimes_body, issue_type="Feature"), [])
        self.assertFalse(ticket_form.has_errors(ticket_form.check_ticket(title, chimes_body)))
        h2_body = chimes_body.replace("### ", "## ")
        self.assertEqual(ticket_form.check_ticket(title, h2_body, issue_type="Feature"), [])

    def test_fixed_lines_missing_invalid_and_ascii_colon(self) -> None:
        cases = [
            ("missing-data", "改動說明\n- 權限：沒碰\n- 不做：不改舊票", "flow-data"),
            ("invalid-data", "改動說明\n- 資料流：不清楚\n- 權限：沒碰\n- 不做：不改舊票", "flow-data"),
            ("unchosen-data", "改動說明\n- 資料流：碰到／沒碰\n- 權限：沒碰\n- 不做：不改舊票", "flow-data"),
            ("missing-perm", "改動說明\n- 資料流：沒碰\n- 不做：不改舊票", "flow-permission"),
            ("invalid-perm", "改動說明\n- 資料流：沒碰\n- 權限：待確認\n- 不做：不改舊票", "flow-permission"),
            ("missing-nongoal", "改動說明\n- 資料流：沒碰\n- 權限：沒碰", "non-goal"),
            ("placeholder-nongoal", "改動說明\n- 資料流：沒碰\n- 權限：沒碰\n- 不做：待補", "non-goal"),
        ]
        for name, spec_text, expected_code in cases:
            with self.subTest(case=name):
                findings = ticket_form.check_ticket(VALID_TITLE, build_body({"規格說明": spec_text}), issue_type="Feature")
                self.assertIn(expected_code, [item.code for item in findings])
                self.assertTrue(ticket_form.has_errors(findings))

        ascii_spec = "改動說明\n資料流: 碰到(改內文)\n* 權限:沒碰\n+ 不做:不改前端"
        self.assertEqual(
            ticket_form.check_ticket(VALID_TITLE, build_body({"規格說明": ascii_spec}), issue_type="Feature"),
            [],
        )

    def test_criteria_zero_seven_and_eight_checkboxes(self) -> None:
        for bad_ac in ("純文字沒有方塊", "- [ ]\n- [x]   ", "```\n- [ ] 在程式碼區塊裡\n```\n說明文字"):
            with self.subTest(ac=bad_ac):
                findings = ticket_form.check_ticket(VALID_TITLE, build_body({"驗收標準": bad_ac}), issue_type="Feature")
                self.assertIn("no-criteria", [item.code for item in findings])
                self.assertTrue(ticket_form.has_errors(findings))

        seven = "\n".join(f"- [ ] 驗收條件第 {idx} 項" for idx in range(1, 8))
        self.assertEqual(
            ticket_form.check_ticket(VALID_TITLE, build_body({"驗收標準": seven}), issue_type="Feature"),
            [],
        )

        eight = "\n".join(f"- [ ] 驗收條件第 {idx} 項" for idx in range(1, 9))
        warn_findings = ticket_form.check_ticket(VALID_TITLE, build_body({"驗收標準": eight}), issue_type="Feature")
        self.assertEqual([(item.code, item.severity) for item in warn_findings], [("too-many-criteria", "warning")])
        self.assertFalse(ticket_form.has_errors(warn_findings))

    def test_windows_line_endings_and_60000_chars(self) -> None:
        crlf_body = build_body(header=True).replace("\n", "\r\n")
        self.assertEqual(ticket_form.check_ticket(VALID_TITLE, crlf_body, issue_type="Feature"), [])

        long_text = "長內文測試段落。" * 7600
        self.assertGreater(len(long_text), 60000)
        long_body = build_body({"背景與目的": long_text})
        self.assertEqual(ticket_form.check_ticket(VALID_TITLE, long_body, issue_type="Feature"), [])

    def test_title_with_no_sentence(self) -> None:
        for bad_title in ("", "   ", "RIV-076", "RIV-076 [BE]", "RIV-076 [BE]   ", "RIV-076 TEST:", "RIV-076 [FE] -", "換行\n標題"):
            with self.subTest(title=bad_title):
                findings = ticket_form.check_ticket(bad_title, build_body(), issue_type="Feature")
                self.assertTrue(any(item.section == "標題" and item.severity == "error" for item in findings), findings)

    def test_bug_details_error_vs_warning(self) -> None:
        body = build_body()
        for kwargs in ({"issue_type": "Bug"}, {"labels": ["kind:fix"]}):
            with self.subTest(kwargs=kwargs):
                findings = ticket_form.check_ticket(VALID_TITLE, body, **kwargs)
                self.assertEqual([(item.code, item.severity) for item in findings], [("bug-details", "error")])

        unknown_findings = ticket_form.check_ticket(VALID_TITLE, body)
        self.assertEqual([(item.code, item.severity) for item in unknown_findings], [("bug-details", "warning")])
        self.assertFalse(ticket_form.has_errors(unknown_findings))

        bug_bg = "使用者回報列表空白。\n- 重現步驟：開啟列表頁\n- 預期：顯示 10 筆資料\n- 實際：顯示 0 筆"
        self.assertEqual(
            ticket_form.check_ticket(VALID_TITLE, build_body({"背景與目的": bug_bg}), issue_type="Bug"),
            [],
        )

    def test_bug_fields_and_section_content_table(self) -> None:
        styles: tuple[tuple[str, str, bool], ...] = (
            ("label", "重現步驟：", True),
            ("list", "- 重現步驟：", True),
            ("bold", "**重現步驟**：", True),
            ("bold-inner-colon", "**重現步驟：**", True),
            ("heading", "#### 重現步驟", False),
            ("heading-h5", "##### 重現步驟", False),
            ("heading-h6", "###### 重現步驟", False),
        )
        rest_of_fields = "預期：顯示 10 筆\n實際：顯示 0 筆"
        cases: tuple[tuple[str, str, list[str]], ...] = (
            ("next-field-heading-missing", "{start}\n#### 預期\n顯示 10 筆\n#### 實際\n顯示 0 筆", ["重現步驟"]),
            ("next-field-heading-present", "{start}\n開啟列表頁\n#### 預期\n顯示 10 筆\n#### 實際\n顯示 0 筆", []),
            ("other-heading-missing", "{start}\n#### 備註\n不是步驟\n" + rest_of_fields, ["重現步驟"]),
            ("other-heading-present", "{start}\n開啟列表頁\n#### 備註\n補充\n" + rest_of_fields, []),
            ("blank-line-then-steps-present", "{start}\n\n1. Open the page\n" + rest_of_fields, []),
            ("blank-line-then-next-field-missing", "{start}\n\n" + rest_of_fields, ["重現步驟"]),
            ("code-fence-steps-present", "{start}\n```\n1. Open the page\n```\n" + rest_of_fields, []),
            ("empty-code-fence-missing", "{start}\n```\n```\n" + rest_of_fields, ["重現步驟"]),
            ("blank-code-fence-missing", "{start}\n```\n   \n```\n" + rest_of_fields, ["重現步驟"]),
            (
                "fenced-label-heading-does-not-start-field",
                "{start}\n```markdown\n#### 預期\n預期：假內容\n```\n實際：顯示 0 筆",
                ["預期"],
            ),
            (
                "fenced-label-heading-does-not-end-field",
                "{start}\n```markdown\n#### 備註\n預期：假內容\n```\n開啟列表頁\n" + rest_of_fields,
                [],
            ),
            ("numbered-dot-placeholder-missing", "{start}\n1. 待補\n" + rest_of_fields, ["重現步驟"]),
            ("numbered-paren-placeholder-missing", "{start}\n1) 待補\n" + rest_of_fields, ["重現步驟"]),
            ("numbered-dot-content-present", "{start}\n1. Open the page\n" + rest_of_fields, []),
            ("numbered-paren-content-present", "{start}\n1) Open the page\n" + rest_of_fields, []),
            ("html-comment-single-missing", "{start}\n<!-- 請補重現步驟 -->\n" + rest_of_fields, ["重現步驟"]),
            ("html-comment-multi-missing", "{start}\n<!--\n1. Open\n2. Click\n-->\n" + rest_of_fields, ["重現步驟"]),
            ("html-comment-then-content-present", "{start}\n<!-- hint -->\n開啟列表頁\n" + rest_of_fields, []),
            ("html-comment-inside-fence-present", "{start}\n```html\n<!-- example -->\n```\n" + rest_of_fields, []),
            ("duplicate-second-has-content", "{start}\n預期：顯示 10 筆\n{start}\n開啟列表頁\n實際：顯示 0 筆", []),
            ("duplicate-first-has-content", "{start}\n開啟列表頁\n預期：顯示 10 筆\n{start}\n實際：顯示 0 筆", []),
            ("duplicate-both-empty", "{start}\n預期：顯示 10 筆\n{start}\n實際：顯示 0 筆", ["重現步驟"]),
        )
        for style_name, start_token, is_label in styles:
            for case_name, template, expected_missing in cases:
                section_text = template.format(start=start_token)
                with self.subTest(style=style_name, case=case_name):
                    self.assertEqual(ticket_form.missing_bug_fields(section_text), expected_missing)
            if is_label:
                inline_cases: tuple[tuple[str, str, list[str]], ...] = (
                    ("inline-content", f"{start_token} 開啟列表頁\n{rest_of_fields}", []),
                    ("inline-numbered-placeholder", f"{start_token} 1. 待補\n{rest_of_fields}", ["重現步驟"]),
                    ("inline-comment-only", f"{start_token} <!-- hint -->\n{rest_of_fields}", ["重現步驟"]),
                    ("inline-comment-and-content", f"{start_token} <!-- hint --> 開啟列表頁\n{rest_of_fields}", []),
                )
                for case_name, section_text, expected_missing in inline_cases:
                    with self.subTest(style=style_name, case=case_name):
                        self.assertEqual(ticket_form.missing_bug_fields(section_text), expected_missing)

        section_cases: tuple[tuple[str, str, bool], ...] = (
            ("fence-with-content", "```text\n只有程式碼區塊的說明\n```", False),
            ("tilde-fence-with-content", "~~~\n只有波浪程式碼區塊\n~~~", False),
            ("empty-fence", "```text\n```", True),
            ("blank-fence", "```\n   \n```", True),
            ("single-line-comment", "<!-- only comment -->", True),
            ("multi-line-comment", "<!--\nline 1\nline 2\n-->", True),
            ("comment-plus-content", "<!-- hint -->\n有實質內容", False),
            ("comment-in-fence", "```html\n<!-- example -->\n```", False),
            ("numbered-dot-placeholder", "1. 待補", True),
            ("numbered-paren-placeholder", "1) 待補", True),
            ("numbered-dot-content", "1. 讓流程更快", False),
            ("numbered-paren-content", "1) 讓流程更快", False),
        )
        for case_name, content, expected_empty in section_cases:
            with self.subTest(section_case=case_name):
                self.assertEqual(ticket_form.is_placeholder_section(content), expected_empty)
                findings = ticket_form.check_ticket(VALID_TITLE, build_body({"目的分類": content}), issue_type="Feature")
                empty_codes = [item.code for item in findings if item.code == "section-empty"]
                self.assertEqual(bool(empty_codes), expected_empty)

        value_cases: tuple[tuple[str, bool], ...] = (
            ("1. 待補", True),
            ("1) 待補", True),
            ("2. ", True),
            ("2)", True),
            ("1. Open the page", False),
            ("1) Open the page", False),
            ("1.5", False),
            ("<!-- comment -->", True),
            ("<!--\ncomment\n-->", True),
            ("1. <!-- comment -->", True),
            ("<!-- comment --> 待補", True),
            ("<!-- comment --> Open the page", False),
        )
        for value, expected_placeholder in value_cases:
            with self.subTest(value=value):
                self.assertEqual(ticket_form.is_placeholder_value(value), expected_placeholder)

    def test_github_issue_template_matches_ticket_form(self) -> None:
        config_data = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/config.yml").read_text(encoding="utf-8"))
        self.assertIs(config_data.get("blank_issues_enabled"), False)

        form_data = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/ticket.yml").read_text(encoding="utf-8"))
        yaml_sections = [
            (entry["attributes"]["label"], bool((entry.get("validations") or {}).get("required", False)))
            for entry in form_data.get("body", [])
            if entry.get("type") != "markdown"
        ]
        code_sections = [(spec.label, spec.required) for spec in ticket_form.SECTIONS]
        self.assertEqual(yaml_sections, code_sections)

    def test_check_ticket_strict_ignores_fenced_flow_and_indented_headings(self) -> None:
        fenced_spec = (
            "改動說明\n"
            "```\n"
            "- 資料流：沒碰\n"
            "- 權限：沒碰\n"
            "```\n"
            "- 不做：不改前端\n"
        )
        findings = ticket_form.check_ticket(VALID_TITLE, build_body({"規格說明": fenced_spec}), issue_type="Feature")
        codes = [item.code for item in findings]
        self.assertIn("flow-data", codes)
        self.assertIn("flow-permission", codes)

        indented_body = build_body().replace("### 規格說明", "  ### 規格說明")
        indented_findings = ticket_form.check_ticket(VALID_TITLE, indented_body, issue_type="Feature")
        self.assertIn(("section-missing", "規格說明", "error"), [(item.code, item.section, item.severity) for item in indented_findings])

    def test_parse_rivendell_body_web_form_and_default_module(self) -> None:
        web_body = build_body(extra="### 相依性\n\n_No response_")
        zh, module, version, note = ticket_form.parse_rivendell_body(
            web_body, labels=["module:dev.tickets"], default_zh="網頁開票"
        )
        self.assertEqual((zh, module, version), ("網頁開票", "dev.tickets", "-"))
        self.assertEqual(note, web_body.strip())

        _, default_module, default_version, _ = ticket_form.parse_rivendell_body(web_body, labels=[], default_zh="無模組")
        self.assertEqual((default_module, default_version), (ticket_form.DEFAULT_MODULE, "-"))

        for bad_web in (
            "### 目的分類\n只有一段",
            build_body({"驗收標準": None}),
            build_body({"規格說明": "_No response_"}),
            build_body() + "\n\n### 規格說明\n重複段落\n",
        ):
            with self.subTest(bad_web=bad_web[:30]):
                with self.assertRaises(ValueError):
                    ticket_form.parse_rivendell_body(bad_web)

    def test_parse_rivendell_body_rejects_broken_old_header_with_sections(self) -> None:
        one_section = "### 目的分類\n讓使用者看得到狀態。\n"
        all_sections = build_body()
        broken_prefixes = [
            ("missing_zh", "module: dev.tickets\nversion: 1.2.3\n\n"),
            ("missing_module", "zh: 舊票\nversion: 1.2.3\n\n"),
            ("missing_version", "zh: 舊票\nmodule: dev.tickets\n\n"),
            ("wrong_order_module_first", "module: dev.tickets\nzh: 舊票\nversion: 1.2.3\n\n"),
            ("wrong_order_version_first", "version: 1.2.3\nzh: 舊票\nmodule: dev.tickets\n\n"),
            ("no_empty_line_after_header", "zh: 舊票\nmodule: dev.tickets\nversion: 1.2.3\n"),
        ]
        for suffix_name, suffix in (("one_section", one_section), ("all_sections", all_sections)):
            for case_name, prefix in broken_prefixes:
                with self.subTest(case=case_name, suffix=suffix_name):
                    with self.assertRaisesRegex(ValueError, "zh、module、version"):
                        ticket_form.parse_rivendell_body(prefix + suffix, labels=["module:dev.tickets"], default_zh="舊票")

    def test_looks_like_rivendell_header_only_checks_before_first_heading(self) -> None:
        web_with_version = build_body({"目的分類": "version: 2.0 is visible to users"})
        self.assertFalse(ticket_form.looks_like_rivendell_header(web_with_version))
        self.assertEqual(ticket_form.check_ticket(VALID_TITLE, web_with_version, issue_type="Feature"), [])
        zh, module, version, _ = ticket_form.parse_rivendell_body(
            web_with_version, labels=["module:dev.tickets"], default_zh="網頁票"
        )
        self.assertEqual((zh, module, version), ("網頁票", "dev.tickets", "-"))

        allowed_cases = [
            ("zh_in_first_section", build_body({"目的分類": "zh: 說明\n給使用者看"})),
            ("module_in_first_section", build_body({"目的分類": "module: core\n給使用者看"})),
            ("after_h1_heading", "# text\nversion: 2\n\n" + build_body()),
            ("fenced_header_before_heading", "```yaml\nzh: x\nmodule: x\nversion: 2\n```\n\n" + build_body()),
            ("indented_heading_before_sections", "  ### 目的分類\n縮排文字\n\n" + build_body()),
        ]
        for case_name, body in allowed_cases:
            with self.subTest(allowed=case_name):
                self.assertFalse(ticket_form.looks_like_rivendell_header(body))
                self.assertFalse(
                    ticket_form.has_errors(ticket_form.check_ticket(VALID_TITLE, body, issue_type="Feature"))
                )
                ticket_form.parse_rivendell_body(body, labels=["module:dev.tickets"], default_zh="網頁票")

        rejected_cases = [
            ("empty_line_before_wrong_header", "\nmodule: dev.tickets\nzh: 舊票\nversion: 1.2.3\n\n" + build_body()),
            ("empty_line_before_header", "\nzh: 舊票\nmodule: dev.tickets\nversion: 1.2.3\n\n" + build_body()),
            ("many_empty_lines_before_header", "\n\n\n\n\n\nversion: 2\n\n" + build_body()),
            ("text_before_header", "前置說明\nzh: 舊票\nmodule: dev.tickets\nversion: 1.2.3\n\n" + build_body()),
            ("fenced_heading_before_header", "```markdown\n### 目的分類\n```\nversion: 2\n\n" + build_body()),
            ("tilde_fenced_heading_before_header", "~~~\n# text\n~~~\nmodule: x\n\n" + build_body()),
        ]
        for case_name, body in rejected_cases:
            with self.subTest(rejected=case_name):
                self.assertTrue(ticket_form.looks_like_rivendell_header(body))
                self.assertTrue(
                    ticket_form.has_errors(ticket_form.check_ticket(VALID_TITLE, body, issue_type="Feature"))
                )
                with self.assertRaisesRegex(ValueError, "zh、module、version"):
                    ticket_form.parse_rivendell_body(body, labels=["module:dev.tickets"], default_zh="舊票")

    def test_comments_around_old_header(self) -> None:
        for line, body, note in commented_header_cases():
            with self.subTest(line=line):
                self.assertEqual(ticket_form.check_ticket(VALID_TITLE, body, issue_type="Feature"), [])
                self.assertTrue(ticket_form.looks_like_rivendell_header(body))
                self.assertEqual(ticket_form.strip_rivendell_header(body), note)
                self.assertEqual(ticket_form.parse_rivendell_body(body), ("票單格式檢查", "dev.tickets", "-", note))

    def test_check_ticket_and_parse_rivendell_body_agree_on_seeded_bodies(self) -> None:
        bodies = generate_agreement_bodies(seed=76006, count=800)
        self.assertGreaterEqual(len(bodies), 500)

        mismatches: list[str] = []
        accepted_count = 0
        rejected_count = 0

        for case_label, body in bodies:
            preamble_kind = case_label.split("_", 2)[2]
            findings = ticket_form.check_ticket(VALID_TITLE, body, issue_type="Feature")
            check_ok = not ticket_form.has_errors(findings)
            try:
                ticket_form.parse_rivendell_body(body, labels=["module:dev.tickets"], default_zh="測試")
                parse_ok = True
                parse_err = ""
            except ValueError as exc:
                parse_ok = False
                parse_err = str(exc)

            if check_ok:
                accepted_count += 1
            else:
                rejected_count += 1

            if check_ok and not parse_ok:
                mismatches.append(f"{case_label}: check accepted but parse failed ({parse_err})")
            if preamble_kind in BROKEN_PREAMBLE_KINDS and (check_ok or parse_ok):
                mismatches.append(
                    f"{case_label}: broken preamble expected reject (check_ok={check_ok}, parse_ok={parse_ok})"
                )

        self.assertEqual(mismatches, [], "\n".join(mismatches[:25]))
        self.assertGreaterEqual(accepted_count, 200)
        self.assertGreaterEqual(rejected_count, 100)

    def test_rivendell_title_re_matches_origin_main_with_same_groups(self) -> None:
        origin_main_title = re.compile(r"^(RIV-\d+) ([A-Z0-9-]+): (.+)$")
        cases = [
            ("RIV-001 OLD: Legacy note", ("RIV-001", "OLD", "Legacy note")),
            ("RIV-052 CHECK-2: Check issues", ("RIV-052", "CHECK-2", "Check issues")),
            ("RIV-1024 FIX: Large ticket id", ("RIV-1024", "FIX", "Large ticket id")),
            ("RIV-077 FIX:  Fix export", ("RIV-077", "FIX", " Fix export")),
            ("RIV-077 FIX:   Fix export", ("RIV-077", "FIX", "  Fix export")),
            ("RIV-077 FIX: \tFix export", ("RIV-077", "FIX", "\tFix export")),
            ("RIV-077 FIX:  \t Fix export", ("RIV-077", "FIX", " \t Fix export")),
            ("RIV-077 FIX: Fix export   ", ("RIV-077", "FIX", "Fix export   ")),
            ("RIV-077 FIX:  Fix export  ", ("RIV-077", "FIX", " Fix export  ")),
            ("RIV-077 FIX:  ", ("RIV-077", "FIX", " ")),
            ("RIV-077 FIX:   ", ("RIV-077", "FIX", "  ")),
            ("RIV-077 FIX: \t", ("RIV-077", "FIX", "\t")),
            ("RIV-077 FIX: line1\rline2", ("RIV-077", "FIX", "line1\rline2")),
            ("RIV-077 FIX: ", None),
            ("RIV-077 FIX:", None),
            ("RIV-077 FIX:Fix export", None),
            ("RIV-077 fix: Lowercase slug", None),
            ("RIV-077 FIX: line1\nline2", None),
            ("RIV-077 FIX: line1\n", None),
            ("RIV-076 [FE] Fix export", ("RIV-076", "[FE]", "Fix export")),
            ("RIV-076 [FE+BE] 開票前檢查統一票單格式", ("RIV-076", "[FE+BE]", "開票前檢查統一票單格式")),
            ("RIV-076 [FE]  Fix export", ("RIV-076", "[FE]", " Fix export")),
            ("RIV-076 [FE] \tFix export", ("RIV-076", "[FE]", "\tFix export")),
            ("RIV-076 [FE] Fix export   ", ("RIV-076", "[FE]", "Fix export   ")),
            ("RIV-076 [FE]   ", ("RIV-076", "[FE]", "  ")),
            ("RIV-076 [FE] ", None),
            ("RIV-076 [FE]: Fix export", None),
            ("RIV-076 [] Fix export", None),
            ("RIV-076 [FE]Fix export", None),
            ("ERP-076 [FE] Fix export", None),
        ]
        self.assertGreaterEqual(len(cases), 20)
        self.assertIs(tickets.TITLE, ticket_form.RIVENDELL_TITLE_RE)
        for title, expected_groups in cases:
            with self.subTest(title=title):
                main_match = origin_main_title.fullmatch(title)
                new_match = ticket_form.RIVENDELL_TITLE_RE.fullmatch(title)
                if main_match is not None:
                    self.assertIsNotNone(new_match)
                    self.assertEqual(new_match.groups(), main_match.groups())
                self.assertEqual(new_match.groups() if new_match else None, expected_groups)
                if expected_groups is not None:
                    self.assertEqual(
                        tickets.title_fields(title),
                        dict(zip(("id", "slug", "title"), expected_groups)),
                    )
                else:
                    with self.assertRaises(ValueError):
                        tickets.title_fields(title)

    def test_check_github_issue_shape_matrix(self) -> None:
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
        all_required = ("type", "issue_field_values", "stateReason", "closedAt", "url")

        def base_issue() -> dict:
            return {
                "number": 1,
                "title": "RIV-001 [BE] 檢查票單格式",
                "body": build_body(),
                "state": "open",
                "labels": [{"name": "module:dev.tickets"}],
                "type": {"name": "Feature"},
                "issue_field_values": [
                    {
                        "issue_field_name": "Priority",
                        "single_select_option": {"name": "Medium"},
                    }
                ],
                "stateReason": None,
                "closedAt": None,
                "url": "https://example.invalid/issues/1",
            }

        for state_text in ("open", "OPEN", "Open", "closed", "CLOSED", "Closed"):
            row = base_issue()
            row["state"] = state_text
            self.assertIs(ticket_form.check_github_issue(row, required_fields=all_required), row)

        for reason_text in (None, "", "COMPLETED", "completed", "NOT_PLANNED", "REOPENED", "DUPLICATE"):
            row = base_issue()
            row["stateReason"] = reason_text
            self.assertIs(ticket_form.check_github_issue(row, required_fields=all_required), row)

        row_with_closed_at = base_issue()
        row_with_closed_at["closedAt"] = "2026-12-23T20:00:00Z"
        self.assertIs(ticket_form.check_github_issue(row_with_closed_at, required_fields=all_required), row_with_closed_at)

        self.assertIsNone(ticket_form.check_github_issue({"pull_request": {}}, skip_pull_requests=True))
        for non_object in (None, 1, "text", [], True, "", "unknown"):
            with self.assertRaises(ticket_form.IssueShapeError):
                ticket_form.check_github_issue(non_object, required_fields=all_required, skip_pull_requests=True)

        expected_ok: dict[str, set[str]] = {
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
            "stateReason": {"null", "empty text"},
            "closedAt": {"null"},
            "url": {"text", "unknown text"},
        }

        def mutate(field_name: str, value: object) -> dict:
            row = base_issue()
            if field_name in ("number", "title", "body", "state", "labels", "type", "issue_field_values", "stateReason", "closedAt", "url"):
                if value is missing:
                    del row[field_name]
                else:
                    row[field_name] = value
            elif field_name == "labels[]":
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
            else:
                raise AssertionError(f"Unexpected field: {field_name}")
            return row

        for field_name, allowed_values in expected_ok.items():
            for value_name, value in matrix_values:
                if field_name.endswith("[]") and value is missing:
                    continue
                with self.subTest(field=field_name, value=value_name):
                    candidate = mutate(field_name, value)
                    if value_name in allowed_values:
                        self.assertIs(
                            ticket_form.check_github_issue(candidate, required_fields=all_required),
                            candidate,
                        )
                    else:
                        with self.assertRaises(ticket_form.IssueShapeError):
                            ticket_form.check_github_issue(candidate, required_fields=all_required)


class LinearParsingTests(unittest.TestCase):
    def test_heading_reading_matches_old_regex_on_random_lines(self) -> None:
        old_heading_re = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")

        def read_old(line: str) -> tuple[int, str] | None:
            match = old_heading_re.match(line)
            if not match:
                return None
            return len(match.group(1)), match.group(2).strip()

        explicit_cases = [
            "",
            "#",
            "# ",
            "#  ",
            "#\t",
            "#\t ",
            "# #",
            "#  #",
            "# ##",
            "# ##  ",
            "#text",
            "##text",
            "####### too deep",
            "### 驗收標準 (AC) ###  \t",
            "## Title\t###\t ",
            "# a#  #",
            "# a###",
            "# ###  #",
            "# \v #",
            " ### leading space",
            "# a\n",
            "# a\n\n",
            "# a\nb",
        ]
        for line in explicit_cases:
            with self.subTest(line=line):
                self.assertEqual(ticket_form.parse_heading(line), read_old(line))

        self.assertEqual(
            list(ticket_form.iter_headings("### Title ### \t\n## # ##\n## #text\n#text\n", min_level=1, max_level=6)),
            [(1, 3, "Title"), (2, 2, "#"), (3, 2, "#text")],
        )

        rng = random.Random(76007)
        alphabet = ["#", "#", "#", " ", " ", "\t", "a", "b", "驗", "收", "-", ":", "[", "]", "`", "\v", "\f", "\r"]
        differences: list[tuple[str, tuple[int, str] | None, tuple[int, str] | None]] = []
        for index in range(20_000):
            if index % 4 == 0:
                prefix = "#" * rng.randint(0, 8) + "".join(rng.choices([" ", "\t", ""], k=rng.randint(0, 4)))
                tail = "".join(rng.choices(alphabet, k=rng.randint(0, 12)))
                line = prefix + tail
            else:
                line = "".join(rng.choices(alphabet, k=rng.randint(0, 16)))
            expected = read_old(line)
            actual = ticket_form.parse_heading(line)
            if actual != expected:
                differences.append((line, expected, actual))
                if len(differences) >= 5:
                    break
        self.assertEqual(differences, [])

    def test_public_readers_finish_hostile_60k_inputs_within_one_second(self) -> None:
        hostile_len = 60_000
        payloads: dict[str, str] = {
            "spaces": " " * hostile_len,
            "tabs": "\t" * hostile_len,
            "hashes": "#" * hostile_len,
            "backticks": "`" * hostile_len,
            "tildes": "~" * hostile_len,
            "dashes": "-" * hostile_len,
            "brackets": "[" * hostile_len,
            "colons": ":" * hostile_len,
            "newlines": "\n" * hostile_len,
            "heading_spaces": "### a" + " " * (hostile_len - 6) + "b",
            "task_spaces": "- [ ]" + " " * (hostile_len - 5),
            "zh_spaces": "zh:" + " " * (hostile_len - 3),
            "module_spaces": "zh:\nmodule:" + " " * (hostile_len - 11),
            "version_spaces": "zh:\nmodule:a\nversion:" + " " * (hostile_len - 21),
            "bug_headings": "#### 預期\n" * (hostile_len // 8),
            "bug_labels": "預期：\n" * (hostile_len // 4),
            "alternating_comments": "<!----> " * (hostile_len // 8),
            "html_comment_opens": "<!--" * (hostile_len // 4),
            "fences": "```\n" * (hostile_len // 4),
        }
        for name, text in payloads.items():
            self.assertEqual(len(text), hostile_len, msg=name)

        issue_profiles = json.loads((ROOT / "data/issue-check.json").read_text(encoding="utf-8"))
        erp_profile = issue_profiles["Chimes-AI-Projects/Chimes-ERP"]
        riv_profile = issue_profiles["manibari/rivendell"]
        ready_profile = {
            "mode": "block",
            "limit": 15,
            "waiting_label": "status:review",
            "criteria_heading": "驗收標準",
            "require_flow_answer": True,
        }

        def ignore_value_error(func, *args, **kwargs):
            try:
                return func(*args, **kwargs)
            except ValueError:
                return None

        def call_readers(text: str) -> list[tuple[str, object]]:
            sectioned = (
                "### 目的分類\n說明\n"
                f"### 背景與目的\n{text}\n"
                f"### 規格說明\n{text}\n"
                f"### 驗收標準\n{text}"
            )
            issue_obj = {
                "number": 1,
                "title": text,
                "body": text,
                "state": "open",
                "labels": [],
                "type": None,
                "issue_field_values": [],
            }
            ready_issue = {
                "number": 1,
                "title": "RIV-1 " + text,
                "body": text,
                "state": "open",
                "labels": [],
            }
            snapshot_row = {
                "id": "RIV-1",
                "slug": "TEST",
                "title": text,
                "status": "open",
                "zh": text,
                "module": "core",
                "version": "-",
                "note": text,
            }
            return [
                ("ticket_form.parse_heading", lambda: ticket_form.parse_heading(text)),
                ("ticket_form.normalize_newlines", lambda: ticket_form.normalize_newlines(text)),
                ("ticket_form.looks_like_rivendell_header", lambda: ticket_form.looks_like_rivendell_header(text)),
                ("ticket_form.parse_rivendell_body", lambda: ignore_value_error(ticket_form.parse_rivendell_body, text)),
                ("ticket_form.strip_rivendell_header", lambda: ticket_form.strip_rivendell_header(text)),
                ("ticket_form.iter_non_code_lines", lambda: list(ticket_form.iter_non_code_lines(text))),
                ("ticket_form.iter_headings", lambda: list(ticket_form.iter_headings(text))),
                ("ticket_form.match_section_spec", lambda: ticket_form.match_section_spec(text)),
                (
                    "ticket_form.missing_section_headings",
                    lambda: ticket_form.missing_section_headings(text, ("目的分類", "背景與目的", "規格說明", "驗收標準")),
                ),
                ("ticket_form.has_form_sections", lambda: ticket_form.has_form_sections(text)),
                ("ticket_form.parse_sections", lambda: ticket_form.parse_sections(text)),
                ("ticket_form.is_placeholder_value", lambda: ticket_form.is_placeholder_value(text)),
                ("ticket_form.is_placeholder_section", lambda: ticket_form.is_placeholder_section(text)),
                ("ticket_form.has_flow_answer", lambda: ticket_form.has_flow_answer(text, "資料流")),
                ("ticket_form.missing_flow_answers", lambda: ticket_form.missing_flow_answers(text)),
                ("ticket_form.has_non_goal", lambda: ticket_form.has_non_goal(text)),
                ("ticket_form.has_criteria", lambda: ticket_form.has_criteria("### 驗收標準\n" + text)),
                ("ticket_form.count_criteria", lambda: ticket_form.count_criteria("### 驗收標準\n" + text)),
                ("ticket_form.check_title", lambda: ticket_form.check_title(text)),
                ("ticket_form.missing_bug_fields", lambda: ticket_form.missing_bug_fields(text)),
                ("ticket_form.check_ticket", lambda: ticket_form.check_ticket(text, text, kind="bug")),
                ("ticket_form.check_ticket_sections", lambda: ticket_form.check_ticket(text, sectioned, kind="bug")),
                ("ticket_form.check_github_issue", lambda: ticket_form.check_github_issue(issue_obj)),
                ("tickets.title_fields", lambda: ignore_value_error(tickets.title_fields, text)),
                ("tickets.parse_body", lambda: ignore_value_error(tickets.parse_body, text)),
                ("tickets.criteria_count", lambda: tickets.criteria_count("### 驗收標準\n" + text)),
                ("tickets.snapshot_line", lambda: tickets.snapshot_line(snapshot_row)),
                ("tickets_check.check_issues", lambda: tickets_check.check_issues("manibari/rivendell", [issue_obj])),
                ("issue_check.title_matches_riv", lambda: issue_check.title_matches(text, "ticket_form.RIVENDELL_TITLE_RE")),
                ("issue_check.title_matches_erp", lambda: issue_check.title_matches(text, erp_profile["title_pattern"])),
                ("issue_check.gaps_erp", lambda: list(issue_check.gaps(issue_obj, erp_profile))),
                ("issue_check.gaps_riv", lambda: list(issue_check.gaps(issue_obj, riv_profile))),
                ("ready_check.find_ticket_issue", lambda: ready_check.find_ticket_issue("RIV-1", [issue_obj])),
                (
                    "ready_check.evaluate",
                    lambda: ready_check.evaluate("RIV-1", "manibari/rivendell", ready_profile, [ready_issue], "feature"),
                ),
                ("ready_check.has_criteria", lambda: ready_check.has_criteria("### 驗收標準\n" + text)),
                ("ready_check.has_flow_answer", lambda: ready_check.has_flow_answer(text, "資料流")),
                ("ready_check.missing_flow_answers", lambda: ready_check.missing_flow_answers(text)),
            ]

        for payload_name, text in payloads.items():
            for reader_name, action in call_readers(text):
                started = time.perf_counter()
                action()
                elapsed = time.perf_counter() - started
                self.assertLessEqual(
                    elapsed,
                    1.0,
                    msg=f"{reader_name} took {elapsed:.3f}s on {payload_name}",
                )


if __name__ == "__main__":
    unittest.main()
