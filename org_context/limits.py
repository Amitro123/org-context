"""Shared numeric limits for the tool surface, in one place."""

MAX_OFFSET = 100_000  # paging offset for discovery, capabilities and evidence listings
MAX_EVIDENCE_OFFSET = 1_000_000  # character offset inside one retained document
MAX_RESPONSE_CHARS = 200_000  # largest serialized MCP tool result
MAX_BATCH_RESPONSE_CHARS = 1_000_000  # all responses of one JSON-RPC batch, together
MAX_REFERENCE_BYTES = 100_000  # largest synthetic reference result
MAX_MCP_LINE = 16_384  # one stdio frame
MAX_CI_LINE = 4_096  # one workflow line read by the CI extractor
MAX_CONTENT_BYTES = 256_000  # largest retained evidence body (bytes)
