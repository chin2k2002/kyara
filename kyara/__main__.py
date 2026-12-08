"""起動: kyara.exe [--minimized] [--headless] [設定JSON]

トレイに常駐し、設定画面はブラウザで開く(http://127.0.0.1:ポート/)。
"""
import argparse
import os
import sys
import threading
import webbrowser

from . import autostart
from .engine import Controller, setup_logging
from .player import RoutingPlayer
from .schedule import Schedule


def selftest() -> int:
    """exe に OpenCV / PyMuPDF / 設定画面が正しく同梱されたかを確認する(CI 用)。"""
    import tempfile
    import traceback
    log_path = os.path.join(tempfile.gettempdir(), "kyara_selftest.log")
    try:
        import cv2
        import numpy as np
        import pymupdf

        from .pdfplayer import render_page
        from .videoplayer import letterbox
        from .webui import WEB_DIR
        doc = pymupdf.open()
        doc.new_page(width=400, height=300).insert_text((50, 100), "selftest")
        img = render_page(doc, 0, 800, 600)
        assert img.shape == (600, 800, 3), img.shape
        out = letterbox(np.zeros((100, 200, 3), np.uint8), 400, 400)
        assert out.shape == (400, 400, 3)
        cv2.imencode(".png", out)
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        assert "__TOKEN__" in html, "設定画面の HTML が同梱されていません"
        open(log_path, "w").write("OK")
        return 0
    except Exception:
        open(log_path, "w").write(traceback.format_exc())
        return 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("config", nargs="?")
    ap.add_argument("--minimized", action="store_true", help="設定画面を開かずトレイだけで起動")
    ap.add_argument("--selftest", action="store_true", help="同梱ライブラリの動作確認")
    ap.add_argument("--headless", action="store_true", help="設定画面もトレイも出さずに実行")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(selftest())

    base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "kyara")
    cfg = a.config or os.path.join(base, "schedule.json")
    port_file = os.path.join(base, "port.txt")
    log_path = os.path.join(base, "kyara.log")
    setup_logging(log_path)
    if not autostart.acquire_single_instance():
        # 既に起動中: そのアプリの設定画面を開く
        try:
            webbrowser.open(f"http://127.0.0.1:{int(open(port_file).read().strip())}/")
        except (OSError, ValueError):
            pass
        return

    schedule = Schedule.load(cfg)
    ctl = Controller(schedule, RoutingPlayer())
    stop = threading.Event()
    worker = threading.Thread(target=ctl.run, args=(stop,), daemon=True)
    worker.start()

    if a.headless:
        try:
            worker.join()
        except KeyboardInterrupt:
            stop.set()
            worker.join(5)
        return

    from .tray import make_tray
    from .webui import Api, start_server

    state = {"server": None, "tray": None}

    def quit_app() -> None:
        stop.set()
        worker.join(5)  # 再生を止めてから閉じる
        if state["server"]:
            state["server"].shutdown()
        if state["tray"]:
            state["tray"].stop()
        stop.set()

    api = Api(schedule, cfg, ctl, log_path, on_quit=quit_app)
    server = state["server"] = start_server(api)
    os.makedirs(base, exist_ok=True)
    with open(port_file, "w") as f:
        f.write(str(server.port))

    def open_ui() -> None:
        webbrowser.open(server.url)

    tray = state["tray"] = make_tray(open_ui, quit_app)
    if not a.minimized:
        open_ui()
    if tray is not None:
        tray.run()  # 「終了」が選ばれるまでブロック
    else:
        stop.wait()  # トレイが使えない環境: ブラウザの「終了」ボタンで終了する
    try:
        os.remove(port_file)
    except OSError:
        pass


if __name__ == "__main__":
    main()
