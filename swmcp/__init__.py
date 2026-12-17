"""SolidWorks MCP server (stdio)."""


def main():
    import io
    import os
    import sys

    import anyio
    from mcp.server.stdio import stdio_server

    # Keep the MCP pipes private: prints, and programs started by model-written code, must not touch them.
    stdin = io.TextIOWrapper(os.fdopen(os.dup(0), "rb"), encoding="utf-8")
    stdout = io.TextIOWrapper(os.fdopen(os.dup(1), "wb"), encoding="utf-8", newline="\n")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    from .server import mcp

    async def serve():
        async with stdio_server(anyio.wrap_file(stdin), anyio.wrap_file(stdout)) as (read, write):
            await mcp._mcp_server.run(read, write, mcp._mcp_server.create_initialization_options())

    anyio.run(serve)
    os._exit(0)  # a COM call blocked by a SolidWorks dialog must not keep this process alive


if __name__ == "__main__":
    main()
