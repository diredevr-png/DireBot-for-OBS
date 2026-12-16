"""
DireBot Move, drawn by OBS's own engine (libobs) with no OBS window: a box
on the left in one scene and on the right in the next has to slide there.
test_real_windows.py runs it in a process of its own, which only it ends:

    python tests/move_in_obs.py <OBS's folder> <direbot-for-obs.dll> <its data folder>
"""

import ctypes as C
import os
import sys
import tempfile
import time

ROOT, MODULE, DATA = (os.path.abspath(p) for p in sys.argv[1:4])
BIN = os.path.join(ROOT, "bin", "64bit")
WIDTH, HEIGHT = 640, 360

os.add_dll_directory(BIN)
# (OBS 31 only looks for an add-on's own needs beside it and on the PATH.)
os.environ["PATH"] = BIN + os.pathsep + os.environ["PATH"]
os.chdir(BIN)
obs = C.CDLL(os.path.join(BIN, "obs.dll"))
P, S, U32, INT, B, F = C.c_void_p, C.c_char_p, C.c_uint32, C.c_int, C.c_bool, C.c_float


def fn(name, result, *args):
    f = getattr(obs, name)
    f.restype, f.argtypes = result, list(args)
    return f


class Video(C.Structure):       # obs_video_info
    _fields_ = [("graphics_module", S), ("fps_num", U32), ("fps_den", U32), ("base_width", U32),
                ("base_height", U32), ("output_width", U32), ("output_height", U32), ("format", INT),
                ("adapter", U32), ("gpu_conversion", B), ("colorspace", INT), ("range", INT), ("scale", INT)]


class Audio(C.Structure):       # obs_audio_info
    _fields_ = [("rate", U32), ("speakers", INT)]


class Frame(C.Structure):       # video_data
    _fields_ = [("data", C.POINTER(C.c_uint8) * 8), ("linesize", U32 * 8), ("timestamp", C.c_uint64)]


class Vec2(C.Structure):
    _fields_ = [("x", F), ("y", F)]


def load(path, data):
    module = P()
    assert fn("obs_open_module", INT, C.POINTER(P), S, S)(C.byref(module), path.encode(), data.encode()) == 0, path
    assert fn("obs_init_module", B, P)(module), path


assert fn("obs_startup", B, S, S, P)(b"en-US", tempfile.mkdtemp().encode(), None)
fn("obs_add_data_path", None, S)(b"../../data/libobs/")
video = Video(b"libobs-d3d11.dll", 30, 1, WIDTH, HEIGHT, WIDTH, HEIGHT, 2, 0, True, 2, 1, 2)
assert fn("obs_reset_video", INT, C.POINTER(Video))(C.byref(video)) == 0
assert fn("obs_reset_audio", B, C.POINTER(Audio))(C.byref(Audio(48000, 2)))
# (OBS 33 keeps its own plugins in core\, each in its own folder.)
image = [p for p in (os.path.join(ROOT, "obs-plugins", "64bit", "image-source.dll"),
                     os.path.join(ROOT, "core", "image-source", "image-source.dll")) if os.path.exists(p)][0]
load(image, os.path.join(ROOT, "data", "obs-plugins", "image-source"))
load(MODULE, DATA)

make = fn("obs_source_create_private", P, S, S, P)
source_of = fn("obs_scene_get_source", P, P)
settings = fn("obs_data_create", P)()
for key, value in ((b"color", 0xffffffff), (b"width", 100), (b"height", 100)):
    fn("obs_data_set_int", None, P, S, C.c_longlong)(settings, key, value)
box = make(b"color_source_v3", b"box", settings)
assert box


def scene(name, x):
    made = fn("obs_scene_create_private", P, S)(name)
    item = fn("obs_scene_add", P, P, P)(made, box)
    fn("obs_sceneitem_set_pos", None, P, C.POINTER(Vec2))(item, C.byref(Vec2(x, 100)))
    return source_of(made)


left, right = scene(b"left", 0), scene(b"right", 500)
move = make(b"direbot_move_transition", b"move", None)
assert move, "no DireBot Move"
fn("obs_transition_set_size", None, P, U32, U32)(move, WIDTH, HEIGHT)
fn("obs_transition_set", None, P, P)(move, left)
fn("obs_set_output_source", None, U32, P)(0, move)

newest = [None]
CALLBACK = C.CFUNCTYPE(None, P, C.POINTER(Frame))


@CALLBACK
def drawn(_, frame):
    line = frame.contents.linesize[0]
    newest[0] = (C.string_at(frame.contents.data[0], line * HEIGHT), line)


fn("obs_add_raw_video_callback", None, P, CALLBACK, P)(None, drawn, None)


def where():
    """The bright box's left and right edges, and how bright it is."""
    picture, line = newest[0]
    row = picture[150 * line:150 * line + WIDTH]
    bright = [x for x, value in enumerate(row) if value > 60]
    return (bright[0], bright[-1], max(row)) if bright else None


until = time.time() + 20
while (newest[0] is None or where() is None) and time.time() < until:
    time.sleep(0.05)
print("before", where())
assert where()[0] < 5 and where()[1] < 110

time_of = fn("obs_transition_get_time", F, P)
assert fn("obs_transition_start", B, P, INT, U32, P)(move, 0, 2000, right)
on_the_way = []
until = time.time() + 3
while time.time() < until:
    t, at = time_of(move), where()
    if 0.3 < t < 0.7:
        on_the_way.append(at)
    time.sleep(0.03)
print("on the way", on_the_way[:3], "...", on_the_way[-3:])
print("after", where())
# One box, full brightness, on its way from left to right - not one box
# fading out where it was and another fading in.
assert len(on_the_way) > 5
for at in on_the_way:
    assert at and at[1] - at[0] < 110 and at[2] > 200, at
    assert 20 < at[0] < 480, at
assert on_the_way[-1][0] - on_the_way[0][0] > 50
assert 495 <= where()[0] <= 505 and where()[2] > 200
print("DireBot Move slides")
sys.stdout.flush()
os._exit(0)     # (nothing here is OBS's window: no tidy way to take it all down)
