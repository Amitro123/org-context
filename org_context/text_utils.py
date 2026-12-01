"""Shared YAML scalar parsing utilities used by workflow_refs and ci_installs.

Canonical location for _BLOCK_SCALAR and _scalar, previously cross-imported
from workflow_refs into ci_installs.
"""

from .workflow_refs import _BLOCK_SCALAR, _scalar  # noqa: F401

__all__ = ["BLOCK_SCALAR", "scalar"]

BLOCK_SCALAR = _BLOCK_SCALAR
scalar = _scalar
