"""Review direct project commands. This does not follow scripts started by
other scripts or inspect user hooks in ~/.claude.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
from urllib.parse import urlsplit

from . import trust_read
from .talk_store import database, lookup, registered

_SETTINGS = (".claude/settings.json", ".claude/settings.local.json", ".mcp.json")
_AGENT = ".claude/agents/drafter.md"
_READ = "無法讀取專案檔案"
_JSON = "專案設定的 JSON 格式錯誤"
_CHANGED = "專案檔案已變更，請重新檢查並核准"
_UNKNOWN = "無法安全判讀指令"
_SCHEMA = """CREATE TABLE IF NOT EXISTS approvals (
    project TEXT PRIMARY KEY, repo TEXT, folder TEXT, fingerprint TEXT, approved_by TEXT)"""


class Refused(ValueError):
    """Safe for display."""


def _url(value):
    try:
        parts = urlsplit(value)
        if parts.scheme and parts.hostname:
            return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{parts.path}"
    except ValueError:
        pass
    raise Refused("無法安全判讀網址")


def _display(value):
    clean = re.sub(r"""[a-zA-Z][\w+.-]*://[^\s'"]+""", lambda m: _url(m[0]), value)
    return trust_read.masked(clean)


def _invalid_constant(value):
    raise ValueError


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _inside(root, path):
    target = path.resolve()
    if not target.is_relative_to(root):
        raise Refused("檔案位於專案目錄外")
    return target


def _arguments(command):
    if any(c in command for c in ("\n", "\r", "`", "$(", "\x00")):
        raise Refused(_UNKNOWN)
    try:
        return shlex.split(command)
    except ValueError:
        raise Refused(_UNKNOWN) from None


def _path(word):
    for prefix in ("$CLAUDE_PROJECT_DIR/", "${CLAUDE_PROJECT_DIR}/"):
        if word.startswith(prefix):
            return word[len(prefix):], True
    return word, False


class _Review:
    def __init__(self, root):
        self.root = root
        self.files = {}
        self.commands = []
        self.hooks = []
        self.servers = []
        self.unresolved = []
        self.names = {"env": set(), "headers": set()}

    def read(self, name, optional=False):
        path = self.root / name
        try:
            target = _inside(self.root, path)
            relative = str(target.relative_to(self.root))
            try:
                mode = target.stat().st_mode
            except FileNotFoundError:
                self.files[name] = (relative, None)
                if optional and not path.is_symlink():
                    return None
                raise Refused("找不到檔案") from None
            if not stat.S_ISREG(mode) or not mode & 0o444:
                raise Refused(_READ)
            data = target.read_bytes()
            self.files[name] = (relative, hashlib.sha256(data).hexdigest())
            return data
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, Refused) else _READ
            self.files.setdefault(name, (None, None))
            self.unresolved.append({"file": _display(name), "reason": reason})
            return None

    def command(self, args):
        cwd = self.root

        def locate(word):
            suffix, absolute = _path(word)
            if re.search(r"[$~*?{}\[\]]", suffix):
                raise Refused(_UNKNOWN)
            return (self.root if absolute else cwd) / suffix

        if args[:1] == ["cd"] and args[2:3] == ["&&"]:
            cwd = _inside(self.root, locate(args[1]))
            if not cwd.is_dir():
                raise Refused("找不到工作目錄")
            args = args[3:]
        if not args or any(re.search(r"[;&|<>\n`]", a) or "$(" in a for a in args):
            raise Refused(_UNKNOWN)
        program = Path(args[0]).name
        if not program or program in ("eval", "source", "env", "exec", "command"):
            raise Refused(_UNKNOWN)
        interpreter = program in ("bash", "sh", "zsh", "python", "python3", "node")
        executable = locate(args[0])
        if Path(args[0]).is_absolute() and not executable.is_relative_to(self.root):
            # An external interpreter can still start a project script.
            if not interpreter or not executable.is_file():
                raise Refused(_UNKNOWN)
        elif "/" in args[0] or "." in program or executable.is_file() or executable.is_symlink():
            self.read(str(executable.relative_to(self.root)))
        elif not re.fullmatch(r"[\w-]+", program):
            raise Refused(_UNKNOWN)
        if interpreter:
            if args[1:2] == ["--"]:
                args = args[1:]
            if len(args) < 2 or args[1].startswith("-"):
                raise Refused(_UNKNOWN)
            self.read(str(locate(args[1]).relative_to(self.root)))
        elif len(args) > 1 and any(
                "/" in a or a.endswith((".sh", ".py", ".mjs", ".js")) for a in args[1:]):
            raise Refused(_UNKNOWN)

    def environment(self, source, item):
        for reason in trust_read.unsafe_env(item.get("env", {}).keys()):
            self.unresolved.append(dict(file=source, reason=reason))

    def record(self, source, item, row, is_server=False):
        self.environment(source, item)
        for key in self.names:
            names = sorted(item.get(key, {}).keys())
            self.names[key].update(names)
            row[key] = names
        if "url" in item:
            row["url"] = _url(item["url"])
        if "command" in item:
            command = item["command"]
            row["command"] = _display(command)
            args = item.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise ValueError
            row["args"] = trust_read.masked_args(command, args, _display)
            try:
                words = [command] if is_server else _arguments(command)
                self.command(words + args)
            except (Refused, ValueError, OSError, RuntimeError) as exc:
                reason = str(exc) if isinstance(exc, Refused) else _UNKNOWN
                self.unresolved.append({"file": source, "reason": reason})
        elif "url" not in item:
            raise Refused(_UNKNOWN)

    def settings(self, source, data):
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                         parse_constant=_invalid_constant)
        for key in self.names:
            self.names[key].update(obj.get(key, {}).keys())
        self.environment(source, obj)
        if any(trust_read.plugins(obj.get(key)) for key in ("enabledPlugins", "extraKnownMarketplaces")):
            self.unresolved.append(dict(file=source, reason="專案設定會載入外掛，無法檢查"))
        for key, command in trust_read.settings_commands(obj):
            row = {}
            self.record(source, {"command": command}, row)
            self.commands.append(dict(file=source, key=key, command=row["command"]))
        for event, groups in obj.get("hooks", {}).items():
            if not isinstance(groups, list):
                raise ValueError
            for group in groups:
                if not isinstance(group["hooks"], list):
                    raise ValueError
                for hook in group["hooks"]:
                    row = dict(file=source, event=event, matcher=group.get("matcher", ""))
                    if not isinstance(row["matcher"], str):
                        raise ValueError
                    self.hooks.append(row)
                    self.record(source, hook, row)
        for name, server in obj.get("mcpServers", {}).items():
            row = dict(file=source, name=name)
            self.servers.append(row)
            self.record(source, server, row, True)

    def document(self, name):
        data = self.read(name)
        if data is None:
            return
        try:
            for key, command in trust_read.markdown(data, name == _AGENT):
                closing = "`" if key == "shell" and command.endswith("`") else ""
                text = _display(command.removesuffix(closing)) + closing
                self.commands.append(dict(file=_display(name), key=key, command=text))
        except ValueError:
            reason = ("總管設定檔裡有 hook 或 MCP，請移到專案設定" if name == _AGENT
                      else "無法安全判讀技能或指令檔")
            self.unresolved.append(dict(file=_display(name), reason=reason))

    def result(self):
        def problem(path):
            self.unresolved.append(dict(file=_display(str(path.relative_to(self.root))), reason=_READ))

        self.document(_AGENT)
        for name in trust_read.documents(self.root, _inside, problem):
            self.document(name)
        for source in _SETTINGS:
            data = self.read(source, optional=True)
            if data is None:
                continue
            try:
                self.settings(source, data)
            except Refused as exc:
                self.unresolved.append({"file": source, "reason": str(exc)})
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                self.unresolved.append({"file": source, "reason": _JSON})
        manifest = json.dumps(self.files, sort_keys=True).encode()
        return dict(commands=self.commands, hooks=self.hooks, servers=self.servers, agent=_AGENT,
                    files=sorted(_display(k) for k, (_, digest) in self.files.items() if digest),
                    unresolved=self.unresolved, fingerprint=hashlib.sha256(manifest).hexdigest(),
                    **{k: sorted(v) for k, v in self.names.items()})


def inspect(path):
    """Return names and commands, never the file bodies or environment values."""
    try:
        root = Path(path).resolve(strict=True)
        if root.is_dir():
            return _Review(root).result()
    except Exception:
        pass
    raise Refused(_READ)


def fingerprint(path):
    return inspect(path)["fingerprint"]


def _git(path, *args):
    try:
        return subprocess.run(
            ["git", *args], cwd=path, check=True, timeout=5, text=True,
            env={"PATH": os.environ["PATH"], "GIT_OPTIONAL_LOCKS": "0"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout.rstrip("\n")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Refused("無法確認 Git 儲存庫或預設分支") from None


def _folder(entry):
    path = Path(entry.path).resolve(strict=True)
    if (path / ".git").is_file():
        raise Refused("不可使用連結工作樹")
    if (not (path / ".git").is_dir()
            or _git(path, "rev-parse", "--show-toplevel") != str(path)
            or _git(path, "rev-parse", "--git-common-dir") != ".git"):
        raise Refused("專案目錄不是主要 Git 儲存庫")
    origin = _git(path, "remote", "get-url", "--all", "origin")
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                        + re.escape(entry.repo) + r"(?:\.git)?", origin):
        raise Refused("遠端來源與登記的儲存庫不符")
    default = entry.default_branch
    if not default:
        ref = _git(path, "symbolic-ref", "refs/remotes/origin/HEAD")
        if not ref.startswith("refs/remotes/origin/"):
            raise Refused("無法確認遠端預設分支")
        default = ref.removeprefix("refs/remotes/origin/")
    branch = _git(path, "branch", "--show-current")
    if not branch or branch != default:
        raise Refused(f"目前分支為「{branch or '未連結'}」，請切回預設分支「{default}」")
    return path


def _entry(project, reader):
    try:
        return lookup(project, reader)
    except Exception:
        raise Refused("無法確認專案登記資料") from None


def start_folder(project, *, read_project=registered):
    try:
        return _folder(_entry(project, read_project))
    except Refused:
        raise
    except Exception:
        raise Refused(_READ) from None


def _check(entry):
    path = _folder(entry)
    review = inspect(path)
    if review["unresolved"]:
        raise Refused(review["unresolved"][0]["reason"])
    return str(path), review["fingerprint"]


def approve(project, fingerprint, by, *, read_project=registered):
    """by is the authenticated owner's account ID."""
    try:
        entry = _entry(project, read_project)
        with database() as db:
            db.execute(_SCHEMA)
            folder, current = _check(entry)
            if current != fingerprint:
                raise Refused(_CHANGED)
            if not by:
                raise Refused("缺少核准人")
            db.execute("INSERT OR REPLACE INTO approvals VALUES(?,?,?,?,?)",
                       (project, entry.repo, folder, current, by))
    except Refused:
        raise
    except Exception:
        raise Refused("無法核准專案") from None


def revoke(project):
    try:
        with database() as db:
            db.execute(_SCHEMA)
            db.execute("DELETE FROM approvals WHERE project=?", (project,))
    except Exception:
        raise Refused("無法撤銷專案核准") from None


def may_start(project, *, read_project=registered) -> tuple[bool, str]:
    try:
        entry = _entry(project, read_project)
        with database() as db:
            db.execute(_SCHEMA)
            row = db.execute("SELECT repo, folder, fingerprint FROM approvals WHERE project=?",
                             (project,)).fetchone()
            folder, current = _check(entry)
            if not row:
                return False, "擁有者尚未核准此專案"
            if row != (entry.repo, folder, current):
                return False, _CHANGED
            return True, ""
    except Refused as exc:
        return False, str(exc)
    except Exception:
        return False, "無法確認專案是否已核准"
