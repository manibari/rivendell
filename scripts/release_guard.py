"""Shared supersede evidence verification and cross-worktree release lock."""

from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time


SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
BLOCK = re.compile(r"^```json[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)
FILES = ("VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
LOCK_NAME = "rivendell-release.lock"
LOCK_TIMEOUT_SECONDS = 60.0
LOCK_POLL_SECONDS = 0.05


def _is_nul_command(args):
    options = args[:args.index("--")] if "--" in args else args
    return "-z" in options


def git_run(root, *args):
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout if _is_nul_command(args) else result.stdout.strip()


def ledger_records_supersede(ledger_text, ticket, old_version, version):
    records = []
    for match in BLOCK.finditer(ledger_text):
        try:
            record = json.loads(match[1])
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    old_marked = any(
        record.get("version") == old_version
        and isinstance(record.get("work_ids"), list)
        and ticket in record["work_ids"]
        and record.get("not_shipped") is True
        for record in records
    )
    new_supersedes = any(
        record.get("version") == version
        and isinstance(record.get("work_ids"), list)
        and ticket in record["work_ids"]
        and not record.get("not_shipped")
        and isinstance(record.get("release"), dict)
        and record["release"].get("supersedes") == old_version
        for record in records
    )
    return old_marked and new_supersedes


def verify_release_commit(root, ticket_ids, release_commit, reviewed_commit=None, *, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    scope = ", ".join(ticket_ids)
    parent_parts = runner("rev-list", "--parents", "-n", "1", release_commit).split()
    parents = parent_parts[1:] if len(parent_parts) > 1 else []
    if reviewed_commit is not None:
        if not parent_parts or parent_parts[0] != release_commit or parents != [reviewed_commit]:
            parent_desc = ", ".join(parent[:7] for parent in parents) if parents else "none"
            raise ValueError(
                f"{scope} 發布提交 {release_commit[:7]} ({release_commit}) 的父提交為 {parent_desc}，"
                f"不是已審查提交 {reviewed_commit[:7]}；未建立標籤、未寫入 GitHub、也未移動分支，"
                f"請檢查提交 {release_commit} / "
                f"Release commit {release_commit[:7]} ({release_commit}) has parent {parent_desc}, "
                f"not reviewed commit {reviewed_commit[:7]}; no tag created, nothing written to GitHub, "
                f"branch not moved; inspect commit {release_commit}"
            )
    elif not parent_parts or parent_parts[0] != release_commit or len(parents) != 1:
        parent_desc = ", ".join(parent[:7] for parent in parents) if parents else "none"
        raise ValueError(
            f"{scope} 提交 {release_commit[:7]} ({release_commit}) 的父提交為 {parent_desc}，"
            f"不是單一父提交的發布提交；未建立標籤、未寫入 GitHub / "
            f"Commit {release_commit[:7]} ({release_commit}) has parents ({parent_desc}), expected 1; "
            f"not a release commit; no tag created, nothing written to GitHub"
        )
    output = runner(
        "diff-tree", "-z", "--no-commit-id", "--name-only", "--no-renames", "-r", release_commit,
    )
    committed_files = {entry for entry in output.split("\0") if entry}
    if committed_files != set(FILES):
        detail = ", ".join(sorted(committed_files)) or "none"
        raise ValueError(
            f"{scope} 發布提交 {release_commit[:7]} ({release_commit}) 包含非預期的檔案變更（{detail}）；"
            f"未建立標籤、未寫入 GitHub、也未移動分支，請檢查提交 {release_commit} / "
            f"Release commit {release_commit[:7]} ({release_commit}) changed unexpected files ({detail}); "
            f"no tag created, nothing written to GitHub, branch not moved; inspect commit {release_commit}"
        )


def read_git_blob(root, rev, path, ticket, *, source_zh="origin/main", source_en="origin/main"):
    result = subprocess.run(
        ["git", "cat-file", "blob", f"{rev}:{path}"],
        cwd=root,
        capture_output=True,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip() or "git cat-file failed"
        raise ValueError(
            f"{ticket} 無法讀取 {source_zh} 的 {path}：{detail} / "
            f"Cannot read {path} from {source_en}: {detail}"
        )
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{ticket} 無法解析 {source_zh} 的 {path}：{exc} / "
            f"Cannot decode {path} from {source_en}: {exc}"
        ) from None


def parse_delivery_blocks(text, label_zh, label_en, scope):
    open_fences = len(re.findall(r"(?m)^```json\b", text))
    blocks = list(BLOCK.finditer(text))
    if open_fences != len(blocks):
        raise ValueError(
            f"{scope} 無法解析 {label_zh}：JSON 區塊未完整封閉 / "
            f"Cannot parse {label_en}: malformed JSON fence"
        )
    parsed = []
    for match in blocks:
        try:
            record = json.loads(match[1])
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{scope} 無法解析 {label_zh}：{exc} / "
                f"Cannot parse {label_en}: {exc}"
            ) from None
        if (not isinstance(record, dict)
                or not isinstance(record.get("version"), str)
                or not isinstance(record.get("work_ids"), list)
                or not all(isinstance(item, str) for item in record["work_ids"])):
            raise ValueError(
                f"{scope} 無法解析 {label_zh}：紀錄格式錯誤 / "
                f"Cannot parse {label_en}: invalid record format"
            )
        parsed.append((match, record))
    return parsed


def parse_origin_deliveries(text, origin_version, ticket):
    parsed = parse_delivery_blocks(
        text,
        "origin/main 的 docs/development/deliveries.md",
        "origin/main docs/development/deliveries.md",
        ticket,
    )
    if not parsed and tuple(map(int, origin_version.split("."))) > (0, 3, 0):
        raise ValueError(
            f"{ticket} 無法解析 origin/main 的 docs/development/deliveries.md：缺少交付紀錄 / "
            f"Cannot parse origin/main docs/development/deliveries.md: no delivery records"
        )
    return [record for _, record in parsed]


def _version_tuple(version):
    return tuple(int(part) for part in version.split("."))


def resolve_origin_main(root, ticket, *, fetch=False, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    if fetch:
        try:
            runner("fetch", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main")
        except ValueError as exc:
            raise ValueError(
                f"{ticket} 無法同步 origin/main：{exc} / "
                f"Failed to fetch origin/main: {exc}"
            ) from None
    try:
        return runner("rev-parse", "--verify", "refs/remotes/origin/main^{commit}")
    except ValueError:
        raise ValueError(
            f"{ticket} 找不到 origin/main / Missing origin/main"
        ) from None


def read_origin_main_state(root, origin_main, scope):
    origin_version = read_git_blob(root, origin_main, "VERSION", scope).strip()
    if not SEMVER.fullmatch(origin_version):
        raise ValueError(
            f"{scope} 無法解析 origin/main 的 VERSION：{origin_version!r} / "
            f"Cannot parse origin/main VERSION: {origin_version!r}"
        )
    origin_changelog = read_git_blob(root, origin_main, "CHANGELOG.md", scope)
    if not re.search(r"(?m)^## Unreleased\s*$", origin_changelog):
        raise ValueError(
            f"{scope} 無法解析 origin/main 的 CHANGELOG.md：缺少 ## Unreleased / "
            f"Cannot parse origin/main CHANGELOG.md: missing ## Unreleased"
        )
    origin_deliveries = read_git_blob(root, origin_main, "docs/development/deliveries.md", scope)
    origin_records = parse_origin_deliveries(origin_deliveries, origin_version, scope)
    return origin_version, origin_changelog, origin_records


def check_version_not_in_origin_main(
    root,
    scope,
    version,
    *,
    origin_main=None,
    fetch=False,
    git_fn=None,
    origin_state=None,
):
    if origin_main is None:
        origin_main = resolve_origin_main(root, scope, fetch=fetch, git_fn=git_fn)
    if origin_state is None:
        origin_state = read_origin_main_state(root, origin_main, scope)
    origin_version, origin_changelog, origin_records = origin_state
    evidence = []
    if origin_version == version:
        evidence.append("VERSION")
    if re.search(rf"(?m)^## {re.escape(version)}(?:\s|$)", origin_changelog):
        evidence.append("CHANGELOG.md")
    if any(rec["version"] == version for rec in origin_records):
        evidence.append("docs/development/deliveries.md")
    if evidence:
        sources = ", ".join(evidence)
        raise ValueError(
            f"{scope} 版本 {version} 已存在於 origin/main（origin/main 的 {sources} 已記錄），"
            f"未寫入任何檔案；請重新執行發布以取得下一個版本號 / "
            f"Version {version} already exists in origin/main ({sources}); nothing written; "
            f"run release again to take the next version number"
        )
    if _version_tuple(origin_version) > _version_tuple(version):
        raise ValueError(
            f"{scope} origin/main 版本已推進至 {origin_version}，高於計畫版本 {version}，"
            f"未寫入任何檔案；請先同步 main 後重新執行發布 / "
            f"origin/main VERSION is already {origin_version}, newer than planned {version}; "
            f"nothing written; sync main and run release again"
        )
    return origin_main


def _origin_records_supersede(origin_records, origin_version, ticket, old_version, replacement_version):
    if not replacement_version or origin_version == old_version:
        return False
    old_matches = [rec for rec in origin_records if rec["version"] == old_version]
    if len(old_matches) != 1:
        return False
    old_rec = old_matches[0]
    if ticket not in old_rec["work_ids"] or old_rec.get("not_shipped") is not True:
        return False
    new_matches = [rec for rec in origin_records if rec["version"] == replacement_version]
    if len(new_matches) != 1:
        return False
    new_rec = new_matches[0]
    if (
        ticket not in new_rec["work_ids"]
        or new_rec.get("not_shipped")
        or not isinstance(new_rec.get("release"), dict)
        or new_rec["release"].get("supersedes") != old_version
        or not set(old_rec["work_ids"]).issubset(set(new_rec["work_ids"]))
    ):
        return False
    return True


def check_old_version_not_in_origin_main(
    root,
    ticket,
    old_version,
    *,
    old_commit=None,
    origin_main=None,
    fetch=False,
    git_fn=None,
    origin_state=None,
    replacement_version=None,
):
    if origin_main is None:
        origin_main = resolve_origin_main(root, ticket, fetch=fetch, git_fn=git_fn)
    old_tag = f"v{old_version}"
    if old_commit is None:
        probe = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/tags/{old_tag}^{{commit}}"],
            cwd=root,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        if probe.returncode == 0:
            old_commit = probe.stdout.strip()
    ancestor_in_main = False
    if old_commit is not None:
        in_main = subprocess.run(
            ["git", "merge-base", "--is-ancestor", old_commit, origin_main],
            cwd=root,
            text=True,
            capture_output=True,
        )
        if in_main.returncode == 0:
            ancestor_in_main = True
        elif in_main.returncode != 1:
            raise ValueError(
                f"{ticket} 無法檢查 {old_tag} 是否已合併至 origin/main / Failed to check origin/main"
            )
    if ancestor_in_main and not replacement_version:
        raise ValueError(
            f"{ticket} 已有版本 {old_version} 且已合併至 main / "
            f"{ticket} already has version {old_version} in origin/main"
        )
    if origin_state is None:
        origin_state = read_origin_main_state(root, origin_main, ticket)
    origin_version, origin_changelog, origin_records = origin_state
    if replacement_version and _origin_records_supersede(
        origin_records, origin_version, ticket, old_version, replacement_version,
    ):
        return origin_main
    if ancestor_in_main:
        raise ValueError(
            f"{ticket} 已有版本 {old_version} 且已合併至 main / "
            f"{ticket} already has version {old_version} in origin/main"
        )
    evidence = []
    if origin_version == old_version:
        evidence.append("VERSION")
    if re.search(rf"(?m)^## {re.escape(old_version)}(?:\s|$)", origin_changelog):
        evidence.append("CHANGELOG.md")
    if any(rec["version"] == old_version and ticket in rec["work_ids"] for rec in origin_records):
        evidence.append("docs/development/deliveries.md")
    if evidence:
        sources = ", ".join(evidence)
        raise ValueError(
            f"{ticket} 已有版本 {old_version} 且已合併至 main（origin/main 的 {sources} 已記錄） / "
            f"{ticket} already has version {old_version} in origin/main ({sources})"
        )
    return origin_main


def read_supersede_ledger(root, ticket, old_version, version, commit):
    if not version or not SEMVER.fullmatch(version):
        raise ValueError(
            f"{ticket} 已有版本 {old_version}，版本號無效：{version!r} / "
            f"{ticket} already has version {old_version}: invalid version {version!r}"
        )
    tag = f"v{version}"
    try:
        tag_commit = git_run(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    except ValueError:
        raise ValueError(
            f"{ticket} 已有版本 {old_version}，找不到標籤 {tag} / "
            f"{ticket} already has version {old_version}: tag {tag} not found"
        ) from None
    if not commit or commit.startswith("-"):
        raise ValueError(
            f"{ticket} 已有版本 {old_version}，提交編號無效：{commit!r} / "
            f"{ticket} already has version {old_version}: invalid commit {commit!r}"
        )
    try:
        given_commit = git_run(root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    except ValueError:
        raise ValueError(
            f"{ticket} 已有版本 {old_version}，找不到提交 {commit} / "
            f"{ticket} already has version {old_version}: commit {commit} not found"
        ) from None
    if given_commit != tag_commit:
        raise ValueError(
            f"{ticket} 已有版本 {old_version}，提交 {commit}（{given_commit[:7]}）與標籤 {tag}（{tag_commit[:7]}）不符 / "
            f"{ticket} already has version {old_version}: commit {commit} ({given_commit[:7]}) "
            f"does not match tag {tag} ({tag_commit[:7]})"
        )
    check_old_version_not_in_origin_main(root, ticket, old_version, replacement_version=version)
    return read_git_blob(
        root,
        tag_commit,
        "docs/development/deliveries.md",
        ticket,
        source_zh=f"標籤 {tag}",
        source_en=f"tag {tag}",
    )


def resolve_lock_path(root, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    common_dir = runner("rev-parse", "--git-common-dir")
    if not common_dir:
        raise ValueError("無法取得 Git 共用目錄 / Cannot resolve git common dir")
    common_path = Path(common_dir)
    if not common_path.is_absolute():
        common_path = (Path(root) / common_path).resolve()
    else:
        common_path = common_path.resolve()
    if not common_path.is_dir():
        raise ValueError(f"Git 共用目錄不存在：{common_path} / Git common dir does not exist: {common_path}")
    return common_path / LOCK_NAME


def read_lock_holder(lock_path):
    try:
        text = lock_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if not first_line:
        return None, None
    try:
        data = json.loads(first_line)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    pid = data.get("pid") if isinstance(data.get("pid"), int) and not isinstance(data.get("pid"), bool) else None
    worktree = data.get("worktree") if isinstance(data.get("worktree"), str) and data.get("worktree") else None
    return pid, worktree


def write_lock_holder(lock_fd, root):
    payload = (
        json.dumps({"pid": os.getpid(), "worktree": str(Path(root).resolve())}, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    os.lseek(lock_fd, 0, os.SEEK_SET)
    os.write(lock_fd, payload)
    os.ftruncate(lock_fd, len(payload))


def clear_lock_holder(lock_fd):
    try:
        os.lseek(lock_fd, 0, os.SEEK_SET)
        os.ftruncate(lock_fd, 0)
    except OSError:
        pass


@contextmanager
def acquire_release_lock(root, ticket_ids, *, timeout=None, poll_interval=LOCK_POLL_SECONDS, git_fn=None):
    scope = ", ".join(ticket_ids)
    limit = LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    lock_path = resolve_lock_path(root, git_fn=git_fn)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    lock_fd = os.open(lock_path, flags, 0o600)
    acquired = False
    try:
        deadline = time.monotonic() + limit
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    holder_pid, holder_worktree = read_lock_holder(lock_path)
                    pid_zh = str(holder_pid) if holder_pid is not None else "未知"
                    pid_en = str(holder_pid) if holder_pid is not None else "unknown"
                    wt_zh = holder_worktree or "未知"
                    wt_en = holder_worktree or "unknown"
                    seconds_text = f"{limit:g}"
                    raise ValueError(
                        f"{scope} 等待發布鎖定逾時（超過 {seconds_text} 秒），目前由程序 PID {pid_zh}（工作樹：{wt_zh}）持有 / "
                        f"Timed out waiting for release lock after {seconds_text}s; held by PID {pid_en} (worktree: {wt_en})"
                    ) from None
                time.sleep(min(poll_interval, remaining))
        write_lock_holder(lock_fd, root)
        yield lock_path
    finally:
        if acquired:
            clear_lock_holder(lock_fd)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(lock_fd)


def _tag_prefixes(ticket, old_version):
    if old_version:
        return (
            f"{ticket} 已有版本 {old_version}，",
            f"{ticket} already has version {old_version}: ",
        )
    return f"{ticket} ", f"{ticket} "


def _tag_ref_status(root, tag, zh_prefix, en_prefix):
    probe = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/tags/{tag}"],
        cwd=root,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if probe.returncode == 0:
        return "exists"
    if probe.returncode == 1:
        return "missing"
    detail = probe.stderr.strip() or "git show-ref failed"
    raise ValueError(
        f"{zh_prefix}無法檢查標籤 {tag}：{detail} / "
        f"{en_prefix}cannot check tag {tag}: {detail}"
    )


def _is_ancestor(root, ancestor, descendant, zh_prefix, en_prefix, tag):
    probe = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=root,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if probe.returncode == 0:
        return True
    if probe.returncode == 1:
        return False
    detail = probe.stderr.strip() or "git merge-base failed"
    raise ValueError(
        f"{zh_prefix}無法檢查標籤 {tag} 的提交位置：{detail} / "
        f"{en_prefix}cannot check branch ancestry for tag {tag}: {detail}"
    )


def _commit_on_branch_or_origin_main(root, full_commit, zh_prefix, en_prefix, tag, *, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    branch = runner("branch", "--show-current")
    if branch and _is_ancestor(root, full_commit, f"refs/heads/{branch}", zh_prefix, en_prefix, tag):
        return True
    origin_probe = subprocess.run(
        ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"],
        cwd=root,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if origin_probe.returncode == 0:
        if _is_ancestor(root, full_commit, "refs/remotes/origin/main", zh_prefix, en_prefix, tag):
            return True
    return False


def verify_release_commit_for_tag(root, ticket, version, commit, *, old_version=None, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    zh_prefix, en_prefix = _tag_prefixes(ticket, old_version)
    if not version or not SEMVER.fullmatch(version):
        raise ValueError(
            f"{zh_prefix}版本號無效：{version!r} / {en_prefix}invalid version {version!r}"
        )
    tag = f"v{version}"
    if not commit or commit.startswith("-"):
        raise ValueError(
            f"{zh_prefix}找不到標籤 {tag}，且提交編號無效：{commit!r} / "
            f"{en_prefix}tag {tag} not found and invalid commit {commit!r}"
        )
    try:
        full_commit = runner("rev-parse", "--verify", f"{commit}^{{commit}}")
    except ValueError:
        raise ValueError(
            f"{zh_prefix}找不到標籤 {tag}，且找不到提交 {commit} / "
            f"{en_prefix}tag {tag} not found and commit {commit} not found"
        ) from None
    try:
        verify_release_commit(root, [ticket], full_commit, reviewed_commit=None, git_fn=runner)
    except ValueError as exc:
        raise ValueError(
            f"{zh_prefix}無法補建標籤 {tag}：{exc} / "
            f"{en_prefix}cannot create tag {tag}: {exc}"
        ) from None
    subject = runner("show", "-s", "--format=%s", full_commit)
    expected_prefix = f"release: {version} — "
    if not subject.startswith(expected_prefix) or not subject[len(expected_prefix):].strip():
        raise ValueError(
            f"{zh_prefix}提交 {full_commit[:7]} 主旨不符發布格式（預期 release: {version} — <標題>），"
            f"拒絕補建標籤 {tag} / "
            f"{en_prefix}commit {full_commit[:7]} subject does not match 'release: {version} — <title>'; "
            f"refused to create tag {tag}"
        )
    title = subject[len(expected_prefix):]
    commit_version = read_git_blob(
        root, full_commit, "VERSION", ticket,
        source_zh=f"提交 {full_commit[:7]}", source_en=f"commit {full_commit[:7]}",
    ).strip()
    if commit_version != version:
        raise ValueError(
            f"{zh_prefix}提交 {full_commit[:7]} 的 VERSION 為 {commit_version!r}，與 {version} 不符，"
            f"拒絕補建標籤 {tag} / "
            f"{en_prefix}commit {full_commit[:7]} VERSION is {commit_version!r}, expected {version}; "
            f"refused to create tag {tag}"
        )
    commit_changelog = read_git_blob(
        root, full_commit, "CHANGELOG.md", ticket,
        source_zh=f"提交 {full_commit[:7]}", source_en=f"commit {full_commit[:7]}",
    )
    if not re.search(rf"(?m)^## {re.escape(version)}(?:\s|$)", commit_changelog):
        raise ValueError(
            f"{zh_prefix}提交 {full_commit[:7]} 的 CHANGELOG.md 缺少 ## {version}，拒絕補建標籤 {tag} / "
            f"{en_prefix}commit {full_commit[:7]} CHANGELOG.md missing ## {version}; "
            f"refused to create tag {tag}"
        )
    commit_deliveries = read_git_blob(
        root, full_commit, "docs/development/deliveries.md", ticket,
        source_zh=f"提交 {full_commit[:7]}", source_en=f"commit {full_commit[:7]}",
    )
    parsed = parse_delivery_blocks(
        commit_deliveries,
        f"提交 {full_commit[:7]} 的 docs/development/deliveries.md",
        f"commit {full_commit[:7]} docs/development/deliveries.md",
        ticket,
    )
    matching = [record for _, record in parsed if record["version"] == version]
    if len(matching) != 1 or ticket not in matching[0]["work_ids"] or matching[0].get("not_shipped") is True:
        raise ValueError(
            f"{zh_prefix}提交 {full_commit[:7]} 的交付紀錄未包含版本 {version} 的有效紀錄（票號 {ticket}），"
            f"拒絕補建標籤 {tag} / "
            f"{en_prefix}commit {full_commit[:7]} delivery record does not name {ticket} for version {version}; "
            f"refused to create tag {tag}"
        )
    if not _commit_on_branch_or_origin_main(root, full_commit, zh_prefix, en_prefix, tag, git_fn=runner):
        raise ValueError(
            f"{zh_prefix}提交 {full_commit[:7]} 不在目前分支或 origin/main 上，拒絕補建標籤 {tag} / "
            f"{en_prefix}commit {full_commit[:7]} is not on the current branch or in origin/main; "
            f"refused to create tag {tag}"
        )
    return full_commit, title, commit_deliveries


def ensure_release_tag(
    root, ticket, version, commit, *, old_version=None, before_tag_check=None, git_fn=None,
):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    zh_prefix, en_prefix = _tag_prefixes(ticket, old_version)
    if not version or not SEMVER.fullmatch(version):
        raise ValueError(
            f"{zh_prefix}版本號無效：{version!r} / {en_prefix}invalid version {version!r}"
        )
    tag = f"v{version}"
    if _tag_ref_status(root, tag, zh_prefix, en_prefix) == "exists":
        return False
    full_commit, title, commit_deliveries = verify_release_commit_for_tag(
        root, ticket, version, commit, old_version=old_version, git_fn=runner,
    )
    if before_tag_check is not None:
        before_tag_check(commit_deliveries)
    with acquire_release_lock(root, [ticket], git_fn=runner):
        if _tag_ref_status(root, tag, zh_prefix, en_prefix) == "exists":
            tag_commit = runner("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
            if tag_commit != full_commit:
                raise ValueError(
                    f"{zh_prefix}標籤 {tag} 已存在於 {tag_commit[:7]}，與提交 {full_commit[:7]} 不符，不會移動既有標籤 / "
                    f"{en_prefix}tag {tag} already exists at {tag_commit[:7]}, does not match {full_commit[:7]}; "
                    f"existing tag will not be moved"
                )
            return False
        if not _commit_on_branch_or_origin_main(root, full_commit, zh_prefix, en_prefix, tag, git_fn=runner):
            raise ValueError(
                f"{zh_prefix}提交 {full_commit[:7]} 不在目前分支或 origin/main 上，拒絕補建標籤 {tag} / "
                f"{en_prefix}commit {full_commit[:7]} is not on the current branch or in origin/main; "
                f"refused to create tag {tag}"
            )
        runner("tag", "-a", tag, "-m", f"{version} — {title}", full_commit)
    return True


def find_release_commit(root, ticket, version, *, git_fn=None):
    if not version or not SEMVER.fullmatch(version):
        return None
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    prefix = f"release: {version} — "
    refs = []
    try:
        branch = runner("branch", "--show-current")
    except ValueError:
        branch = ""
    if branch:
        refs.append(f"refs/heads/{branch}")
    origin_probe = subprocess.run(
        ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"],
        cwd=root,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if origin_probe.returncode == 0:
        refs.append("refs/remotes/origin/main")
    seen = set()
    for ref in refs:
        try:
            output = runner("log", "--fixed-strings", f"--grep={prefix}", "--format=%H %s", ref)
        except ValueError:
            continue
        for line in output.splitlines():
            full_hash, _, subject = line.partition(" ")
            if not full_hash or full_hash in seen or not subject.startswith(prefix):
                continue
            seen.add(full_hash)
            try:
                verify_release_commit_for_tag(root, ticket, version, full_hash, git_fn=runner)
                return runner("rev-parse", "--short", full_hash)
            except ValueError:
                continue
    return None
