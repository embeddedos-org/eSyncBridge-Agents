"""eSyncBridge core: transport-neutral, read-only inventory and dry-run sync planning.

Standard library only, so it can run inside a GitHub Actions runner (or any Python 3.11+ process) without
installing anything. Nothing in this package writes to a provider: it reads with the caller's own token, keeps
state in a file the caller owns, and produces reports and dry-run plans. See docs/github-action.md.
"""

__version__ = "0.1.0"
TOOL_NAME = "esyncbridge"
