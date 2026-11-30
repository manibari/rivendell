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


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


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
                found |= json.loads(block).get("version") == version
            except json.JSONDecodeError:
                continue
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
            changed = git("diff", "--name-only", f"{tag}..HEAD").splitlines()
            product_changed = any(path.startswith(PRODUCT) and not path.lower().endswith(".md") for path in changed)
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
