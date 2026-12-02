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

    def test_responses_past_the_cap_become_per_request_errors(self):
        cap = 2 + 2 * self.one_size  # room for exactly two answers
        calls = []
        real = Session.handle

        def counting(session, req):
            if isinstance(req, dict):
                calls.append(req.get("id"))
            return real(session, req)

        batch = [
            request(1),
            request(2),
            request(3),
            {"jsonrpc": "2.0", "method": "x"},
            request(4),
        ]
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
        self.assertLessEqual(
            len(json.dumps(responses[:2], ensure_ascii=True)),
            cap,
            "answers that fit stay within the cap",
        )

    def test_full_batch_answers_non_object_items_with_an_error(self):
        with mock.patch.object(mcp_server, "MAX_BATCH_RESPONSE_CHARS", 10):
            responses = self.session.handle([request(1), 7])
        self.assertEqual([r["error"]["code"] for r in responses], [-32000, -32000])
        self.assertIsNone(responses[1]["id"])

    def test_batch_of_only_notifications_has_no_response(self):
        self.assertIsNone(self.session.handle([{"jsonrpc": "2.0", "method": "x"}]))


if __name__ == "__main__":
    unittest.main()
