"""Antigravity plugin entrypoint: runs the bundled swmcp stdio MCP server."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from swmcp import main  # noqa: E402

if __name__ == "__main__":
    main()
