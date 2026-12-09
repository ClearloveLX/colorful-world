"""`SquareCropDialog`（main.py 里的方形头像裁切框）的交互冒烟测试。

开发机（WSL / CI）通常没装 tkinter，但 `main.py` 的 import 需要它，所以这里在
**子进程**里插入一套极简的 tkinter / cv2 替身再 import main —— 不污染 pytest 进程的
`sys.modules`（同一进程里其他测试模块 import main 时用的仍是真实环境）。

替身只实现"接线"相关接口，因此本测试覆盖的是：
  · 正方框默认居中、拖动/缩放手柄后仍在图内且保持正方形（几何已由 test_avatar_crop 覆盖）
  · 鼠标按下 → 拖动 → 确认 这条主链路真的能跑通，并且**裁出来的就是框住的那块像素**
  · 预览刷新、渲染图层、取消/关闭不会残留定时器
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUB_TKINTER_INIT = '''
"""极简 tkinter 替身：只实现 main.py 用到的接口。"""
import sys
import types

TclError = type("TclError", (Exception,), {})

# 常量
NW, N, NE, W, E, SW, S, SE, CENTER = "nw", "n", "ne", "w", "e", "sw", "s", "se", "center"
LEFT, RIGHT, TOP, BOTTOM, BOTH, X, Y, END = "left", "right", "top", "bottom", "both", "x", "y", "end"
HORIZONTAL, VERTICAL, NORMAL, DISABLED, RAISED, SUNKEN, FLAT = (
    "horizontal", "vertical", "normal", "disabled", "raised", "sunken", "flat")
TkVersion = 8.6
TclVersion = 8.6


class _FakeTk(object):
    def call(self, *a, **kw):
        return ""


class Misc(object):
    def __init__(self, master=None, **kw):
        self.master = master
        self.kw = dict(kw)
        self.bindings = {}
        self.after_jobs = {}
        self._after_seq = 0
        self.destroyed = False
        self.tk = _FakeTk()
        self.name = "widget"

    # --- 布局 / 窗口 ---
    def pack(self, **kw):
        self.pack_info = kw

    def grid(self, **kw):
        self.grid_info = kw
        self.grid_removed = False

    def grid_remove(self):
        self.grid_removed = True

    def grid_forget(self):
        self.grid_removed = True

    def pack_forget(self):
        self.pack_info = None

    def config(self, **kw):
        self.kw.update(kw)

    configure = config

    def bind(self, seq, fn=None):
        self.bindings[seq] = fn

    def unbind(self, seq):
        self.bindings.pop(seq, None)

    def fire(self, seq, event):
        """测试用：把事件直接派发给该控件上注册的处理函数。"""
        handler = self.bindings.get(seq)
        if handler is None:
            raise AssertionError("no binding for %s" % seq)
        return handler(event)

    def title(self, *a, **kw):
        pass

    def transient(self, *a, **kw):
        pass

    def resizable(self, *a, **kw):
        pass

    def protocol(self, *a, **kw):
        pass

    def geometry(self, *a, **kw):
        self.geometry_value = a[0] if a else ""

    def focus_set(self):
        pass

    def focus_force(self):
        pass

    def grab_set(self):
        self.grabbed = True

    def grab_release(self):
        self.grabbed = False

    def update_idletasks(self):
        pass

    def destroy(self):
        self.destroyed = True

    def winfo_exists(self):
        return 0 if self.destroyed else 1

    def winfo_width(self):
        return 800

    def winfo_height(self):
        return 600

    def winfo_rootx(self):
        return 100

    def winfo_rooty(self):
        return 100

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def winfo_reqwidth(self):
        return 900

    def winfo_reqheight(self):
        return 700

    def wait_window(self, *a, **kw):
        return None

    def mainloop(self, *a, **kw):
        return None

    # --- 定时器 ---
    def after(self, ms, fn=None, *args):
        self._after_seq += 1
        self.after_jobs[self._after_seq] = fn
        return self._after_seq

    def after_cancel(self, job):
        self.after_jobs.pop(job, None)

    def run_pending(self):
        """测试用：立刻执行所有挂起的 after 回调。"""
        jobs = list(self.after_jobs.values())
        self.after_jobs.clear()
        for fn in jobs:
            if fn is not None:
                fn()
        return len(jobs)

    def pending_count(self):
        return len(self.after_jobs)


class Widget(Misc):
    def __init__(self, master=None, **kw):
        Misc.__init__(self, master, **kw)
        if master is not None and hasattr(master, "children"):
            master.children.append(self)

    children = property(lambda self: self.__dict__.setdefault("_children", []))


class Tk(Widget):
    pass


class Toplevel(Widget):
    pass


class Frame(Widget):
    pass


class Label(Widget):
    pass


class Button(Widget):
    def invoke(self):
        return (self.kw.get("command") or (lambda: None))()


class Canvas(Widget):
    def __init__(self, master=None, **kw):
        Widget.__init__(self, master, **kw)
        self.items = []

    def create_image(self, *a, **kw):
        self.items.append(("image", a, kw))
        return len(self.items)

    def create_rectangle(self, *a, **kw):
        self.items.append(("rect", a, kw))
        return len(self.items)

    def create_line(self, *a, **kw):
        self.items.append(("line", a, kw))
        return len(self.items)

    def create_text(self, *a, **kw):
        self.items.append(("text", a, kw))
        return len(self.items)

    def delete(self, tag):
        if tag == "all":
            self.items = []
        else:
            self.items = [it for it in self.items if tag not in str(it[2].get("tags", ""))]

    def overlay_items(self):
        return [it for it in self.items if "ov" in str(it[2].get("tags", ""))]


class Text(Widget):
    pass


class Entry(Widget):
    pass


class PhotoImage(object):
    def __init__(self, **kw):
        self.kw = kw
        self.name = "pyimage1"
        self.tk = _FakeTk()

    def paste(self, *a, **kw):
        pass

    def width(self):
        return self.kw.get("width", 0)

    def height(self):
        return self.kw.get("height", 0)

    def __str__(self):
        return self.name


class _Var(object):
    def __init__(self, master=None, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class BooleanVar(_Var):
    pass


class StringVar(_Var):
    pass


class IntVar(_Var):
    pass


class DoubleVar(_Var):
    pass


_SUBMODULES = ("ttk", "filedialog", "messagebox", "simpledialog", "font", "colorchooser")


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    if name in _SUBMODULES:
        # 必须真的去 import 子模块：这里返回替身会把 tkinter.ttk 挡住
        import importlib
        return importlib.import_module("tkinter." + name)
    # 未知控件（Scrollbar / Combobox / LabelFrame ...）一律给个通用替身
    return type(name, (Widget,), {})
'''

STUB_SUBMODULE = '''
from tkinter import Widget


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    return type(name, (Widget,), {})
'''

STUB_DIALOG_MODULE = '''
CALLS = []


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)

    def _stub(*a, **kw):
        CALLS.append((name, [str(x) for x in a]))
        return True

    return _stub
'''

STUB_CV2 = '''
"""极简 cv2 替身：只让 main.py 能 import，并让视频取帧走"读不到帧"的真实分支。"""


class VideoCapture(object):
    def __init__(self, *a, **kw):
        pass

    def get(self, prop):
        return 0.0

    def set(self, prop, value):
        return False

    def read(self):
        return False, None

    def release(self):
        pass


COLOR_BGR2RGB = 4


def cvtColor(frame, code):
    return frame


class _Anything(object):
    def __init__(self, *a, **kw):
        pass

    def __call__(self, *a, **kw):
        return _Anything()

    def __getattr__(self, name):
        return _Anything()


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    return _Anything()
'''

DRIVER = r'''
import base64
import io
import json
import os
import sys
from types import SimpleNamespace

from PIL import Image

import tkinter
from tkinter import messagebox

import main as app

CHECKS = []


def check(name, ok, detail=""):
    CHECKS.append({"name": name, "ok": bool(ok), "detail": str(detail)})


def event(x, y, **kw):
    return SimpleNamespace(x=x, y=y, state=kw.get("state", 0), delta=kw.get("delta", 0),
                           num=kw.get("num", None))


def two_tone(size=400):
    img = Image.new("RGB", (size, size), (255, 0, 0))
    for x in range(size // 2, size):
        for y in range(size):
            img.putpixel((x, y), (0, 0, 255))
    return img


def decode(data):
    return Image.open(io.BytesIO(base64.b64decode(data)))


root = tkinter.Tk()
source = two_tone(400)

# ---------- 默认框 ----------
dlg = app.SquareCropDialog(root, source, title="测试裁切", out_size=64)
check("display_scale_is_identity_for_small_image", dlg.scale == 1.0, dlg.scale)
check("display_size_matches_source", (dlg.disp_w, dlg.disp_h) == (400, 400), (dlg.disp_w, dlg.disp_h))
check("default_box_centered_square", dlg.box == (36, 36, 328), dlg.box)
check("render_draws_overlay_items", len(dlg.canvas.overlay_items()) == 17,
      len(dlg.canvas.overlay_items()))
check("initial_preview_drawn", len(dlg.preview_canvas.items) == 1, dlg.preview_canvas.items)

# ---------- 拖动移动（并夹在图内） ----------
dlg.box = (100, 100, 200)
dlg.canvas.fire("<Button-1>", event(200, 200))
check("press_inside_is_move_mode", dlg._drag and dlg._drag["mode"] == "move", dlg._drag)
dlg.canvas.fire("<B1-Motion>", event(240, 240))
check("move_follows_pointer", dlg.box == (140, 140, 200), dlg.box)
dlg.canvas.fire("<B1-Motion>", event(900, 900))
check("move_is_clamped_inside_image", dlg.box == (200, 200, 200), dlg.box)
dlg.canvas.fire("<ButtonRelease-1>", event(900, 900))
check("release_clears_drag_state", dlg._drag is None, dlg._drag)

# ---------- 拖手柄缩放：锚点不动、保持正方形 ----------
box_before = (100, 100, 200)
dlg.box = box_before
dlg.canvas.fire("<Button-1>", event(box_before[0] + box_before[2], box_before[1] + box_before[2]))
check("press_on_corner_selects_handle", dlg._drag and dlg._drag["mode"] == "se", dlg._drag)
dlg.canvas.fire("<B1-Motion>", event(260, 240))
x, y, size = dlg.box
check("corner_resize_keeps_anchor", (x, y) == (box_before[0], box_before[1]), (x, y))
check("corner_resize_uses_larger_axis", size == 160, (x, y, size))
check("corner_resize_stays_inside", x + size <= 400 and y + size <= 400, (x, y, size))
dlg.canvas.fire("<ButtonRelease-1>", event(260, 240))

# ---------- 滚轮 / 键盘 / 按钮 ----------
size_before = dlg.box[2]
dlg.canvas.fire("<MouseWheel>", event(200, 200, delta=120))
check("wheel_zooms_in", dlg.box[2] > size_before, dlg.box)
dlg.canvas.fire("<Button-4>", event(200, 200, num=4))
dlg.canvas.fire("<Button-5>", event(200, 200, num=5))
check("x11_wheel_events_do_not_crash", True, dlg.box)

dlg.box = (100, 100, 200)
dlg.win.fire("<Right>", event(0, 0))
check("arrow_key_nudges_by_one", dlg.box == (101, 100, 200), dlg.box)
dlg.win.fire("<Left>", event(0, 0, state=1))
check("shift_arrow_nudges_by_ten", dlg.box == (91, 100, 200), dlg.box)

dlg._select_all()
check("select_all_uses_full_short_side", dlg.box == (0, 0, 400), dlg.box)
dlg._reset()
check("reset_returns_to_centered_box", dlg.box == (36, 36, 328), dlg.box)

# ---------- 预览刷新是延时的，松开鼠标立刻刷 ----------
dlg._schedule_preview()
check("preview_is_debounced", dlg.win.pending_count() >= 1, dlg.win.pending_count())
dlg.win.run_pending()
check("debounced_preview_runs", dlg.win.pending_count() == 0, dlg.win.pending_count())

# ---------- 确认：裁出来的必须正是框住的像素 ----------
# 框右半（蓝）→ 头像应该是蓝的
dlg.box = (200, 0, 200)
result = dlg._confirm()
check("confirm_returns_base64", isinstance(dlg.result, str) and len(dlg.result) > 100, type(dlg.result))
avatar = decode(dlg.result)
check("avatar_is_square_jpeg", avatar.format == "JPEG" and avatar.size == (64, 64), avatar.size)
blue = avatar.getpixel((32, 32))
check("avatar_matches_selected_region", blue[2] > 200 and blue[0] < 60, blue)
check("confirm_closes_window", dlg.win.destroyed, dlg.win.destroyed)
check("confirm_leaves_no_timer", dlg.win.pending_count() == 0, dlg.win.pending_count())

# 框左半（红）→ 头像应该是红的，证明方块位置真的被用上了
dlg2 = app.SquareCropDialog(root, source, title="测试裁切2", out_size=64)
dlg2.box = (0, 0, 200)
dlg2._confirm()
red = decode(dlg2.result).getpixel((32, 32))
check("different_box_gives_different_avatar", red[0] > 200 and red[2] < 60, red)

# ---------- 取消 ----------
dlg3 = app.SquareCropDialog(root, source, title="测试裁切3", out_size=64)
dlg3._schedule_preview()
dlg3._cancel()
check("cancel_returns_none", dlg3.result is None, dlg3.result)
check("cancel_closes_window", dlg3.win.destroyed, dlg3.win.destroyed)
check("cancel_leaves_no_timer", dlg3.win.pending_count() == 0, dlg3.win.pending_count())

# ---------- show() 的居中/模态代码路径不炸 ----------
dlg4 = app.SquareCropDialog(root, source, title="测试裁切4", out_size=64)
check("show_without_confirm_returns_none", dlg4.show() is None, dlg4.result)
check("show_centered_window", str(dlg4.win.geometry_value).startswith("+"), dlg4.win.geometry_value)
dlg4._cancel()

# ---------- 小图 / 竖图 ----------
small = app.SquareCropDialog(root, Image.new("RGB", (60, 40), (10, 20, 30)), out_size=64)
check("small_image_box_inside", small.box[2] <= 40 and small.box[0] + small.box[2] <= 60, small.box)
small._select_all()
small._confirm()
check("small_image_still_produces_avatar", decode(small.result).size == (64, 64), True)

tall = app.SquareCropDialog(root, Image.new("RGB", (300, 900), (0, 255, 0)), out_size=64)
check("tall_image_display_fits_height", tall.disp_h <= 620 and tall.disp_w <= 860, (tall.disp_w, tall.disp_h))
check("tall_image_box_inside", tall.box[1] + tall.box[2] <= tall.disp_h, tall.box)

# ---------- load_image_for_avatar ----------
tmp = os.path.join(os.environ["CW_TEST_TMP"], "src.png")
Image.new("RGBA", (80, 80), (255, 0, 0, 0)).save(tmp)
loaded = app.load_image_for_avatar(tmp)
check("loads_transparent_png_as_rgba", loaded.mode == "RGBA" and loaded.size == (80, 80),
      (loaded.mode, loaded.size))

tmp_jpg = os.path.join(os.environ["CW_TEST_TMP"], "src.jpg")
Image.new("RGB", (4000, 3000), (200, 100, 50)).save(tmp_jpg, quality=90)
loaded_jpg = app.load_image_for_avatar(tmp_jpg)
check("jpeg_is_draft_downscaled", loaded_jpg.size == (2000, 1500), loaded_jpg.size)

small_jpg = os.path.join(os.environ["CW_TEST_TMP"], "small.jpg")
Image.new("RGB", (800, 600), (200, 100, 50)).save(small_jpg, quality=90)
check("small_jpeg_is_not_resized", app.load_image_for_avatar(small_jpg).size == (800, 600),
      app.load_image_for_avatar(small_jpg).size)

# 裁剪区域映射必须跟着降采样后的尺寸走：能从降采样图里裁出干净的颜色
dlg5 = app.SquareCropDialog(root, loaded_jpg, title="缩略图裁切", out_size=64)
dlg5._confirm()
check("downscaled_jpeg_still_crops", decode(dlg5.result).size == (64, 64), True)

# ---------- pick_square_avatar 的错误处理 ----------
messagebox.CALLS[:] = []
check("pick_square_avatar_missing_file_returns_none",
      app.ImageClassifierApp.pick_square_avatar(None, root, "不存在的文件.jpg") is None)
check("pick_square_avatar_reports_error",
      any(name == "showerror" for name, _args in messagebox.CALLS), messagebox.CALLS)

# ---------- 从已录入媒体里挑预览图 ----------
import time

PICK_DIR = os.path.join(os.environ["CW_TEST_TMP"], "picker")
os.makedirs(PICK_DIR, exist_ok=True)


def make_pick_files(count=30):
    rows = []
    for i in range(count):
        path = os.path.join(PICK_DIR, "p%02d.png" % i)
        if not os.path.exists(path):
            Image.new("RGB", (120, 80), (30 * (i % 8), 90, 200 - 5 * i)).save(path)
        rows.append({"id": "pick%02d" % i, "file_path": path, "media_kind": "image",
                     "original_file_name": "照片%02d.jpg" % i, "duration_ms": None,
                     "thumbnail_path": None})
    return rows


PICK_ROWS = make_pick_files()


def pick_fetch(media_kind, limit):
    return list(PICK_ROWS[:limit]) if media_kind == "image" else []


def pump_until(widget, predicate, timeout=8.0):
    """测试用：反复执行挂起的 after 回调，直到条件成立（后台线程会往里投递贴图任务）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        widget.run_pending()
        if predicate():
            return True
        time.sleep(0.02)
    widget.run_pending()
    return predicate()


def new_picker(batch_size=6, fetch=None):
    dlg = app.MediaPreviewPickerDialog(root, fetch or pick_fetch, title="选择预览图",
                                       subtitle="测试", batch_size=batch_size)
    loaded = pump_until(dlg.win, lambda: all(t["photo"] for t in dlg._tiles))
    return dlg, loaded


picker, loaded = new_picker()
check("picker_tiles_loaded", loaded, [t["row"] and t["row"]["id"] for t in picker._tiles])
check("picker_batch_size", len({t["row"]["id"] for t in picker._tiles}) == 6,
      len(picker._tiles))
check("picker_starts_without_selection", picker._selected == -1, picker._selected)
check("picker_confirm_disabled_initially", str(picker.ok_btn.kw.get("state")) == "disabled",
      picker.ok_btn.kw.get("state"))

picker._select(2)
check("picker_click_selects", picker._selected == 2, picker._selected)
check("picker_selected_highlighted",
      picker._tiles[2]["canvas"].kw.get("highlightbackground") == "#6799fe",
      picker._tiles[2]["canvas"].kw.get("highlightbackground"))
check("picker_confirm_enabled_after_select", str(picker.ok_btn.kw.get("state")) == "normal",
      picker.ok_btn.kw.get("state"))
first_batch_ids = {t["row"]["id"] for t in picker._tiles}
picker._confirm()
check("picker_confirm_returns_media", picker.result and picker.result["source"] == "media",
      picker.result and picker.result.get("source"))
check("picker_confirm_returns_clicked_row", picker.result["row"]["id"] in first_batch_ids,
      picker.result["row"]["id"])
check("picker_closes_on_confirm", picker.win.destroyed, picker.win.destroyed)

picker2, loaded2 = new_picker()
second_first_ids = {t["row"]["id"] for t in picker2._tiles}
picker2.reload()
loaded3 = pump_until(picker2.win, lambda: all(t["photo"] for t in picker2._tiles))
second_batch_ids = {t["row"]["id"] for t in picker2._tiles}
check("picker_shuffle_loads_again", loaded3, loaded3)
check("picker_shuffle_does_not_repeat", not (second_first_ids & second_batch_ids),
      sorted(second_first_ids & second_batch_ids))
check("picker_shuffle_clears_selection", picker2._selected == -1, picker2._selected)

picker2._choose_local()
check("picker_local_returns_local", picker2.result == {"source": "local"}, picker2.result)

picker3, _ = new_picker()
picker3._cancel()
check("picker_cancel_returns_none", picker3.result is None, picker3.result)
check("picker_cancel_closes", picker3.win.destroyed, picker3.win.destroyed)
check("picker_worker_stops_after_close", picker3._alive is False, picker3._alive)

empty_picker = app.MediaPreviewPickerDialog(root, lambda kind, limit: [], title="空",
                                            batch_size=6)
check("picker_empty_state_has_message", "还没有已录入的媒体" in empty_picker.empty_label.kw.get("text", ""),
      empty_picker.empty_label.kw.get("text"))
check("picker_empty_hides_tiles", all(t["frame"].grid_removed for t in empty_picker._tiles), True)
empty_picker._cancel()

# 媒体行 → 图片 / 缩略图
row_abs = dict(PICK_ROWS[0])
img = app.load_media_preview_image(row_abs)
check("load_media_preview_image_reads_file", img.size == (120, 80), img.size)
thumb = app.load_media_thumbnail_image(row_abs, size=(60, 40))
check("load_media_thumbnail_image_fits", thumb.size[0] <= 60 and thumb.size[1] <= 40, thumb.size)
check("media_kind_of_row_uses_field", app._media_kind_of_row({"media_kind": "video"}) == "video")
check("media_kind_of_row_falls_back_to_extension",
      app._media_kind_of_row({}, "/x/a.MP4") == "video", app._media_kind_of_row({}, "/x/a.MP4"))
check("format_duration_short", app._format_duration_short(95000) == "1:35",
      app._format_duration_short(95000))
check("format_duration_short_empty", app._format_duration_short(None) == "",
      app._format_duration_short(None))

messagebox.CALLS[:] = []
missing_row = {"id": "x", "file_path": os.path.join(PICK_DIR, "缺失.png"), "media_kind": "image"}
try:
    app.load_media_preview_image(missing_row)
    check("load_media_preview_image_missing_raises", False, "no exception")
except FileNotFoundError:
    check("load_media_preview_image_missing_raises", True, "FileNotFoundError")

try:
    app.load_media_preview_image({"id": "a", "file_path": PICK_ROWS[0]["file_path"],
                                  "media_kind": "audio"})
    check("load_media_preview_image_rejects_audio", False, "no exception")
except ValueError as exc:
    check("load_media_preview_image_rejects_audio", "音频" in str(exc), str(exc))

# 视频取帧 / 缩略图失败的路径（替身 cv2 永远读不到帧）
video_row = {"id": "v1", "file_path": PICK_ROWS[0]["file_path"], "media_kind": "video",
             "duration_ms": 95000}
badge_canvas = tkinter.Canvas(root, width=196, height=130)
app.MediaPreviewPickerDialog._draw_video_badge(picker2, badge_canvas, video_row)
check("video_badge_draws", len(badge_canvas.items) == 2, len(badge_canvas.items))
try:
    app.read_video_frame_image(PICK_ROWS[0]["file_path"])
    check("video_frame_read_failure_is_explicit", False, "no exception")
except RuntimeError as exc:
    check("video_frame_read_failure_is_explicit", "视频帧" in str(exc), str(exc))
try:
    app.load_media_thumbnail_image(video_row, size=(60, 40))
    check("video_thumbnail_failure_propagates_to_caller", False, "no exception")
except RuntimeError:
    check("video_thumbnail_failure_propagates_to_caller", True, "RuntimeError")

# ---------- 视频必须裁"系统封面"，不是首帧 ----------
# 媒体文件本身是青色、封面是洋红色：几条颜色断言就能证明用的到底是哪一张
cover_dir = os.path.join(os.environ["CW_TEST_TMP"], "covers")
os.makedirs(cover_dir, exist_ok=True)
video_media_path = os.path.join(PICK_DIR, "video_src.png")
Image.new("RGB", (640, 360), (0, 255, 255)).save(video_media_path)        # 青：视频画面
cover_path = os.path.join(cover_dir, "v1_thumb.jpg")
Image.new("RGB", (480, 270), (255, 0, 255)).save(cover_path, quality=95)  # 洋红：库里封面

video_with_cover = {"id": "vc", "file_path": video_media_path, "media_kind": "video",
                    "duration_ms": 60000, "thumbnail_path": cover_path}
video_without_cover = {"id": "vn", "file_path": video_media_path, "media_kind": "video",
                       "duration_ms": 60000, "thumbnail_path": None}
video_with_dead_cover = dict(video_with_cover, thumbnail_path=os.path.join(cover_dir, "已删除.jpg"))

cover_img = app.load_media_preview_image(video_with_cover)
cover_px = cover_img.getpixel((cover_img.width // 2, cover_img.height // 2))
check("video_preview_uses_stored_cover", cover_px[0] > 200 and cover_px[1] < 60,
      (cover_img.size, cover_px))
check("video_preview_keeps_cover_resolution", cover_img.size == (480, 270), cover_img.size)
check("video_cover_helper_reads_file",
      app.load_media_cover_image(video_with_cover).size == (480, 270), True)
check("video_cover_helper_missing_file_is_none",
      app.load_media_cover_image(video_with_dead_cover) is None, True)
check("video_cover_helper_without_field_is_none",
      app.load_media_cover_image(video_without_cover) is None, True)
try:
    app.load_media_preview_image(video_without_cover)
    check("video_without_cover_falls_back_to_frame", False, "no exception")
except RuntimeError:
    check("video_without_cover_falls_back_to_frame", True, "RuntimeError（回退到取帧）")
# 封面文件丢了也要能回退，而不是报错
try:
    app.load_media_preview_image(video_with_dead_cover)
    check("video_with_dead_cover_falls_back_to_frame", False, "no exception")
except RuntimeError:
    check("video_with_dead_cover_falls_back_to_frame", True, "RuntimeError（回退到取帧）")

# 选择器格子与裁切用图同源：同一行取两次，主色必须一致
tile_img = app.load_media_thumbnail_image(video_with_cover, size=(60, 40))
tile_px = tile_img.getpixel((tile_img.width // 2, tile_img.height // 2))
check("tile_and_crop_come_from_same_image",
      abs(tile_px[0] - cover_px[0]) < 40 and abs(tile_px[2] - cover_px[2]) < 40,
      (tile_px, cover_px))
check("tile_is_downscaled_from_cover", max(tile_img.size) <= 60, tile_img.size)

# 端到端：格子显示封面 → 选中确定 → 裁出来的头像也是封面（洋红），不是视频画面（青）
cover_picker = app.MediaPreviewPickerDialog(
    root, lambda kind, limit: [video_with_cover] if kind == "video" else [],
    title="视频封面", batch_size=1)
pump_until(cover_picker.win, lambda: all(t["photo"] for t in cover_picker._tiles))
cover_picker._select(0)
cover_picker._confirm()
picked_video = cover_picker.result["row"]
cropped = app.SquareCropDialog(root, app.load_media_preview_image(picked_video), out_size=64)
cropped._select_all()
cropped._confirm()
avatar_px = decode(cropped.result).getpixel((32, 32))
check("video_avatar_is_cover_not_frame",
      avatar_px[0] > 200 and avatar_px[1] < 60 and avatar_px[2] > 200, avatar_px)

# 文件不在时：每个格子显示"读取失败"而不是崩掉
missing_rows = [{"id": "m%d" % i, "file_path": os.path.join(PICK_DIR, "缺失%d.png" % i),
                 "media_kind": "image"} for i in range(6)]
def tile_texts(tile):
    return [it[2].get("text") for it in tile["canvas"].items if it[0] == "text"]


broken_picker = app.MediaPreviewPickerDialog(
    root, lambda kind, limit: list(missing_rows) if kind == "image" else [],
    title="缺文件", batch_size=6)
pump_until(broken_picker.win,
           lambda: all("读取失败" in tile_texts(t) for t in broken_picker._tiles))
failed_texts = [text for t in broken_picker._tiles for text in tile_texts(t)]
check("broken_tiles_show_failure", failed_texts.count("读取失败") == 6, failed_texts)
check("broken_picker_still_selectable_after_click", broken_picker._select(1) is None, True)
broken_picker._cancel()

# ---------- 取数函数接到真实 Database 上 ----------
# 选择器的 fetch 是注入的：这里用假 self + 真 Database 跑一遍 _preview_source_fetch，
# 验证"只取该模特/该标签的媒体"这条 SQL 真的成立（不是只验证假函数）。
import backend.data.database as database_module

picker_db = app.Database(db_path=os.path.join(os.environ["CW_TEST_TMP"], "picker_src.db"),
                         background_count_repair=False)
picker_model = picker_db.add_model("取数模特")
picker_tag = picker_db.add_tag("取数标签")
other_model = picker_db.add_model("别的模特")
media_root = os.environ["CW_DATA_ROOT"]
mine_dir = os.path.join(media_root, "good", picker_model)
other_dir = os.path.join(media_root, "good", other_model)
os.makedirs(mine_dir, exist_ok=True)
os.makedirs(other_dir, exist_ok=True)

mine_ids = []
for i in range(3):
    p = os.path.join(mine_dir, "mine%d.png" % i)
    Image.new("RGB", (60, 40), (i * 40, 80, 150)).save(p)
    fid = picker_db.add_file(p, media_kind="image")
    picker_db.add_file_model(fid, picker_model)
    picker_db.add_file_tag(fid, picker_tag)
    mine_ids.append(fid)
other_path = os.path.join(other_dir, "other.png")
Image.new("RGB", (60, 40), (9, 9, 9)).save(other_path)
other_id = picker_db.add_file(other_path, media_kind="image")
picker_db.add_file_model(other_id, other_model)

fake_app = SimpleNamespace(db=picker_db)
fetch_by_model = app.ImageClassifierApp._preview_source_fetch(fake_app, model_id=picker_model)
fetch_by_tag = app.ImageClassifierApp._preview_source_fetch(fake_app, tag_id=picker_tag)
model_rows = fetch_by_model("image", 10)
tag_rows = fetch_by_tag("image", 10)
check("fetch_by_model_returns_only_that_model",
      {r["id"] for r in model_rows} == set(mine_ids), [r["id"] for r in model_rows])
check("fetch_by_tag_returns_only_that_tag",
      {r["id"] for r in tag_rows} == set(mine_ids), [r["id"] for r in tag_rows])
check("fetch_respects_media_kind", fetch_by_model("video", 10) == [], fetch_by_model("video", 10))
check("fetch_rows_store_relative_paths",
      model_rows and not os.path.isabs(model_rows[0]["file_path"]), model_rows[0]["file_path"])
check("resolve_media_row_path_is_absolute",
      os.path.isabs(app.resolve_media_row_path(model_rows[0])),
      app.resolve_media_row_path(model_rows[0]))
check("thumbnail_loads_from_db_row",
      app.load_media_thumbnail_image(model_rows[0], size=(40, 30)).size[0] <= 40, True)
check("preview_image_loads_from_db_row",
      app.load_media_preview_image(model_rows[0]).size == (60, 40),
      app.load_media_preview_image(model_rows[0]).size)

# 端到端：选择器 → 选中一条 → 确定 → 返回的 row 能直接喂给裁切
real_picker = app.MediaPreviewPickerDialog(root, fetch_by_model, title="真实取数", batch_size=3)
pump_until(real_picker.win, lambda: all(t["photo"] for t in real_picker._tiles))
real_picker._select(0)
real_picker._confirm()
picked_row = real_picker.result and real_picker.result.get("row")
check("picker_end_to_end_row_is_from_db", (picked_row or {}).get("id") in mine_ids, picked_row and picked_row.get("id"))
picked_image = app.load_media_preview_image(picked_row)
check("picker_end_to_end_image_croppable", picked_image.size == (60, 40), picked_image.size)

print("RESULT:" + json.dumps(CHECKS, ensure_ascii=False))
'''


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


class SquareCropDialogHeadlessTestCase(unittest.TestCase):
    """在子进程里用假 tkinter 驱动真实的 SquareCropDialog。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        stub_root = os.path.join(cls._tmp.name, "stubs")
        _write(os.path.join(stub_root, "tkinter", "__init__.py"), STUB_TKINTER_INIT)
        for name in ("ttk", "filedialog", "simpledialog"):
            _write(os.path.join(stub_root, "tkinter", name + ".py"), STUB_SUBMODULE)
        _write(os.path.join(stub_root, "tkinter", "messagebox.py"), STUB_DIALOG_MODULE)
        _write(os.path.join(stub_root, "cv2.py"), STUB_CV2)
        driver_path = os.path.join(stub_root, "driver.py")
        _write(driver_path, DRIVER)

        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([stub_root, PROJECT_ROOT])
        env["CW_TEST_TMP"] = stub_root
        # 别碰真实库：子进程里 main.py 只是被 import，但保险起见仍然改掉数据根目录
        env["CW_DATA_ROOT"] = os.path.join(stub_root, "data")
        env["CW_DB_PATH"] = os.path.join(stub_root, "test.db")
        env["PYTHONIOENCODING"] = "utf-8"
        completed = subprocess.run(
            [sys.executable, driver_path],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300,
        )
        cls._stdout = completed.stdout
        cls._stderr = completed.stderr
        cls._checks = []
        for line in completed.stdout.splitlines():
            if line.startswith("RESULT:"):
                cls._checks = json.loads(line[len("RESULT:"):])
        cls._returncode = completed.returncode

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _assert_driver_ran(self):
        if self._returncode != 0 or not self._checks:
            self.fail(
                "驱动脚本没有跑完（returncode=%s）\n--- stdout ---\n%s\n--- stderr ---\n%s"
                % (self._returncode, self._stdout, self._stderr)
            )

    def test_driver_produced_checks(self):
        self._assert_driver_ran()
        self.assertGreater(len(self._checks), 25, self._checks)

    def test_every_check_passed(self):
        self._assert_driver_ran()
        failed = [c for c in self._checks if not c["ok"]]
        self.assertEqual([], failed, "\n".join("%s -> %s" % (c["name"], c["detail"]) for c in failed))

    def test_driver_had_no_stdout_noise(self):
        self._assert_driver_ran()
        # Database 自己会往 stdout 打迁移/备份日志（新库首次打开就会走一次），不算噪声
        noise = [line for line in self._stdout.splitlines()
                 if not line.startswith("RESULT:") and not line.startswith("[database]")]
        self.assertEqual([], noise)


if __name__ == "__main__":
    unittest.main()
