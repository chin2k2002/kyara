import http.client
import json
import threading
import time

import pytest

from kyara.schedule import Schedule
from kyara.webui import Api, start_server


class FakeCtl:
    def __init__(self):
        self.schedule = None
        self.resumed = 0

    def set_schedule(self, s):
        self.schedule = s

    def status(self):
        return "再生中テスト"

    def resume(self):
        self.resumed += 1


@pytest.fixture
def env(tmp_path):
    (tmp_path / "a.pptx").write_text("x")
    (tmp_path / "b.mp4").write_text("x")
    (tmp_path / "c.pdf").write_text("x")
    (tmp_path / "note.txt").write_text("x")
    (tmp_path / "sub").mkdir()
    quit_called = threading.Event()
    ctl = FakeCtl()
    log = tmp_path / "kyara.log"
    log.write_text("\n".join(f"line{i}" for i in range(300)), encoding="utf-8")
    api = Api(Schedule(folder=str(tmp_path)), str(tmp_path / "cfg" / "s.json"), ctl,
              str(log), on_quit=quit_called.set)
    srv = start_server(api, 0)
    yield srv, api, ctl, tmp_path, quit_called
    srv.shutdown()


def call(srv, method, path, body=None, token=True, host=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{srv.port}", "Content-Type": "application/json"}
    if token:
        h["X-Kyara-Token"] = srv.token
    c.request(method, path, json.dumps(body) if body is not None else None, h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw.decode()


def entry(tmp, **kw):
    d = {"days": [0, 1], "start": "09:00", "end": "12:00", "file": str(tmp / "a.pptx"),
         "slide_seconds": "45"}
    d.update(kw)
    return d


def test_index_has_token_and_requires_valid_host(env):
    srv, *_ = env
    code, html = call(srv, "GET", "/", token=False)
    assert code == 200 and srv.token in html and "__TOKEN__" not in html
    assert call(srv, "GET", "/", token=False, host="evil.example:80")[0] == 403


def test_api_requires_token_and_host(env):
    srv, *_ = env
    assert call(srv, "GET", "/api/state", token=False)[0] == 403
    assert call(srv, "GET", "/api/state", host="evil.example:80")[0] == 403
    assert call(srv, "GET", "/api/state")[0] == 200


def test_entry_crud_and_state(env):
    srv, api, ctl, tmp, _ = env
    assert call(srv, "POST", "/api/entries", entry(tmp))[0] == 200
    st = call(srv, "GET", "/api/state")[1]
    e = st["schedule"]["entries"][0]
    assert e["start"] == 540 and e["end"] == 720 and e["slide_seconds"] == 45
    assert [s["id"] for s in st["segments"][0]] == [e["id"]]
    assert st["segments"][2] == []
    assert sorted(st["media"]) == ["a.pptx", "b.mp4", "c.pdf"]
    assert ctl.schedule is api.schedule and (tmp / "cfg" / "s.json").exists()
    code, _ = call(srv, "PUT", f"/api/entries/{e['id']}",
                   entry(tmp, end="13:00", slide_seconds="1:30"))
    assert code == 200
    e2 = call(srv, "GET", "/api/state")[1]["schedule"]["entries"][0]
    assert e2["end"] == 780 and e2["slide_seconds"] == 90
    assert call(srv, "DELETE", f"/api/entries/{e['id']}")[0] == 200
    assert call(srv, "GET", "/api/state")[1]["schedule"]["entries"] == []
    assert call(srv, "PUT", f"/api/entries/{e['id']}", entry(tmp))[0] == 404


def test_validation_errors_are_japanese_and_change_nothing(env):
    srv, api, _, tmp, _ = env
    call(srv, "POST", "/api/entries", entry(tmp))
    rev = api.rev
    code, r = call(srv, "POST", "/api/entries", entry(tmp, start="11:00", end="14:00"))
    assert code == 400 and "重なって" in r["error"]
    assert call(srv, "POST", "/api/entries", entry(tmp, file="nope.pptx"))[0] == 400
    code, r = call(srv, "POST", "/api/entries", entry(tmp, file=str(tmp / "zzz.mp4")))
    assert code == 400 and "見つかりません" in r["error"]
    assert call(srv, "POST", "/api/entries", entry(tmp, days=[]))[0] == 400
    assert call(srv, "POST", "/api/entries", entry(tmp, start="25:00"))[0] == 400
    assert call(srv, "POST", "/api/entries", entry(tmp, slide_seconds="0"))[0] == 400
    assert call(srv, "POST", "/api/entries", entry(tmp, slide_seconds="abc"))[0] == 400
    assert api.rev == rev


def test_relative_name_resolved_in_folder_and_overnight(env):
    srv, _, _, tmp, _ = env
    code, _ = call(srv, "POST", "/api/entries",
                   entry(tmp, file="b.mp4", days=[6], start="22:00", end="06:00"))
    assert code == 200
    st = call(srv, "GET", "/api/state")[1]
    assert st["schedule"]["entries"][0]["file"].endswith("b.mp4")
    assert [(s["start"], s["end"]) for s in st["segments"][6]] == [(1320, 1440)]
    assert [(s["start"], s["end"]) for s in st["segments"][0]] == [(0, 360)]


def test_powerpoint_missing_needs_confirm(env, monkeypatch):
    srv, *_, tmp, _ = env
    monkeypatch.setattr("kyara.webui.powerpoint_available", lambda: False)
    code, r = call(srv, "POST", "/api/entries", entry(tmp))
    assert code == 409 and "PowerPoint" in r["confirm"]
    assert call(srv, "POST", "/api/entries", entry(tmp, force=True))[0] == 200
    assert call(srv, "POST", "/api/entries",
                entry(tmp, file=str(tmp / "c.pdf"), start="13:00", end="14:00"))[0] == 200


def test_default_settings_resume_autostart_quit_log(env):
    srv, api, ctl, tmp, quit_called = env
    assert call(srv, "PUT", "/api/default",
                {"file": "b.mp4", "slide_seconds": "30"})[0] == 200
    assert api.schedule.default.slide_seconds == 30
    assert call(srv, "PUT", "/api/settings", {"resume_minutes": 25})[0] == 200
    assert api.schedule.resume_minutes == 25
    assert call(srv, "PUT", "/api/settings", {"resume_minutes": 5000})[0] == 400
    assert call(srv, "PUT", "/api/settings", {"folder": str(tmp / "nodir")})[0] == 400
    assert call(srv, "PUT", "/api/settings", {"folder": str(tmp / "sub")})[0] == 200
    assert call(srv, "POST", "/api/resume")[0] == 200 and ctl.resumed == 1
    assert call(srv, "POST", "/api/autostart", {"on": True})[0] == 400  # Linux
    text = call(srv, "GET", "/api/log")[1]["text"]
    assert text.splitlines()[-1] == "line299" and len(text.splitlines()) == 200
    assert call(srv, "POST", "/api/quit")[0] == 200
    assert quit_called.wait(2)


def test_browse(env):
    srv, _, _, tmp, _ = env
    code, r = call(srv, "GET", f"/api/browse?path={tmp}&mode=file")
    assert code == 200 and r["dirs"] == ["cfg", "sub"] or r["dirs"] == ["sub"]
    assert r["files"] == ["a.pptx", "b.mp4", "c.pdf"]  # note.txt は出ない
    code, r = call(srv, "GET", f"/api/browse?path={tmp}&mode=dir")
    assert r["files"] == []
    assert call(srv, "GET", f"/api/browse?path={tmp}/missing")[0] == 400


def test_unknown_route_and_bad_json(env):
    srv, *_ = env
    assert call(srv, "GET", "/api/nope")[0] == 404
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    c.request("POST", "/api/entries", b"{bad", {"X-Kyara-Token": srv.token,
              "Host": f"127.0.0.1:{srv.port}", "Content-Length": "4"})
    assert c.getresponse().status == 400
