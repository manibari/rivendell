"""Validate release metadata and the local product change gate."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
PRODUCT = ("apps/", "bin/", "platform/", "scripts/", "agents/", "assistant/", "gateway/", "dockerfiles/")


def is_product_file(path):
    return path.startswith(PRODUCT) and not path.lower().endswith(".md")


def has_product_changes(paths):
    return any(is_product_file(path) for path in paths)


def is_nul_command(args):
    options = args[:args.index("--")] if "--" in args else args
    return "-z" in options


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, encoding="utf-8", capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout if is_nul_command(args) else result.stdout.strip()


def git_nul(run_git, *args):
    cmd = args if is_nul_command(args) else (args[0], "-z", *args[1:])
    output = run_git(*cmd)
    return [entry for entry in output.split("\0") if entry]


def check(since_tag=False):
    errors = []
    warnings = []
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not SEMVER.fullmatch(version):
        errors.append("VERSION 格式錯誤 / VERSION must use MAJOR.MINOR.PATCH")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    if not re.search(r"(?m)^## Unreleased\s*$", changelog):
        errors.append("缺少未發布段落 / CHANGELOG.md needs ## Unreleased")
    if SEMVER.fullmatch(version) and not re.search(rf"(?m)^## {re.escape(version)}\s", changelog):
        errors.append(f"缺少版本段落 / CHANGELOG.md needs ## {version} heading")
    if SEMVER.fullmatch(version) and tuple(map(int, version.split("."))) > (0, 3, 0):
        deliveries = (ROOT / "docs/development/deliveries.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```json\s*\n(.*?)\n```", deliveries, re.DOTALL)
        found = False
        for block in blocks:
            try:
                record = json.loads(block)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            if "not_shipped" in record and not isinstance(record["not_shipped"], bool):
                errors.append("交付紀錄 not_shipped 格式錯誤 / deliveries.md not_shipped must be a boolean")
            release_meta = record.get("release")
            if isinstance(release_meta, dict) and "supersedes" in release_meta:
                superseded = release_meta["supersedes"]
                if not isinstance(superseded, str) or not SEMVER.fullmatch(superseded):
                    errors.append("交付紀錄 supersedes 格式錯誤 / deliveries.md supersedes must use MAJOR.MINOR.PATCH")
            if record.get("version") == version and not record.get("not_shipped"):
                found = True
        if not found:
            errors.append(f"缺少交付記錄 / deliveries.md needs version {version}")
    if since_tag:
        try:
            tag = git("describe", "--tags", "--match", "v[0-9]*", "--abbrev=0", "HEAD")
        except ValueError as exc:
            if "No names found" in str(exc) or "No tags can describe" in str(exc) or "No annotated tags" in str(exc):
                warnings.append("尚無版本標籤，首次發布會建立 / No version tag yet; the first release creates one")
                tag = None
            else:
                raise
        if tag:
            changed = git_nul(git, "diff", "--no-renames", "--name-only", f"{tag}..HEAD")
            product_changed = has_product_changes(changed)
            if product_changed and version == tag[1:]:
                errors.append("產品程式碼變更但版本未更新 / Product code changed since the newest tag without a VERSION bump")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since-tag", action="store_true")
    args = parser.parse_args()
    try:
        errors, warnings = check(args.since_tag)
    except (OSError, ValueError) as exc:
        errors, warnings = [f"無法檢查版本：{exc} / Cannot check version: {exc}"], []
    for warning in warnings:
        print(warning, file=sys.stderr)
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print("版本檢查通過 / Version check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
