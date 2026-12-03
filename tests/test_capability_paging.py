"""find_capabilities builds only the requested page (review F-4): memory is bounded by the page,
not by how many capabilities the inventory holds, and paging answers stay the same."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import capabilities, cli
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context

COUNT = 40


class CapabilityPagingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "repo"
        for n in range(COUNT):
            path = root / "skills" / f"s{n:02d}" / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text(
                f"---\nname: s{n:02d}\ndescription: shared widget number {n}\n---\n"
            )
        db_path = Path(tmp.name) / "inv.sqlite"
        db = cli.connect(db_path)
        cli.scan(db, root)
        db.close()
        self.context = Context(db_path)
        self.addCleanup(self.context.close)

    def page(self, offset, limit):
        return find_capabilities(
            self.context, {"query": "widget", "offset": offset, "limit": limit}
        )

    def test_pages_are_the_same_slices_as_before(self):
        everything = [f"s{n:02d}" for n in range(COUNT)]
        for offset, limit in ((0, 5), (17, 10), (35, 5), (30, 10), (39, 20)):
            with self.subTest(offset=offset, limit=limit):
                out = self.page(offset, limit)
                self.assertEqual(
                    [r["capability_id"] for r in out["results"]],
                    everything[offset : offset + limit],
                )
                more = offset + limit < COUNT
                self.assertEqual(out["has_more"], more)
                self.assertEqual(out["next_offset"], offset + limit if more else None)
        past = self.page(COUNT, 5)
        self.assertEqual(past["results"], [])
        self.assertEqual(past["empty_result"]["kind"], "end_of_pagination")

    def test_matching_stops_one_past_the_page(self):
        real = capabilities._match_report
        with mock.patch.object(capabilities, "_match_report", side_effect=real) as spy:
            out = self.page(0, 5)
        self.assertTrue(out["has_more"])
        self.assertEqual(spy.call_count, 6)
