"""Unified ticket form definition and validator (pure, no network or file I/O)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
import re


@dataclass(frozen=True)
class SectionSpec:
    key: str
    label: str
    required: bool


class FormRejected(Exception):
    pass


class IssueShapeError(ValueError):
    """GitHub issue payload does not match the expected shape."""


ISSUE_STATES: frozenset[str] = frozenset({"open", "closed"})
ISSUE_STATE_REASONS: frozenset[str] = frozenset({"", "completed", "not_planned", "reopened", "duplicate"})


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_iso_datetime(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def check_github_issue(
    issue: object,
    *,
    required_fields: Iterable[str] = (),
    skip_pull_requests: bool = False,
) -> dict | None:
    """Validate one GitHub issue dict before any filter or rule reads it."""
    if not isinstance(issue, dict):
        raise IssueShapeError("票單項目不是物件")
    if skip_pull_requests and "pull_request" in issue:
        return None

    number = issue.get("number")
    if "number" not in issue or not _is_positive_int(number):
        raise IssueShapeError("票單缺少有效的 number 欄位")
    prefix = f"#{number} "

    if "title" not in issue or not isinstance(issue["title"], str):
        raise IssueShapeError(f"{prefix}票單缺少有效的 title 欄位")

    if "body" not in issue or (issue["body"] is not None and not isinstance(issue["body"], str)):
        raise IssueShapeError(f"{prefix}票單的 body 欄位格式不正確")

    state = issue.get("state")
    if "state" not in issue or not isinstance(state, str) or state.lower() not in ISSUE_STATES:
        raise IssueShapeError(f"{prefix}票單的 state 欄位不是 open 或 closed")

    labels = issue.get("labels")
    if "labels" not in issue or not isinstance(labels, list):
        raise IssueShapeError(f"{prefix}票單的 labels 欄位不是清單")
    for entry in labels:
        if not isinstance(entry, dict) or "name" not in entry or not _is_nonempty_str(entry["name"]):
            raise IssueShapeError(f"{prefix}票單的 labels 項目格式不正確")

    required = set(required_fields)

    if "type" in required and "type" not in issue:
        raise IssueShapeError(f"{prefix}票單缺少 type 欄位")
    if "type" in issue:
        raw_type = issue["type"]
        if raw_type is not None and (
            not isinstance(raw_type, dict) or "name" not in raw_type or not _is_nonempty_str(raw_type["name"])
        ):
            raise IssueShapeError(f"{prefix}票單的 type 欄位格式不正確")

    if "issue_field_values" in required and "issue_field_values" not in issue:
        raise IssueShapeError(f"{prefix}票單缺少 issue_field_values 欄位")
    if "issue_field_values" in issue:
        raw_fields = issue["issue_field_values"]
        if not isinstance(raw_fields, list):
            raise IssueShapeError(f"{prefix}票單的 issue_field_values 欄位不是清單")
        for entry in raw_fields:
            if (
                not isinstance(entry, dict)
                or "issue_field_name" not in entry
                or not _is_nonempty_str(entry["issue_field_name"])
            ):
                raise IssueShapeError(f"{prefix}票單的 issue_field_values 項目格式不正確")
            if "single_select_option" in entry and entry["single_select_option"] is not None:
                option = entry["single_select_option"]
                if not isinstance(option, dict) or "name" not in option or not _is_nonempty_str(option["name"]):
                    raise IssueShapeError(f"{prefix}票單的 single_select_option 欄位格式不正確")

    if "stateReason" in required and "stateReason" not in issue:
        raise IssueShapeError(f"{prefix}票單缺少 stateReason 欄位")
    if "stateReason" in issue:
        reason = issue["stateReason"]
        if reason is not None and (not isinstance(reason, str) or reason.lower() not in ISSUE_STATE_REASONS):
            raise IssueShapeError(f"{prefix}票單的 stateReason 欄位格式不正確")

    if "closedAt" in required and "closedAt" not in issue:
        raise IssueShapeError(f"{prefix}票單缺少 closedAt 欄位")
    if "closedAt" in issue:
        closed_at = issue["closedAt"]
        if closed_at is not None and not _is_iso_datetime(closed_at):
            raise IssueShapeError(f"{prefix}票單的 closedAt 欄位格式不正確")

    if "url" in required and "url" not in issue:
        raise IssueShapeError(f"{prefix}票單缺少 url 欄位")
    if "url" in issue and not _is_nonempty_str(issue["url"]):
        raise IssueShapeError(f"{prefix}票單的 url 欄位格式不正確")

    return issue


@dataclass(frozen=True)
class Finding:
    code: str
    section: str
    message: str
    severity: str = "error"

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "severity": self.severity, "section": self.section, "message": self.message}

@dataclass(frozen=True)
class ParsedSection:
    spec: SectionSpec
    heading: str
    level: int
    line_no: int
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec("目的分類", "目的分類", True),
    SectionSpec("背景與目的", "背景與目的", True),
    SectionSpec("規格說明", "規格說明", True),
    SectionSpec("相依性", "相依性", False),
    SectionSpec("驗收標準", "驗收標準 (AC)", True),
)
SECTION_ORDER: dict[str, int] = {spec.key: idx for idx, spec in enumerate(SECTIONS)}
FLOW_KEYS: tuple[str, str] = ("資料流", "權限")
FIXED_LINES: tuple[str, str, str] = ("資料流", "權限", "不做")
BUG_FIELDS: tuple[str, str, str] = ("重現步驟", "預期", "實際")
MAX_CRITERIA = 7
DEFAULT_MODULE = "-"
RIVENDELL_HEADER_KEYS: tuple[str, str, str] = ("zh", "module", "version")
RIVENDELL_TITLE_RE = re.compile(r"^(RIV-\d+) ([A-Z0-9-]+(?=: )|\[[^\]]+\](?= )):? (.+)$")
RIVENDELL_NUMBER_RE = re.compile(r"^RIV-(\d+)")
RIVENDELL_TEMPLATE_TITLE = "<ID> [<區域>] <一句話說明完成後的改變>"
RIVENDELL_TITLE_ERROR = "標題格式應為 RIV-票號 SLUG: 說明或 RIV-票號 [AREA] 說明"
RIVENDELL_HEADER_LINE_RE = re.compile(r"^(?:zh|module|version):")
RIVENDELL_HEADER_ERROR = "格式錯誤，zh、module、version 要依序放在最前面三行，正文前要空一行"

FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
HEADING_PREFIX_RE = re.compile(r"^(#{1,6})([ \t]+)")
LEGACY_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+")
LEGACY_TASK_BOX_RE = re.compile(r"^[ \t]*-[ \t]+\[[ xX]\][ \t]+\S")
TASK_BOX_TEXT_RE = re.compile(r"^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])[ \t]+\[[ xX]\][ \t]+(\S.*)$")
TASK_BOX_ANY_RE = re.compile(r"^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])[ \t]+\[[ xX]\](?:[ \t]|$)")
LIST_MARK_RE = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+[.)])(?:[ \t]+|$))?")
# Only the scanner may insert this boundary. Drop it when reading values.
_COMMENT = "\ue000"


def _content(text: str) -> str:
    return text.replace(_COMMENT, "")


_BUG_FIELD_ALT = "|".join(re.escape(field) for field in BUG_FIELDS)
BUG_LABEL_RE = re.compile(
    rf"^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(?:\*\*)?({_BUG_FIELD_ALT})[^\n：:*{_COMMENT}]{{0,6}}(?:\*\*)?[：:](?:\*\*)?[ \t]*"
)
TITLE_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+(?=$|\s)")
TITLE_AREA_RE = re.compile(r"^\[[^\]]+\](?=$|\s)")
TITLE_SLUG_RE = re.compile(r"^[A-Z0-9-]+:")

SAMPLE_PROMPTS: dict[str, tuple[str, ...]] = {
    "目的分類": ("（一句話說明誰從這張票得到什麼）",),
    "背景與目的": ("（引用原話；若是錯誤修復，請補上重現步驟、預期、實際）",),
    "規格說明": ("（說明要改什麼）", "- 資料流：碰到／沒碰（說明）", "- 權限：碰到／沒碰（說明）", "- 不做：待補"),
    "驗收標準": ("- [ ] 待補",),
    "相依性": ("（有相依時才填理由；相依連結請用 GitHub blocked by）",),
}
ALL_SAMPLE_LINES: frozenset[str] = frozenset(line.strip() for lines in SAMPLE_PROMPTS.values() for line in lines)
PLACEHOLDER_TOKENS: frozenset[str] = frozenset({"_no response_", "no response", "n/a", "na", "tbd", "todo", "待補", "待補充", "...", "…", "-"})


def normalize_newlines(text: str | None) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def empty_form() -> str:
    return "\n\n".join(f"### {spec.label}\n" + "\n".join(SAMPLE_PROMPTS[spec.key]) for spec in SECTIONS) + "\n"


@dataclass(frozen=True)
class _TicketParts:
    header: tuple[str, str, str] | None
    body: str
    malformed: bool = False
    in_comment: bool = False


def _split_rivendell_body(text: str | None) -> _TicketParts:
    normalized = normalize_newlines(text)
    lines = normalized.rstrip("\n").split("\n", 4)
    # Read visible header fields but keep the author's note intact.
    visible = []
    in_comment = False
    for line in lines[:4]:
        value, in_comment = _visible_line(_content(line), in_comment)
        visible.append(value)
    if len(visible) >= 3:
        zh, module, version = visible[:3]
        if (zh.startswith("zh:") and module.startswith("module:") and _content(module[7:])
                and version.startswith("version:") and _content(version[8:])
                and (len(visible) == 3 or not _content(visible[3]))):
            zh, module, version = map(_content, visible[:3])
            header = (zh[3:].lstrip(" "), module[7:].lstrip(" ") or " ", version[8:].lstrip(" ") or " ")
            return _TicketParts(header, lines[4] if len(lines) == 5 else "", in_comment=in_comment)

    for kind, line in _iter_section_tokens(normalized):
        if kind in ("code", "fence"):
            continue
        if parse_heading(line) is not None:
            break
        if RIVENDELL_HEADER_LINE_RE.match(line):
            return _TicketParts(None, normalized, malformed=True)
    return _TicketParts(None, normalized)


def parse_heading(line: str) -> tuple[int, str] | None:
    if "\n" in line:
        if line.endswith("\n") and "\n" not in line[:-1]:
            line = line[:-1]
        else:
            return None
    match = HEADING_PREFIX_RE.match(line)
    if not match:
        return None
    level = len(match.group(1))
    rest = line[match.end() :]
    if not rest:
        return (level, "") if len(match.group(2)) >= 2 else None
    trimmed = rest.rstrip(" \t").rstrip("#")
    title = trimmed.rstrip(" \t") if trimmed else rest[:1]
    return level, title.strip()


def looks_like_rivendell_header(text: str | None) -> bool:
    parts = _split_rivendell_body(text)
    return parts.header is not None or parts.malformed


def module_from_labels(labels: Iterable[str]) -> str:
    for item in labels:
        if isinstance(item, str) and item.startswith("module:"):
            value = item.split(":", 1)[1]
            if value:
                return value
    return DEFAULT_MODULE


def parse_rivendell_body(
    text: str | None, *, labels: Iterable[str] = (), default_zh: str = ""
) -> tuple[str, str, str, str | None]:
    parts = _split_rivendell_body(text)
    if parts.header is not None:
        return (*parts.header, parts.body or None)
    normalized = parts.body
    if parts.malformed:
        raise ValueError(RIVENDELL_HEADER_ERROR)
    if not has_form_sections(normalized):
        raise ValueError(RIVENDELL_HEADER_ERROR)
    struct_findings, _ = _check_section_structure(parse_sections(normalized))
    errors = [item for item in struct_findings if item.severity == "error"]
    if errors:
        raise ValueError("；".join(item.message for item in errors))
    return default_zh, module_from_labels(labels), "-", normalized.strip()


def strip_rivendell_header(text: str | None) -> str:
    return _split_rivendell_body(text).body


def _visible_line(line: str, in_comment: bool) -> tuple[str, bool]:
    if in_comment:
        end = line.find("-->")
        if end < 0:
            return "", True
        line = _COMMENT + line[end + 3:]
    if "<!--" not in line:
        return line, False

    # A backtick run opens inline code only if a matching run follows.
    # Index the last run of each size to avoid searching the suffix repeatedly.
    last = {len(m[0]): m.start() for m in re.finditer(r"`+", line)}
    parts: list[str] = []
    start = 0
    inline = 0
    for token in re.finditer(r"`+|<!--", line):
        if token.start() < start:
            continue
        marker = token[0]
        if marker.startswith("`"):
            size = len(marker)
            if inline == size:
                inline = 0
            elif not inline and last[size] > token.start():
                inline = size
        elif not inline and marker == "<!--":
            parts.append(line[start:token.start()])
            parts.append(_COMMENT)
            end = line.find("-->", token.end())
            if end < 0:
                return "".join(parts), True
            start = end + 3
    parts.append(line[start:])
    return "".join(parts), False


_LIST = re.compile(r"(?:[-*+]|[0-9]{1,9}[.)])(?= |$)")
_RULE = re.compile(r"(?:-(?: *-){2,}|\*(?: *\*){2,}|_(?: *_){2,}) *$")
_SETEXT = re.compile(r"(?:=+|-+) *$")


# CommonMark HTML blocks 1-5 have explicit terminators. Types 6 and 7
# consume nonblank lines, even after a closing tag.
_RAW_TAG = r"(?:pre|script|style|textarea)"
_RAW_END = re.compile(r"</" + _RAW_TAG + ">", re.I | re.ASCII)
_HTML_STARTS = (
    (re.compile("<" + _RAW_TAG + r"(?=\s|>|$)", re.I | re.ASCII), _RAW_END),
    (re.compile("<!--"), re.compile("-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile("<![A-Za-z]"), re.compile(">")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
)
_BLANK = re.compile("^$")
_BLOCK_TAG = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|"
    r"dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
    r"h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|"
    r"ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|"
    r"title|tr|track|ul)(?=\s|/?>|$)", re.I | re.ASCII,
)
_TAG_NAME = r"[A-Za-z][A-Za-z0-9-]*"
_ATTRIBUTE = r""" +[A-Za-z_:][A-Za-z0-9:._-]*(?: *= *(?:[^"'=<>`\x00-\x20]+|'[^']*'|"[^"]*"))?"""
_COMPLETE_TAG = re.compile(r"(?:</" + _TAG_NAME + r" *>|<" + _TAG_NAME + "(?:" + _ATTRIBUTE + r")* */?>) *$")


def _html_end(body: str, paragraph: bool) -> re.Pattern | None:
    if body.startswith("<"):
        for start, end in _HTML_STARTS:
            if start.match(body):
                return end
        if _BLOCK_TAG.match(body) or (not paragraph and _COMPLETE_TAG.fullmatch(body)):
            return _BLANK
    return None


def _markdown_lines(text: str) -> Iterator[tuple[str, str]]:
    """Track block indentation relative to the current list item."""
    margins = [0]
    fence = quote_fence = ""
    comment = paragraph = quoted_text = False
    quote_indented = False
    html = None
    inline_end = ""
    table = previous_pipe = False
    for raw in normalize_newlines(text).split("\n"):
        # Ordinary prose at the root cannot open a block. Avoid running
        # every block matcher on each field of a long form.
        if (len(margins) == 1 and not (html or fence or comment or quoted_text or inline_end or table)
                and raw and raw[0].isalpha() and "<!--" not in raw):
            paragraph = True
            previous_pipe = "|" in raw
            quote_fence = ""
            yield "text", raw
            continue
        expanded = raw.expandtabs(4)
        body = expanded.lstrip(" ")
        indent = len(expanded) - len(body)
        # Unmarked text may still belong to the preceding quote.
        in_paragraph = paragraph or (quoted_text and not quote_indented)
        plain = ((quoted_text or indent < margins[-1]) and body and not _html_end(body, in_paragraph)
                 and not _RULE.fullmatch(body) and not FENCE_RE.match(body)
                 and not body.startswith((">", "<!--")) and not re.match(r"^#{1,6}(?: |$)", body))
        deep_quote = quoted_text and body and indent >= margins[-1] + 4
        if (deep_quote and not body.startswith(">")) or (quoted_text and plain and not _LIST.match(body)):
            quote_indented = quote_indented or deep_quote
            yield "literal", _visible_line(raw, False)[0]
            continue
        quote_indented = False
        quoted_text = False
        if not paragraph or not body:
            inline_end = ""
        if body and indent < margins[-1]:
            # Plain continuation lines do not close the enclosing item.
            if paragraph and plain and ((indent >= 4 and len(margins) == 2) or not _LIST.match(body)):
                yield "continuation", _visible_line(raw, False)[0]
                continue
            paragraph = False
            while margins[-1] > indent:
                margins.pop()
                fence = ""
                html = None
                comment = table = False
        offset = indent - margins[-1]
        if not body.startswith(">"):
            quote_fence = ""
        if fence:
            if offset < 4 and body.startswith(fence) and not body.rstrip(" ").strip(fence[0]):
                fence = ""
                yield "fence", raw
            else:
                yield "code", raw
            continue
        if html and (body or html is not _BLANK):
            if html.search(body):
                html = None
            yield "literal", raw
            continue
        html = None
        if comment:
            line, comment = _visible_line(raw, True)
            yield "literal", line
            continue
        if not body:
            paragraph = table = False
            yield "text", raw
            continue
        if offset >= 4 and not deep_quote:
            table = False
            yield ("continuation", _visible_line(raw, False)[0]) if paragraph else ("code", raw)
            continue

        # A list marker sets the column for its child blocks.
        marker = _LIST.match(body)
        if paragraph and marker and marker[0][0].isdigit() and int(marker[0][:-1]) != 1:
            yield "continuation", _visible_line(raw, False)[0]
            continue
        pos = indent
        while item := _LIST.match(expanded, pos):
            if pos == indent and _RULE.fullmatch(expanded, pos):
                break
            pos = item.end()
            while pos < len(expanded) and expanded[pos] == " ":
                pos += 1
            padding = pos - item.end()
            margins.append(item.end() + (padding if 1 <= padding <= 4 else 1))
            inline_end = ""
            paragraph = table = False
            if padding > 4:
                break
        body = expanded[pos:]
        if pos - margins[-1] >= 4 and not deep_quote:
            yield "code", raw
            continue
        match = FENCE_RE.match(body)
        if match and not (match[1][0] == "`" and "`" in body[match.end():]):
            fence = match[1]
            paragraph = table = False
            yield "fence", raw
            continue
        if body.startswith(">"):
            paragraph = table = False
            quoted = body[1:].lstrip(" ")
            if quote_fence:
                if quoted.startswith(quote_fence) and not quoted.rstrip().strip(quote_fence[0]):
                    quote_fence = ""
                    yield "fence", raw
                else:
                    yield "code", raw
            elif marker := FENCE_RE.match(quoted):
                quote_fence = marker[1]
                yield "fence", raw
            else:
                quoted_text = bool(quoted) and not deep_quote
                yield "literal", raw
            continue
        # A definition can span a label, a destination and a quoted title.
        if not paragraph and body.startswith("[") and re.match(r"\[[^\[\]]+\]:", body):
            rest = body.partition("]:")[2].strip()
            tail = rest.split(maxsplit=1)
            if not rest:
                inline_end = "\n"
            elif len(tail) == 2 and tail[1][0] in "\"'(":
                closer = ")" if tail[1][0] == "(" else tail[1][0]
                if closer not in tail[1][1:]:
                    inline_end = closer
            paragraph = bool(inline_end)
            yield "literal", raw
            continue
        if not paragraph and body.startswith("[") and re.fullmatch(r"\[[^\[\]]*", body):
            inline_end = "]"
        if body.startswith("<") and re.match(r"<[A-Za-z][A-Za-z0-9-]* [^>]*$", body):
            inline_end = ">"
        end = _html_end(body, paragraph)
        if end and not body.startswith("<!--"):
            paragraph = table = False
            html = None if end.search(body) else end
            yield "literal", raw
            continue
        line, comment = _visible_line(raw, False)
        if body.startswith("<!--"):
            paragraph = table = False
            # Preserve the form's inline annotations attached to a field.
            # Standalone comments and multiline closing lines stay literal.
            attached = re.match(r"\S", body.partition("-->")[2])
            yield ("text" if attached and not comment else "literal"), line
            continue
        if re.match(r"^#{1,6}(?: |$)", body):
            paragraph = table = False
        elif paragraph and _SETEXT.fullmatch(body):
            paragraph = False
            yield "underline", raw
            continue
        elif _RULE.fullmatch(body):
            paragraph = table = False
            yield "rule", raw
            continue
        elif paragraph and previous_pipe and "|" in body and all(
            re.fullmatch(r" *:?-+:? *", cell) for cell in body.rstrip().strip("|").split("|")
        ):
            table, paragraph = True, False
            yield "rule", raw
            continue
        else:
            paragraph = bool(body) and not table
        previous_pipe = "|" in body
        if inline_end and paragraph:
            if inline_end in body or inline_end == "\n":
                inline_end = ""
                paragraph = False
            yield "literal", line
        else:
            yield "text", line


def _iter_lines_with_code_flag(
    text: str, *, distinguish_fences: bool = False
) -> Iterator[tuple[int, str, bool | str]]:
    """A setext underline can turn a pending task paragraph into a heading."""
    rows = list(_markdown_lines(_content(text)))
    pending = None
    for i, (kind, line) in enumerate(rows):
        if kind == "continuation":
            rows[i] = ("literal" if TASK_BOX_ANY_RE.match(line) else "text", line)
            continue
        # Require plain text when markup could consume the whole label.
        if kind == "text" and "[" in line and (box := TASK_BOX_TEXT_RE.match(line)):
            label = _content(box[1]).strip()
            if not label or label.startswith(("<", "`", "![", "[![", "[]")):
                rows[i] = ("literal", line)
        if kind == "underline" and pending is not None:
            rows[pending] = ("literal", rows[pending][1])
        if kind != "text" or not line.strip() or _LIST.match(line.lstrip()) or line.startswith("#") and parse_heading(line):
            pending = i if kind == "text" and TASK_BOX_ANY_RE.match(line) else None
    for number, (kind, line) in enumerate(rows, 1):
        if kind in ("rule", "underline"):
            line = ""
        yield number, line, kind if distinguish_fences else kind in ("code", "fence")


def _iter_section_tokens(text: str) -> Iterator[tuple[str, str]]:
    for _, line, kind in _iter_lines_with_code_flag(text, distinguish_fences=True):
        yield kind, line


def iter_non_code_lines(text: str) -> Iterator[tuple[int, str]]:
    for line_no, line, in_code in _iter_lines_with_code_flag(text):
        if not in_code:
            yield line_no, _content(line)


def _marked_headings(text: str, *, min_level: int = 2, max_level: int = 3) -> Iterator[tuple[int, int, str]]:
    for line_no, line, kind in _iter_lines_with_code_flag(text, distinguish_fences=True):
        if kind != "text":
            continue
        heading = parse_heading(line)
        if heading is not None and min_level <= heading[0] <= max_level:
            yield line_no, heading[0], heading[1]


def iter_headings(text: str, *, min_level: int = 2, max_level: int = 3) -> Iterator[tuple[int, int, str]]:
    for number, level, title in _marked_headings(text, min_level=min_level, max_level=max_level):
        yield number, level, _content(title)


def match_section_spec(heading_title: str) -> SectionSpec | None:
    return next((spec for spec in SECTIONS if heading_title.startswith(spec.key)), None)


def missing_section_headings(text: str, required: Iterable[str]) -> list[str]:
    headings = [title for _, _, title in _marked_headings(text, min_level=2, max_level=3)]
    return [sec for sec in required if not any(title.startswith(sec) for title in headings)]


def has_form_sections(text: str) -> bool:
    return any(match_section_spec(title) is not None for _, _, title in _marked_headings(text))


def parse_sections(text: str) -> list[ParsedSection]:
    sections: list[ParsedSection] = []
    cur_spec: SectionSpec | None = None
    cur_heading, cur_level, cur_line = "", 0, 0
    cur_lines: list[str] = []

    def flush() -> None:
        nonlocal cur_spec, cur_lines
        if cur_spec is not None:
            sections.append(ParsedSection(cur_spec, cur_heading, cur_level, cur_line, tuple(cur_lines)))
            cur_spec, cur_lines = None, []

    source = normalize_newlines(text).split("\n")
    for line_no, line, kind in _iter_lines_with_code_flag(text, distinguish_fences=True):
        if kind == "text" and (heading := parse_heading(line)) is not None:
            level, title = heading
            spec = match_section_spec(title) if 2 <= level <= 3 else None
            if spec is not None:
                flush()
                cur_spec, cur_heading, cur_level, cur_line = spec, _content(title), level, line_no
                continue
            if cur_spec is not None and level <= cur_level:
                flush()
                continue
        if cur_spec is not None:
            cur_lines.append(source[line_no - 1])
    flush()
    return sections


def is_placeholder_value(value: str) -> bool:
    raw = _content("\n".join(line for _, line, _ in _iter_lines_with_code_flag(value))).strip()
    if not raw or raw in ALL_SAMPLE_LINES:
        return True
    cleaned = LIST_MARK_RE.sub("", raw).strip().strip("（）()「」『』[]*` ").lower()
    return not cleaned or cleaned in PLACEHOLDER_TOKENS


def _text_line_has_content(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped in ALL_SAMPLE_LINES or is_placeholder_value(stripped):
        return False
    box_match = TASK_BOX_TEXT_RE.match(stripped)
    if box_match and is_placeholder_value(box_match.group(1)):
        return False
    return True


def _tokens_have_content(tokens: Iterable[tuple[str, str]]) -> bool:
    for kind, line in tokens:
        if kind == "code":
            if line.strip():
                return True
        elif kind in ("text", "literal") and _text_line_has_content(line):
            return True
    return False


def is_placeholder_section(text: str) -> bool:
    return not _tokens_have_content(_iter_section_tokens(text))


def _match_flow_answer(lines: Iterable[str], key: str) -> bool:
    line_re = re.compile(rf"^[ \t]*(?:[-*+][ \t]+)?{re.escape(key)}[：:][ \t]*(碰到|沒碰)(.*)$")
    for line in lines:
        match = line_re.match(line)
        if not match:
            continue
        answer, rest = match.group(1), match.group(2)
        other = "沒碰" if answer == "碰到" else "碰到"
        if not re.match(rf"^[ \t]*(?:/|／|\||或)[ \t]*{other}", rest):
            return True
    return False


# ChimesERP ready_check relies on has_flow_answer and has_criteria reading raw lines, including comments and fences.
def has_flow_answer(text: str, key: str) -> bool:
    return _match_flow_answer(normalize_newlines(text).splitlines(), key)


def missing_flow_answers(text: str) -> list[str]:
    return [key for key in FLOW_KEYS if not has_flow_answer(text, key)]


def has_non_goal(text: str) -> bool:
    return _match_non_goal(line for kind, line in _iter_section_tokens(text) if kind == "text")


def _match_non_goal(lines: Iterable[str]) -> bool:
    line_re = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?不做[：:][ \t]*")
    return any(
        (match := line_re.match(line)) and not is_placeholder_value(line[match.end() :])
        for line in lines
    )


def _iter_section_lines(text: str, heading_prefix: str) -> Iterator[str]:
    section_level: int | None = None
    for kind, line in _iter_section_tokens(text):
        if kind != "text":
            continue
        if (heading := parse_heading(line)) is not None:
            level, title = heading
            if section_level is None:
                section_level = level if title.startswith(heading_prefix) else None
            elif level <= section_level:
                section_level = level if title.startswith(heading_prefix) else None
            continue
        if section_level is not None:
            yield line


def has_criteria(text: str, heading: str = "驗收標準") -> bool:
    section_level: int | None = None
    for line in normalize_newlines(text).splitlines():
        heading_match = LEGACY_HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = line[heading_match.end() :].strip()
            if section_level is None:
                if title.startswith(heading):
                    section_level = level
            elif level <= section_level:
                section_level = level if title.startswith(heading) else None
            continue
        if section_level is not None and LEGACY_TASK_BOX_RE.match(line):
            return True
    return False


def count_criteria(text: str, *, heading_prefix: str = "驗收") -> int:
    return sum(1 for line in _iter_section_lines(text, heading_prefix) if TASK_BOX_TEXT_RE.match(line))


def is_rivendell_candidate(title: str) -> bool:
    return title.lstrip()[:4].upper() == "RIV-" or title.strip() == RIVENDELL_TEMPLATE_TITLE


def check_title(title: str | None) -> list[Finding]:
    raw = (title or "").strip()
    if not raw or "\n" in raw or "\r" in raw:
        return [Finding("title-missing", "標題", "標題不可空白或換行，請補上一句說明完成後的改變。")]
    rest = TITLE_SLUG_RE.sub("", TITLE_AREA_RE.sub("", TITLE_ID_RE.sub("", raw).strip()).strip()).strip()
    if len(rest.strip(":：-— ")) < 2:
        return [Finding("title-no-sentence", "標題", "標題缺少說明句子，請補上一句說明完成後的改變。")]
    return []


def resolve_bug_kind(*, issue_type: str | None = None, labels: Iterable[str] = (), kind: str | None = None) -> str:
    label_set = {item.strip().lower() for item in labels if isinstance(item, str)}
    norm_type, norm_kind = (issue_type or "").strip().lower(), (kind or "").strip().lower()
    if norm_type == "bug" or "kind:fix" in label_set or norm_kind in ("fix", "bug"):
        return "bug"
    if norm_type in ("feature", "task") or (label_set & {"kind:feature", "kind:task"}) or norm_kind in ("feature", "task"):
        return "other"
    return "unknown"


def _parse_bug_fields(section_text: str) -> dict[str, list[list[tuple[str, str]]]]:
    fields: dict[str, list[list[tuple[str, str]]]] = {key: [] for key in BUG_FIELDS}
    current_tokens: list[tuple[str, str]] | None = None
    for kind, line in _iter_section_tokens(section_text):
        if kind != "text":
            if current_tokens is not None and kind == "code":
                current_tokens.append((kind, line))
            continue
        heading = parse_heading(line)
        if heading is not None:
            level, title = heading
            heading_text = title.strip("* \t")
            field_key = next((key for key in BUG_FIELDS if heading_text.startswith(key)), None) if 4 <= level <= 6 else None
            if field_key is not None:
                current_tokens = []
                fields[field_key].append(current_tokens)
            else:
                current_tokens = None
            continue
        label_match = BUG_LABEL_RE.match(line)
        if label_match is not None:
            field_key = label_match.group(1)
            current_tokens = [("text", line[label_match.end() :])]
            fields[field_key].append(current_tokens)
            continue
        if current_tokens is not None:
            current_tokens.append((kind, line))
    return fields


def missing_bug_fields(section_text: str) -> list[str]:
    fields = _parse_bug_fields(section_text)
    return [
        field
        for field in BUG_FIELDS
        if not any(_tokens_have_content(occurrence) for occurrence in fields[field])
    ]


def _check_section_structure(parsed: list[ParsedSection]) -> tuple[list[Finding], dict[str, ParsedSection]]:
    findings: list[Finding] = []
    first_by_key: dict[str, ParsedSection] = {}
    duplicates: set[str] = set()
    for sec in parsed:
        if sec.spec.key in first_by_key:
            duplicates.add(sec.spec.key)
        else:
            first_by_key[sec.spec.key] = sec

    for spec in SECTIONS:
        if spec.key in duplicates:
            findings.append(Finding("section-duplicate", spec.label, f"「{spec.label}」章節重複出現，請合併為一個章節。"))

    max_order, seen_order = -1, set()
    for sec in parsed:
        if sec.spec.key in seen_order or sec.spec.key == "相依性":
            continue
        seen_order.add(sec.spec.key)
        order = SECTION_ORDER[sec.spec.key]
        if order < max_order:
            findings.append(
                Finding("section-order", sec.spec.label, f"「{sec.spec.label}」章節順序與建議不符，建議依序排列：目的分類、背景與目的、規格說明、相依性、驗收標準 (AC)。", severity="warning")
            )
        else:
            max_order = order

    valid: dict[str, ParsedSection] = {}
    for spec in SECTIONS:
        sec = first_by_key.get(spec.key)
        if sec is None:
            if spec.required:
                findings.append(Finding("section-missing", spec.label, f"缺少必填章節「{spec.label}」，請靠左寫「### {spec.label}」並補上內容。"))
        elif is_placeholder_section(sec.text):
            if spec.required:
                findings.append(Finding("section-empty", spec.label, f"「{spec.label}」沒有實質內容或僅留範本字樣，請補上具體說明。"))
        else:
            valid[spec.key] = sec
    return findings, valid


def check_ticket(
    title: str | None, text: str | None, *, labels: Iterable[str] = (), issue_type: str | None = None, kind: str | None = None,
    rivendell: bool = True,
) -> list[Finding]:
    """Validate ticket title and markdown body against the unified form."""
    findings = list(check_title(title))
    if rivendell and is_rivendell_candidate(title or "") and not RIVENDELL_TITLE_RE.fullmatch(title):
        findings.append(Finding("rivendell-title-format", "標題", RIVENDELL_TITLE_ERROR))
    parts = _split_rivendell_body(text)
    if parts.malformed:
        findings.append(Finding("header-format", "標頭", RIVENDELL_HEADER_ERROR))
    # Carry an open header comment into the section scanner only.
    body_text = ("<!--" if parts.in_comment else "") + parts.body
    struct_findings, valid = _check_section_structure(parse_sections(body_text))
    findings.extend(struct_findings)

    if "規格說明" in valid:
        spec_text = valid["規格說明"].text
        spec_lines = [line for kind, line in _iter_section_tokens(spec_text) if kind == "text"]
        if not _match_flow_answer(spec_lines, "資料流"):
            findings.append(Finding("flow-data", "規格說明", "「規格說明」缺少有效回答，請空一行後靠左寫「資料流：碰到（說明）」或「資料流：沒碰」。"))
        if not _match_flow_answer(spec_lines, "權限"):
            findings.append(Finding("flow-permission", "規格說明", "「規格說明」缺少有效回答，請空一行後靠左寫「權限：碰到（說明）」或「權限：沒碰」。"))
        if not _match_non_goal(spec_lines):
            findings.append(Finding("non-goal", "規格說明", "「規格說明」缺少「不做：」說明，請空一行後靠左寫「不做：」及範圍。"))

    if "驗收標準" in valid:
        boxes = [
            match.group(1).strip()
            for kind, line in _iter_section_tokens(valid["驗收標準"].text)
            if kind == "text" and (match := TASK_BOX_TEXT_RE.match(line)) and not is_placeholder_value(match.group(1))
        ]
        if not boxes:
            findings.append(Finding("no-criteria", "驗收標準 (AC)", "「驗收標準 (AC)」缺少有文字的核取方塊，請空一行後靠左寫「- [ ] 具體驗收條件」。"))
        elif len(boxes) > MAX_CRITERIA:
            findings.append(
                Finding("too-many-criteria", "驗收標準 (AC)", f"「驗收標準 (AC)」有 {len(boxes)} 項核取方塊（超過 {MAX_CRITERIA} 項上限），建議拆成多張票。", severity="warning")
            )

    if "背景與目的" in valid:
        bug_kind = resolve_bug_kind(issue_type=issue_type, labels=labels, kind=kind)
        if bug_kind in ("bug", "unknown") and (missing_bug := missing_bug_fields(valid["背景與目的"].text)):
            joined = "、".join(missing_bug)
            if bug_kind == "bug":
                findings.append(Finding("bug-details", "背景與目的", f"錯誤修復票在「背景與目的」缺少：{joined}，請補齊後再送出。"))
            else:
                findings.append(
                    Finding("bug-details", "背景與目的", f"未指定票的類型；若本票為錯誤修復（Bug），請在「背景與目的」補上：{joined}。", severity="warning")
                )
    return findings


def has_errors(findings: Iterable[Finding]) -> bool:
    return any(item.severity == "error" for item in findings)


def format_findings(findings: Iterable[Finding]) -> str:
    return "\n".join(
        f"[{'警告' if item.severity == 'warning' else '錯誤'}] [{item.code}] ({item.section}) {item.message}"
        for item in findings
    )
