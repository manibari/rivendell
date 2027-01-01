import json
import unittest
from unittest.mock import patch

from scripts import release, release_guard


TICKET = "RIV-092"
OLD, NEXT, LAST = "0.30.1", "0.30.2", "0.30.3"
ROW = {"id": TICKET, "version": "-"}


def record(version, previous=None, marked=False, ticket=TICKET):
    item = {"version": version, "work_ids": [ticket]}
    if previous:
        item["release"] = {"supersedes": previous}
    if marked:
        item["not_shipped"] = True
    return item


def tags(ledgers):
    refs = []
    blobs = []
    for version, records in ledgers.items():
        refs.append(f"refs/tags/v{version}\tcommit\tsha{version}\t\t\t.")
        text = "".join(f"```json\n{json.dumps(item)}\n```\n" for item in records).encode()
        blobs.append(f"oid blob {len(text)}\n".encode() + text + b"\n")
    return release_guard.read_tag_deliveries(
        ".", TICKET, git_fn=lambda *args: "\n".join(refs),
        git_bytes_fn=lambda *args, **kwargs: b"".join(blobs),
    )


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(release, "_release_commit_hint", return_value="abc"))
        self.old = record(OLD, marked=True)
        self.next = record(NEXT, OLD)

    def test_unconfirmed_marks(self):
        for source in ("branch", "main", "tag", "tag_only"):
            for other in ([], [record(NEXT, OLD, ticket="RIV-093")],
                          [record(NEXT, OLD, marked=True)], [record("0.30.0", OLD)]):
                with self.subTest(source=source, other=other):
                    records = [self.old, *other]
                    ledgers = {OLD: [record(OLD)]} if source == "tag" else {}
                    if source.startswith("tag"):
                        ledgers[LAST] = records
                    with self.assertRaisesRegex(ValueError, "mark-released"):
                        release.check_recorded_release(
                            ROW, records if source == "main" else [],
                            records if source == "branch" else [], *tags(ledgers),
                        )

    def test_unrelated_release_does_not_validate_a_mark(self):
        for replacement in (record(NEXT), record(NEXT, "0.30.0")):
            branch = [self.old, replacement]
            with self.subTest(replacement=replacement):
                self.assertFalse(release_guard._origin_records_supersede(
                    branch, None, TICKET, OLD,
                ))
                with self.assertRaisesRegex(ValueError, OLD):
                    release.check_recorded_release(ROW, [], [], *tags({LAST: branch}))

    def test_tag_own_mark_alone_refused(self):
        with self.assertRaisesRegex(ValueError, OLD):
            release.check_recorded_release(ROW, [], [], *tags({OLD: [self.old]}))

    def test_branch_requires_matching_tag(self):
        branch = [self.old, self.next]
        for ledgers in ({}, {NEXT: [self.next]}, {NEXT: [self.old, record(NEXT)]},
                        {LAST: branch}):
            with self.subTest(ledgers=ledgers):
                own, evidence = tags(ledgers)
                self.assertFalse(release_guard._origin_records_supersede(
                    branch, None, TICKET, OLD, tagged=evidence,
                ))
                with self.assertRaisesRegex(ValueError, "mark-released"):
                    release.check_recorded_release(ROW, [], branch, own, evidence)

    def test_chain(self):
        chain = [self.old, record(NEXT, OLD, marked=True), record(LAST, NEXT)]
        own, evidence = tags({OLD: [record(OLD)], NEXT: [self.old, self.next], LAST: chain})
        for tagged in (None, evidence):
            self.assertTrue(release_guard._origin_records_supersede(
                chain, None, TICKET, OLD, tagged=tagged,
            ))
        release.check_recorded_release(dict(ROW, version=LAST), chain, chain, own, evidence)
        with self.assertRaisesRegex(ValueError, LAST):
            release.check_recorded_release(ROW, chain, chain, own, evidence)
