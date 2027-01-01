"""Shared supersede evidence verification and cross-worktree release lock."""

from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import stat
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


def verify_release_commit(root, ticket_ids, release_commit, reviewed_commit, *, git_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    scope = ", ".join(ticket_ids)
    parent_parts = runner("rev-list", "--parents", "-n", "1", release_commit).split()
    parents = parent_parts[1:] if len(parent_parts) > 1 else []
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


def _git_run_bytes(root, *args, input_bytes=None):
    run_kwargs = {"input": input_bytes} if input_bytes is not None else {}
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        **run_kwargs,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or f"git {' '.join(args)} failed")
    return result.stdout


def _parse_batch_blobs(output, specs):
    blobs = {}
    offset = 0
    total = len(output)
    for key in specs:
        if offset >= total:
            raise ValueError("git cat-file --batch output truncated")
        header_end = output.index(b"\n", offset)
        header = output[offset:header_end].decode("utf-8", errors="replace")
        offset = header_end + 1
        if header.endswith(" missing") or header.endswith(" ambiguous"):
            continue
        parts = header.split()
        if len(parts) != 3:
            raise ValueError(f"Unexpected git cat-file --batch header: {header!r}")
        obj_type = parts[1]
        size = int(parts[2])
        payload = output[offset : offset + size]
        offset += size + 1
        if obj_type == "blob":
            blobs[key] = payload
    return blobs


def read_tag_deliveries(root, scope, *, git_fn=None, git_bytes_fn=None):
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    bytes_runner = (
        git_bytes_fn
        if git_bytes_fn is not None
        else (lambda *args, input_bytes=None: _git_run_bytes(root, *args, input_bytes=input_bytes))
    )
    ref_output = runner(
        "for-each-ref",
        "--format=%(refname)%09%(objecttype)%09%(objectname)%09%(*objecttype)%09%(*objectname)%09.",
        "refs/tags/v*",
    )
    tags = []
    for line in ref_output.splitlines():
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) != 6 or parts[5] != ".":
            raise ValueError(
                f"{scope} 無法解析 git for-each-ref 輸出：{line!r} / "
                f"Cannot parse git for-each-ref output: {line!r}"
            )
        ref_name, obj_type, obj_sha, peeled_type, peeled_sha, _ = parts
        if not ref_name.startswith("refs/tags/"):
            continue
        tag_name = ref_name[len("refs/tags/"):]
        if not tag_name.startswith("v"):
            continue
        version = tag_name[1:]
        if not SEMVER.fullmatch(version):
            continue
        if obj_type == "commit":
            commit_sha = obj_sha
        elif obj_type == "tag" and peeled_type == "commit" and peeled_sha:
            commit_sha = peeled_sha
        else:
            continue
        tags.append((version, commit_sha))
    if not tags:
        return [], set()
    batch_input = "".join(
        f"{commit_sha}:docs/development/deliveries.md\n" for _, commit_sha in tags
    ).encode("utf-8")
    batch_output = bytes_runner("cat-file", "--batch", input_bytes=batch_input)
    blobs = _parse_batch_blobs(batch_output, tags)
    tag_records = []
    tag_evidence = set()
    for version, commit_sha in tags:
        raw = blobs.get((version, commit_sha))
        if raw is None:
            continue
        tag = f"v{version}"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"{scope} 無法解析標籤 {tag} 的 docs/development/deliveries.md：{exc} / "
                f"Cannot decode tag {tag} docs/development/deliveries.md: {exc}"
            ) from None
        parsed = parse_delivery_blocks(
            text,
            f"標籤 {tag} 的 docs/development/deliveries.md",
            f"tag {tag} docs/development/deliveries.md",
            scope,
        )
        records = [record for _, record in parsed]
        for record in records:
            old = record["version"]
            if old == version:
                tag_records.append((tag, record))
            if (record.get("not_shipped") is not True or not SEMVER.fullmatch(old)
                    or _version_tuple(old) >= _version_tuple(version)):
                continue
            # Keep unverified marks even when the original tag is absent.
            tag_records.append((tag, record))
            for ticket in record["work_ids"]:
                if _origin_records_supersede(records, None, ticket, old, version):
                    tag_evidence.add((old, ticket, version))
                elif _origin_records_supersede(records, None, ticket, old):
                    # Historical evidence cannot authenticate a different version's tag.
                    tag_evidence.add((old, ticket, None))
    return tag_records, tag_evidence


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


def _origin_records_supersede(
    origin_records, origin_version, ticket, old_version, replacement_version=None, *, tagged=None,
):
    if origin_version == old_version or not SEMVER.fullmatch(old_version):
        return False
    old_matches = [rec for rec in origin_records if rec["version"] == old_version]
    if len(old_matches) != 1:
        return False
    old = old_matches[0]
    if ticket not in old["work_ids"] or old.get("not_shipped") is not True:
        return False
    for new in origin_records:
        version = new["version"]
        if replacement_version is not None and version != replacement_version:
            continue
        if (
            ticket not in new["work_ids"]
            or not isinstance(new.get("release"), dict)
            or new["release"].get("supersedes") != old_version
            or not SEMVER.fullmatch(version)
            or _version_tuple(version) <= _version_tuple(old_version)
            or sum(rec["version"] == version for rec in origin_records) != 1
            or (tagged is not None and (old_version, ticket, version) not in tagged)
        ):
            continue
        if origin_version is not None and not set(old["work_ids"]).issubset(new["work_ids"]):
            continue
        if not new.get("not_shipped"):
            return True
        if new.get("not_shipped") is True and _origin_records_supersede(
            origin_records, origin_version, ticket, version, tagged=tagged,
        ):
            return True
    return False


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


def _tag_prefixes(ticket, old_version):
    if old_version:
        return (
            f"{ticket} 已有版本 {old_version}，",
            f"{ticket} already has version {old_version}: ",
        )
    return f"{ticket} ", f"{ticket} "


def verify_delivery_record(
    deliveries,
    ticket,
    version,
    *,
    label_zh="docs/development/deliveries.md",
    label_en="docs/development/deliveries.md",
    zh_prefix=None,
    en_prefix=None,
):
    zh_prefix = f"{ticket} " if zh_prefix is None else zh_prefix
    en_prefix = f"{ticket} " if en_prefix is None else en_prefix
    parsed = parse_delivery_blocks(deliveries, label_zh, label_en, ticket)
    matching = [record for _, record in parsed if record["version"] == version]
    if len(matching) != 1 or ticket not in matching[0]["work_ids"] or matching[0].get("not_shipped") is True:
        raise ValueError(
            f"{zh_prefix}{label_zh} 未包含版本 {version} 的唯一有效紀錄（票號 {ticket}） / "
            f"{en_prefix}{label_en} must have exactly one valid record for version {version} naming {ticket}"
        )
    return matching[0]


def verify_changelog_version(changelog, version, scope):
    matches = re.findall(rf"(?m)^## {re.escape(version)}(?:\s|$)", changelog)
    if len(matches) != 1:
        raise ValueError(
            f"{scope} CHANGELOG.md 須有且僅有一筆版本 {version} 的標題（目前有 {len(matches)} 筆） / "
            f"{scope} CHANGELOG.md must have exactly one heading for version {version} (found {len(matches)})"
        )


def verify_tagged_release(root, ticket, version, commit, *, old_version=None):
    zh_prefix, en_prefix = _tag_prefixes(ticket, old_version)
    if not version or not SEMVER.fullmatch(version):
        raise ValueError(
            f"{zh_prefix}版本號無效：{version!r} / {en_prefix}invalid version {version!r}"
        )
    tag = f"v{version}"
    try:
        tag_commit = git_run(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    except ValueError:
        raise ValueError(
            f"{zh_prefix}找不到標籤 {tag} / {en_prefix}tag {tag} not found"
        ) from None
    if not commit or commit.startswith("-"):
        raise ValueError(
            f"{zh_prefix}提交編號無效：{commit!r} / {en_prefix}invalid commit {commit!r}"
        )
    try:
        given_commit = git_run(root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    except ValueError:
        raise ValueError(
            f"{zh_prefix}找不到提交 {commit} / {en_prefix}commit {commit} not found"
        ) from None
    if given_commit != tag_commit:
        raise ValueError(
            f"{zh_prefix}提交 {commit}（{given_commit[:7]}）與標籤 {tag}（{tag_commit[:7]}）不符 / "
            f"{en_prefix}commit {commit} ({given_commit[:7]}) "
            f"does not match tag {tag} ({tag_commit[:7]})"
        )
    deliveries = read_git_blob(
        root,
        tag_commit,
        "docs/development/deliveries.md",
        ticket,
        source_zh=f"標籤 {tag}",
        source_en=f"tag {tag}",
    )
    verify_delivery_record(
        deliveries,
        ticket,
        version,
        label_zh=f"標籤 {tag} 的 docs/development/deliveries.md",
        label_en=f"tag {tag} docs/development/deliveries.md",
        zh_prefix=zh_prefix,
        en_prefix=en_prefix,
    )
    return deliveries


def read_supersede_ledger(root, ticket, old_version, version, commit):
    deliveries = verify_tagged_release(root, ticket, version, commit, old_version=old_version)
    check_old_version_not_in_origin_main(root, ticket, old_version, replacement_version=version)
    return deliveries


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


def read_worktree_file(path):
    read_flags = os.O_RDONLY | (os.O_NOFOLLOW if hasattr(os, "O_NOFOLLOW") else 0)
    fd = os.open(path, read_flags)
    try:
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        handle = os.fdopen(fd, "r", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        return handle.read(), mode


def classify_worktree_files(root, old, new):
    safe = []
    changed = []
    for name in FILES:
        path = root / name
        if path.is_symlink():
            changed.append(name)
            continue
        try:
            current_text, _ = read_worktree_file(path)
        except (OSError, UnicodeDecodeError):
            changed.append(name)
            continue
        if current_text in (old[name], new[name]):
            safe.append(name)
        else:
            changed.append(name)
    return safe, changed


def is_stopped_release_leftover(root, changed_files, scope, *, git_fn=None):
    if not changed_files or not set(changed_files).issubset(FILES):
        return False
    runner = git_fn if git_fn is not None else (lambda *args: git_run(root, *args))
    try:
        parent_parts = runner("rev-list", "--parents", "-n", "1", "HEAD").split()
        if len(parent_parts) != 2:
            return False
        head_commit, parent_commit = parent_parts
        diff_output = runner(
            "diff-tree", "-z", "--no-commit-id", "--name-only", "--no-renames", "-r", head_commit,
        )
        committed_files = {entry for entry in diff_output.split("\0") if entry}
        if committed_files != set(FILES):
            return False
        head_texts = {name: read_git_blob(root, head_commit, name, scope) for name in FILES}
        head_version = head_texts["VERSION"].strip()
        if not SEMVER.fullmatch(head_version):
            return False
        tag_commit = runner("rev-parse", "--verify", f"refs/tags/v{head_version}^{{commit}}")
        if tag_commit != head_commit:
            return False
        parsed = parse_delivery_blocks(
            head_texts["docs/development/deliveries.md"],
            "HEAD 的 docs/development/deliveries.md",
            "HEAD docs/development/deliveries.md",
            scope,
        )
        if not any(
            record["version"] == head_version and record.get("not_shipped") is not True
            for _, record in parsed
        ):
            return False
        parent_texts = {name: read_git_blob(root, parent_commit, name, scope) for name in FILES}
        _, changed_worktree = classify_worktree_files(root, parent_texts, head_texts)
        if changed_worktree:
            return False
        for name in FILES:
            index_text = read_git_blob(root, "", name, scope)
            if index_text not in (parent_texts[name], head_texts[name]):
                return False
    except (OSError, ValueError):
        return False
    return True


def format_recovery(version, ticket_ids, commit, exc, *, restore_files=None):
    ids = " ".join(ticket_ids)
    lines = [
        f"版本 {version} 已建立，但後續步驟失敗：{exc} / "
        f"Release {version} exists, but a later step failed: {exc}",
    ]
    if restore_files is not None:
        safe, changed = restore_files
        if changed:
            changed_names = ", ".join(changed)
            lines.append(
                f"以下檔案有本地變更，請先保留副本：{changed_names} / "
                f"Files changed locally, keep a copy first: {changed_names}"
            )
        if safe:
            lines.append(
                f"復原安全檔案 / Restore safe files: "
                f"git restore --source=HEAD --staged --worktree -- {' '.join(safe)}"
            )
        if changed:
            lines.append(
                f"僅復原已變更檔案的暫存區（保留工作目錄變更）/ "
                f"Restore index only for changed files (keeps worktree edits): "
                f"git restore --source=HEAD --staged -- {' '.join(changed)}"
            )
    lines.extend([
        f"每張票執行（可重複執行）/ Run for each ticket, safe to repeat ({ids}): "
        f"python3 scripts/tickets.py mark-released RIV-NNN {version} {commit}",
        f"然後 / Then: git commit --only -m 'docs: ticket snapshot after {version}' -- TODOS.md",
    ])
    return "\n".join(lines)
