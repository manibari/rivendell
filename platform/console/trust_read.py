"""Read project command sources without running them."""
import re
from textwrap import dedent

from monitoring.live.mask import mask
from monitoring.system.processes import _SECRET

_HELPERS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport",
            "gcpAuthRefresh", "otelHeadersHelper")
_ENV = {"PATH", "NODE_OPTIONS", "BASH_ENV", "ENV", "ZDOTDIR", "PYTHONSTARTUP",
        "PYTHONPATH", "LD_PRELOAD"}
# The shared mask has a minimum length and only recognizes some xox variants.
_PREFIX = re.compile(r"(?<![A-Za-z0-9_])(?:sk-|ghp_|gho_|github_pat_|xox|AKIA|eyJ)[\w.-]+")
_HEADER = re.compile(r"""(?i)(Authorization:\s+Bearer\s+)[^\s"'`]+""")


def masked(text):
    # Keep the scheme visible. The generic mask treats it as the value.
    parts = _HEADER.split(text)
    for i in range(0, len(parts), 2):
        # Use the process redactor's flag rules without its display length limit.
        clean = _SECRET.sub(r"\1***", parts[i])
        parts[i] = mask(_PREFIX.sub("***", clean))
    for i in range(1, len(parts), 2):
        parts[i] += "***"
    return "".join(parts)


def _takes_value(text):
    last = text.rstrip().rsplit(None, 1)
    if not last:
        return False
    flag = last[-1].strip("'\"")
    return flag.startswith("-") and bool(_SECRET.fullmatch(flag + " X"))


def masked_args(command, args, display):
    result = []
    hide = _takes_value(command)
    for arg in args:
        result.append("***" if hide else display(arg))
        hide = not hide and _takes_value(arg)
    return result


def settings_commands(obj):
    for key in ("statusLine", "subagentStatusLine", "fileSuggestion"):
        if "command" in obj.get(key, {}):
            yield key + ".command", obj[key]["command"]
    for key in _HELPERS:
        if key in obj:
            yield key, obj[key]


def plugins(value):
    if isinstance(value, dict):
        return any(plugins(item) for item in value.values())
    return isinstance(value, list) or bool(value)


def unsafe_env(names):
    for name in sorted(names):
        if name in _ENV or name.startswith("DYLD_"):
            yield "專案設定會改變執行環境：" + name


def front_matter(text):
    """Accept plain top-level keys only. Keep each block for owner review."""
    lines = text.lstrip().splitlines()
    if not lines or not lines[0].startswith("---"):
        return {}
    if lines[0].rstrip() != "---":
        raise ValueError
    end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
    if end is None or any("\t" in line for line in lines[:end]):
        raise ValueError
    blocks = {}
    key = None
    for line in dedent("\n".join(lines[1:end])).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "- ")) and key:
            blocks[key].append(line)
            continue
        match = re.fullmatch(r"([\w-]+) *:(.*)", line)
        if not match or match[1] in blocks:
            raise ValueError
        key = match[1]
        if key not in ("hooks", "mcpServers") and match[2].lstrip().startswith(("{", "[")):
            raise ValueError
        blocks[key] = [line]
    return {key: "\n".join(lines) for key, lines in blocks.items()}


def markdown(data, agent=False):
    text = data.decode("utf-8-sig")
    blocks = front_matter(text)
    if agent:
        if "hooks" in blocks or "mcpServers" in blocks:
            raise ValueError
        return
    if "hooks" in blocks:
        yield "hooks", blocks["hooks"]
    for line in text.splitlines():
        if "!`" in line:
            yield "shell", line


def documents(root, inside, problem):
    """Check links before listing directories, including nested command folders."""
    def walk(folder, skills, parents):
        try:
            target = inside(root, folder)
            if target in parents:
                raise ValueError
            for child in sorted(folder.iterdir()):
                try:
                    resolved = inside(root, child)
                    resolved.stat()
                    if resolved.is_dir():
                        if skills:
                            path = child / "SKILL.md"
                            try:
                                path.lstat()
                            except FileNotFoundError:
                                continue
                            yield path
                        else:
                            yield from walk(child, False, parents | {target})
                    elif not skills and child.name.endswith(".md"):
                        yield child
                except (OSError, ValueError, RuntimeError):
                    problem(child)
        except FileNotFoundError:
            if folder.is_symlink() or parents:
                problem(folder)
        except (OSError, ValueError, RuntimeError):
            problem(folder)

    for name in ("skills", "commands"):
        for path in walk(root / ".claude" / name, name == "skills", set()):
            yield str(path.relative_to(root))
