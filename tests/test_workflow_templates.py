"""Regression tests for Review Round 3 findings R1-R4."""

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from org_context import cli
from org_context.inventory_context import Context
from org_context.mcp_server import Session
from org_context.reference import load_demo
from org_context.workflow_refs import MAX_REFS, pipeline_metadata


def _init_session(ctx):
    session = Session(ctx)
    session.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
    )
    session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return session


def _call_tool(session, name, arguments, rid=2):
    return session.handle(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )["result"]


class TemplateContextTests(TestCase):
    def test_parameter_object_default_template_is_not_classified_as_include(self):
        yaml_text = (
            "parameters:\n"
            "- name: data\n"
            "  type: object\n"
            "  default:\n"
            "  - template: data/not-used.yml\n"
            "steps:\n"
            "- script: echo ok\n"
        )
        meta = pipeline_metadata(yaml_text)
        self.assertEqual(meta["references"], [])
        self.assertEqual(meta["omitted_or_over_limit"], 1)
        self.assertNotIn("data/not-used.yml", json.dumps(meta))

    def test_nested_parameter_object_with_steps_and_block_scalars_are_not_includes(
        self,
    ):
        yaml_text = (
            "parameters:\n"
            "- name: cfg\n"
            "  type: object\n"
            "  default:\n"
            "    steps:\n"
            "    - template: data/nested-param.yml\n"
            "steps:\n"
            "- script: |\n"
            "    - template: data/in-script.yml\n"
            "- template: real/step.yml\n"
        )
        meta = pipeline_metadata(yaml_text)
        self.assertEqual(
            meta["references"], [{"kind": "template", "reference": "real/step.yml"}]
        )
        self.assertEqual(meta["omitted_or_over_limit"], 1)
        self.assertNotIn("nested-param", json.dumps(meta))
        self.assertNotIn("in-script", json.dumps(meta))

    def test_supported_template_contexts_preserved(self):
        yaml_text = (
            "extends:\n"
            "  template: base/root.yml\n"
            "variables:\n"
            "- template: vars/common.yml\n"
            "stages:\n"
            "- template: stages/build.yml@templates\n"
            "- stage: Deploy\n"
            "  jobs:\n"
            "  - template: jobs/lint.yml\n"
            "  - deployment: Ship\n"
            "    strategy:\n"
            "      runOnce:\n"
            "        deploy:\n"
            "          steps:\n"
            "          - template: steps/deploy.yml\n"
            "          - template: ${{ parameters.dynamic }}\n"
        )
        meta = pipeline_metadata(yaml_text)
        self.assertEqual(
            meta["references"],
            [
                {"kind": "template", "reference": "base/root.yml"},
                {"kind": "template", "reference": "vars/common.yml"},
                {"kind": "template", "reference": "stages/build.yml@templates"},
                {"kind": "template", "reference": "jobs/lint.yml"},
                {"kind": "template", "reference": "steps/deploy.yml"},
            ],
        )
        self.assertEqual(meta["omitted_or_over_limit"], 1)
        # Verify MAX_REFS cap still holds
        many = "steps:\n" + "".join(
            f"- template: s/t{i}.yml\n" for i in range(MAX_REFS + 3)
        )
        capped = pipeline_metadata(many)
        self.assertEqual(len(capped["references"]), MAX_REFS)
        self.assertEqual(capped["omitted_or_over_limit"], 3)
