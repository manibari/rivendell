import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from idle_containers import (Container, classify, last_commit, project_folders,  # noqa: E402
                             repo_root, resolve)
from port_registry import Claim  # noqa: E402

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


class IdleContainersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.active = base / "active"
        self.idle = base / "idle"
        for d in (self.active, self.idle):
            d.mkdir()
        self.commits = {str(self.active): NOW - timedelta(days=2),
                        str(self.idle): NOW - timedelta(days=9)}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _classify(self, containers, claims=()):
        return {d.name: d for d in classify(containers, list(claims), NOW, 7,
                                             root_of=lambda f: f, commit_of=self.commits.get)}

    def test_recent_commit_keeps_and_old_commit_stops(self) -> None:
        out = self._classify([Container("a-db", folder=str(self.active)),
                              Container("i-db", folder=str(self.idle))])
        self.assertEqual(out["a-db"].action, "keep")
        self.assertEqual(out["i-db"].action, "stop")
        self.assertEqual(out["i-db"].age_days, 9)

    def test_missing_label_folder_falls_back_to_ports_conf(self) -> None:
        claims = [Claim(5060, "people", "db", "docker:people-db"),
                  Claim(8060, "people", "api", str(self.idle))]
        out = self._classify([Container("people-db", folder="/gone/people")], claims)
        self.assertEqual(out["people-db"].action, "stop")
        self.assertEqual(out["people-db"].root, str(self.idle))

    def test_sibling_in_same_compose_project(self) -> None:
        out = self._classify([Container("m-api", folder="/gone/mops", compose_project="mops"),
                              Container("m-db", folder=str(self.idle), compose_project="mops")])
        self.assertEqual(out["m-api"].root, str(self.idle))
        self.assertEqual(out["m-api"].action, "stop")

    def test_no_owner_is_unknown_and_not_stopped(self) -> None:
        out = self._classify([Container("lonely-db")])
        self.assertEqual(out["lonely-db"].action, "unknown")
        self.assertIn("docker:lonely-db", out["lonely-db"].reason)

    def test_no_commit_history_is_unknown(self) -> None:
        empty = Path(self.tmp.name).resolve() / "empty"
        empty.mkdir()
        out = self._classify([Container("e-db", folder=str(empty))])
        self.assertEqual(out["e-db"].action, "unknown")

    def test_just_started_container_is_kept_unless_crash_looping(self) -> None:
        fresh = NOW - timedelta(hours=1)
        out = self._classify([
            Container("new-db", folder=str(self.idle), started_at=fresh),
            Container("loop-db", folder=str(self.idle), started_at=fresh, restarting=True)])
        self.assertEqual(out["new-db"].action, "keep")
        self.assertEqual(out["loop-db"].action, "stop")

    def test_project_folders_skips_docker_and_app_owners(self) -> None:
        claims = [Claim(1, "p", "a", "docker:x"), Claim(2, "p", "b", "app:Code"),
                  Claim(3, "p", "c", str(self.active))]
        self.assertEqual(project_folders(claims), {"p": str(self.active)})

    def test_folder_of_repos_uses_the_newest_commit(self) -> None:
        parent = Path(self.tmp.name).resolve() / "multi"
        for name, stamp in (("old", "2026-11-01T00:00:00Z"), ("new", "2026-11-25T00:00:00Z")):
            repo = parent / name
            repo.mkdir(parents=True)
            env = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp,
                   "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x"],
                           check=True, env=env)
        self.assertEqual(repo_root(str(parent)), str(parent))
        self.assertEqual(last_commit(str(parent)), datetime(2026, 11, 25, tzinfo=timezone.utc))

    def test_folder_that_is_not_a_repo(self) -> None:
        found = resolve([Container("x", folder=str(self.active))], [], root_of=lambda f: None)
        self.assertIsNone(found["x"][0])
        self.assertIn("不是 git repo", found["x"][1])


if __name__ == "__main__":
    unittest.main()
