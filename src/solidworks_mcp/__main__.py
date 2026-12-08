"""Entry point so the server can be run as ``python -m solidworks_mcp``.

With no arguments this runs the MCP server over stdio; ``install``, ``uninstall``,
``doctor`` and ``skills`` set the machine up (see :mod:`.cli`).
"""

from .cli import main

if __name__ == "__main__":
    main()
