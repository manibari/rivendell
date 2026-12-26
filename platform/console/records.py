"""Read fixed comment forms. Project heads are literal prefixes."""
import re

from .sources import mask

RESULTS = {"pass": "通過", "fail": "未通過", "sent": "已送出", "open": "仍有項目待確認"}


def settings(raw):
    gates = raw.get("records", [15, 18])
    if (not isinstance(gates, list)
            or any(type(n) is not int or n not in (8, 14, 15, 16, 17, 18) for n in gates)
            or len(set(gates)) != len(gates)):
        raise ValueError("court.json 的 records 格式錯誤")
    hold = raw.get("hold_label", "")
    if "hold_label" in raw and (not isinstance(hold, str) or not hold.strip()):
        raise ValueError("court.json 的 hold_label 格式錯誤")
    forms = raw.get("record_forms", [])
    if not isinstance(forms, list):
        raise ValueError("court.json 的 record_forms 必須是清單")
    seen = set()
    for form in forms:
        if (not isinstance(form, dict) or not {"gate", "result"} <= form.keys()
                or ("head" in form) == ("contains" in form)
                or form.keys() - {"head", "contains", "gate", "result", "who", "note", "failed", "pending", "screen"}
                or type(form["gate"]) is not int or not 1 <= form["gate"] <= 19
                or any(not isinstance(v, str) or not v.strip() for k, v in form.items()
                       if k not in ("gate", "screen", "contains"))
                or form["result"] not in RESULTS
                or ("screen" in form and (form["gate"] != 4 or type(form["screen"]) is not bool))):
            raise ValueError("court.json 的 record_forms 格式錯誤")
        key = form.get("head")
        if "contains" in form:
            words = form["contains"]
            if (not isinstance(words, list) or not 1 <= len(words) <= 5
                    or any(not isinstance(w, str) or not w.strip() for w in words)):
                raise ValueError("court.json 的 contains 需要一至五段文字")
            key = frozenset(words)
        if key in seen:
            raise ValueError("court.json 的 record_forms 有重複條件")
        seen.add(key)
    return dict(records=gates, hold_label=hold.strip(),
                record_forms=sorted(forms, key=lambda f: -len(f.get("head", ""))))


def row(at, gate, who, model, result, note):
    return dict(at=mask(at), gate=gate, who=mask(who), model=mask(model),
                result=result, note=mask(note)[:160])


def plain_lines(body):
    fence = ""
    for line in body.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{%d,}" % len(fence) + r"\s*", line):
                fence = ""
            continue
        start = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if start:
            fence = start[1]
        elif line.strip() and not re.match(r"\s*>|    |\s*\t", line):
            yield line.strip()


def parse_comment(comment, forms=()):
    at = comment["createdAt"]
    lines = list(plain_lines(comment["body"]))
    if not lines:
        return None
    head = comment["body"].splitlines()[0]
    if head.strip() != lines[0]:
        return None
    if head.startswith("Rewrite:"):
        return row(at, 2, "開票員", "", "pass", "已重新開票")
    text = "\n".join(lines)
    for form in forms:
        if "head" in form and not head.startswith(form["head"]):
            continue
        if "contains" in form and not all(word in head for word in form["contains"]):
            continue
        result = form["result"]
        for key, value in (("pending", "open"), ("failed", "fail")):
            if key in form:
                count = re.search(re.escape(form[key]) + r"\s*(\d+)", text)
                if not count:
                    return None
                if count[1].strip("0"):
                    result = value
        note = form.get("note", RESULTS[result])
        if form.get("screen") is False:
            note = "無畫面"
        record = row(at, form["gate"], form.get("who", "專案"), "", result, note)
        if form.get("screen") is True:
            record["screen"] = True
        if form["gate"] == 12 and result == "fail":
            cards = re.search(r"^Cards:[ \t]*(.+)$", text, re.M)
            if cards:
                ids = [item.strip().upper() for item in cards[1].split(",")]
                if all(re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", item) for item in ids):
                    record["cards"] = ids
        return record

    gate = re.search(r"^Gate:\s*([^,\n]+)", text, re.M)
    if gate and (head.startswith("Gate:") or head.startswith(("門下省：退回", "門下省：放行"))):
        failed = head.startswith("門下省：退回") or gate[1].lower().strip() in ("returned", "fail")
        return row(at, 3, "審票員", gate[1].strip(), "fail" if failed else "pass",
                   "退回開票" if failed else "審票通過")

    for role, field, number in (("Reviewer", "Verdict", 9), ("Acceptor", "Acceptance", 10)):
        author = re.match(role + r":[ \t]*(\S+)(?:\s+\(([^,;)]+))?", head)
        verdict = re.findall("^" + field + r":[ \t]*(.+)$", text, re.M)
        if not author or len(verdict) != 1:
            continue
        value = verdict[0].lower().rstrip(".")
        if value not in ("pass", "fail", "failed", "changes needed", "open", "pending"):
            continue
        result = "pass" if value == "pass" else "open" if value in ("open", "pending") else "fail"
        item = re.search(r"^- \[(fail|open)\] (.+)", text, re.M)
        return row(at, number, author[1], author[2] or author[1], result,
                   item[2] if item and result != "pass" else RESULTS[result])
    return None
