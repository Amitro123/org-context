"""Experimental bounded local stdio MCP tools, protocol 2025-03-26."""

import argparse
import json
import logging
import sqlite3
import sys
from typing import Any

from . import __version__
from .capabilities import CAPABILITY_TOOL, find_capabilities
from .discovery import (
    DISCOVERY_TOOLS,
    PAGING,
    snapshot,
)
from .discovery import (
    NAMES as DISCOVERY_NAMES,
)
from .discovery import (
    call as discovery_call,
)
from .evidence_pages import READ_TOOL, add_scan_root, read_evidence
from .inventory_context import CARD_PROJECT_ID_PATTERN, EVIDENCE_KINDS, Context
from .inventory_status import NAME as STATUS_NAME
from .inventory_status import TOOL as STATUS_TOOL
from .inventory_status import status as inventory_status
from .limits import MAX_BATCH_RESPONSE_CHARS, MAX_OFFSET, MAX_RESPONSE_CHARS
from .limits import MAX_MCP_LINE as MAX_LINE
from .wiki_tools import NAMES as WIKI_NAMES
from .wiki_tools import TOOLS as WIKI_TOOLS
from .wiki_tools import blueprints, get_wiki_page, search_wiki

log = logging.getLogger(
    "org_context.mcp"
)  # stderr only: stdout is the protocol channel
VERSION = "2025-03-26"

HARD_LIMIT = 1_048_576
BATCH_LIMIT_MESSAGE = (
    "Batch response size limit reached; this request was not answered. Resend it on its own "
    "or in a smaller batch."
)
PROJECT_SCHEMA = {
    "type": "object",
    "properties": {
        "project_id": {"type": "string", "pattern": "^" + CARD_PROJECT_ID_PATTERN + "$"}
    },
    "required": ["project_id"],
    "additionalProperties": False,
}
CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "project_id": {
            "type": "string",
            "pattern": "^" + CARD_PROJECT_ID_PATTERN + "$",
        },
        "evidence_offset": {"type": "integer", "minimum": 0, "maximum": MAX_OFFSET},
        "evidence_limit": {"type": "integer", "minimum": 1, "maximum": 20},
        "evidence_kind": {"type": "string", "enum": list(EVIDENCE_KINDS)},
        "evidence_path": {"type": "string", "minLength": 1, "maxLength": 256},
    },
    "required": ["project_id"],
    "additionalProperties": False,
}
TOOLS = [
    {
        "name": "project_card",
        "description": "Read scanned project evidence (paged/filterable), dependencies and coverage, or a synthetic reference card. evidence_limit is 1..20. evidence_kind filters evidence only (dependencies are the root dependencies array, not an evidence kind). Workflow evidence carries lexical references only: empty workflow_declarations.references does NOT mean a pipeline does not deploy (deploy steps, IaC and collector configuration are not classified or indexed); read coverage.workflow_body_semantics, deploy_steps_classified, workflow_body.path_mentions (non-authoritative) and coverage.not_indexed_path_patterns_suggested (suggestions, not scan results).",
        "inputSchema": CARD_SCHEMA,
    },
    {
        "name": "get_reference_blueprint",
        "description": "Read a synthetic reference; real scanned projects return not_available unless a reference is separately supported. Takes project_id only; any other property is rejected.",
        "inputSchema": PROJECT_SCHEMA,
    },
]
TOOLS.append(
    {
        "name": "find_projects_using",
        "description": "Find declared package dependencies in scanned inventory; not proof of runtime use. Matching is exact on the declared package name (case-insensitive; - _ . equivalent for python), not on a product family or substring: azure-monitor does not match azure-monitor-ingestion, and opentelemetry is not a package name. An empty result is not evidence that the product is unused; when empty it may include near_miss_hints (suggestions, not matches). An empty page carries empty_result: kind is no_sources_in_scope (nothing of this kind is mapped in the query scope), no_match_in_scope (such declarations exist but none matched) or end_of_pagination (matches exist; the offset is past the last), with scope and source counts. None of them means the thing is absent or unused.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "technology": {"type": "string", "minLength": 1, "maxLength": 160},
                "ecosystem": {"type": "string", "enum": ["python", "npm"]},
                **PAGING,
            },
            "required": ["technology"],
            "additionalProperties": False,
        },
    }
)
TOOLS.extend(DISCOVERY_TOOLS)
TOOLS.append(CAPABILITY_TOOL)
TOOLS.append(STATUS_TOOL)


def error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


class Session:
    def __init__(self, context, evidence_pages=False, wiki=False):
        self.context = context
        self.initialized = False
        self.ready = False
        self.evidence_pages = evidence_pages
        self.wiki = wiki
        self.tools = (
            TOOLS
            + ([READ_TOOL] if evidence_pages else [])
            + (WIKI_TOOLS if wiki else [])
        )

    def _batch(self, items):
        """Answer a batch within MAX_BATCH_RESPONSE_CHARS in total.

        Each response is already capped, but 20 of them could still make one multi-megabyte
        stdout frame. The answer that would pass the cap is replaced by an error, and the
        requests after it are not executed: each gets its own error with its id, so the client
        keeps the answers that fit and knows exactly which requests to resend.
        """

        def envelope(rid):
            return error(rid, -32000, BATCH_LIMIT_MESSAGE)

        def size_of(response):
            return len(json.dumps(response, ensure_ascii=True)) + 1  # + separator

        def limit_error(item):
            # A notification (no id) never gets a reply, not even an error.
            if isinstance(item, dict) and "id" not in item:
                return None
            return envelope(item.get("id") if isinstance(item, dict) else None)

        # Every item may still need its limit error, so their space is reserved up front: the
        # total stays within the cap whichever item the cap is reached at.
        # An item without an id may still be answered (an invalid request gets an error with
        # id null), so every item reserves at least that.
        reserved = [size_of(limit_error(i) or envelope(None)) for i in items]
        pending = sum(reserved)
        responses: list[dict[str, Any]] = []
        total = 2  # the enclosing brackets
        if total + pending > MAX_BATCH_RESPONSE_CHARS:
            # Even the errors alone would not fit: one bounded error for the whole batch.
            return [envelope(None)]
        full = False
        for item, reserve in zip(items, reserved, strict=True):
            pending -= reserve
            if full:
                response = limit_error(item)
                if response is not None:
                    responses.append(response)
                    total += reserve
                continue
            response = self.handle(item)
            if response is None:
                continue
            size = size_of(response)
            if total + size + pending > MAX_BATCH_RESPONSE_CHARS:
                full = True
                response = envelope(response.get("id"))
                size = size_of(response)
            total += size
            responses.append(response)
        return responses or None

    def handle(self, req):
        if isinstance(req, list):
            if not req or len(req) > 20 or any(isinstance(x, list) for x in req):
                return error(None, -32600, "Invalid batch")
            return self._batch(req)
        if not isinstance(req, dict):
            return error(None, -32600, "Invalid request")
        rid = req.get("id")
        if (
            req.get("jsonrpc") != "2.0"
            or not isinstance(req.get("method"), str)
            or (
                "id" in req
                and (isinstance(rid, bool) or not isinstance(rid, (int, str)))
            )
        ):
            return error(None, -32600, "Invalid request")
        method = req["method"]
        params = req.get("params", {})
        if "id" not in req:
            if method == "notifications/initialized" and self.initialized:
                self.ready = True
            return None
        if not isinstance(params, dict):
            return error(rid, -32602, "Parameters must be an object")
        value: dict[str, Any]
        if method == "initialize":
            if self.initialized:
                return error(rid, -32600, "Already initialized")
            if (
                not isinstance(params.get("protocolVersion"), str)
                or not isinstance(params.get("capabilities"), dict)
                or not isinstance(params.get("clientInfo"), dict)
            ):
                return error(rid, -32602, "Invalid initialization")
            self.initialized = True
            value = {
                "protocolVersion": VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "org-context", "version": __version__},
            }
        elif method == "ping":
            value = {}
        elif not self.initialized:
            return error(
                rid, -32002, "Initialize first"
            )  # notifications/initialized is optional for real clients
        elif method == "tools/list":
            if params.get("cursor") is not None:
                return error(rid, -32602, "No cursor supported")
            value = {"tools": self.tools}
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if (
                set(params) - {"name", "arguments", "_meta"}
                or not isinstance(name, str)
                or name not in {t["name"] for t in self.tools}
            ):
                return error(rid, -32602, "Unknown tool or invalid call")
            if not isinstance(arguments, dict):
                return error(rid, -32602, "arguments must be an object")
            try:
                if name in DISCOVERY_NAMES:
                    result = discovery_call(self.context, name, arguments)
                elif name == "find_capabilities":
                    result = find_capabilities(self.context, arguments)
                elif name == STATUS_NAME:
                    result = inventory_status(self.context, arguments)
                elif name == "read_evidence":
                    result = read_evidence(self.context, arguments)
                elif name in WIKI_NAMES:
                    result = (search_wiki if name == "search_wiki" else get_wiki_page)(
                        self.context, arguments
                    )
                elif (
                    name == "project_card"
                    and getattr(self.context, "db", None) is not None
                ):
                    with snapshot(self.context.db):
                        result = add_scan_root(
                            self.context,
                            self.context.call(
                                name, arguments, include_content=self.evidence_pages
                            ),
                        )
                else:
                    result = self.context.call(
                        name, arguments, include_content=self.evidence_pages
                    )
                    if name == "project_card":
                        result = add_scan_root(self.context, result)
                    elif self.wiki and result.get("status") == "not_available":
                        result = blueprints(self.context, result)
                text = json.dumps(result, ensure_ascii=True)
                if len(text) > MAX_RESPONSE_CHARS:
                    raise ValueError("Result too large; narrow inventory")
                value = {"content": [{"type": "text", "text": text}], "isError": False}
            except ValueError as exc:
                value = {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                }
            except Exception as exc:  # noqa: BLE001 - deliberate catch-all: keep the server alive and log
                log.exception("tool %s failed: %s", name, type(exc).__name__)
                # error_type is intentionally included: it exposes only the exception
                # class name (e.g. "RuntimeError"), never the message or traceback.
                # This helps the client distinguish transient failures from bugs
                # without leaking repository content through error messages.
                value = {
                    "content": [{"type": "text", "text": "Context read failed"}],
                    "isError": True,
                    "error_type": type(exc).__name__,
                }
        else:
            return error(rid, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": rid, "result": value}


def serve(context, source, sink, evidence_pages=False, wiki=False):
    session = Session(context, evidence_pages=evidence_pages, wiki=wiki)
    # Read byte frames before decoding: TextIOWrapper can decode ahead of a newline.
    source = getattr(source, "buffer", source)

    def send(r):
        if r is not None:
            sink.write(json.dumps(r, ensure_ascii=True) + "\n")
            sink.flush()

    while True:
        try:
            line = source.readline(MAX_LINE + 1)
            if not line:
                return
            newline = b"\n" if isinstance(line, bytes) else "\n"
            if len(line) > MAX_LINE:
                total = len(line)
                while not line.endswith(newline) and total <= HARD_LIMIT:
                    line = source.readline(MAX_LINE + 1)
                    if not line:
                        break
                    total += len(line)
                send(error(None, -32600, "Message too large"))
                if total > HARD_LIMIT or not line.endswith(newline):
                    return
                continue
        except UnicodeError:
            # A text-only custom stream cannot promise frame resynchronization.
            send(error(None, -32700, "Parse error"))
            return
        try:
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="strict")
            response = session.handle(json.loads(line))
        except (ValueError, UnicodeError, RecursionError):
            response = error(None, -32700, "Parse error")
        send(response)


def main():
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", required=True)
    p.add_argument(
        "--evidence-pages",
        action="store_true",
        help="Opt in to scanned-evidence excerpts and bounded document paging; may reveal sensitive retained text",
    )
    p.add_argument(
        "--wiki",
        action="store_true",
        help="Opt in to search_wiki/get_wiki_page over agent-written project wikis (unreviewed, untrusted text)",
    )
    p.add_argument(
        "--self-test",
        action="store_true",
        help="Print the tool names this server would expose (no evidence-body tool unless --evidence-pages) and exit 0; for checking a client configuration without a client",
    )
    a = p.parse_args()
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="org-context: %(levelname)s %(message)s",
    )
    try:
        context = Context(a.db)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log.error("cannot open %s: %s", a.db, type(exc).__name__)
        p.exit(
            2,
            "Inventory/reference database missing or invalid. Scan or import first.\n",
        )
    if a.self_test:
        try:
            print(
                json.dumps(
                    {
                        "server": "org-context",
                        "version": __version__,
                        "tools": [
                            t["name"]
                            for t in Session(
                                context, evidence_pages=a.evidence_pages, wiki=a.wiki
                            ).tools
                        ],
                    }
                )
            )
            return
        finally:
            context.close()
    try:
        serve(
            context, sys.stdin, sys.stdout, evidence_pages=a.evidence_pages, wiki=a.wiki
        )
    finally:
        context.close()


if __name__ == "__main__":
    main()
