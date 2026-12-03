---
id: blueprints/read-only-stdio-mcp-server
title: Build a read-only stdio MCP server over a local index
page_type: blueprint
summary: Recipe for exposing a local, pre-built index to coding agents as a dependency-free Python MCP server on stdio, with bounded frames, read-only storage and fenced text.
tags: [mcp, blueprint, stdio, python, read-only]
related_pages: [components/mcp-server, capabilities/untrusted-text-fencing]
source_commit: 01f2b4bc541aaeaee4e0a14cdb7529275c3d0abc
generated_at: 2026-12-03T16:17:40Z
generator: org-context-wiki@1
reuse_steps:
  - action: reuse
    step: Copy serve() for newline-delimited JSON-RPC framing with size limits and parse-error recovery.
    claims: [framing, parse-errors]
  - action: adapt
    step: Copy Session.handle and replace the tool dispatch with the new server's tools; keep initialize gating and the error codes.
    claims: [lifecycle, dispatch-errors]
  - action: reuse
    step: Open the index read-only (mode=ro URI plus query_only) so no tool can write.
    claims: [read-only]
  - action: create
    step: Write the new tools, their JSON schemas and a response size cap for each.
    claims: [response-cap]
  - action: reuse
    step: Fence every field that carries repository or agent text with the fencing helpers.
    claims: [fencing]
  - action: verify
    step: Add a --self-test flag and run the exact client command with it to confirm registration.
    claims: [self-test]
  - action: approval_required
    step: Decide which tools are opt-in per session (bodies, unreviewed text) before exposing the server to agents.
claims:
  - id: framing
    kind: implements
    statement: serve() reads size-capped newline-delimited frames from stdin and writes one JSON response line per request to stdout.
    anchors:
      - path: org_context/mcp_server.py
        lines: [260, 290]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: b2723bb919b8b9dcc255c3722a12967a3ff40b390ae6367a0615a882aea778d2
  - id: parse-errors
    kind: implements
    statement: A frame that is not strict UTF-8 JSON gets a -32700 error and the loop continues.
    anchors:
      - path: org_context/mcp_server.py
        lines: [291, 297]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: ea8b722b9d8689adb17b74d26d76ef5bacbf4f35ecee405ab853d849e6d5b1b0
  - id: lifecycle
    kind: implements
    statement: Session.handle answers initialize once, rejects other methods with -32002 until then, and serves tools/list and tools/call.
    anchors:
      - path: org_context/mcp_server.py
        lines: [143, 195]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: 98119e0f4070ac3ae27cf5b9d7999b1e377dc97f3f222d634be458a4c69d7b5c
  - id: dispatch-errors
    kind: implements
    statement: Tool errors become isError results; unexpected exceptions are logged and return only the exception class name, never the message.
    anchors:
      - path: org_context/mcp_server.py
        lines: [238, 255]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: ab46372c08741c0844797a683034e750a3a0ef815217f871e9856939538c0a29
  - id: read-only
    kind: implements
    statement: The index is opened with a mode=ro SQLite URI and PRAGMA query_only.
    anchors:
      - path: org_context/inventory_context.py
        lines: [54, 60]
        sha256: 228e01ba6184566c5e5e1f61021b8ff148ae730c691c047705522c1bd34fec01
        snippet_sha256: af713a98b893e432cb2f221b33aa6d0594cd6475a5ae3171ea258c617f02a9d4
  - id: response-cap
    kind: implements
    statement: Serialized tool results longer than MAX_RESPONSE_CHARS are refused with an error asking the caller to narrow the request.
    anchors:
      - path: org_context/mcp_server.py
        lines: [235, 237]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: 493b8a9c685767e366802b4e8eaa1e34c4678343a3b13eefc42327a63b20db60
  - id: fencing
    kind: invokes
    statement: Untrusted text is sanitized, has end markers neutralized and is wrapped in a labelled fence before it is returned.
    anchors:
      - path: org_context/evidence_pages.py
        lines: [176, 181]
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        snippet_sha256: c5bbb070cad1c8f5c01379d71fd127848cb51c563ed0317ff51001828219cf75
  - id: self-test
    kind: implements
    statement: "--self-test prints the exposed tool names and exits without starting the protocol loop."
    anchors:
      - path: org_context/mcp_server.py
        lines: [335, 353]
        sha256: f211ef9a9a1057db185e4b922203ce5a1d98b003b787badce18fcd1956d09147
        snippet_sha256: 9a3fbcbd511c3abd9af6e259d0c90fd470a1ac4394752e15bf6e53756c690e00
---

## Summary

The server has no runtime dependencies: the standard library `json`, `sqlite3` and
`argparse` are enough. The index is built by a separate command. The server only reads it.

## Facts

- Framing and error recovery live in one loop [claim:framing] [claim:parse-errors].
- Lifecycle gating and dispatch are in Session.handle [claim:lifecycle] [claim:dispatch-errors].
- Storage is read-only at the database level [claim:read-only].
- Responses are size-capped [claim:response-cap].
- Untrusted text is fenced [claim:fencing].
- Registration can be checked without a client [claim:self-test].

## How to reuse

1. Start from `org_context/mcp_server.py`, keeping `serve`, `error` and `Session.handle`.
2. Replace the tool list and the dispatch branch with your own tools.
3. Keep `--self-test` and run it with the exact client command line.

## Unknowns

- Protocol version negotiation: the server answers with a fixed protocol version.
- Packaging for a new project (entry point name, console script).
- Whether the target client needs MCP resources or prompts; only tools are implemented here.
