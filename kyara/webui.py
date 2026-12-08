"""設定画面(ブラウザ)用の小さな Web サーバー。標準ライブラリのみ。

- 127.0.0.1 だけで待ち受ける(他の PC からは見えない)。
- ページに埋め込んだトークンと Host ヘッダーを検証し、他のサイトからの操作を防ぐ。
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import sys
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import autostart
from .calview import day_segments, parse_hm, parse_seconds
from .files import browse, list_media, needs_powerpoint, resolve_media_path
from .player import powerpoint_available
from .schedule import DAY, Default, Entry, Schedule, ScheduleError

log = logging.getLogger("kyara")
WEB_DIR = Path(__file__).parent / "web"
DEFAULT_PORT = 8765


class NeedConfirm(Exception):
    """確認が必要(PowerPoint が無い PC で PPT を指定した、など)。"""


class Api:
    def __init__(self, schedule: Schedule, cfg_path: str, controller,
                 log_path: str = "", on_quit=None) -> None:
        self.schedule, self.cfg_path, self.ctl = schedule, cfg_path, controller
        self.log_path, self.on_quit = log_path, on_quit
        self.rev = 0
        self._lock = threading.Lock()

    # --- 読み取り ---
    def status(self) -> dict:
        n = datetime.now()
        return {"status": self.ctl.status(), "rev": self.rev,
                "now": {"weekday": n.weekday(), "minutes": n.hour * 60 + n.minute}}

    def state(self) -> dict:
        s = self.schedule
        segs = [[{"id": e.id, "start": a, "end": b} for a, b, e in day_segments(s, d)]
                for d in range(7)]
        return {**self.status(), "schedule": s.to_dict(), "segments": segs,
                "media": list_media(s.folder), "powerpoint": powerpoint_available(),
                "autostart": autostart.is_enabled(), "windows": sys.platform == "win32"}

    def log_tail(self, lines: int = 200) -> str:
        try:
            text = Path(self.log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "(ログはまだありません)"
        return "\n".join(text.splitlines()[-lines:])

    # --- 変更(コピーを編集 → 保存 → 反映。失敗時は何も変わらない) ---
    def _commit(self, new: Schedule) -> None:
        new.save(self.cfg_path)
        self.schedule = new
        self.ctl.set_schedule(new)
        self.rev += 1

    def _entry(self, d: dict, entry_id: str | None, folder: str) -> Entry:
        try:
            days = tuple(int(x) for x in d.get("days", []))
            start = parse_hm(str(d.get("start", ""))) % DAY
            end = parse_hm(str(d.get("end", "")))
            sec = parse_seconds(str(d.get("slide_seconds", "")))
        except (TypeError, ValueError) as e:
            raise ValueError(str(e) or "入力が正しくありません") from e
        path = resolve_media_path(d.get("file", ""), folder)
        if needs_powerpoint(path) and not powerpoint_available() and not d.get("force"):
            raise NeedConfirm("この PC には PowerPoint が入っていないため、このファイルは"
                              "再生できません。PowerPoint を PDF に書き出して指定してください。"
                              "\n\nこのまま登録しますか?")
        return Entry(days, start, end, path, sec, entry_id or uuid.uuid4().hex)

    def save_entry(self, d: dict, entry_id: str | None = None) -> None:
        with self._lock:
            new = self.schedule.copy()
            e = self._entry(d, entry_id, new.folder)
            if entry_id:
                if not any(x.id == entry_id for x in new.entries):
                    raise LookupError("この予定は既に削除されています")
                new.update(e)
            else:
                new.add(e)
            self._commit(new)

    def delete_entry(self, entry_id: str) -> None:
        with self._lock:
            new = self.schedule.copy()
            new.remove(entry_id)
            self._commit(new)

    def set_default(self, d: dict) -> None:
        with self._lock:
            new = self.schedule.copy()
            path = resolve_media_path(d.get("file", ""), new.folder)
            new.default = Default(path, parse_seconds(str(d.get("slide_seconds", ""))))
            self._commit(new)

    def set_settings(self, d: dict) -> None:
        with self._lock:
            new = self.schedule.copy()
            if "folder" in d:
                f = str(d["folder"]).strip()
                if f and not os.path.isdir(f):
                    raise ValueError(f"フォルダが見つかりません: {f}")
                new.folder = os.path.normpath(f) if f else ""
            if "resume_minutes" in d:
                try:
                    m = int(d["resume_minutes"])
                except (TypeError, ValueError) as e:
                    raise ValueError("再開までの時間は 0〜1440 分で入力してください") from e
                if not 0 <= m <= 1440:
                    raise ValueError("再開までの時間は 0〜1440 分で入力してください")
                new.resume_minutes = m
            self._commit(new)

    def set_autostart(self, on: bool) -> None:
        if sys.platform != "win32":
            raise ValueError("自動起動は Windows でのみ設定できます")
        autostart.set_enabled(bool(on))


class Handler(BaseHTTPRequestHandler):
    server_version = "kyara"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a) -> None:  # 標準エラーに出さない(--noconsole 対策)
        pass

    @property
    def api(self) -> Api:
        return self.server.api  # type: ignore[attr-defined]

    # --- 共通 ---
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _token_ok(self) -> bool:
        return hmac.compare_digest(self.headers.get("X-Kyara-Token", ""),
                                   self.server.token)  # type: ignore[attr-defined]

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise ValueError("リクエストが大きすぎます")
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "forbidden"})
        u = urlparse(self.path)
        if method == "GET" and u.path in ("/", "/index.html"):
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            html = html.replace("__TOKEN__", self.server.token)  # type: ignore[attr-defined]
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if not u.path.startswith("/api/"):
            return self._json(404, {"error": "not found"})
        if not self._token_ok():
            return self._json(403, {"error": "forbidden"})
        try:
            self._route(method, u.path, parse_qs(u.query))
        except NeedConfirm as e:
            self._json(409, {"confirm": str(e)})
        except LookupError as e:
            self._json(404, {"error": str(e)})
        except (ScheduleError, ValueError, json.JSONDecodeError) as e:
            self._json(400, {"error": str(e) or "入力が正しくありません"})
        except Exception:
            log.exception("設定画面の処理でエラー")
            self._json(500, {"error": "内部エラーが発生しました(ログを確認してください)"})

    def _route(self, method: str, path: str, q: dict) -> None:
        api = self.api
        parts = path.strip("/").split("/")[1:]  # "api" を除く
        if method == "GET":
            if parts == ["state"]:
                return self._json(200, api.state())
            if parts == ["status"]:
                return self._json(200, api.status())
            if parts == ["browse"]:
                return self._json(200, browse(q.get("path", [""])[0],
                                              q.get("mode", ["file"])[0]))
            if parts == ["log"]:
                return self._json(200, {"text": api.log_tail()})
        elif method == "POST":
            if parts == ["entries"]:
                api.save_entry(self._body())
                return self._json(200, {"ok": True})
            if parts == ["resume"]:
                api.ctl.resume()
                return self._json(200, {"ok": True})
            if parts == ["autostart"]:
                api.set_autostart(self._body().get("on"))
                return self._json(200, {"ok": True})
            if parts == ["quit"]:
                self._json(200, {"ok": True})
                if api.on_quit:
                    threading.Thread(target=api.on_quit, daemon=True).start()
                return
        elif method == "PUT":
            if len(parts) == 2 and parts[0] == "entries":
                api.save_entry(self._body(), parts[1])
                return self._json(200, {"ok": True})
            if parts == ["default"]:
                api.set_default(self._body())
                return self._json(200, {"ok": True})
            if parts == ["settings"]:
                api.set_settings(self._body())
                return self._json(200, {"ok": True})
        elif method == "DELETE":
            if len(parts) == 2 and parts[0] == "entries":
                api.delete_entry(parts[1])
                return self._json(200, {"ok": True})
        self._json(404, {"error": "not found"})

    def do_GET(self) -> None: self._dispatch("GET")
    def do_POST(self) -> None: self._dispatch("POST")
    def do_PUT(self) -> None: self._dispatch("PUT")
    def do_DELETE(self) -> None: self._dispatch("DELETE")


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, api: Api, port: int) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.api = api
        self.token = secrets.token_urlsafe(24)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"


def start_server(api: Api, preferred: int = DEFAULT_PORT) -> WebServer:
    """preferred から順に空きポートを探して起動する(port=0 なら OS が選ぶ)。"""
    last: OSError | None = None
    for port in ([0] if preferred == 0 else range(preferred, preferred + 20)):
        try:
            srv = WebServer(api, port)
            break
        except OSError as e:
            last = e
    else:
        raise last or OSError("空きポートがありません")
    threading.Thread(target=srv.serve_forever, daemon=True, name="kyara-web").start()
    log.info("設定画面: %s", srv.url)
    return srv
