---
id: capabilities/untrusted-text-fencing
title: Untrusted text fencing in tool output
page_type: capability
summary: Repository and agent-written text returned by MCP tools is wrapped in fence markers, stripped of bidi and zero-width characters, and cannot close its own fence.
tags: [security, prompt-injection, mcp, sanitization]
related_pages: [components/mcp-server]
source_commit: 282f123a7d52a4b8cb8a2d95dc03c349ff14bb5c
generated_at: 2026-12-02T11:10:36Z
generator: org-context-wiki@1
claims:
  - id: fence-markers
    kind: declares
    statement: The fence begin and end markers are fixed module constants shared by every fenced tool.
    anchors:
      - path: org_context/evidence_pages.py
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        lines: [14, 15]
        snippet_sha256: 1b4d46f570abd1f0e3464bea429545a179067323841d9bf6f7402f31350dab8f
  - id: strip-hidden
    kind: implements
    statement: _sanitize_chunk removes bidi controls, zero-width characters and control/format characters except tab, newline and carriage return, and reports whether it removed any.
    anchors:
      - path: org_context/evidence_pages.py
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        lines: [16, 46]
        snippet_sha256: e8746940e61c48815c5a6a3abae84337665577bc8b8f9390e396a15b9f54796c
  - id: escape-end-marker
    kind: implements
    statement: _neutralize_markers rewrites any end marker inside the text, so content cannot close the fence early.
    anchors:
      - path: org_context/evidence_pages.py
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        lines: [48, 50]
        snippet_sha256: 62c59117d3a6a439367fbb355ebc778b7c46dff44c49e92459086e7cbecb9e72
  - id: fenced-evidence
    kind: invokes
    statement: read_evidence sanitizes and neutralizes each page of stored evidence and labels the fence with the source path and offset.
    anchors:
      - path: org_context/evidence_pages.py
        sha256: cca549b2c08728caa6f4e191cd1fcfe4151619a0ba36ebe6410331d606224399
        lines: [176, 181]
        snippet_sha256: c5bbb070cad1c8f5c01379d71fd127848cb51c563ed0317ff51001828219cf75
  - id: fenced-wiki
    kind: invokes
    statement: get_wiki_page fences wiki bodies with the same helpers and labels them wiki:<page-id>.
    anchors:
      - path: org_context/wiki_tools.py
        sha256: 2e0ff0c54fe1ef55e166045c8b6e9a8c8b88928474db2ba97b7d707685f5a6d2
        lines: [363, 368]
        snippet_sha256: a7977d5a783e60d8394cb71a758bc0d6b3893449e61d45b83f2103f120542018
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
