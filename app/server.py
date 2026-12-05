"""
evening213 local - web server.

    python app/server.py              opens http://127.0.0.1:7213 in your browser
    python app/server.py --no-browser

Only listens on 127.0.0.1, and every API call needs a per-start token, so other websites can't drive it.
"""
import json
import mimetypes
import os
import socket
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core import APP_NAME, App  # noqa: E402
from providers import ProviderError  # noqa: E402

_BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
WEB = _BASE / "web"
PORT = int(os.environ.get("E213_PORT", "7213"))
TOKEN = secrets.token_urlsafe(24)
APP = App()

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("image/x-icon", ".ico")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _host_ok(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def _auth(self, qs=None):
        auth = self.headers.get("Authorization") or ""
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        tok = self.headers.get("X-Token") or bearer or (qs or {}).get("token", [""])[0]
        return self._host_ok() and bool(tok) and secrets.compare_digest(tok, TOKEN)

    def _send(self, code, body, ctype="application/json", cache=False):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, body):
        return self._send(code, body)

    def _state(self):
        return {
            "app": APP_NAME,
            "settings": APP.settings,
            "busy": APP.busy,
            "since": APP.bus.reset_index,
            "accounts": APP.accounts(),
            "sessions": APP.list_sessions(),
            "current": APP.session.id,
            "workspace": str(APP.workspace()),
            "architectures": APP.list_architectures(),
            "swarm_summary": APP.swarm.summary() if APP.swarm else {},
            "model_load": APP.model_load_status(),
            "update": APP.update_status(),
        }

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        if u.path in ("/", "/index.html"):
            html = (WEB / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if not u.path.startswith("/api/") and not u.path.startswith("/v1/"):
            f = (WEB / u.path.lstrip("/")).resolve()
            if WEB.resolve() in f.parents and f.is_file():
                return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                                  cache=f.suffix in (".png", ".mp4", ".webm"))
            return self._send(404, {"error": "not found"})
        if not self._auth(qs):
            return self._send(401, {"error": "unauthorized"})
        if u.path == "/v1/models":
            prov_filter = (qs.get("provider") or [""])[0].strip()
            return self._send(200, APP.subscriptions.openai_models_payload(prov_filter or None))
        if u.path == "/api/state":
            return self._send(200, self._state())
        if u.path == "/api/models":
            return self._send(200, APP.models())
        if u.path == "/api/model/status":
            check = (qs.get("check") or ["0"])[0].lower() in ("1", "true", "yes")
            return self._send(200, APP.model_load_status(check_ps=check))
        if u.path == "/api/architectures":
            return self._send(200, {"architectures": APP.list_architectures(), "active": APP.settings.get("architecture", "")})
        if u.path == "/api/swarm":
            return self._send(200, APP.swarm_snapshot())
        if u.path == "/api/events":
            return self._sse(int(qs.get("since", ["0"])[0]))
        self._send(404, {"error": "not found"})

    def _sse(self, idx):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                evs = APP.bus.since(idx)
                if evs:
                    for ev in evs:
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                    idx = evs[-1]["id"] + 1
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (OSError, ConnectionError):
            pass

    def _relay(self, u):
        """Antigravity bridge relay (runs inside Antigravity). Authenticated by its own token, not the UI token."""
        agy = APP.subscriptions.antigravity
        if not self._host_ok() or not agy.check_token(self.headers.get("X-Relay-Token") or ""):
            return self._send(401, {"error": "unauthorized"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        if u.path == "/agy/poll":
            return self._send(200, {"job": agy.relay_poll(bool(b.get("env")))})
        return self._send(200, {"ok": agy.relay_result(str(b.get("id", "")), b.get("result"))})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path in ("/agy/poll", "/agy/result"):
            return self._relay(u)
        if not self._auth():
            return self._send(401, {"error": "unauthorized"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        try:
            if u.path == "/v1/chat/completions":
                return APP.subscriptions._handle_chat_completion(self, b)
            if u.path == "/api/send":
                ok, reason, detail = APP.send_checked(str(b.get("text", "")), list(b.get("images") or []))
                if ok:
                    return self._send(200, {"ok": True})
                return self._send(409, {"ok": False, "reason": reason, "error": detail, "model_load": APP.model_load_status()})
            if u.path == "/api/model/load":
                st = APP.ensure_local_model_loaded(
                    model_ref=b.get("model"),
                    force=bool(b.get("force", True)),
                )
                return self._send(200, {"ok": True, "model_load": st})
            if u.path == "/api/approve":
                return self._send(200, {"ok": APP.approve(b.get("tid"), b.get("decision", "deny"), b.get("feedback", ""))})
            if u.path == "/api/update/check":
                return self._send(200, {"ok": True, "update": APP.check_update()})
            if u.path == "/api/update/apply":
                APP.apply_update(restart=True)
                threading.Timer(0.6, lambda: os._exit(0)).start()
                return self._send(200, {"ok": True})
            if u.path == "/api/stop":
                APP.stop(hard=bool(b.get("hard")))
                return self._send(200, {"ok": True})
            if u.path == "/api/settings":
                APP.save_settings(b)
                return self._send(200, {"ok": True, "settings": APP.settings, "model_load": APP.model_load_status()})
            if u.path == "/api/session/new":
                APP.new_session()
                return self._send(200, {"ok": True})
            if u.path == "/api/session/open":
                APP.open_session(str(b.get("id")))
                return self._send(200, {"ok": True})
            if u.path == "/api/session/delete":
                APP.delete_session(str(b.get("id")))
                return self._send(200, {"ok": True})
            if u.path == "/api/accounts/key":
                n_models = APP.set_key(str(b.get("provider")), str(b.get("key", "")))
                return self._send(200, {"ok": True, "models": n_models, "accounts": APP.accounts()})
            if u.path == "/api/accounts/remove":
                APP.remove_key(str(b.get("provider")))
                return self._send(200, {"ok": True, "accounts": APP.accounts()})
            if u.path == "/api/accounts/mode":
                accs = APP.set_auth_mode(str(b.get("provider", "")), str(b.get("mode", "")))
                return self._send(200, {"ok": True, "accounts": accs})
            if u.path == "/api/accounts/refresh":
                accs = APP.refresh_accounts()
                return self._send(200, {"ok": True, "accounts": accs})
            if u.path == "/api/accounts/login":
                res = APP.launch_subscription_login(str(b.get("provider", "")))
                return self._send(200, {**res, "accounts": APP.accounts()})
            if u.path == "/api/accounts/install":
                res = APP.install_subscription_cli(str(b.get("provider", "")))
                return self._send(200, {**res, "accounts": APP.accounts()})
            if u.path == "/api/architectures/validate":
                val = APP.validate_architecture(b.get("architecture") or b, check_models=bool(b.get("check_models", True)))
                return self._send(200, {"ok": True, "validation": val})
            if u.path == "/api/architectures/save":
                arch = b.get("architecture") if isinstance(b.get("architecture"), dict) else b
                saved = APP.save_architecture(arch)
                if b.get("activate"):
                    APP.save_settings({"architecture": saved["id"], "mode": "custom"})
                return self._send(200, {"ok": True, "architecture": saved, "architectures": APP.list_architectures()})
            if u.path == "/api/architectures/delete":
                ok = APP.delete_architecture(str(b.get("id", "")))
                return self._send(200, {"ok": ok, "architectures": APP.list_architectures()})
            if u.path == "/api/swarm/post":
                res = APP.post_board(str(b.get("text", "")), channel=str(b.get("channel") or "main"))
                return self._send(200, {"ok": True, **res, "swarm": APP.swarm_snapshot()})
            if u.path == "/api/swarm/scan":
                res = APP.swarm.scan()
                return self._send(200, {"ok": True, "scan": res, "swarm": APP.swarm_snapshot()})
            if u.path == "/api/swarm/nudge":
                aid = str(b.get("agent", "")).strip()
                if not aid:
                    raise ValueError("Agent id is required.")
                res = APP.nudge_agent(aid, str(b.get("text", "")))
                return self._send(200, {"ok": True, **res, "swarm": APP.swarm_snapshot()})
            if u.path == "/api/swarm/resolve":
                inc = APP.swarm.resolve_incident(str(b.get("id", "")), str(b.get("reason") or "ui_resolve"))
                return self._send(200, {"ok": bool(inc), "incident": inc, "swarm": APP.swarm_snapshot()})
        except (ProviderError, ValueError, RuntimeError) as e:
            return self._send(400, {"ok": False, "error": str(e)})
        self._send(404, {"error": "not found"})


class _Server(ThreadingHTTPServer):
    """On Windows SO_REUSEADDR lets a second process bind a port that is already in use, so two copies of
    the app would share 7213 and answer each other's requests. Bind exclusively instead."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def start_background_server(preferred_port=PORT):
    """Start the local HTTP server on preferred_port (or an ephemeral port if busy)."""
    try:
        srv = _Server(("127.0.0.1", preferred_port), Handler)
    except OSError:
        srv = _Server(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    actual_port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{actual_port}"
    if "--smoke-test" not in sys.argv:  # a test start must not take the Antigravity bridge away from the real app
        try:
            APP.subscriptions.antigravity.publish(url)
        except OSError:
            pass
    APP.start_updater()
    return srv, url


def main():
    srv, url = start_background_server(PORT)
    print(f"{APP_NAME} is running at {url}   (Ctrl+C to quit)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        while True:
            threading.Event().wait(1.0)
    except KeyboardInterrupt:
        APP.stop()
        APP.subscriptions.shutdown()
        APP.save_session()
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
