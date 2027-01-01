"""Update CHANGELOG.md and docs/development/deliveries.md for superseded releases."""

import json
import re

if __package__:
    from . import release_guard
else:
    import release_guard


def mark_changelog_not_shipped(changelog, old_version, new_version):
    match = re.search(rf"(?m)^## {re.escape(old_version)}(?:\s|$)[^\n]*$", changelog)
    if not match:
        raise ValueError(f"CHANGELOG.md 找不到舊版本段落 {old_version} / CHANGELOG.md missing ## {old_version}")
    next_heading = re.search(r"(?m)^## ", changelog[match.end():])
    end = match.end() + next_heading.start() if next_heading else len(changelog)
    body = changelog[match.end():end].strip()
    note = f"此版本未上線，由 {new_version} 取代。"
    new_body = f"\n\n{note}\n\n{body}" if body else f"\n\n{note}"
    tail = "\n\n" + changelog[end:].lstrip("\n") if end < len(changelog) else "\n"
    return changelog[:match.end()] + new_body + tail


def read_tagged_delivery_work_ids(root, git_fn, old_version, superseded_tickets):
    scope = ", ".join(superseded_tickets)
    old_tag = f"v{old_version}"
    try:
        old_commit = git_fn("rev-parse", "--verify", f"refs/tags/{old_tag}^{{commit}}")
    except ValueError:
        raise ValueError(f"{scope} 找不到舊版本標籤 {old_tag} / Tag {old_tag} not found") from None
    tagged_text = release_guard.read_git_blob(
        root,
        old_commit,
        "docs/development/deliveries.md",
        scope,
        source_zh=f"標籤 {old_tag}",
        source_en=f"tag {old_tag}",
    )
    parsed = release_guard.parse_delivery_blocks(
        tagged_text,
        f"標籤 {old_tag} 的 docs/development/deliveries.md",
        f"tag {old_tag} docs/development/deliveries.md",
        scope,
    )
    matches = [record for _, record in parsed if record["version"] == old_version]
    if not matches:
        raise ValueError(
            f"標籤 {old_tag} 的交付紀錄找不到舊版本 {old_version}（票號：{scope}） / "
            f"tag {old_tag} deliveries.md missing old version {old_version} for {scope}"
        )
    if len(matches) > 1:
        involved = ", ".join(dict.fromkeys([
            *superseded_tickets,
            *(ticket_id for record in matches for ticket_id in record["work_ids"]),
        ]))
        raise ValueError(
            f"標籤 {old_tag} 的交付紀錄有 {len(matches)} 筆舊版本 {old_version}（票號：{involved}），拒絕重標 / "
            f"tag {old_tag} deliveries.md has {len(matches)} records for old version {old_version} ({involved})"
        )
    return matches[0]["work_ids"]


def mark_delivery_not_shipped(
    deliveries, old_version, superseded_tickets, release_tickets=None, tagged_work_ids=None,
):
    if release_tickets is None:
        release_tickets = superseded_tickets
    scope = ", ".join(superseded_tickets)
    parsed = release_guard.parse_delivery_blocks(
        deliveries,
        "docs/development/deliveries.md",
        "docs/development/deliveries.md",
        scope,
    )
    matches = [(match, record) for match, record in parsed if record["version"] == old_version]
    if not matches:
        raise ValueError(
            f"交付紀錄找不到舊版本 {old_version}（票號：{scope}） / "
            f"deliveries.md missing old version {old_version} for {scope}"
        )
    if len(matches) > 1:
        involved = ", ".join(dict.fromkeys([
            *superseded_tickets,
            *(ticket_id for _, record in matches for ticket_id in record["work_ids"]),
        ]))
        raise ValueError(
            f"交付紀錄有 {len(matches)} 筆舊版本 {old_version}（票號：{involved}），拒絕重標 / "
            f"deliveries.md has {len(matches)} records for old version {old_version} ({involved})"
        )
    target_match, target_record = matches[0]
    branch_work_ids = target_record["work_ids"]
    if tagged_work_ids is not None:
        if set(branch_work_ids) != set(tagged_work_ids):
            branch_text = ", ".join(dict.fromkeys(branch_work_ids)) or "無"
            tagged_text = ", ".join(dict.fromkeys(tagged_work_ids)) or "無"
            raise ValueError(
                f"分支交付紀錄的舊版本 {old_version} 票號（{branch_text}）"
                f"與標籤 v{old_version} 紀錄（{tagged_text}）不符，拒絕取代 / "
                f"Branch deliveries.md record for {old_version} ({branch_text}) does not match "
                f"tag v{old_version} record ({tagged_text}); supersede refused"
            )
        work_ids = tagged_work_ids
    else:
        work_ids = branch_work_ids
    missing = [ticket_id for ticket_id in superseded_tickets if ticket_id not in work_ids]
    if missing:
        missing_text = ", ".join(missing)
        recorded_text = ", ".join(dict.fromkeys(work_ids)) or "無"
        raise ValueError(
            f"交付紀錄的舊版本 {old_version} 未包含被取代票號 {missing_text}（紀錄內為：{recorded_text}） / "
            f"deliveries.md record for {old_version} is missing superseded tickets {missing_text} "
            f"(has {recorded_text})"
        )
    release_set = set(release_tickets)
    extra = list(dict.fromkeys(ticket_id for ticket_id in work_ids if ticket_id not in release_set))
    if extra:
        extra_text = ", ".join(extra)
        release_text = ", ".join(release_tickets)
        raise ValueError(
            f"交付紀錄的舊版本 {old_version} 包含未在本次發布中的票號 {extra_text}（本次發布：{release_text}），"
            f"否則該票號會保留未上線版本 / "
            f"deliveries.md record for {old_version} also names tickets not in this release: "
            f"{extra_text} (release has {release_text})"
        )
    target_record["not_shipped"] = True
    replacement = "```json\n" + json.dumps(target_record, ensure_ascii=False, indent=2) + "\n```"
    return deliveries[:target_match.start()] + replacement + deliveries[target_match.end():]
