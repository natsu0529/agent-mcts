"""A local web page for starting, watching, comparing and applying runs (`agent-mcts ui`).

It reads the journals and the node branches, as the CLI's `show` does, and starts
`agent-mcts run` and `agent-mcts apply` as subprocesses, so it can move to its own
package later without reaching into the engine.
"""

from __future__ import annotations

import errno
import webbrowser
from collections.abc import Callable
from pathlib import Path

from agent_mcts.ui.server import ViewerConfig, is_loopback, make_server, url_for

DEFAULT_PORT = 8765

__all__ = ["DEFAULT_PORT", "ViewerConfig", "is_loopback", "serve"]


def serve(
    repo: Path,
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    open_browser: bool = True,
    read_only: bool = False,
    announce: Callable[[str], None] = print,
) -> None:
    """Serve the viewer until Ctrl-C. Without a port, 8765 is tried, then any free one.

    Anything but a loopback address is served read-only: starting runs from a page other
    machines can reach would hand them a shell.
    """
    config = ViewerConfig(
        repo=repo,
        host=host,
        port=DEFAULT_PORT if port is None else port,
        read_only=read_only or not is_loopback(host),
    )
    try:
        server = make_server(config)
    except OSError as exc:
        if port is not None or exc.errno != errno.EADDRINUSE:
            raise
        config.port = 0
        server = make_server(config)
    url = url_for(config)
    announce(url)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
