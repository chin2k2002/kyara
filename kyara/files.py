"""素材ファイルまわりの共通処理(GUI 非依存)。"""
from __future__ import annotations

import os
from pathlib import Path

from .schedule import VIDEO_EXTENSIONS

PPT_EXTENSIONS = {".pptx", ".ppt", ".pptm", ".ppsx", ".pps"}
MEDIA_EXT = PPT_EXTENSIONS | {".pdf"} | VIDEO_EXTENSIONS


def is_media(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in MEDIA_EXT and not name.startswith("~$")


def list_media(folder: str) -> list[str]:
    """素材フォルダ直下の、再生できるファイル名の一覧。"""
    if not folder or not os.path.isdir(folder):
        return []
    try:
        return sorted(n for n in os.listdir(folder)
                      if is_media(n) and os.path.isfile(os.path.join(folder, n)))
    except OSError:
        return []


def resolve_media_path(text: str, folder: str) -> str:
    """入力を検証してフルパスで返す。問題があれば ValueError(日本語メッセージ)。"""
    t = (text or "").strip().strip('"')
    if not t:
        raise ValueError("ファイルを指定してください")
    path = t
    if not os.path.isabs(path) and folder:
        path = os.path.join(folder, path)
    if not os.path.isabs(path):
        raise ValueError("ファイルはフルパスで指定するか、素材フォルダを設定して"
                         "一覧から選んでください")
    if not os.path.isfile(path):
        raise ValueError(f"ファイルが見つかりません: {path}")
    return os.path.normpath(path)


def needs_powerpoint(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    return ext in PPT_EXTENSIONS


def browse(path: str, mode: str = "file") -> dict:
    """サーバー側(この PC)のフォルダ一覧。ブラウザではフルパスを取れないため。"""
    import sys
    if not path:
        if sys.platform == "win32":
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]
            return {"path": "", "parent": None, "dirs": drives, "files": [], "drives": True}
        path = "/"
    p = Path(path)
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        raise ValueError(f"フォルダが見つかりません: {path}")
    try:
        entries = list(os.scandir(p))
    except OSError as e:
        raise ValueError(f"フォルダを開けません: {e.strerror or e}") from e
    dirs = sorted((e.name for e in entries
                   if not e.name.startswith((".", "$")) and _is_dir(e)), key=str.lower)
    files = sorted((e.name for e in entries if mode == "file" and is_media(e.name)
                    and _is_file(e)), key=str.lower)
    parent = str(p.parent) if p.parent != p else ""
    return {"path": str(p), "parent": parent, "dirs": dirs, "files": files, "drives": False}


def _is_dir(e) -> bool:
    try:
        return e.is_dir()
    except OSError:
        return False


def _is_file(e) -> bool:
    try:
        return e.is_file()
    except OSError:
        return False
