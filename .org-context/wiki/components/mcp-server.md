---
id: components/mcp-server
title: Read-only stdio MCP server
page_type: component
summary: Serves the scanned SQLite inventory to coding agents over newline-delimited JSON-RPC on stdio, read-only, with opt-in tools behind flags.
tags: [mcp, json-rpc, stdio, sqlite, read-only]
related_pages: [capabilities/untrusted-text-fencing, blueprints/read-only-stdio-mcp-server]
source_commit: c3fc641052a11b56248251cd471426f99764a697
generated_at: 2026-12-05T12:08:03Z
generator: org-context-wiki@1
claims:
  - id: stdio-framing
    kind: implements
    statement: serve() reads one newline-delimited frame at a time, capped at MAX_LINE + 1 bytes, answers oversized frames with -32600 and drops the stream past HARD_LIMIT.
    anchors:
      - path: org_context/mcp_server.py
        lines: [289, 319]
        sha256: 798dd662a8ea46fa24f77c2496e9f719ec958332da28df12e495350c7fe341c7
        snippet_sha256: b2723bb919b8b9dcc255c3722a12967a3ff40b390ae6367a0615a882aea778d2
  - id: parse-errors
    kind: implements
    statement: Each frame is decoded as strict UTF-8 and parsed as JSON; decode or parse failures return a -32700 error instead of ending the session.
    anchors:
      - path: org_context/mcp_server.py
        lines: [320, 326]
        sha256: 798dd662a8ea46fa24f77c2496e9f719ec958332da28df12e495350c7fe341c7
        snippet_sha256: ea8b722b9d8689adb17b74d26d76ef5bacbf4f35ecee405ab853d849e6d5b1b0
  - id: read-only-db
    kind: implements
    statement: Context opens the inventory with a mode=ro SQLite URI and sets PRAGMA query_only, so tools cannot write.
    anchors:
      - path: org_context/inventory_context.py
        lines: [58, 64]
        sha256: f0a94542771bdc7998fcbaad9838d411783438ec77d1c031c5b3cdc661ab5b6f
        snippet_sha256: af713a98b893e432cb2f221b33aa6d0594cd6475a5ae3171ea258c617f02a9d4
  - id: stderr-logging
    kind: configures
    statement: Logging goes to stderr because stdout carries the protocol.
    anchors:
      - path: org_context/mcp_server.py
        lines: [34, 36]
        sha256: 798dd662a8ea46fa24f77c2496e9f719ec958332da28df12e495350c7fe341c7
        snippet_sha256: d5e3b5d9523a2c45344baf5b9636c1761f1b29807307a8d6f64593b86fe6a8d0
  - id: opt-in-tools
    kind: implements
    statement: Session adds READ_TOOL to its tool list only with --evidence-pages, and WIKI_TOOLS only with --wiki.
    anchors:
      - path: org_context/mcp_server.py
        lines: [104, 115]
        sha256: 798dd662a8ea46fa24f77c2496e9f719ec958332da28df12e495350c7fe341c7
        snippet_sha256: 4fbf3a6193d9e0f755068859276fabfa75afa080a23f3773102230316887a2ce
  - id: self-test
    kind: implements
    statement: "--self-test prints the tool names the configured server would expose and exits, to check a client registration without a client."
    anchors:
      - path: org_context/mcp_server.py
        lines: [364, 382]
        sha256: 798dd662a8ea46fa24f77c2496e9f719ec958332da28df12e495350c7fe341c7
        snippet_sha256: 9a3fbcbd511c3abd9af6e259d0c90fd470a1ac4394752e15bf6e53756c690e00
---

## Summary

The server is `python -m org_context.mcp_server --db <inventory.sqlite>`. It owns no
state beyond the read-only database connection.

## Facts

- Frames are newline-delimited and size-capped; oversized input gets a JSON-RPC error [claim:stdio-framing].
- Malformed frames return -32700 and the session continues [claim:parse-errors].
- The database connection is read-only at the SQLite level [claim:read-only-db].
- Logs never touch stdout [claim:stderr-logging].
- Sensitive or unreviewed tool sets are opt-in per session [claim:opt-in-tools].
- `--self-test` lists the exposed tools and exits [claim:self-test].

## Unknowns

- How many concurrent clients a deployment runs; each client starts its own process.
- Which MCP clients beyond Cursor and Claude Code were tested.
