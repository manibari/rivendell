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
LOCK_NAME = "rivendell-release.lock"
LOCK_TIMEOUT_SECONDS = 60.0
LOCK_POLL_SECONDS = 0.05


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
    return result.stdout.strip()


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
