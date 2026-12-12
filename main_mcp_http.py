"""Run only the MCP HTTP transport; the sibling API process owns probes."""

from __future__ import annotations

from main import _make_mcp_runner


def main() -> None:
    """Start MCP without a second probe server in split-process mode."""

    _make_mcp_runner("mcp_http")()


if __name__ == "__main__":
    main()
