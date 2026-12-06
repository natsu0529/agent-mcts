"""The viewer's HTTP server: a page over a repository's runs, live while they run.

Standard library only (`http.server`), so the UI adds no dependencies. Every request
passes two checks before anything else:

- the `Host` header must name the address the server is bound to, which stops a page on
  another site from reaching it through DNS rebinding;
- the request must carry the start-up token, as a cookie (set when the URL printed at
  start-up is opened) or as `?token=`, which stops other local users and other sites.

Requests that change something (start or stop a run, apply an attempt) are POSTs and
must also carry the token as the cookie alone, a JSON body, the `X-Agent-MCTS` header
and, when the browser sends one, an `Origin` naming this server. A page on another site
can send none of these without the browser asking this server first, and it never says
yes. A read-only viewer (`--read-only`, or any address but loopback) refuses them all.

Live updates are Server-Sent Events: the server tails the journal and sends each new
record to the page.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import mimetypes
import secrets
import socket
import subprocess
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from agent_mcts.ui import runs
from agent_mcts.ui.launcher import Launcher, LaunchError, RunRequest

_STATIC = {"app.js", "style.css"}
_LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
_SSE_POLL_S = 0.5
_SSE_HEARTBEAT_S = 15.0
_MAX_BODY = 64_000
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def allowed_hosts(host: str, port: int) -> frozenset[str] | None:
    """The `Host` header values the server answers to; None accepts any (a wildcard bind)."""
    if host in ("0.0.0.0", "::", ""):
        return None
    names: set[str] = set(_LOOPBACK_NAMES) if is_loopback(host) else set()
    names.add(f"[{host}]" if ":" in host and not host.startswith("[") else host)
    return frozenset(f"{name}:{port}" for name in names)


@dataclass
class ViewerConfig:
    repo: Path
    host: str
    port: int
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    read_only: bool = False
    launcher: Launcher | None = None

    def __post_init__(self) -> None:
        if not self.read_only and self.launcher is None:
            self.launcher = Launcher(self.repo)

    @property
    def cookie_name(self) -> str:
        # Cookies are not kept apart by port, so two viewers on one machine need two names.
        return f"agent_mcts_token_{self.port}"


def _page() -> bytes:
    return resources.files("agent_mcts.ui").joinpath("static", "index.html").read_bytes()


def _static(name: str) -> bytes:
    return resources.files("agent_mcts.ui").joinpath("static", name).read_bytes()


class Handler(BaseHTTPRequestHandler):
    server_version = "agent-mcts-ui"
    config: ViewerConfig  # set on the subclass made by `make_server`

    def log_message(self, format: str, *args: Any) -> None:
        return  # requests are not worth a line each in the user's terminal

    # --- checks -------------------------------------------------------------------

    def _host_ok(self) -> bool:
        allowed = allowed_hosts(self.config.host, self.config.port)
        if allowed is None:
            return True
        return (self.headers.get("Host") or "").lower() in allowed

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.config.cookie_name:
                return value
        return None

    def _token_ok(self, query: dict[str, list[str]]) -> bool:
        expected = self.config.token.encode()
        for given in (self._cookie_token(), *query.get("token", [])):
            if given is not None and hmac.compare_digest(given.encode(), expected):
                return True
        return False

    # --- responses ----------------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _CSP)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    # --- routing ------------------------------------------------------------------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        if not self._host_ok():
            self._send(HTTPStatus.FORBIDDEN, b"unexpected Host header\n", "text/plain")
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if not self._token_ok(query):
            self._send(
                HTTPStatus.FORBIDDEN,
                b"open the URL that `agent-mcts ui` printed (it carries the token)\n",
                "text/plain; charset=utf-8",
            )
            return
        if "token" in query:
            # Keep the token in an HttpOnly cookie and out of the address bar and history.
            cookie = (
                f"{self.config.cookie_name}={self.config.token}; Path=/; HttpOnly; SameSite=Strict"
            )
            self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", Location="/", Set_Cookie=cookie)
            return
        parts = [p for p in url.path.split("/") if p]
        try:
            self._route(parts)
        except KeyError:
            self._error(HTTPStatus.NOT_FOUND, "not found")
        except LookupError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except (ValueError, OSError) as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def _route(self, parts: list[str]) -> None:
        repo = self.config.repo
        launcher = self.config.launcher
        live = launcher.running_run_id() if launcher else None
        query = parse_qs(urlsplit(self.path).query)
        match parts:
            case []:
                self._send(HTTPStatus.OK, _page(), "text/html; charset=utf-8")
            case ["static", name] if name in _STATIC:
                kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
                self._send(HTTPStatus.OK, _static(name), f"{kind}; charset=utf-8")
            case ["api", "repo"]:
                self._json({"repo": str(repo), "can_launch": launcher is not None})
            case ["api", "runs"]:
                rows = runs.list_runs(repo)
                for row in rows:
                    if row.get("run_id") == live:
                        row["state"] = "running"  # its process is alive, whatever the journal says
                self._json(rows)
            case ["api", "runs", run_id]:
                run = runs.describe(repo, run_id)
                run["launched_here"] = run_id == live
                if run_id == live:
                    run["state"] = "running"
                self._json(run)
            case ["api", "launch"] if launcher:
                self._json(launcher.status())
            case ["api", "launch", "defaults"] if launcher:
                self._json(launcher.defaults())
            case ["api", "launch", "preflight"] if launcher:

                def first(key: str) -> str:
                    return query.get(key, [""])[0]

                self._json(
                    launcher.preflight(
                        first("agent"),
                        first("model") or None,
                        first("generate_tests") == "true",
                        first("value") or None,
                    )
                )
            case ["api", "runs", run_id, "events"]:
                self._events(runs.journal_path(repo, run_id))
            case ["api", "runs", run_id, "nodes", node_id, "diff"]:
                against = parse_qs(urlsplit(self.path).query).get("against", ["base"])[0]
                self._json(runs.diff(repo, run_id, node_id, against=against))
            case _:
                raise KeyError(self.path)

    def do_POST(self) -> None:
        if not self._host_ok():
            self._send(HTTPStatus.FORBIDDEN, b"unexpected Host header\n", "text/plain")
            return
        refusal = self._post_refusal()
        if refusal is not None:
            self._error(HTTPStatus.FORBIDDEN, refusal)
            return
        launcher = self.config.launcher
        if launcher is None:
            self._error(HTTPStatus.FORBIDDEN, "this viewer is read-only")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= _MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "the body is not JSON")
            return
        parts = [p for p in urlsplit(self.path).path.split("/") if p]
        try:
            match parts:
                case ["api", "launch"]:
                    self._json(launcher.start(RunRequest.parse(body)), HTTPStatus.ACCEPTED)
                case ["api", "launch", "stop"]:
                    self._json(launcher.stop())
                case ["api", "runs", run_id, "nodes", node_id, "apply"]:
                    self._json(launcher.apply(run_id, node_id))
                case _:
                    raise KeyError(self.path)
        except LaunchError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except KeyError:
            self._error(HTTPStatus.NOT_FOUND, "not found")
        except LookupError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def _post_refusal(self) -> str | None:
        """Why a state-changing request is refused, or None to let it through."""
        given = self._cookie_token()
        if given is None or not hmac.compare_digest(given.encode(), self.config.token.encode()):
            return "missing or wrong token"
        if self.headers.get("X-Agent-MCTS") != "1":
            return "missing X-Agent-MCTS header"
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return "expected application/json"
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host', '')}":
            return "request from another origin"
        return None

    def _events(self, path: Path) -> None:
        """Stream the journal's new records until the page goes away."""
        if not path.is_file():
            raise KeyError(path.name)
        tail = runs.JournalTail(path, offset=path.stat().st_size)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        last = time.monotonic()
        try:
            while True:
                records = tail.read_new()
                if records:
                    for record in records:
                        self.wfile.write(b"data: " + json.dumps(record).encode() + b"\n\n")
                    self.wfile.flush()
                    last = time.monotonic()
                elif time.monotonic() - last > _SSE_HEARTBEAT_S:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    last = time.monotonic()
                time.sleep(_SSE_POLL_S)
        except (BrokenPipeError, ConnectionResetError):
            return


class _Server(ThreadingHTTPServer):
    daemon_threads = True  # an open event stream must not keep Ctrl-C from exiting


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(config: ViewerConfig) -> ThreadingHTTPServer:
    """Bind the server. `config.port` 0 picks a free port and is updated to it."""
    bound = type("BoundHandler", (Handler,), {"config": config})
    server_class = _Server6 if ":" in config.host else _Server
    server = server_class((config.host.strip("[]"), config.port), bound)
    config.port = server.server_address[1]
    return server


def url_for(config: ViewerConfig) -> str:
    host = config.host if config.host not in ("0.0.0.0", "::", "") else "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{config.port}/?token={config.token}"
