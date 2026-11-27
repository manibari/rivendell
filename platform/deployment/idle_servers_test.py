import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from idle_servers import (Proc, Server, classify, inbound_counts, kill_plan,  # noqa: E402
                          managed, parse_etime)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
DAY = 86400


class IdleServersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.lane = self.base / "repo" / ".worktrees" / "lane"
        self.lane.mkdir(parents=True)
        self.scope = [str(self.base)]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, servers, procs, last, lpids=frozenset(), inbound=None):
        out = classify(servers, procs, set(lpids), inbound or {}, NOW, 24,
                       activity_of=lambda folder: (folder, last), scope=self.scope)
        return {d.pid: d for d in out}

    def _procs(self, *rows):
        return {r[0]: Proc(*r) for r in rows}

    def test_parse_etime(self) -> None:
        self.assertEqual(parse_etime("05:10"), 310)
        self.assertEqual(parse_etime("02:00:01"), 7201)
        self.assertEqual(parse_etime("9-11:58:03"), 9 * DAY + 11 * 3600 + 58 * 60 + 3)

    def test_idle_for_a_day_stops(self) -> None:
        procs = self._procs((10, 1, 10, 3 * DAY, "next-server"))
        out = self._run([Server(10, [3114], str(self.lane), "next-server", 3 * DAY)], procs,
                        NOW - timedelta(days=9))
        self.assertEqual(out[10].action, "stop")
        self.assertEqual(out[10].idle_hours, 9 * 24)

    def test_recent_change_or_young_server_keeps(self) -> None:
        procs = self._procs((10, 1, 10, 3 * DAY, "python"), (11, 1, 11, 3600, "python"))
        out = self._run([Server(10, [8112], str(self.lane), "python", 3 * DAY)], procs,
                        NOW - timedelta(hours=2))
        self.assertEqual(out[10].action, "keep")
        out = self._run([Server(11, [8113], str(self.lane), "python", 3600)], procs,
                        NOW - timedelta(days=9))
        self.assertEqual(out[11].action, "keep")

    def test_launchd_service_is_skipped(self) -> None:
        procs = self._procs((20, 1, 20, 30 * DAY, "next-server"), (21, 20, 20, 30 * DAY, "node"))
        out = self._run([Server(21, [3150], str(self.lane), "node", 30 * DAY)], procs,
                        NOW - timedelta(days=30), lpids={20})
        self.assertEqual(out[21].action, "skip")

    def test_server_with_a_user_connection_keeps(self) -> None:
        procs = self._procs((10, 1, 10, 3 * DAY, "python"))
        out = self._run([Server(10, [8114], str(self.lane), "python", 3 * DAY)], procs,
                        NOW - timedelta(days=9), inbound={10: 2})
        self.assertEqual(out[10].action, "keep")

    def test_deleted_folder_stops(self) -> None:
        procs = self._procs((10, 1, 10, 3600, "node"))
        gone = self.base / "removed-worktree"
        out = self._run([Server(10, [3115], str(gone), "node", 3600)], procs, None)
        self.assertEqual(out[10].action, "stop")

    def test_outside_scope_is_ignored(self) -> None:
        procs = self._procs((10, 1, 10, 3 * DAY, "node"))
        out = self._run([Server(10, [5000], "/somewhere/else", "node", 3 * DAY)], procs, None)
        self.assertEqual(out, {})

    def test_kill_plan_takes_the_group_only_when_it_holds_dev_tools(self) -> None:
        procs = self._procs((30, 1, 30, DAY, "npm"), (31, 30, 30, DAY, "node"),
                            (32, 31, 30, DAY, "next-server"))
        self.assertEqual(kill_plan(32, procs), (30, [30, 31, 32]))
        procs = self._procs((40, 1, 40, DAY, "claude"), (41, 40, 40, DAY, "python"),
                            (42, 41, 40, DAY, "python"))
        self.assertEqual(kill_plan(41, procs), (None, [41, 42]))

    def test_managed_walks_up_to_a_launch_agent(self) -> None:
        procs = self._procs((50, 1, 50, DAY, "npm"), (51, 50, 50, DAY, "node"))
        self.assertTrue(managed(51, procs, {50}))
        self.assertFalse(managed(51, procs, {99}))

    def test_inbound_from_the_same_checkout_does_not_count(self) -> None:
        servers = [Server(10, [8040], "/r/api", "python", DAY)]
        socks = [
            (10, "127.0.0.1:8040", "127.0.0.1:50001"),  # from the worker, same checkout
            (11, "127.0.0.1:50001", "127.0.0.1:8040"),
            (10, "127.0.0.1:8040", "127.0.0.1:50002"),  # from a browser
            (12, "127.0.0.1:50002", "127.0.0.1:8040"),
            (10, "127.0.0.1:55555", "127.0.0.1:5432"),  # its own database pool: outbound
        ]
        cwds = {10: "/r/api", 11: "/r/worker", 12: "/Applications/Chrome"}
        counts = inbound_counts(servers, socks, peer_cwd=lambda pids: cwds, root_of=lambda f: "/r")
        self.assertEqual(counts, {10: 1})


if __name__ == "__main__":
    unittest.main()
