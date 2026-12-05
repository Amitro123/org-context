---
id: capabilities/untrusted-text-fencing
title: Untrusted text fencing in tool output
page_type: capability
summary: Repository and agent-written text returned by MCP tools is wrapped in fence markers, stripped of bidi and zero-width characters, and cannot close its own fence.
tags: [security, prompt-injection, mcp, sanitization]
related_pages: [components/mcp-server]
source_commit: bef7eba43188acaece6f9587bfb3515c0610c083
generated_at: 2026-12-05T08:35:39Z
generator: org-context-wiki@1
claims:
  - id: fence-markers
    kind: declares
    statement: The fence begin and end markers are fixed module constants shared by every fenced tool.
    anchors:
      - path: org_context/evidence_pages.py
        lines: [14, 15]
        sha256: b344821c29affecd30286b88c5d3a001dba7e5803f882e2c135bc58880e367d7
        snippet_sha256: 1b4d46f570abd1f0e3464bea429545a179067323841d9bf6f7402f31350dab8f
  - id: strip-hidden
    kind: implements
    statement: _sanitize_chunk removes bidi controls, zero-width characters and control/format characters except tab, newline and carriage return, and reports whether it removed any.
    anchors:
      - path: org_context/evidence_pages.py
        lines: [16, 46]
        sha256: b344821c29affecd30286b88c5d3a001dba7e5803f882e2c135bc58880e367d7
        snippet_sha256: e8746940e61c48815c5a6a3abae84337665577bc8b8f9390e396a15b9f54796c
  - id: escape-end-marker
    kind: implements
    statement: _neutralize_markers rewrites any end marker inside the text, so content cannot close the fence early.
    anchors:
      - path: org_context/evidence_pages.py
        lines: [48, 50]
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        snippet_sha256: 62c59117d3a6a439367fbb355ebc778b7c46dff44c49e92459086e7cbecb9e72
  - id: fenced-evidence
    kind: invokes
    statement: read_evidence sanitizes and neutralizes each page of stored evidence and labels the fence with the source path and offset.
    anchors:
      - path: org_context/evidence_pages.py
        lines: [176, 181]
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        snippet_sha256: c5bbb070cad1c8f5c01379d71fd127848cb51c563ed0317ff51001828219cf75
  - id: fenced-wiki
    kind: invokes
    statement: get_wiki_page passes each page body through _fence, which uses the same sanitising and escaping helpers.
    anchors:
      - path: org_context/wiki_tools.py
        lines: [524, 524]
        sha256: 7ebf5d61f66eec09db930e5a471df44d53deb24ef25d77067499b82895ede42a
        snippet_sha256: 6988d79535d7c6b1745ba76e85136c5d2e9c47b3e39fb45bafc7a6304ed8797f
---

## Facts

- Fenced output has fixed begin and end markers [claim:fence-markers].
- Hidden characters are stripped and the response says so [claim:strip-hidden].
- Content cannot forge the end marker [claim:escape-end-marker].
- Evidence pages and wiki bodies both go through these helpers [claim:fenced-evidence] [claim:fenced-wiki].

## How to reuse

1. Copy the three helpers from `org_context/evidence_pages.py` into the new server.
2. Fence every field that carries repository or agent-written text, not only bodies.

## Unknowns

- How each MCP client renders the fence; the marker is a convention, not enforcement.
