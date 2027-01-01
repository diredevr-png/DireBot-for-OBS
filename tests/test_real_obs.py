"""
DireBot for OBS inside a real OBS, with the very client DireBot uses
(obsws-python). OBS runs on a pretend screen (Xvfb) with its own empty
settings, so nothing of anyone's is touched, and nothing streams.

Skipped unless OBS, Xvfb and the test build are there (Linux):

    add-apt-repository ppa:obsproject/obs-studio   (OBS 31.1 or newer)
    apt install obs-studio xvfb xdotool
    BUILD_DIR=/tmp/direbot-obs tools/build-linux-test.sh
    DIREBOT_OBS_PLUGIN=/tmp/direbot-obs/direbot-for-obs.so \\
        python3 -m pytest tests/test_real_obs.py
"""

import http.server
import json
import math
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import wave

import pytest

obsws = pytest.importorskip("obsws_python")

PLUGIN = os.environ.get("DIREBOT_OBS_PLUGIN", "")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(HERE, "buildspec.json"), encoding="utf-8") as f:
    VERSION = json.load(f)["version"]

pytestmark = pytest.mark.skipif(
    not (PLUGIN and os.path.exists(PLUGIN) and shutil.which("obs")
         and shutil.which("Xvfb")),
    reason="needs OBS, Xvfb and the test build (see the top of this file)")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_for(test, seconds=10.0, step=0.05):
    until = time.time() + seconds
    while time.time() < until:
        try:
            if test():
                return True
        except Exception:
            pass
        time.sleep(step)
    return bool(test())


def sine_wav(path, seconds=2, rate=48000, hz=440, level=0.5):
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(seconds * rate):
            v = int(level * 32767 * math.sin(2 * math.pi * hz * i / rate))
            frames += struct.pack("<hh", v, v)
        w.writeframes(bytes(frames))


class Obs:
    """One OBS, from start to a proper close. `home`: start again with the
    settings of one that closed (its scene collection, profile...)."""

    def __init__(self, home=None):
        self.home = home or tempfile.mkdtemp(prefix="direbot-obs-home-")
        config = os.path.join(self.home, ".config", "obs-studio")
        self.config = config
        plugin = os.path.join(config, "plugins", "direbot-for-obs")
        os.makedirs(os.path.join(plugin, "bin", "64bit"), exist_ok=True)
        shutil.copy(PLUGIN, os.path.join(plugin, "bin", "64bit"))
        shutil.copytree(os.path.join(HERE, "data"),
                        os.path.join(plugin, "data"), dirs_exist_ok=True)
        # OBS's normal websocket too, to check the plugin's requests work
        # over it as well.
        self.ws_port = free_port()
        # Not a first start: OBS's first-run setup wizard would hold its
        # outputs (no recording or streaming while it's open).
        for ini in ("user.ini", "global.ini"):    # OBS 31+, OBS 30
            path = os.path.join(config, ini)
            if not os.path.exists(path):
                with open(path, "w") as f:
                    f.write("[General]\nFirstRun=true\n")
        ws = os.path.join(config, "plugin_config", "obs-websocket")
        os.makedirs(ws, exist_ok=True)
        with open(os.path.join(ws, "config.json"), "w") as f:
            json.dump({"alerts_enabled": False, "auth_required": False,
                       "first_load": False, "server_enabled": True,
                       "server_password": "", "server_port": self.ws_port},
                      f)
        self.link_path = os.path.join(config, "plugin_config",
                                      "direbot-for-obs", "link.json")
        self.logs = os.path.join(config, "logs")
        self.sound = os.path.join(self.home, "tone.wav")
        sine_wav(self.sound)

        self.display = ":%d" % random.randint(150, 400)
        self.xvfb = subprocess.Popen(
            ["Xvfb", self.display, "-screen", "0", "1600x900x24",
             "-nolisten", "tcp"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        time.sleep(0.5)
        # No internet for this OBS: its services list update then fails at
        # once instead of holding OBS's window while it waits.
        nowhere = "http://127.0.0.1:9"
        env = dict(os.environ, HOME=self.home,
                   XDG_CONFIG_HOME=os.path.join(self.home, ".config"),
                   DISPLAY=self.display, LIBGL_ALWAYS_SOFTWARE="1",
                   http_proxy=nowhere, https_proxy=nowhere,
                   HTTP_PROXY=nowhere, HTTPS_PROXY=nowhere, no_proxy="")
        # A sanitizer build of the plugin needs its runtime loaded first:
        # DIREBOT_OBS_PRELOAD=$(gcc -print-file-name=libasan.so)
        if os.environ.get("DIREBOT_OBS_PRELOAD"):
            env["LD_PRELOAD"] = os.environ["DIREBOT_OBS_PRELOAD"]
        self.out = open(os.path.join(self.home, "obs-out.log"), "w")
        self.proc = subprocess.Popen(
            ["obs", "--disable-updater", "--disable-shutdown-check",
             "--multi"], cwd=self.home, env=env, stdout=self.out,
            stderr=subprocess.STDOUT)
        if not wait_for(lambda: os.path.exists(self.link_path), 90, 0.2):
            self.close()
            raise AssertionError("the link never came on:\n" + self.log())
        self.link = json.load(open(self.link_path))
        # OBS's window is busy for a few seconds after it opens (it waits
        # for its services list), and adding a scene waits for the window.
        # The window answers first: OBS itself (32.2, with no add-on too)
        # can freeze if a scene is added while it's still opening.
        warm = obsws.ReqClient(host="127.0.0.1", port=self.link["port"],
                               password=self.link["password"], timeout=60)
        warm.send("SetCurrentProgramScene", {"sceneName": warm.send(
            "GetCurrentProgramScene", raw=True)["currentProgramSceneName"]})
        try:
            warm.create_scene("Warm up")
        except obsws.error.OBSSDKRequestError:
            pass                # there from last time
        warm.disconnect()

    def log(self):
        try:
            newest = max(os.listdir(self.logs))
            return open(os.path.join(self.logs, newest),
                        errors="replace").read()
        except (OSError, ValueError):
            return ""

    def client(self, password=None):
        return obsws.ReqClient(
            host="127.0.0.1", port=self.link["port"], timeout=5,
            password=self.link["password"] if password is None else password)

    def close(self, seconds=30):
        """Close OBS the way its window's X does (SIGINT on Linux)."""
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                raise AssertionError("OBS didn't close")
        self.xvfb.terminate()
        self.xvfb.wait()
        self.out.close()
        return self.proc.returncode


@pytest.fixture(scope="module")
def obs():
    o = Obs()
    yield o
    if o.proc.poll() is None:
        o.close()
    shutil.rmtree(o.home, ignore_errors=True)


def test_the_link_file_says_where_and_only_this_user_can_open_it(obs):
    link = obs.link
    assert link["format"] == 1 and link["plugin"] == VERSION
    assert link["pid"] == obs.proc.pid
    assert len(link["password"]) >= 40
    # Only this user can read it (Windows: the user's own AppData).
    import stat
    assert stat.S_IMODE(os.stat(obs.link_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(obs.link_path)).st_mode) == 0o700
    assert link["obs"].split(".")[0].isdigit() and int(link["obs"].split(".")[0]) >= 30
    assert "DireBot Link is on (port %d" % link["port"] in obs.log()
    # The password is never in OBS's log.
    assert link["password"] not in obs.log()


def test_requests_answer_through_real_obs_websocket(obs):
    c = obs.client()
    try:
        assert c.get_version().obs_version == obs.link["obs"]
        c.create_scene("DireBot test")
        names = [s["sceneName"] for s in c.get_scene_list().scenes]
        assert "DireBot test" in names
        with pytest.raises(obsws.error.OBSSDKRequestError) as e:
            c.create_scene("DireBot test")
        assert e.value.code == 601          # already there: OBS's own answer
        # Lists of plain values come back whole (obs_data can't hold them).
        kinds = c.send("GetInputKindList", {"unversioned": True}, raw=True)
        assert "ffmpeg_source" in kinds["inputKinds"]
    finally:
        c.disconnect()


def test_a_wrong_password_gets_nothing(obs):
    with pytest.raises(Exception):
        obs.client(password="not-it").get_version()
    c = obs.client()
    assert c.get_version().obs_version
    c.disconnect()


def test_scene_events_reach_direbot(obs):
    got = []

    def on_current_program_scene_changed(data):
        got.append(data.scene_name)

    events = obsws.EventClient(host="127.0.0.1", port=obs.link["port"],
                               password=obs.link["password"],
                               subs=obsws.Subs.SCENES, timeout=5)
    events.callback.register(on_current_program_scene_changed)
    c = obs.client()
    try:
        time.sleep(0.3)
        c.create_scene("DireBot events")
        c.set_current_program_scene("DireBot events")
        assert wait_for(lambda: "DireBot events" in got)
        c.set_current_program_scene("Scene")
        assert wait_for(lambda: got[-1:] == ["Scene"])
    finally:
        events.disconnect()
        c.disconnect()


def test_audio_levels_like_obs_websockets_own(obs):
    c = obs.client()
    c.set_current_program_scene("Scene")
    c.create_input("Scene", "Tone", "ffmpeg_source",
                   {"local_file": obs.sound, "looping": True,
                    "is_local_file": True}, True)
    levels = {}

    def on_input_volume_meters(data):
        for row in data.inputs:
            levels[row["inputName"]] = row["inputLevelsMul"]

    events = obsws.EventClient(host="127.0.0.1", port=obs.link["port"],
                               password=obs.link["password"],
                               subs=obsws.Subs.INPUTVOLUMEMETERS, timeout=5)
    events.callback.register(on_input_volume_meters)
    try:
        assert wait_for(lambda: levels.get("Tone") and
                        levels["Tone"][0][0] > 0.1, 15), levels
        channels = levels["Tone"]
        assert len(channels) == 2
        level, peak, input_peak = channels[0]
        # A sine at half volume: level ~0.35, peak ~0.5.
        assert 0.25 < level < 0.45 and 0.4 < peak < 0.6, channels
        c.set_input_mute("Tone", True)
        assert wait_for(lambda: levels["Tone"][0][0] == 0 and
                        levels["Tone"][0][2] > 0.4, 5), levels["Tone"]
        c.set_input_mute("Tone", False)
        c.set_input_volume("Tone", vol_mul=0.5)
        assert wait_for(lambda: 0.2 < levels["Tone"][0][1] < 0.3 and
                        levels["Tone"][0][2] > 0.4, 5), levels["Tone"]
    finally:
        events.disconnect()
        c.disconnect()


def vendor(client, request, data=None):
    return client.send("CallVendorRequest", {
        "vendorName": "direbot", "requestType": request,
        "requestData": data or {}}, raw=True)["responseData"]


def test_the_plugins_own_requests_over_the_link_and_obs_websocket(obs):
    c = obs.client()
    try:
        info = vendor(c, "GetInfo")
        assert info["plugin"] == VERSION and info["api"] == 1
        assert info["link"] is True and info["link_port"] == obs.link["port"]
        assert info["features"] == {"link": True, "meters": True,
                                    "usage": True, "vertical": True,
                                    "multistream": True, "follow_cam": True,
                                    "record": True, "moves": True,
                                    "blur": True, "face_avatar": True,
                                    "page_click": True,
                                    "vertical_replay": True}
        usage = vendor(c, "GetUsage")
        assert usage["fps"] > 0 and usage["frame_budget_ms"] > 0
        assert usage["memory_mb"] > 10
        names = [s["name"] for s in usage["sources"]]
        assert "Tone" in names
        tone = next(s for s in usage["sources"] if s["name"] == "Tone")
        assert tone["kind"] == "ffmpeg_source" and tone["type"] == "input"
        assert tone["hints"]["local_file"] is True
        # No file paths or web addresses in a report.
        assert obs.sound not in json.dumps(usage)
        with pytest.raises(obsws.error.OBSSDKRequestError) as e:
            vendor(c, "NoSuchThing")
        assert e.value.code == 600
    finally:
        c.disconnect()
    # OBS's normal websocket (no password set for this test).
    plain = obsws.ReqClient(host="127.0.0.1", port=obs.ws_port, password="",
                            timeout=5)
    try:
        info = vendor(plain, "GetInfo")
        assert info["plugin"] == VERSION
        assert info["features"]["link"] is True
    finally:
        plain.disconnect()


def test_the_stream_key_never_comes_back_through_the_link(obs):
    # Whoever reads link.json can put a key in, but never read one back.
    c = obs.client()
    try:
        c.send("SetStreamServiceSettings", {
            "streamServiceType": "rtmp_custom",
            "streamServiceSettings": {"server": "rtmp://127.0.0.1/live",
                                      "key": "PROBE-KEY-1234"}})
        settings = c.send("GetStreamServiceSettings",
                          raw=True)["streamServiceSettings"]
        assert settings["key"] == "********"
        assert settings["server"] == "rtmp://127.0.0.1/live"
        # Another server without the key itself (the stars sent back, or
        # no key): refused - OBS would send the real key there.
        settings["server"] = "rtmp://127.0.0.1/other"
        for sent in (settings, {"server": "rtmp://127.0.0.1/other"}):
            with pytest.raises(Exception):
                c.send("SetStreamServiceSettings", {
                    "streamServiceType": "rtmp_custom",
                    "streamServiceSettings": sent})
        # A key inside the server's address is hidden too.
        c.send("SetStreamServiceSettings", {
            "streamServiceType": "rtmp_custom",
            "streamServiceSettings": {"server": "rtmp://127.0.0.1/live/IN-URL-KEY",
                                      "key": "PROBE-KEY-1234"}})
        settings = c.send("GetStreamServiceSettings",
                          raw=True)["streamServiceSettings"]
        assert "IN-URL-KEY" not in json.dumps(settings)
        c.send("SetStreamServiceSettings", {
            "streamServiceType": "rtmp_custom",
            "streamServiceSettings": {"server": "rtmp://127.0.0.1/live",
                                      "key": "PROBE-KEY-1234"}})
    finally:
        c.disconnect()
    plain = obsws.ReqClient(host="127.0.0.1", port=obs.ws_port, password="",
                            timeout=5)
    try:
        real = plain.send("GetStreamServiceSettings",
                          raw=True)["streamServiceSettings"]
        assert real["key"] == "PROBE-KEY-1234"
        assert real["server"] == "rtmp://127.0.0.1/live"
    finally:
        plain.disconnect()


def test_a_browser_overlays_address_is_never_reported(obs):
    c = obs.client()
    try:
        c.create_input("Scene", "Overlay", "browser_source",
                       {"url": "http://127.0.0.1:8123/overlay?key=SECRET1",
                        "width": 1920, "height": 1080}, True)
        c.create_input("Scene", "Widget", "browser_source",
                       {"url": "https://example.com/widget/SECRET2"}, False)
        report = json.dumps(vendor(c, "GetUsage"))
        assert "SECRET" not in report and "example.com" not in report
        usage = json.loads(report)
        overlay = next(s for s in usage["sources"] if s["name"] == "Overlay")
        assert overlay["hints"]["this_pc"] is True
        assert overlay["hints"]["port"] == 8123
        widget = next(s for s in usage["sources"] if s["name"] == "Widget")
        assert widget["hints"]["this_pc"] is False
        assert "port" not in widget["hints"]
    except obsws.error.OBSSDKRequestError as e:
        if e.code == 605:     # this OBS was built without its browser
            pytest.skip("no browser source in this OBS")
        raise
    finally:
        c.disconnect()


# ---- 0.11.0: a click on one of DireBot's own pages -------------------------

CLICK_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;width:100vw;height:100vh;background:#123">
<iframe id="f" src="http://localhost:%(port)d/inner"
  style="position:absolute;left:0;top:0;width:50%%;height:100%%;border:0"></iframe>
<script>
function tell(what){ var r = new XMLHttpRequest();
  var copy = (location.search.match(/[?&]copy=([a-z]+)/) || [])[1] || '';
  r.open('GET', what + (what.indexOf('?') < 0 ? '?' : '&') + 'page=' + location.pathname +
         '&copy=' + copy, true); r.send(); }
document.addEventListener('mousedown', function(e){ tell('/clicked?x=' + e.clientX + '&y=' + e.clientY); });
var told = false;
setInterval(function(){
  if (!told && document.activeElement === document.getElementById('f')){ told = true; tell('/focus'); }
}, 100);
window.onload = function(){ tell('/loaded?w=' + innerWidth + '&h=' + innerHeight); };
</script></body></html>"""

INNER_PAGE = """<!DOCTYPE html><html><body style="margin:0;background:#321">
<script>
document.addEventListener('mousedown', function(e){
  var r = new XMLHttpRequest(); r.open('GET', '/inner-clicked?x=' + e.clientX + '&y=' + e.clientY, true); r.send(); });
</script></body></html>"""


class ClickPages:
    """A pretend DireBot on this machine: /overlay and /elsewhere are pages
    that say when they're loaded and clicked (and where), and when the
    focus goes into the frame on their left half - a page from another
    site (localhost, not 127.0.0.1), as Twitch's player is in DireBot's
    clip queue; the frame says when it's clicked itself."""

    def __init__(self):
        self.heard = []
        self.lock = threading.Lock()
        pages = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(url.query))
                if url.path in ("/overlay", "/elsewhere"):
                    body = (CLICK_PAGE % {"port": pages.port}).encode()
                elif url.path == "/inner":
                    body = INNER_PAGE.encode()
                else:
                    with pages.lock:
                        pages.heard.append((url.path, query))
                    body = b"ok"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def said(self, path, page=None, copy=None):
        with self.lock:
            return [q for p, q in self.heard
                    if p == path and (page is None or q.get("page") == page)
                    and (copy is None or q.get("copy", "") == copy)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def check_page_clicks(c, scene, browser_or_skip):
    """ClickPage clicks DireBot's own page (this PC, DireBot's port, the
    same path) where it's told - into a frame from another site too, which
    takes the focus - and nothing else; it refuses what isn't a spot on a
    page. `browser_or_skip(why)`: what to do when this OBS has no browser
    (skip on Linux; on Windows OBS always has one, so fail)."""
    pages = ClickPages()
    made, made_scene = [], []
    try:
        for name, url in (("Clip page", "http://127.0.0.1:%d/overlay?layout=Chatting" % pages.port),
                          ("Another page", "http://127.0.0.1:%d/elsewhere" % pages.port),
                          ("Another port", "http://127.0.0.1:%d/overlay" % free_port())):
            try:
                c.send("CreateInput", {"sceneName": scene, "inputName": name,
                                       "inputKind": "browser_source",
                                       "inputSettings": {"url": url, "width": 400, "height": 300},
                                       "sceneItemEnabled": True}, raw=True)
            except obsws.error.OBSSDKRequestError as e:
                if e.code == 605:     # this OBS was built without its browser
                    return browser_or_skip("no browser source in this OBS")
                raise
            made.append(name)
        if not wait_for(lambda: pages.said("/loaded", "/overlay") and pages.said("/loaded", "/elsewhere"), 45, 0.2):
            return browser_or_skip("the browser source never loaded a page here")
        loaded = pages.said("/loaded", "/overlay")[0]
        assert (loaded["w"], loaded["h"]) == ("400", "300"), loaded

        # The right half: the page itself, at that spot.
        answer = vendor(c, "ClickPage", {"port": pages.port, "path": "/overlay", "x": 0.75, "y": 0.5})
        assert answer == {"ok": True, "clicked": 1, "hidden": 0, "small": 0}, answer
        assert wait_for(lambda: pages.said("/clicked", "/overlay"), 10), pages.heard
        spot = pages.said("/clicked", "/overlay")[0]
        assert abs(int(spot["x"]) - 300) <= 1 and abs(int(spot["y"]) - 150) <= 1, spot
        assert not pages.said("/focus", "/overlay")

        # The left half: the frame from another site gets the click, and
        # the page sees the focus go into it.
        answer = vendor(c, "ClickPage", {"port": pages.port, "path": "/overlay", "x": 0.25, "y": 0.5})
        assert answer == {"ok": True, "clicked": 1, "hidden": 0, "small": 0}, answer
        assert wait_for(lambda: pages.said("/inner-clicked"), 10), pages.heard
        spot = pages.said("/inner-clicked")[0]
        assert abs(int(spot["x"]) - 100) <= 1 and abs(int(spot["y"]) - 150) <= 1, spot
        assert wait_for(lambda: pages.said("/focus", "/overlay"), 5), pages.heard
        assert len(pages.said("/clicked", "/overlay")) == 1     # the frame's, not the page's

        # Another page of the same pretend DireBot, or the same path at
        # another port: never clicked.
        time.sleep(1)
        assert not pages.said("/clicked", "/elsewhere") and not pages.said("/focus", "/elsewhere")
        assert len(pages.said("/inner-clicked")) == 1, pages.heard
        answer = vendor(c, "ClickPage", {"port": pages.port, "path": "/nowhere", "x": 0.5, "y": 0.5})
        assert answer == {"ok": True, "clicked": 0, "hidden": 0, "small": 0}, answer

        # The same page in a scene that isn't on the stream: never clicked
        # (Twitch lets its player start only where it can be seen).
        c.send("CreateScene", {"sceneName": "Not on stream"}, raw=True)
        made_scene.append("Not on stream")
        c.send("SetCurrentProgramScene", {"sceneName": scene}, raw=True)
        c.send("CreateInput", {"sceneName": "Not on stream", "inputName": "Clip page off stream",
                               "inputKind": "browser_source",
                               "inputSettings": {"url": "http://127.0.0.1:%d/overlay?copy=off" % pages.port,
                                                 "width": 400, "height": 300},
                               "sceneItemEnabled": True}, raw=True)
        made.append("Clip page off stream")
        assert wait_for(lambda: pages.said("/loaded", "/overlay", copy="off"), 45, 0.2), pages.heard
        answer = vendor(c, "ClickPage", {"port": pages.port, "path": "/overlay", "x": 0.75, "y": 0.5})
        assert answer == {"ok": True, "clicked": 1, "hidden": 1, "small": 0}, answer
        assert wait_for(lambda: len(pages.said("/clicked", "/overlay", copy="")) == 2, 10), pages.heard
        # Hidden in the scene that is on the stream (its eye off): not clicked either.
        item = c.send("GetSceneItemId", {"sceneName": scene, "sourceName": "Clip page"}, raw=True)["sceneItemId"]
        c.send("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item, "sceneItemEnabled": False}, raw=True)
        time.sleep(0.5)
        answer = vendor(c, "ClickPage", {"port": pages.port, "path": "/overlay", "x": 0.75, "y": 0.5})
        assert answer == {"ok": True, "clicked": 0, "hidden": 2, "small": 0}, answer
        c.send("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item, "sceneItemEnabled": True}, raw=True)
        time.sleep(0.5)

        # With the player's size: a player half the page across (200 x 300
        # here at its own size) is smaller than Twitch's 400 x 300 - not
        # clicked; the page drawn twice as big, it's 400 x 600 - clicked.
        sized = {"port": pages.port, "path": "/overlay", "x": 0.75, "y": 0.5,
                 "w": 0.5, "h": 1.0, "min_w": 400, "min_h": 300}
        answer = vendor(c, "ClickPage", sized)
        assert answer == {"ok": True, "clicked": 0, "hidden": 1, "small": 1}, answer
        c.send("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item,
                                         "sceneItemTransform": {"scaleX": 2.0, "scaleY": 2.0}}, raw=True)
        time.sleep(0.5)
        answer = vendor(c, "ClickPage", sized)
        assert answer == {"ok": True, "clicked": 1, "hidden": 1, "small": 0}, answer
        assert wait_for(lambda: len(pages.said("/clicked", "/overlay", copy="")) == 3, 10), pages.heard
        assert not pages.said("/clicked", "/overlay", copy="off"), pages.heard

        # Not a spot on a page, not a path, not a port: refused.
        for bad in ({"port": pages.port, "path": "/overlay", "x": 1.5, "y": 0.5},
                    {"port": pages.port, "path": "/overlay", "x": 0.5, "y": -0.1},
                    {"port": pages.port, "path": "overlay", "x": 0.5, "y": 0.5},
                    {"port": pages.port, "path": "/overlay?layout=Chatting", "x": 0.5, "y": 0.5},
                    {"port": pages.port, "path": "/overlay", "x": 0.5, "y": 0.5, "w": 1.5, "h": 1},
                    {"port": pages.port, "path": "/overlay", "x": 0.5, "y": 0.5, "min_w": 400, "min_h": 300},
                    {"port": pages.port, "path": "/overlay", "x": 0.5, "y": 0.5, "w": "half", "h": 1},
                    {"port": 0, "path": "/overlay", "x": 0.5, "y": 0.5},
                    {"port": "8080", "path": "/overlay", "x": 0.5, "y": 0.5},
                    {"path": "/overlay", "x": 0.5, "y": 0.5}, {}):
            answer = vendor(c, "ClickPage", bad)
            assert answer["ok"] is False and answer["error"], (bad, answer)
        time.sleep(0.5)
        assert len(pages.said("/clicked", "/overlay")) == 3 and len(pages.said("/inner-clicked")) == 1
    finally:
        for name in made:
            try:
                c.send("RemoveInput", {"inputName": name}, raw=True)
            except Exception:
                pass
        for name in made_scene:
            try:
                c.send("RemoveScene", {"sceneName": name}, raw=True)
            except Exception:
                pass
        pages.close()


# (OBS's own Linux package closes as its browser takes the click. DireBot
# only clicks on Windows, where test_real_windows.py does this for real.)
@pytest.mark.skipif(not os.environ.get("DIREBOT_OBS_CLICK"),
                    reason="closes OBS's own Linux package (DIREBOT_OBS_CLICK=1 tries it)")
def test_a_click_on_direbots_own_page(obs):
    c = obs.client()
    try:
        info = vendor(c, "GetInfo")
        assert info["features"]["page_click"] is True
        check_page_clicks(c, "Scene", pytest.skip)
    finally:
        c.disconnect()


def test_many_events_and_requests_at_once(obs):
    got = []

    def on_input_name_changed(data):
        got.append(data.input_name)

    events = obsws.EventClient(host="127.0.0.1", port=obs.link["port"],
                               password=obs.link["password"],
                               subs=obsws.Subs.INPUTS, timeout=5)
    events.callback.register(on_input_name_changed)
    clients = [obs.client() for _ in range(4)]
    try:
        time.sleep(0.3)
        name = "Tone"
        for i in range(40):
            new = f"Tone {i}"
            clients[i % 4].set_input_name(name, new)
            name = new
        assert wait_for(lambda: len(got) == 40), len(got)
        assert got == [f"Tone {i}" for i in range(40)]
        clients[0].set_input_name(name, "Tone")
    finally:
        events.disconnect()
        for c in clients:
            c.disconnect()


def test_closing_obs_while_direbot_is_connected(obs):
    # Connected, listening to the meters, and asking for things right up
    # to the moment OBS closes: OBS still closes at once, cleanly.
    c = obs.client()
    events = obsws.EventClient(host="127.0.0.1", port=obs.link["port"],
                               password=obs.link["password"],
                               subs=obsws.Subs.INPUTVOLUMEMETERS |
                               obsws.Subs.SCENES, timeout=5)
    vendor(c, "GetUsage")
    started = time.time()
    code = obs.close()
    assert time.time() - started < 15
    assert code == 0
    log = obs.log()
    assert "[direbot-for-obs] unloaded" in log
    # Its own lines only: nothing it did made OBS complain (OBS makes one
    # or two of these on the way out by itself: obs-websocket's, and on
    # OBS 32 another).
    assert log.count("Tried to call obs_frontend_remove_event_callback") <= 2
    assert "Number of memory leaks: 0" in log
    # The link file goes with OBS.
    assert not os.path.exists(obs.link_path)
    for x in (events, c):
        try:
            x.disconnect()
        except Exception:
            pass
