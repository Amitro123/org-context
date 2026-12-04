"""JSON-RPC batches stay within a total response size (review F-3)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import cli, mcp_server
from org_context.inventory_context import Context
from org_context.mcp_server import Session


def request(rid, name="list_projects"):
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


class BatchLimitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        (base / "repo").mkdir()
        (base / "repo/README.md").write_text("# repo\n")
        db_path = str(base / "inventory.sqlite")
        db = cli.connect(db_path)
        cli.scan(db, base / "repo")
        db.close()
        self.context = Context(db_path)
        self.addCleanup(self.context.close)
        self.session = Session(self.context)
        self.session.handle(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "x",
                    "capabilities": {},
                    "clientInfo": {},
                },
            }
        )
        one = self.session.handle(request(1))
        self.one_size = len(json.dumps(one, ensure_ascii=True)) + 1

    def test_small_batches_are_unchanged(self):
        responses = self.session.handle([request(i) for i in range(1, 6)])
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5])
        self.assertTrue(all("result" in r for r in responses))

    @staticmethod
    def error_size(rid):
        envelope = mcp_server.error(rid, -32000, mcp_server.BATCH_LIMIT_MESSAGE)
        return len(json.dumps(envelope, ensure_ascii=True)) + 1

    def within(self, responses, cap):
        self.assertLessEqual(len(json.dumps(responses, ensure_ascii=True)), cap)

    def test_responses_past_the_cap_become_per_request_errors(self):
        notification = {"jsonrpc": "2.0", "method": "x"}
        # Room for two answers plus the errors the remaining items may still need.
        cap = (
            2
            + 2 * self.one_size
            + self.error_size(3)
            + self.error_size(None)
            + self.error_size(4)
        )
        calls = []
        real = Session.handle

        def counting(session, req):
            if isinstance(req, dict):
                calls.append(req.get("id"))
            return real(session, req)

        batch = [request(1), request(2), request(3), notification, request(4)]
        with (
            mock.patch.object(mcp_server, "MAX_BATCH_RESPONSE_CHARS", cap),
            mock.patch.object(Session, "handle", counting),
        ):
            responses = self.session.handle(batch)
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4])
        self.assertTrue(all("result" in r for r in responses[:2]))
        for r in responses[2:]:
            self.assertEqual(r["error"]["code"], -32000)
            self.assertIn("Resend it", r["error"]["message"])
        self.assertNotIn(4, calls, "requests after the cap are not executed")
        self.within(responses, cap)

    def test_the_whole_batch_stays_within_the_cap_at_every_size(self):
        # The cap holds for every cap from "errors only" upwards, including the errors added
        # after the cap is reached and the notifications after it (which get no reply).
        notification = {"jsonrpc": "2.0", "method": "x"}
        batch = [request(1), request(2), notification, request(3), 7]
        floor = 2 + sum(self.error_size(rid) for rid in (1, 2, None, 3, None))
        for cap in range(floor, floor + 3 * self.one_size, 37):
            with mock.patch.object(mcp_server, "MAX_BATCH_RESPONSE_CHARS", cap):
                responses = self.session.handle(batch)
            self.within(responses, cap)
            self.assertEqual([r["id"] for r in responses], [1, 2, 3, None], cap)

    def test_full_batch_answers_non_object_items_with_an_error(self):
        cap = 2 + self.error_size(1) + self.error_size(None)
        with mock.patch.object(mcp_server, "MAX_BATCH_RESPONSE_CHARS", cap):
            responses = self.session.handle([request(1), 7])
        self.assertEqual([r["error"]["code"] for r in responses], [-32000, -32000])
        self.assertIsNone(responses[1]["id"])
        self.within(responses, cap)

    def test_a_cap_below_the_errors_alone_gives_one_bounded_error(self):
        cap = 2 + self.error_size(1) + self.error_size(None) - 1
        with mock.patch.object(mcp_server, "MAX_BATCH_RESPONSE_CHARS", cap):
            responses = self.session.handle([request(1), 7])
        self.assertEqual(len(responses), 1)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[0]["error"]["code"], -32000)

    def test_batch_of_only_notifications_has_no_response(self):
        self.assertIsNone(self.session.handle([{"jsonrpc": "2.0", "method": "x"}]))


if __name__ == "__main__":
    unittest.main()
