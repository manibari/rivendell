"""Check project names against repo, Claude, and temporary paths."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "platform"))
from monitoring.usage.project_name import cwd_name, project_dir_name


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "home"
    repos = (
        "Code/Chimes/ChimesERP", "Code/Chimes/PTI-ARES",
        "Code/Personal/NPI-DFM-Agent/platform", "Code/Personal/Artcraft/cadcraft",
        "Code/Personal/rivendell", "Code/Personal/mops_dbs",
    )
    for repo in repos:
        (root / repo / ".git").mkdir(parents=True)
    main = root / "Code/Chimes/ChimesERP"
    (main / ".git/worktrees/lane-a").mkdir(parents=True)
    linked = main / ".worktrees/lane-a"
    linked.mkdir(parents=True)
    (linked / ".git").write_text(f"gitdir: {main / '.git/worktrees/lane-a'}\n")
    external_link = root / "Code/Chimes/lane-a"
    external_link.mkdir()
    (external_link / ".git").write_text(f"gitdir: {main / '.git/worktrees/lane-a'}\n")
    (root / "Work/ChimesAI/內部").mkdir(parents=True)
    (root / "Peter/在職碩班").mkdir(parents=True)
    (root / ".local/state/yc-agent-workbench/x").mkdir(parents=True)
    return root


def encoded(path):
    return str(path).replace("/", "-").replace("_", "-").replace(".", "-")


@pytest.mark.parametrize(("relative", "expected"), [
    ("Code/Chimes/ChimesERP/apps/web", "ChimesERP"),
    ("Code/Chimes/PTI-ARES", "PTI-ARES"),
    ("Code/Personal/NPI-DFM-Agent/platform/src", "NPI-DFM-Agent/platform"),
    ("Code/Personal/NPI-DFM-Agent", "Code/Personal"),
    ("Code/Personal/Artcraft/cadcraft", "Artcraft/cadcraft"),
    ("Code/Personal/rivendell", "rivendell"),
    ("Code", "Code"),
    ("Code/Chimes", "Code/Chimes"),
    ("Work/ChimesAI/內部", "Work/ChimesAI"),
    ("Peter/在職碩班", "Peter/在職碩班"),
    (".local/state/yc-agent-workbench/x", "state/yc-agent-workbench"),
])
def test_cwd_names_repos_and_home_folders(home, relative, expected):
    assert cwd_name(str(home / relative), home=home) == expected


def test_linked_and_removed_worktrees_use_main_checkout(home):
    main = home / "Code/Chimes/ChimesERP"
    assert cwd_name(str(main / ".worktrees/lane-a/apps/web"), home=home) == "ChimesERP"
    assert cwd_name(str(home / "Code/Chimes/lane-a/apps/web"), home=home) == "ChimesERP"
    assert cwd_name(str(main / ".worktrees/removed/apps/web"), home=home) == "ChimesERP"
    assert cwd_name(str(main / ".claude/worktrees/removed/apps/web"), home=home) == "ChimesERP"


def test_project_dir_matches_real_folder_with_underscore(home):
    project_dir = encoded(home / "Code/Personal") + "-mops-dbs-apps-web"
    assert project_dir_name(project_dir, home=home) == "mops_dbs"
    assert project_dir_name(encoded(home / "Code/Chimes/ChimesERP") + "-gone", home=home) == "ChimesERP"


@pytest.mark.parametrize("label", [
    "rel-wt", "platform", "chain", "delivery", "sales", "scratchpad", "sketch-a",
])
def test_long_temp_session_uses_encoded_repo(home, label):
    path = f"/private/tmp/claude-501/{encoded(home / 'Code/Chimes/ChimesERP')}/session/scratchpad/{label}"
    assert cwd_name(path, home=home) == "ChimesERP"


def test_short_temp_session_uses_claude_project_only(home):
    path = "/tmp/claude-501/s/id/scratchpad/rel-wt"
    project_dir = encoded(home / "Code/Personal/mops_dbs")
    assert cwd_name(path, project_dir, "claude", home=home) == "mops_dbs"
    assert cwd_name(path, project_dir, "codex", home=home) == "暫存資料夾"


def test_temp_session_without_repo_uses_folder_label(home):
    path = f"/tmp/claude-501/{encoded(home / 'Code')}/session/scratchpad/odb-ws"
    assert cwd_name(path, home=home) == "Code"


def test_external_folder_uses_last_segment(home):
    assert cwd_name("/opt/archive/output", home=home) == "output"


def test_home_folder_is_never_a_repo(home):
    (home / ".git").mkdir()
    assert cwd_name(str(home / "Work/ChimesAI/內部"), home=home) == "Work/ChimesAI"
