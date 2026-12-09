import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import os
import shutil
import zipfile
import tempfile
import base64
import io
import random
import re
import queue
import threading
from PIL import Image, ImageOps, ImageTk, ImageDraw
import cv2
from pathlib import Path
from datetime import datetime
import ctypes
import subprocess
import functools
from collections import OrderedDict

from backend.data.database import Database, compute_md5, get_data_root, resolve_abs
from backend.services.avatar_crop import (
    DEFAULT_AVATAR_SIZE,
    HANDLE_DRAW_SIZE,
    box_to_source,
    centered_square,
    encode_square_base64,
    fit_display_size,
    hit_test,
    select_all_square,
    update_drag,
    zoom_square,
)
from backend.services.file_manager import FileManager
from backend.services.file_order import natural_order_cmp, sorted_paths_by_name
from backend.services.library_layout import resolve_good_subfolder
from backend.services.preview_candidates import BATCH_SIZE, CandidatePool
from backend.services import tag_ui
from backend.services.media_detector import (
    MEDIA_KIND_AUDIO,
    MEDIA_KIND_IMAGE,
    MEDIA_KIND_UNKNOWN,
    MEDIA_KIND_VIDEO,
    detect_media_file,
)

# 数据根目录统一解析（CW_DATA_ROOT → L:\data → 项目 data），来自 backend.data.database
def _win_logical_cmp(a, b):
    try:
        return ctypes.windll.Shlwapi.StrCmpLogicalW(str(a), str(b))
    except Exception:
        return (a > b) - (a < b)


def natural_cmp():
    """资源管理器式自然序比较器（2.jpg 在 10.jpg 前面）。

    顺序规则集中在 backend/services/file_order.py：普通处理的列表、视频预览列表、
    批量导入都调它，避免"看到的顺序"和"导入的顺序"各写一份又走散。
    """
    return natural_order_cmp(_win_logical_cmp)


def _sorted_by_name(paths):
    """按文件名自然序排路径（见 file_order.sorted_paths_by_name）。"""
    return sorted_paths_by_name(paths, natural_cmp())


def scan_media_paths(root_folder, extensions, recursive=False):
    """扫描文件夹里的媒体文件，返回**按文件名自然序**排好的绝对路径列表。

    顺序就是普通处理列表的加载顺序（自然序，2.jpg 在 10.jpg 前面）。批量导入按这个
    顺序逐个入库，文件 ID 与序号子文件夹才会跟用户在列表里看到的顺序一致。
    不递归时 `os.listdir` 只给文件名；递归时 `os.walk` 给完整路径，两者都再排一次 ——
    Windows 的目录序接近自然序但不保证，跨平台更不一致。
    """
    allowed = {str(e).lower() for e in extensions}
    found = []
    try:
        if recursive:
            for root_dir, _dirs, names in os.walk(root_folder):
                for name in names:
                    path = os.path.join(root_dir, name)
                    if os.path.splitext(name)[1].lower() in allowed:
                        found.append(path)
        else:
            for name in os.listdir(root_folder):
                path = os.path.join(root_folder, name)
                if os.path.isfile(path) and os.path.splitext(name)[1].lower() in allowed:
                    found.append(path)
    except OSError:
        pass  # 目录不存在/不可读：返回已经扫到的部分（调用方会自己判空）
    return _sorted_by_name(found)


def _apply_exif_orientation(img):
    """应用 EXIF Orientation 标签，返回方向正确且与文件句柄无关的新图片。

    PIL 的 Image.open 默认忽略 EXIF Orientation（手机/相机竖拍照片通常为 6，
    需要顺时针转 90° 才正立），直接显示会横躺 90°——这就是"部分图片向左转 90°"的根源：
    只有带 Orientation 标签的照片受影响，截图/PNG/无标签图不受影响。
    这里统一用 ImageOps.exif_transpose 转正；无标签时返回拷贝，避免依赖已关闭的文件句柄。
    """
    out = ImageOps.exif_transpose(img)
    return out.copy() if out is img else out


def build_video_preview_images(frame_img, display_size=(170, 110), full_max_width=1024):
    """Prepare both UI-sized preview and save-sized preview from a frame."""
    full_img = frame_img.copy() if hasattr(frame_img, "copy") else frame_img
    if full_img.mode not in ("RGB", "RGBA"):
        full_img = full_img.convert("RGB")
    if full_img.width > full_max_width:
        scale = full_max_width / float(full_img.width)
        resized_w = max(1, int(full_img.width * scale))
        resized_h = max(1, int(full_img.height * scale))
        full_img = full_img.resize((resized_w, resized_h), Image.Resampling.LANCZOS)
    display_img = full_img.copy()
    display_img.thumbnail(display_size, Image.Resampling.LANCZOS)
    return display_img, full_img


def build_video_preview_cache_key(path, start_pct, end_pct, count, mode):
    try:
        mtime = os.path.getmtime(path) if path and os.path.exists(path) else None
    except Exception:
        mtime = None
    return (
        os.path.abspath(path) if path else "",
        mtime,
        int(start_pct),
        int(end_pct),
        int(count),
        str(mode or "").strip(),
    )


class VideoPreviewCache:
    def __init__(self, max_entries=8):
        self.max_entries = max(1, int(max_entries))
        self._store = OrderedDict()

    def get(self, key):
        if key not in self._store:
            return None
        value = self._store.pop(key)
        self._store[key] = value
        return value

    def set(self, key, value):
        if key in self._store:
            self._store.pop(key)
        self._store[key] = value
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def clear(self):
        self._store.clear()


def get_video_processor_toolbar_layout():
    """将视频工具栏拆成两行，避免在窄窗口或高 DPI 下挤掉操作按钮。"""
    return (
        ("refresh", "range", "start", "end", "count", "mode"),
        ("save", "stop", "auto_host", "status"),
    )


# ========== 头像裁切（"设置预览图"） ==========
# 几何计算全部在 backend/services/avatar_crop.py（纯函数、有单元测试），
# 这里只负责画布交互；两套坐标（显示 / 原图）的换算只有 box_to_source() 一个入口。

AVATAR_DIALOG_MAX_DISPLAY = (860, 620)   # 裁切画布上限，屏幕小会自动再收
AVATAR_PREVIEW_SIZE = 168                # 右侧"头像预览"方框边长
# JPEG 解码降采样上限。PIL 的 draft() 只能按 1/2、1/4、1/8 降，且要求**两个方向**
# 都至少是请求尺寸的 2 倍才会真的降：1500 正好让 4000×3000 的手机照片降到 2000×1500
# （解码量和内存都降到 1/4），而 512 的头像仍有约 4 倍超采样，够清晰。
AVATAR_LOAD_MAX_SIDE = 1500


def load_image_for_avatar(path, max_side=AVATAR_LOAD_MAX_SIDE):
    """读取用于裁头像的图片：EXIF 转正 + 模式归一 + 大图解码降采样。

    `Image.draft()` 让 JPEG 在解码阶段就按 1/2、1/4、1/8 降采样：手机照片动辄
    4000×3000，整张 load 又慢又占内存，而头像最终只存 512×512。
    draft 必须在真正解码前调用（这里由 _apply_exif_orientation 触发解码），
    非 JPEG（PNG/GIF/WebP）会走原分辨率，反正它们通常也不大。
    """
    with Image.open(path) as img:
        try:
            if (img.format or "").upper() in ("JPEG", "MPO"):
                img.draft("RGB", (int(max_side), int(max_side)))
        except Exception:
            pass
        out = _apply_exif_orientation(img)
    if out.mode in ("P", "LA"):
        # P 模式直接 LANCZOS 缩放会把调色板当索引值插值，先转 RGBA
        out = out.convert("RGBA")
    elif out.mode not in ("RGB", "RGBA", "L"):
        out = out.convert("RGB")
    return out


class SquareCropDialog:
    """正方形头像裁切对话框：选好图片后拖一个正方框圈住要当头像的部分。

    交互（全部只动显示坐标，确认时一次性换算到原图）：
      · 框内拖动 = 移动；8 个手柄拖动 = 等比缩放，永远保持正方形且不越出图片
      · 滚轮 / +- = 以框中心缩放；方向键微调（按住 Shift 走 10px）；双击 = 最大正方形
      · 回车 = 确认并返回 base64，Esc / 关窗 = 取消返回 None

    结果直接是 base64 JPEG 字符串 —— `Database.update_model_preview()` /
    `update_tag_preview()` 接受"非文件路径"的原样入库，Web 端 `_to_data_url()`
    再补 `data:image/jpeg;base64,` 前缀，所以这里必须是 JPEG。
    """

    _HANDLE_CURSORS = {
        "nw": "size_nw_se", "se": "size_nw_se",
        "ne": "size_ne_sw", "sw": "size_ne_sw",
        "n": "size_ns", "s": "size_ns",
        "w": "size_we", "e": "size_we",
        "move": "fleur",
    }

    def __init__(self, parent, image, title="裁切头像", out_size=DEFAULT_AVATAR_SIZE,
                 info_text=None):
        self.parent = parent
        self.image = image
        self.title = title
        self.out_size = int(out_size)
        self.info_text = info_text or f"拖动方框选择头像区域，确认后自动裁成 {self.out_size}×{self.out_size}"
        self.result = None
        self.box = (0, 0, 1)
        self._drag = None
        self._preview_after_id = None
        self._cursor = None
        self.src_w, self.src_h = image.size
        self._build_ui()
        self.box = centered_square(self.disp_w, self.disp_h)
        self._render()
        self._update_preview()

    # ---------- 窗口搭建 ----------

    def _build_ui(self):
        max_w, max_h = AVATAR_DIALOG_MAX_DISPLAY
        try:
            screen_w = self.parent.winfo_screenwidth()
            screen_h = self.parent.winfo_screenheight()
            max_w = max(360, min(max_w, screen_w - 300))
            max_h = max(300, min(max_h, screen_h - 260))
        except Exception:
            pass
        self.scale, self.disp_w, self.disp_h = fit_display_size(self.src_w, self.src_h, max_w, max_h)
        self.display_image = self.image.resize((self.disp_w, self.disp_h), Image.Resampling.LANCZOS)

        win = tk.Toplevel(self.parent)
        self.win = win
        win.title(self.title)
        win.transient(self.parent)
        win.resizable(False, False)

        body = ttk.Frame(win)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 2))

        left = ttk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(left, width=self.disp_w, height=self.disp_h,
                                highlightthickness=1, highlightbackground="#3a3f4b",
                                cursor="crosshair")
        self.canvas.pack()
        self.photo = ImageTk.PhotoImage(self.display_image)
        self.canvas.create_image(0, 0, anchor=tk.NW, image=self.photo)

        side = ttk.Frame(body)
        side.pack(side=tk.LEFT, fill=tk.Y, padx=(12, 0))
        ttk.Label(side, text="头像预览").pack(anchor=tk.W)
        self.preview_canvas = tk.Canvas(side, width=AVATAR_PREVIEW_SIZE, height=AVATAR_PREVIEW_SIZE,
                                        bg="white", highlightthickness=1,
                                        highlightbackground="#c9ced8")
        self.preview_canvas.pack(pady=(4, 6))
        self.preview_photo = None
        ttk.Label(side, text=f"输出 {self.out_size}×{self.out_size} JPEG",
                  foreground="#666").pack(anchor=tk.W)
        self.size_label = ttk.Label(side, text="", foreground="#666", justify=tk.LEFT)
        self.size_label.pack(anchor=tk.W, pady=(8, 0))
        ttk.Label(side, text=self.info_text, foreground="#666", wraplength=190,
                  justify=tk.LEFT).pack(anchor=tk.W, pady=(8, 0))

        bar = ttk.Frame(win)
        bar.pack(fill=tk.X, padx=10, pady=(6, 10))
        ttk.Label(bar, text="拖动移动 · 拖角/边缩放 · 滚轮缩放 · 方向键微调 · 回车确定",
                  foreground="#888").pack(side=tk.LEFT)
        ttk.Button(bar, text="取消", command=self._cancel).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(bar, text="确定", command=self._confirm).pack(side=tk.RIGHT)
        ttk.Button(bar, text="最大", command=self._select_all).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(bar, text="重置", command=self._reset).pack(side=tk.RIGHT, padx=(6, 0))

        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Double-Button-1>", lambda e: self._select_all())
        # Windows 用 <MouseWheel>，X11 用 Button-4/5；两个都绑，哪个平台都不会失灵
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", self._on_wheel)
        self.canvas.bind("<Button-5>", self._on_wheel)

        win.bind("<Return>", lambda e: self._confirm())
        win.bind("<KP_Enter>", lambda e: self._confirm())
        win.bind("<Escape>", lambda e: self._cancel())
        # 键盘绑两处：焦点在画布上时 widget 级绑定先生效，焦点跑到按钮上时靠 toplevel 级兜底
        for seq, handler in (
            ("<Left>", lambda e: self._nudge(-1, 0, e)),
            ("<Right>", lambda e: self._nudge(1, 0, e)),
            ("<Up>", lambda e: self._nudge(0, -1, e)),
            ("<Down>", lambda e: self._nudge(0, 1, e)),
            ("<a>", lambda e: self._select_all()),
            ("<A>", lambda e: self._select_all()),
            ("<plus>", lambda e: self._zoom(1.12)),
            ("<equal>", lambda e: self._zoom(1.12)),
            ("<KP_Add>", lambda e: self._zoom(1.12)),
            ("<minus>", lambda e: self._zoom(1 / 1.12)),
            ("<KP_Subtract>", lambda e: self._zoom(1 / 1.12)),
        ):
            win.bind(seq, handler)
            self.canvas.bind(seq, handler)
        win.protocol("WM_DELETE_WINDOW", self._cancel)

    # ---------- 绘制 ----------

    def _handle_points(self):
        x, y, size = self.box
        right = x + size
        bottom = y + size
        mid_x = x + size / 2.0
        mid_y = y + size / 2.0
        return ((x, y), (mid_x, y), (right, y), (right, mid_y),
                (right, bottom), (mid_x, bottom), (x, bottom), (x, mid_y))

    def _render(self):
        canvas = self.canvas
        canvas.delete("ov")
        x, y, size = self.box
        right = x + size
        bottom = y + size
        # 框外压暗（Tk 画布没有 alpha，用 stipple 点阵模拟半透明遮罩）
        dim = {"fill": "#0b0f18", "stipple": "gray50", "outline": "", "tags": "ov"}
        canvas.create_rectangle(0, 0, self.disp_w, y, **dim)
        canvas.create_rectangle(0, bottom, self.disp_w, self.disp_h, **dim)
        canvas.create_rectangle(0, y, x, bottom, **dim)
        canvas.create_rectangle(right, y, self.disp_w, bottom, **dim)
        # 三分构图线
        for i in (1, 2):
            offset = size * i / 3.0
            canvas.create_line(x + offset, y, x + offset, bottom, fill="#ffffff", dash=(3, 3), tags="ov")
            canvas.create_line(x, y + offset, right, y + offset, fill="#ffffff", dash=(3, 3), tags="ov")
        canvas.create_rectangle(x, y, right, bottom, outline="#6799fe", width=2, tags="ov")
        half = HANDLE_DRAW_SIZE / 2.0
        for hx, hy in self._handle_points():
            canvas.create_rectangle(hx - half, hy - half, hx + half, hy + half,
                                    fill="#6799fe", outline="#ffffff", width=1, tags="ov")
        self._refresh_size_label()

    def _refresh_size_label(self):
        src_x, src_y, src_size = box_to_source(self.box, self.scale, self.src_w, self.src_h)
        lines = [
            f"图片 {self.src_w}×{self.src_h}",
            f"裁切 {src_size}×{src_size}",
            f"左上角 ({src_x}, {src_y})",
        ]
        # 视频封面通常只有 480~1280 长边，框到最小可用区域时会小于输出边长，提前说清楚
        if min(self.src_w, self.src_h) < self.out_size:
            lines.append(f"⚠ 源图不足 {self.out_size}×{self.out_size}，头像会被放大")
        self.size_label.config(text="\n".join(lines))

    def _update_preview(self):
        self._preview_after_id = None
        try:
            if not self.win.winfo_exists():
                return
        except Exception:
            return
        x, y, size = (int(v) for v in self.box)
        size = max(1, min(size, self.disp_w - x, self.disp_h - y))
        crop = self.display_image.crop((x, y, x + size, y + size))
        crop = crop.resize((AVATAR_PREVIEW_SIZE, AVATAR_PREVIEW_SIZE), Image.Resampling.LANCZOS)
        self.preview_photo = ImageTk.PhotoImage(crop)
        self.preview_canvas.delete("all")
        self.preview_canvas.create_image(AVATAR_PREVIEW_SIZE // 2, AVATAR_PREVIEW_SIZE // 2,
                                         image=self.preview_photo, anchor=tk.CENTER)

    def _schedule_preview(self, immediate=False):
        """拖动时每一帧都重算预览太浪费，压到 90ms 一次；松开鼠标立刻刷新。"""
        if self._preview_after_id is not None:
            try:
                self.win.after_cancel(self._preview_after_id)
            except Exception:
                pass
            self._preview_after_id = None
        if immediate:
            self._update_preview()
        else:
            self._preview_after_id = self.win.after(90, self._update_preview)

    def _apply_box(self, new_box, immediate=False):
        if tuple(new_box) == tuple(self.box):
            return
        self.box = tuple(new_box)
        self._render()
        self._schedule_preview(immediate=immediate)

    # ---------- 鼠标 / 键盘 ----------

    def _on_press(self, event):
        mode = hit_test(self.box, event.x, event.y)
        if mode is None:
            return
        # 记下按下那一刻的框和鼠标位置：拖动全程以它为基准，回到原点就精确回原位
        self._drag = {"mode": mode, "start": (event.x, event.y), "box": self.box}

    def _on_motion(self, event):
        if not self._drag:
            return
        self._apply_box(update_drag(self._drag["box"], self._drag["mode"], self._drag["start"],
                                    (event.x, event.y), self.disp_w, self.disp_h))

    def _on_release(self, event):
        if not self._drag:
            return
        self._drag = None
        self._schedule_preview(immediate=True)

    def _on_hover(self, event):
        cursor = self._HANDLE_CURSORS.get(hit_test(self.box, event.x, event.y), "crosshair")
        if cursor != self._cursor:
            self._cursor = cursor
            try:
                self.canvas.config(cursor=cursor)
            except Exception:
                pass

    def _on_wheel(self, event):
        num = getattr(event, "num", None)
        delta = getattr(event, "delta", 0) or 0
        if num == 4:
            up = True
        elif num == 5:
            up = False
        elif delta:
            up = delta > 0
        else:
            return "break"
        self._zoom(1.12 if up else 1 / 1.12)
        return "break"

    def _nudge(self, dx, dy, event=None):
        step = 10 if (event is not None and (getattr(event, "state", 0) & 0x0001)) else 1
        self._apply_box(update_drag(self.box, "move", (0, 0), (dx * step, dy * step),
                                    self.disp_w, self.disp_h))
        return "break"

    def _zoom(self, factor):
        self._drag = None
        self._apply_box(zoom_square(self.box, factor, self.disp_w, self.disp_h))
        return "break"

    def _reset(self):
        self._drag = None  # 双击会同时触发 <Button-1> 和 <Double-Button-1>，别让半截拖动活下来
        self._apply_box(centered_square(self.disp_w, self.disp_h), immediate=True)
        return "break"

    def _select_all(self):
        self._drag = None
        self._apply_box(select_all_square(self.disp_w, self.disp_h), immediate=True)
        return "break"

    # ---------- 收尾 ----------

    def _confirm(self):
        try:
            source_box = box_to_source(self.box, self.scale, self.src_w, self.src_h)
            self.result = encode_square_base64(self.image, source_box, out_size=self.out_size)
        except Exception as exc:
            messagebox.showerror("裁切失败", f"无法生成头像：{exc}", parent=self.win)
            return "break"
        self._close()
        return "break"

    def _cancel(self):
        self.result = None
        self._close()
        return "break"

    def _close(self):
        if self._preview_after_id is not None:
            try:
                self.win.after_cancel(self._preview_after_id)
            except Exception:
                pass
            self._preview_after_id = None
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass

    def _center_on_parent(self):
        try:
            self.win.update_idletasks()
            width = self.win.winfo_reqwidth()
            height = self.win.winfo_reqheight()
            screen_w = self.win.winfo_screenwidth()
            screen_h = self.win.winfo_screenheight()
            parent_w = self.parent.winfo_width()
            parent_h = self.parent.winfo_height()
            if parent_w <= 1 or parent_h <= 1:
                x = (screen_w - width) // 2
                y = (screen_h - height) // 2
            else:
                x = self.parent.winfo_rootx() + (parent_w - width) // 2
                y = self.parent.winfo_rooty() + (parent_h - height) // 2
            x = max(0, min(x, screen_w - width))
            y = max(0, min(y, screen_h - height))
            self.win.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def show(self):
        """模态显示；返回 base64 头像字符串，用户取消返回 None。"""
        self._center_on_parent()
        try:
            self.win.grab_set()
        except Exception:
            pass
        self.canvas.focus_set()
        try:
            self.win.focus_force()
        except Exception:
            pass
        try:
            self.win.wait_window()
        except Exception:
            pass
        return self.result


# ========== 从已录入媒体里挑预览图 ==========
# 大头像往往就在库里已有的图片/视频里，没必要先去文件管理器翻。
# 取数逻辑在 backend/services/preview_candidates.py（纯函数、有单测），这里只做网格与线程。

PICKER_TILE_W = 196          # 单个候选格子宽（画布）
PICKER_TILE_H = 130          # 单个候选格子高
PICKER_COLUMNS = 5           # 每行 5 个
PICKER_THUMB_MAX_SIDE = 480  # 生成缩略图时的解码上限（只要 196×130，不必读原图）
PICKER_VIDEO_FRAME_RATIO = 0.10  # 视频取帧位置：片头常有黑场，取 10% 处


def _format_duration_short(duration_ms):
    """毫秒 → "m:ss"，用于候选格子上的时长角标。"""
    try:
        total = int(float(duration_ms or 0) // 1000)
    except Exception:
        return ""
    if total <= 0:
        return ""
    return f"{total // 60}:{total % 60:02d}"


def _media_kind_of_row(row, path=None):
    """行里的 media_kind 优先；为空时按扩展名兜底（老数据可能没识别）。"""
    kind = str((row or {}).get("media_kind") or "").strip().lower()
    if kind in (MEDIA_KIND_IMAGE, MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO):
        return kind
    ext = os.path.splitext(str(path or (row or {}).get("file_path") or ""))[1].lower()
    if ext in ImageClassifierApp.VIDEO_EXTENSIONS:
        return MEDIA_KIND_VIDEO
    if ext in ImageClassifierApp.AUDIO_EXTENSIONS:
        return MEDIA_KIND_AUDIO
    if ext in ImageClassifierApp.IMAGE_EXTENSIONS:
        return MEDIA_KIND_IMAGE
    return MEDIA_KIND_UNKNOWN


def read_video_frame_image(path, ratio=PICKER_VIDEO_FRAME_RATIO):
    """读视频的一帧为 PIL 图片：默认取 10% 处（片头常是黑场/台标），失败回退首帧。"""
    cap = cv2.VideoCapture(path)
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 1 and ratio > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, min(total - 1, int(total * ratio))))
        ok, frame = cap.read()
        if (not ok or frame is None) and total > 1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError("无法读取视频帧")
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    finally:
        try:
            cap.release()
        except Exception:
            pass


def resolve_media_row_path(row):
    """取出行里的真实文件路径：查询出口给的是 data/ 相对路径，这里统一转绝对路径。"""
    raw = str((row or {}).get("file_path") or "")
    if not raw:
        return ""
    try:
        # resolve_abs 对越界路径返回 None，此时保留原值让调用方明确报"文件不存在"
        return resolve_abs(raw) or raw
    except Exception:
        return raw


def load_media_cover_image(row, max_side=None):
    """读库里已生成的封面图（视频的"系统封面"，也就是卡片/网格上显示的那张）。

    没有封面字段、封面文件被删、或者根本不是图片 → 返回 None，由调用方回退。
    """
    thumb_path = str((row or {}).get("thumbnail_path") or "")
    if not thumb_path:
        return None
    try:
        thumb_path = resolve_abs(thumb_path) or ""
    except Exception:
        return None
    if not thumb_path or not os.path.isfile(thumb_path):
        return None
    try:
        with Image.open(thumb_path) as handle:
            image = _apply_exif_orientation(handle)
    except Exception:
        return None
    if max_side and max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return image


def load_media_preview_image(row, max_side=AVATAR_LOAD_MAX_SIDE, prefer_cover=True):
    """把一条媒体记录变成能进裁切框的 PIL 图片。

    **视频优先用库里已生成的封面图**（`thumbnail_path`，即选择器格子里显示的那张）：
    裁切框里看到的必须和用户刚点的那张是同一张图，否则就是"看着是这张、裁出来是另一张"。
    只有没有封面（老数据 / 封面文件丢了）才回退到取一帧——片头常见黑场，所以取 10% 处。

    图片没有"封面"概念，直接用原图（JPEG 走 draft 降采样）；音频明确报错（没有可用画面）。
    """
    path = resolve_media_row_path(row)
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(path or "(空路径)")
    kind = _media_kind_of_row(row, path)
    if kind == MEDIA_KIND_AUDIO:
        raise ValueError("音频文件没有可用画面")
    if kind == MEDIA_KIND_VIDEO:
        if prefer_cover:
            cover = load_media_cover_image(row, max_side=max_side)
            if cover is not None:
                return cover
        return read_video_frame_image(path)
    return load_image_for_avatar(path, max_side=max_side)


def load_media_thumbnail_image(row, size=(PICKER_TILE_W - 8, PICKER_TILE_H - 8),
                               max_side=PICKER_THUMB_MAX_SIDE):
    """候选格子用的小图。

    与裁切用图**同源**（都走 `load_media_preview_image`，只是再缩到格子大小），
    这样"格子里看到哪张"和"点确定后裁哪张"在结构上就不可能不一致。
    """
    image = load_media_preview_image(row, max_side=max_side)
    image.thumbnail(size, Image.Resampling.LANCZOS)
    return image


class MediaPreviewPickerDialog:
    """从"本模特 / 本标签的已录入媒体"里挑一张当预览图。

    一次随机展示 10 条（图片 + 视频混合），「换一批」再取 10 条且尽量不与之前重复；
    单击选中，双击直接确定。选中后由调用方接着弹正方框裁切。

    `fetch(media_kind, limit)` 由调用方注入（走 Database.query_files_with_filters），
    所以这个类不关心"模特还是标签"，也不碰数据库。

    show() 返回值：
      · {"source": "media", "row": <file 行>} —— 选中了某条已录入媒体
      · {"source": "local"}                   —— 用户点了"从本地选择图片…"
      · None                                  —— 取消
    """

    def __init__(self, parent, fetch, title="选择预览图", subtitle="", batch_size=BATCH_SIZE,
                 allow_local=True, empty_hint=None):
        self.parent = parent
        self.fetch = fetch
        self.title = title
        self.subtitle = subtitle
        self.batch_size = max(1, int(batch_size))
        self.allow_local = allow_local
        self.empty_hint = empty_hint or "这里还没有已录入的媒体。可以点右上角「从本地选择图片…」"
        self.pool = CandidatePool(fetch, batch_size=self.batch_size)
        self.result = None
        self._token = 0
        self._alive = True
        self._selected = -1
        self._tiles = []
        self._batch = []
        self._build_ui()
        self.reload()

    # ---------- 窗口搭建 ----------

    def _build_ui(self):
        win = tk.Toplevel(self.parent)
        self.win = win
        win.title(self.title)
        win.transient(self.parent)
        win.resizable(False, False)

        header = ttk.Frame(win)
        header.pack(fill=tk.X, padx=12, pady=(10, 2))
        ttk.Label(header, text=self.title, font=("Arial", 10, "bold")).pack(side=tk.LEFT)
        ttk.Button(header, text="换一批", command=self.reload).pack(side=tk.RIGHT)
        if self.allow_local:
            ttk.Button(header, text="从本地选择图片…",
                       command=self._choose_local).pack(side=tk.RIGHT, padx=(0, 6))
        if self.subtitle:
            ttk.Label(win, text=self.subtitle, foreground="#666").pack(anchor=tk.W, padx=12)

        self.grid_frame = ttk.Frame(win)
        self.grid_frame.pack(padx=12, pady=(6, 2))
        for index in range(self.batch_size):
            row, col = divmod(index, PICKER_COLUMNS)
            tile = self._make_tile(self.grid_frame, index)
            tile["frame"].grid(row=row, column=col, padx=5, pady=5)
            self._tiles.append(tile)
        self.empty_label = ttk.Label(self.grid_frame, text="", foreground="#888",
                                     justify=tk.CENTER, wraplength=560)

        self.status_label = ttk.Label(win, text="", foreground="#666")
        self.status_label.pack(anchor=tk.W, padx=14)

        bar = ttk.Frame(win)
        bar.pack(fill=tk.X, padx=12, pady=(6, 12))
        ttk.Label(bar, text="单击选中 · 双击直接使用", foreground="#888").pack(side=tk.LEFT)
        ttk.Button(bar, text="取消", command=self._cancel).pack(side=tk.RIGHT, padx=(6, 0))
        self.ok_btn = ttk.Button(bar, text="确定", command=self._confirm, state=tk.DISABLED)
        self.ok_btn.pack(side=tk.RIGHT)

        win.bind("<Escape>", lambda e: self._cancel())
        win.bind("<Return>", lambda e: self._confirm())
        win.bind("<KP_Enter>", lambda e: self._confirm())
        win.protocol("WM_DELETE_WINDOW", self._cancel)

    def _make_tile(self, parent, index):
        frame = ttk.Frame(parent)
        canvas = tk.Canvas(frame, width=PICKER_TILE_W, height=PICKER_TILE_H, bg="white",
                           highlightthickness=3, highlightbackground="#c9ced8", cursor="hand2")
        canvas.pack()
        label = ttk.Label(frame, text="", width=26, anchor=tk.CENTER, foreground="#555")
        label.pack(pady=(2, 0))
        canvas.bind("<Button-1>", lambda e, i=index: self._select(i))
        canvas.bind("<Double-Button-1>", lambda e, i=index: self._confirm(i))
        return {"frame": frame, "canvas": canvas, "label": label, "photo": None, "row": None}

    # ---------- 取数 / 渲染 ----------

    def _display_name(self, row):
        name = str((row or {}).get("original_file_name") or (row or {}).get("file_name") or "")
        if len(name) > 26:
            name = name[:12] + "…" + name[-11:]
        return name or "(未命名)"

    def _show_empty(self, message=None):
        for tile in self._tiles:
            tile["frame"].grid_remove()
        self.empty_label.config(text=message or self.empty_hint)
        self.empty_label.grid(row=0, column=0, columnspan=PICKER_COLUMNS, pady=40)

    def reload(self):
        """换一批：重新取池并刷新 10 个格子。"""
        self._token += 1
        token = self._token
        self._selected = -1
        self._batch = []
        self.ok_btn.config(state=tk.DISABLED)
        self.status_label.config(text="正在随机读取…")
        for tile in self._tiles:
            tile["row"] = None
            tile["photo"] = None
            tile["label"].config(text="")
            tile["canvas"].delete("all")
            tile["canvas"].config(highlightbackground="#c9ced8")

        try:
            rows = self.pool.next_batch()
        except Exception as exc:
            rows = []
            self.status_label.config(text=f"读取失败：{exc}")
        self._batch = rows
        if not rows:
            self.empty_label.grid_remove()
            self._show_empty()
            self.status_label.config(text="没有可用的候选")
            return

        self.empty_label.grid_remove()
        for index, tile in enumerate(self._tiles):
            if index >= len(rows):
                tile["frame"].grid_remove()
                continue
            row = rows[index]
            tile["frame"].grid()
            tile["row"] = row
            tile["canvas"].create_text(PICKER_TILE_W // 2, PICKER_TILE_H // 2,
                                       text="载入中…", fill="#9aa1ad")
            tile["label"].config(text=self._display_name(row))
        self.status_label.config(text=f"本批 {len(rows)} 条 · 已看过 {self.pool.seen_count} 条")

        threading.Thread(target=self._load_worker, args=(token, list(rows)), daemon=True).start()

    def _load_worker(self, token, rows):
        """后台线程：逐张解码缩略图，回主线程贴图（不直接碰 Tk 控件）。"""
        for index, row in enumerate(rows):
            if not self._alive or token != self._token:
                return
            try:
                image = load_media_thumbnail_image(row)
            except Exception:
                image = None
            if not self._alive or token != self._token:
                return
            try:
                self.win.after(0, lambda i=index, img=image, t=token: self._apply_thumb(t, i, img))
            except Exception:
                return

    def _apply_thumb(self, token, index, image):
        if not self._alive or token != self._token or index >= len(self._tiles):
            return
        tile = self._tiles[index]
        if tile["row"] is None:
            return
        canvas = tile["canvas"]
        canvas.delete("all")
        if image is None:
            canvas.create_text(PICKER_TILE_W // 2, PICKER_TILE_H // 2, text="读取失败", fill="#c0392b")
            return
        photo = ImageTk.PhotoImage(image)
        tile["photo"] = photo  # 必须留引用，否则 Tk 会把图回收掉
        canvas.create_image(PICKER_TILE_W // 2, PICKER_TILE_H // 2, image=photo, anchor=tk.CENTER)
        if _media_kind_of_row(tile["row"]) == MEDIA_KIND_VIDEO:
            self._draw_video_badge(canvas, tile["row"])

    def _draw_video_badge(self, canvas, row):
        text = "▶"
        duration = _format_duration_short((row or {}).get("duration_ms"))
        if duration:
            text = f"▶ {duration}"
        x1, y1 = PICKER_TILE_W - 70, PICKER_TILE_H - 26
        canvas.create_rectangle(x1, y1, PICKER_TILE_W - 6, PICKER_TILE_H - 6,
                                fill="#111827", outline="")
        canvas.create_text(x1 + 32, y1 + 10, text=text, fill="#ffffff", font=("Arial", 8))

    # ---------- 交互 ----------

    def _select(self, index):
        if index >= len(self._tiles) or self._tiles[index]["row"] is None:
            return
        self._selected = index
        for i, tile in enumerate(self._tiles):
            tile["canvas"].config(highlightbackground=("#6799fe" if i == index else "#c9ced8"))
        self.ok_btn.config(state=tk.NORMAL)

    def _selected_row(self):
        if 0 <= self._selected < len(self._tiles):
            return self._tiles[self._selected]["row"]
        return None

    def _confirm(self, index=None):
        if isinstance(index, int) and index < len(self._tiles):
            self._select(index)
        row = self._selected_row()
        if row is None:
            return "break"
        self.result = {"source": "media", "row": row}
        self._close()
        return "break"

    def _choose_local(self):
        self.result = {"source": "local"}
        self._close()
        return "break"

    def _cancel(self):
        self.result = None
        self._close()
        return "break"

    def _close(self):
        self._alive = False
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass

    def show(self):
        """模态显示；见类 docstring 的返回值说明。"""
        self._center_on_parent()
        try:
            self.win.grab_set()
        except Exception:
            pass
        try:
            self.win.focus_force()
        except Exception:
            pass
        try:
            self.win.wait_window()
        except Exception:
            pass
        return self.result

    def _center_on_parent(self):
        try:
            self.win.update_idletasks()
            width = self.win.winfo_reqwidth()
            height = self.win.winfo_reqheight()
            screen_w = self.win.winfo_screenwidth()
            screen_h = self.win.winfo_screenheight()
            parent_w = self.parent.winfo_width()
            parent_h = self.parent.winfo_height()
            if parent_w <= 1 or parent_h <= 1:
                x = (screen_w - width) // 2
                y = (screen_h - height) // 2
            else:
                x = self.parent.winfo_rootx() + (parent_w - width) // 2
                y = self.parent.winfo_rooty() + (parent_h - height) // 2
            x = max(0, min(x, max(0, screen_w - width)))
            y = max(0, min(y, max(0, screen_h - height)))
            self.win.geometry(f"+{x}+{y}")
        except Exception:
            pass


def open_file_externally(path):
    """用系统默认关联程序打开文件。依次尝试 ShellExecuteW → os.startfile → rundll32 → explorer。
    不使用 cmd /c start（文件名含 & 或 " 时存在命令注入风险，见 backend/open_helper.py）。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        # 1. ShellExecuteW
        r = ctypes.windll.shell32.ShellExecuteW(None, "open", path, None, os.path.dirname(path), 1)
        if r > 32:
            return True
    except Exception:
        pass
    try:
        # 2. os.startfile
        os.startfile(path)
        return True
    except Exception:
        pass
    try:
        # 3. rundll32 url.dll,FileProtocolHandler
        subprocess.Popen(["rundll32.exe", "url.dll,FileProtocolHandler", path])
        return True
    except Exception:
        pass
    try:
        # 4. explorer
        subprocess.Popen(["explorer.exe", path])
        return True
    except Exception:
        pass
    return False


# ========== 列表框刷新 ==========
# 模特管理 / 标签管理列表的"改顺序"卡顿来源：rebuild 用 delete(0, END) 清空时，
# Tk 会把 yview 归零（表头位置），而 `selection_set()` **不会**滚动到选中项。
# 于是上移/下移后选中项确实换了位，视图却停在最高点 —— 必须显式 see()。

def find_listbox_index(items, selected_id):
    """在 [(id, 文本), ...] 里按 id 找下标；找不到返回 None（id 为 None 时直接 None）。"""
    if selected_id is None:
        return None
    for idx, item in enumerate(items):
        if item[0] == selected_id:
            return idx
    return None


# ========== 模特分类排序 ==========
# 分类 = 模特类型（models.model_type_id → model_types），类型本身的先后看 model_types.sort_order。
# 未分类的模特统一排在最后，并且全部按名称排序。

# 未分类 / 分类 sort_order 缺失时用的哨兵：只参与排序比较，不会落库
NO_MODEL_TYPE_SORT_KEY = float('inf')

# 名称比较沿用 Windows 资源管理器的自然序（`_win_logical_cmp`）：同一个库里
# "模特2" 排在 "模特10" 前面更符合直觉。cmp_to_key 把比较函数包成排序键，
# 这样类型/未分类的优先级可以继续用普通元组表达。
_NAME_SORT_KEY = functools.cmp_to_key(_win_logical_cmp)


def model_type_display(model):
    """模特在管理列表里的显示名：带分类时写成 "名字 · 分类"。"""
    name = model.get('name') or ''
    type_name = (model.get('model_type_name') or model.get('model_type') or '').strip()
    return f"{name} · {type_name}" if type_name else name


def model_type_sort_key(model, type_sort_orders=None):
    """单个模特的排序键：类型靠前（按 model_types.sort_order），未分类垫底，同类内按名称。"""
    orders = type_sort_orders or {}
    name_key = _NAME_SORT_KEY(model.get('name') or '')
    type_id = model.get('model_type_id')
    if not type_id:
        return (1, NO_MODEL_TYPE_SORT_KEY, name_key)
    order = orders.get(type_id)
    try:
        order = float(order)
    except (TypeError, ValueError):
        order = NO_MODEL_TYPE_SORT_KEY
    return (0, order, name_key)


def sorted_models_by_type(models, type_sort_orders=None):
    """按分类排好序的模特列表（不落库，纯函数）。"""
    return sorted(models, key=lambda m: model_type_sort_key(m, type_sort_orders))


def build_model_type_sort_key(models, type_sort_orders=None):
    """分类排序的结果：[(模特id, 列表显示名), ...]，顺序即分类顺序。

    返回的 id 顺序既能喂给 `Database.reorder_models_by_type()` 落库，
    也能直接喂给 `refresh_listbox()` 渲染列表 —— 两者用同一份顺序，不会各说各话。
    """
    return [(m['id'], model_type_display(m)) for m in sorted_models_by_type(models, type_sort_orders)]


def collect_model_rows(db):
    """取全部模特（带分类名）与 分类id→分类名的映射，供分类排序与列表显示使用。"""
    try:
        models = db.get_all_models_with_type()
    except Exception:
        # 老库没有 model_type_id 列时退回基础查询，仍然能排序（只是没有分类名）
        models = db.get_all_models()
    type_names = {}
    try:
        type_names = {t.get('id'): t.get('name') for t in db.get_all_model_types()}
    except Exception:
        type_names = {}
    for model in models:
        if not model.get('model_type_name'):
            model['model_type_name'] = type_names.get(model.get('model_type_id')) or model.get('model_type') or ''
    return models, type_names


def refresh_listbox(listbox, items, selected_id=None, follow=False, skip_select_event=True):
    """重建 Listbox 内容，同时保留选中项与滚动位置，返回选中项现在的下标（没有则 None）。

    修复的 BUG：刷新后（delete+insert）Tk 把视图归零，`selection_set()` 又不滚动，
    所以"上移/下移"一按，当前画面就跳到列表最高点。

    参数：
      · items          —— [(id, 显示文本), ...]，顺序即列表显示顺序
      · selected_id    —— 期望选中的 id；传 None 则尽量沿用刷新前的选中项
      · follow         —— True=选中项就是 selected_id（必须 see() 到可见，如刚移动过的那一项）；
                          False=尽量不动画面：选中项已在屏幕内就不滚动
      · skip_select_event —— True 时给本次刷新打的选中变化加"静音"标志，
                          让 <<ListboxSelect>> 回调跳过重复的 on_xxx_select()：
                          刷新本身不该被当成用户点击（旧代码正是靠这个多余的
                          selection_clear 事件把视图带回表头的）。
    """
    prev_selection = list(listbox.curselection())
    prev_yview = listbox.yview()

    # 先按"刷新前的选中项"定位：即使列表顺序变了，选中的还是同一个模特/标签
    target_id = selected_id
    if target_id is None and prev_selection:
        prev_idx = prev_selection[0]
        if 0 <= prev_idx < listbox.size():
            prev_key = listbox.get(prev_idx)
            for item in items:
                if item[1] == prev_key:
                    target_id = item[0]
                    break

    listbox.delete(0, tk.END)
    for _item_id, display_text in items:
        listbox.insert(tk.END, display_text)

    new_index = find_listbox_index(items, target_id)
    if new_index is None and selected_id is None and prev_selection:
        # id 对不上（列表被外部改过）时退回原来的下标
        old_idx = prev_selection[0]
        if 0 <= old_idx < len(items):
            new_index = old_idx

    if skip_select_event:
        listbox._skip_select_once = True
    if new_index is None:
        # 没有可恢复的选中项（搜索/筛选后很常见）：保留原滚动位置，别跳回表头
        try:
            listbox.yview_moveto(prev_yview[0])
        except Exception:
            pass
        return None

    listbox.selection_clear(0, tk.END)
    listbox.selection_set(new_index)
    if follow or not prev_selection:
        listbox.see(new_index)
    else:
        # 「刷新」不该移动画面：只有选中项被滚出可视区时才跟随
        first, last = listbox.yview()
        total = max(1, len(items))
        visible = max(1, int(round((last - first) * total)))
        if not (first * total <= new_index < first * total + visible):
            listbox.see(new_index)
    return new_index


class ImageClassifierApp:
    VIDEO_EXTENSIONS = {'.mp4', '.avi', '.mov', '.mkv', '.webm', '.mpeg', '.mpg', '.m4v', '.ts', '.m2ts', '.wmv', '.3gp'}
    AUDIO_EXTENSIONS = {'.mp3', '.m4a'}
    IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp'}

    def _create_blacklist_icon(self, size=18):
        """生成一个简单的禁止图标，避免 Tk 对 emoji 字体上下不居中的问题。"""
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        # 白色圆环 + 白色斜杠，放在红色按钮上清晰且天然居中。
        d.ellipse([2, 2, size - 3, size - 3], outline="#FFFFFF", width=2)
        d.line([(size * 0.3, size * 0.7), (size * 0.7, size * 0.3)], fill="#FFFFFF", width=2)
        return ImageTk.PhotoImage(img)

    def __init__(self, root):
        self.root = root
        self.root.title("图片分类管理界面")
        self.root.geometry("1400x900")
        
        # 初始化数据库
        self.db = Database()
        self.file_manager = FileManager()
        
        # 当前图片信息
        self.current_image_path = None
        self.current_file_id = None
        self.current_image_index = -1
        self.image_files = []
        self.image_display_names = []

        # 预加载缓存
        self._preloaded_photo = None
        self._preloaded_index = -1
        self._preloaded_path = None
        self._preloaded_canvas_w = 0
        self._preloaded_canvas_h = 0
        
        # 自动下一张模式
        self.auto_next = tk.BooleanVar(value=True)

        # 二筛模式：从数据库加载“待处理”标签文件，保存时只改标签不移动文件
        self.secondary_mode = tk.BooleanVar(value=False)

        # 自动保存开关（默认关闭）
        self.auto_save_enabled = tk.BooleanVar(value=False)
        self._saving = False  # 保存重入保护标志（自动保存循环与双击按钮可能并发触发）

        # 上一次选择的分类（用于保留选择）
        self.last_selected_model_id = None  # 改为单选，存储单个ID
        self.last_selected_tag_ids = []
        self.image_preset_var = tk.StringVar(value="")
        self.image_preset_combo = None
        self.image_preset_cache = {"items": [], "by_name": {}, "by_id": {}}
        self.video_preset_cache = {"items": [], "by_name": {}, "by_id": {}}
        self.video_preset_context = None
        self.video_preview_cache = VideoPreviewCache(max_entries=8)
        
        # 跟踪打开的对话框，防止同时打开多个
        self.current_dialog = None
        self.video_cap = None
        self.video_playing = False
        self.video_after_id = None
        self.video_total_frames = 0
        self.video_fps = 0.0
        self.video_is_video = False
        self.gif_img = None
        self.gif_playing = False
        self.gif_after_id = None
        self.gif_total_frames = 0
        self.gif_durations_ms = []
        self.gif_current_index = 0
        self.gif_is_gif = False
        
        # 创建界面
        self.create_widgets()

        # 从数据库加载自动保存开关状态
        self.auto_save_enabled.set(self.db.get_auto_save_enabled())
        self._update_auto_save_btn()

        # 绑定键盘快捷键
        self.bind_shortcuts()
        
        # 窗口显示后，确保sash位置正确（延迟执行，确保窗口完全渲染）
        def on_window_ready():
            self.maintain_sash_position()
        self.root.after(500, on_window_ready)
    
    def load_image_from_base64(self, base64_string):
        """从base64字符串加载图片"""
        if not base64_string:
            return None
        try:
            # 尝试解码base64字符串
            image_data = base64.b64decode(base64_string)
            img = Image.open(io.BytesIO(image_data))
            return _apply_exif_orientation(img)
        except Exception:
            # 如果不是base64，可能是文件路径（兼容旧数据）
            if os.path.exists(base64_string):
                try:
                    with Image.open(base64_string) as img:
                        return _apply_exif_orientation(img)
                except Exception:
                    return None
            return None

    def pick_square_avatar(self, parent, file_path, title="裁切头像"):
        """从本地文件弹正方框裁图 → 返回 base64 JPEG；用户取消 / 读取失败返回 None。"""
        try:
            image = load_image_for_avatar(file_path)
        except Exception as e:
            messagebox.showerror("错误", f"读取图片失败：{str(e)}", parent=parent)
            return None
        return self.crop_avatar_image(parent, image, title=title)

    def crop_avatar_image(self, parent, image, title="裁切头像"):
        """对已读入的图片弹正方框裁切 → base64 JPEG；取消返回 None。"""
        try:
            return SquareCropDialog(parent, image, title=title).show()
        except Exception as e:
            messagebox.showerror("错误", f"打开裁切窗口失败：{str(e)}", parent=parent)
            return None

    def _preview_source_fetch(self, model_id=None, tag_id=None):
        """给预览图选择器用的取数函数：只取该模特 / 该标签的已录入媒体（随机顺序）。"""

        def fetch(media_kind, limit):
            rows = self.db.query_files_with_filters(
                model_ids=[model_id] if model_id else None,
                tag_ids=[tag_id] if tag_id else None,
                order='random',
                seed=str(random.random()),
                limit=int(limit),
                media_kind=media_kind,
            )
            return rows or []

        return fetch

    def pick_preview_avatar(self, parent, title="设置预览图", model_id=None, tag_id=None,
                            subtitle=""):
        """预览图统一入口：先弹"从已录入媒体里挑"的选择器（可切本地选图）→ 正方框裁切 → base64。

        模特和标签两处"设置预览图"都走这里，保证行为完全一致。
        """
        try:
            picker = MediaPreviewPickerDialog(
                parent,
                self._preview_source_fetch(model_id=model_id, tag_id=tag_id),
                title=title,
                subtitle=subtitle,
            )
            choice = picker.show()
        except Exception as e:
            messagebox.showerror("错误", f"打开预览图选择器失败：{str(e)}", parent=parent)
            return None
        if not choice:
            return None
        if choice.get("source") == "local":
            file_path = filedialog.askopenfilename(
                parent=parent,
                title="选择本地图片",
                filetypes=[("图片文件", "*.jpg *.jpeg *.png *.gif *.bmp *.webp"), ("所有文件", "*.*")],
            )
            if not file_path:
                return None
            return self.pick_square_avatar(parent, file_path, title=title)
        row = choice.get("row") or {}
        try:
            image = load_media_preview_image(row)
        except Exception as e:
            messagebox.showerror("错误", f"读取媒体失败：{str(e)}", parent=parent)
            return None
        return self.crop_avatar_image(parent, image, title=title)

    def _get_active_tag_lookup(self):
        tags = self.db.get_tags_with_category_name(only_active=True)
        return {tag['id']: tag for tag in tags}

    def _get_selected_tag_ids(self, tag_vars=None):
        source = tag_vars if tag_vars is not None else self.tag_vars
        return [tag_id for tag_id, var in source.items() if var.get()]

    def _set_tag_selection(self, tag_ids, tag_vars=None):
        source = tag_vars if tag_vars is not None else self.tag_vars
        target_ids = set(tag_ids or [])
        for tag_id, var in source.items():
            var.set(tag_id in target_ids)

    def _load_presets(self, media_type):
        items = self.db.list_presets(media_type)
        cache = {
            "items": items,
            "by_name": {item['name']: item for item in items},
            "by_id": {item['preset_id']: item for item in items},
        }
        if media_type == 'image':
            self.image_preset_cache = cache
        else:
            self.video_preset_cache = cache
        return cache

    def refresh_image_preset_controls(self):
        cache = self._load_presets('image')
        if self.image_preset_combo is not None:
            names = [''] + [item['name'] for item in cache['items']]
            self.image_preset_combo['values'] = names
            if self.image_preset_var.get() not in cache['by_name']:
                self.image_preset_var.set('')

    def _apply_preset_tags_to_vars(self, media_type, preset, tag_vars=None):
        available_tags = self._get_active_tag_lookup()
        preset_tag_ids = preset.get('tags') or []
        missing = [tag_id for tag_id in preset_tag_ids if tag_id not in available_tags]
        if missing:
            raise ValueError(f"预制中存在已失效标签，无法应用：{', '.join(missing)}")
        self._set_tag_selection(preset_tag_ids, tag_vars=tag_vars)
        self.last_selected_tag_ids = list(preset_tag_ids)

    def _get_current_preset(self, media_type, preset_name=None, cache=None):
        name = (preset_name or '').strip()
        if not name:
            return None
        current_cache = cache or (self.image_preset_cache if media_type == 'image' else self.video_preset_cache)
        preset = current_cache.get('by_name', {}).get(name)
        if not preset:
            current_cache = self._load_presets(media_type)
            preset = current_cache.get('by_name', {}).get(name)
        if not preset:
            return None
        return self.db.get_preset(media_type, preset['preset_id'])

    def _restore_current_preset_tags(self, media_type, preset_name=None, tag_vars=None):
        preset = self._get_current_preset(media_type, preset_name=preset_name)
        if not preset:
            return None
        self._apply_preset_tags_to_vars(media_type, preset, tag_vars=tag_vars)
        return preset

    def _overwrite_selected_preset(self, media_type, preset_name, tag_ids, parent=None, tag_vars=None):
        name = (preset_name or '').strip()
        if not name:
            raise ValueError("请先选择一个预制")
        if not tag_ids:
            raise ValueError("请先勾选至少一个标签")
        preset = self._get_current_preset(media_type, preset_name=name)
        if not preset:
            raise ValueError("当前预制不存在或已删除")
        if not messagebox.askyesno(
            "确认覆盖",
            f"确定用当前勾选标签覆盖预制“{preset['name']}”吗？",
            parent=parent,
        ):
            return None
        updated = self.db.update_preset(media_type, preset['preset_id'], tags=tag_ids)
        if not updated:
            raise ValueError("覆盖预制失败")
        self._load_presets(media_type)
        self._apply_preset_tags_to_vars(media_type, updated, tag_vars=tag_vars)
        return updated

    def _cycle_preset_selection(self, preset_var, media_type, step, apply_callback, combo=None):
        cache = self.image_preset_cache if media_type == 'image' else self.video_preset_cache
        items = cache.get('items') or self._load_presets(media_type).get('items', [])
        if not items:
            return False
        names = [''] + [item['name'] for item in items]
        current_name = (preset_var.get() or '').strip()
        if current_name in names:
            current_index = names.index(current_name)
            next_index = max(0, min(len(names) - 1, current_index + step))
        else:
            next_index = 1 if step >= 0 and len(names) > 1 else 0
        if current_name == names[next_index]:
            return False
        preset_var.set(names[next_index])
        if combo is not None:
            try:
                combo.current(next_index)
            except Exception:
                pass
        apply_callback()
        return True

    def on_global_preset_mousewheel(self, event):
        step = -1 if event.delta > 0 else 1
        try:
            event_top = event.widget.winfo_toplevel()
        except Exception:
            event_top = None

        ctx = self.video_preset_context
        if ctx:
            try:
                if ctx['window'].winfo_exists() and event_top == ctx['window']:
                    if self._cycle_preset_selection(
                        ctx['var'],
                        'video',
                        step,
                        ctx['apply'],
                        combo=ctx['combo'],
                    ):
                        return "break"
                    return "break"
            except Exception:
                self.video_preset_context = None

        if event_top == self.root:
            if self._cycle_preset_selection(
                self.image_preset_var,
                'image',
                step,
                self.apply_selected_image_preset,
                combo=self.image_preset_combo,
            ):
                return "break"
            return "break"
        return None

    def on_image_preset_mousewheel(self, event):
        if not (event.state & 0x0004):
            return None
        return self.on_global_preset_mousewheel(event)

    def apply_selected_image_preset(self, event=None):
        name = (self.image_preset_var.get() or '').strip()
        if not name:
            return
        cache = self.image_preset_cache or self._load_presets('image')
        preset = cache['by_name'].get(name)
        if not preset:
            messagebox.showerror("错误", "未找到选中的预制")
            self.refresh_image_preset_controls()
            return
        try:
            full_preset = self.db.get_preset('image', preset['preset_id'])
            if not full_preset:
                raise ValueError("预制不存在或已删除")
            self._apply_preset_tags_to_vars('image', full_preset)
            self.status_label.config(text=f"已应用图片预制：{full_preset['name']}")
        except Exception as e:
            messagebox.showerror("错误", f"应用预制失败：\n{str(e)}")
            self.refresh_image_preset_controls()

    def save_current_image_preset(self):
        selected_tag_ids = self._get_selected_tag_ids()
        if not selected_tag_ids:
            messagebox.showwarning("警告", "请先勾选至少一个标签")
            return
        name = simpledialog.askstring("保存为预制", "请输入预制名称（50字内）:", parent=self.root)
        if name is None:
            return
        try:
            preset_id = self.db.create_preset('image', name=name, sort_order=len(self.image_preset_cache.get('items', [])), tags=selected_tag_ids)
            self.refresh_image_preset_controls()
            preset = self.db.get_preset('image', preset_id)
            if preset:
                self.image_preset_var.set(preset['name'])
            self.status_label.config(text=f"图片预制已保存：{name.strip()}")
        except Exception as e:
            messagebox.showerror("错误", f"保存预制失败：\n{str(e)}")

    def overwrite_current_image_preset(self):
        try:
            updated = self._overwrite_selected_preset(
                'image',
                self.image_preset_var.get(),
                self._get_selected_tag_ids(),
                parent=self.root,
            )
            if updated:
                self.refresh_image_preset_controls()
                self.image_preset_var.set(updated['name'])
                self.status_label.config(text=f"图片预制已覆盖：{updated['name']}")
        except Exception as e:
            messagebox.showerror("错误", f"覆盖预制失败：\n{str(e)}")

    def open_image_preset_manager(self):
        self.open_preset_manager('image', parent=self.root, on_change=self.refresh_image_preset_controls)

    def open_preset_manager(self, media_type, parent=None, on_change=None):
        parent_window = parent or self.root
        title_prefix = "图片" if media_type == 'image' else "视频"
        win = tk.Toplevel(parent_window)
        win.title(f"{title_prefix}预制管理")
        win.geometry("760x520")
        win.transient(parent_window)

        list_frame = ttk.Frame(win)
        list_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        columns = ('name', 'sort_order', 'tags')
        tree = ttk.Treeview(list_frame, columns=columns, show='headings', selectmode='browse')
        tree.heading('name', text='名称')
        tree.heading('sort_order', text='排序')
        tree.heading('tags', text='标签数')
        tree.column('name', width=280)
        tree.column('sort_order', width=80, anchor=tk.CENTER)
        tree.column('tags', width=80, anchor=tk.CENTER)
        scrollbar = ttk.Scrollbar(list_frame, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        editor = ttk.LabelFrame(win, text="编辑")
        editor.pack(fill=tk.X, padx=10, pady=(0, 10))
        name_var = tk.StringVar()
        order_var = tk.StringVar()
        info_var = tk.StringVar(value="请选择一条预制")

        ttk.Label(editor, text="名称").grid(row=0, column=0, padx=5, pady=5, sticky='w')
        name_entry = ttk.Entry(editor, textvariable=name_var, width=32)
        name_entry.grid(row=0, column=1, padx=5, pady=5, sticky='ew')
        ttk.Label(editor, text="排序").grid(row=0, column=2, padx=5, pady=5, sticky='w')
        order_entry = ttk.Entry(editor, textvariable=order_var, width=8)
        order_entry.grid(row=0, column=3, padx=5, pady=5, sticky='w')
        ttk.Label(editor, textvariable=info_var).grid(row=1, column=0, columnspan=4, padx=5, pady=(0, 5), sticky='w')
        editor.grid_columnconfigure(1, weight=1)

        state = {"items": [], "selected_id": None}

        def refresh_tree(select_id=None):
            presets = self.db.list_presets(media_type)
            state["items"] = presets
            state["selected_id"] = select_id if select_id else state.get("selected_id")
            tree.delete(*tree.get_children())
            for item in presets:
                tree.insert('', tk.END, iid=item['preset_id'], values=(item['name'], item['sort_order'], len(item.get('tags') or [])))
            target_id = state["selected_id"]
            if target_id and tree.exists(target_id):
                tree.selection_set(target_id)
                tree.focus(target_id)
                tree.see(target_id)
                on_tree_select()
            else:
                state["selected_id"] = None
                name_var.set('')
                order_var.set('')
                info_var.set("请选择一条预制")
            if on_change:
                on_change()

        def get_selected_preset():
            preset_id = state.get("selected_id")
            if not preset_id:
                return None
            return self.db.get_preset(media_type, preset_id)

        def on_tree_select(event=None):
            selection = tree.selection()
            if not selection:
                state["selected_id"] = None
                return
            preset_id = selection[0]
            preset = self.db.get_preset(media_type, preset_id)
            if not preset:
                refresh_tree()
                return
            state["selected_id"] = preset_id
            name_var.set(preset['name'])
            order_var.set(str(preset['sort_order']))
            active_tags = self._get_active_tag_lookup()
            tag_names = [active_tags[tag_id]['name'] for tag_id in preset.get('tags') or [] if tag_id in active_tags]
            info_var.set("标签：" + ("、".join(tag_names) if tag_names else "无"))

        def save_changes():
            preset = get_selected_preset()
            if not preset:
                messagebox.showwarning("警告", "请先选择一个预制")
                return
            try:
                new_order = int((order_var.get() or '').strip())
            except Exception:
                messagebox.showerror("错误", "排序必须是整数")
                return
            try:
                updated = self.db.update_preset(
                    media_type,
                    preset['preset_id'],
                    name=name_var.get(),
                    sort_order=new_order,
                    tags=preset.get('tags') or []
                )
                refresh_tree(updated['preset_id'])
            except Exception as e:
                messagebox.showerror("错误", f"保存失败：\n{str(e)}")

        def delete_selected():
            preset = get_selected_preset()
            if not preset:
                messagebox.showwarning("警告", "请先选择一个预制")
                return
            if not messagebox.askyesno("确认删除", f"确定删除预制“{preset['name']}”吗？", parent=win):
                return
            try:
                self.db.delete_preset(media_type, preset['preset_id'])
                refresh_tree()
            except Exception as e:
                messagebox.showerror("错误", f"删除失败：\n{str(e)}")

        action_frame = ttk.Frame(win)
        action_frame.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(action_frame, text="保存修改", command=save_changes).pack(side=tk.LEFT, padx=5)
        ttk.Button(action_frame, text="删除预制", command=delete_selected).pack(side=tk.LEFT, padx=5)
        ttk.Button(action_frame, text="刷新", command=lambda: refresh_tree(state.get("selected_id"))).pack(side=tk.LEFT, padx=5)
        ttk.Button(action_frame, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=5)

        tree.bind('<<TreeviewSelect>>', on_tree_select)
        refresh_tree()
    
    def create_widgets(self):
        # 顶部工具栏
        toolbar = ttk.Frame(self.root)
        toolbar.pack(fill=tk.X, padx=5, pady=5)
        
        ttk.Button(toolbar, text="选择源文件夹", command=self.select_source_folder).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="批量导入", command=self.open_batch_import_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="刷新列表", command=self.scan_folder).pack(side=tk.LEFT, padx=5)

        ttk.Button(toolbar, text="模特管理", command=self.open_model_manager).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="标签管理", command=self.open_tag_manager).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="文件回显", command=self.open_file_browser).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="导出", command=self.open_export_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="视频处理", command=self.open_video_processor).pack(side=tk.LEFT, padx=5)
        
        # 自动下一张开关
        auto_check = ttk.Checkbutton(toolbar, text="自动下一张", variable=self.auto_next)
        auto_check.pack(side=tk.LEFT, padx=10)

        # 二筛模式开关
        secondary_check = ttk.Checkbutton(toolbar, text="二筛", variable=self.secondary_mode, command=self.on_secondary_mode_toggle)
        secondary_check.pack(side=tk.LEFT, padx=10)

        # 源文件夹路径显示
        self.source_folder_label = ttk.Label(toolbar, text="未选择文件夹")
        self.source_folder_label.pack(side=tk.LEFT, padx=10)
        
        # 主内容区域
        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        # 左侧：图片预览和操作
        left_frame = ttk.Frame(main_frame)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)
        
        # 使用PanedWindow来更好地控制空间分配
        self.left_paned = ttk.PanedWindow(left_frame, orient=tk.HORIZONTAL)
        self.left_paned.pack(fill=tk.BOTH, expand=True, pady=5)
        
        # 绑定sash移动事件，防止用户将分割线拖到不合理位置
        def on_sash_moved(event):
            # 延迟检查，避免在拖动过程中频繁调用
            if hasattr(self, '_sash_moved_scheduled'):
                self.root.after_cancel(self._sash_moved_scheduled)
            self._sash_moved_scheduled = self.root.after(100, self.maintain_sash_position)
        
        # 注意：ttk.PanedWindow没有直接的sash移动事件，我们需要通过其他方式监控
        # 在窗口完全显示后再设置初始位置
        self.root.after(300, self.maintain_sash_position)
        
        # 上半部分：图片预览和信息
        top_section = ttk.Frame(self.left_paned)
        self.left_paned.add(top_section, weight=1)
        
        # 上半部分：图片预览与信息
        preview_label = ttk.Label(top_section, text="图片预览", font=("Arial", 14, "bold"))
        preview_label.pack(pady=5)
        self.image_canvas = tk.Canvas(top_section, bg="white", width=600, height=400, cursor="hand2")
        self.image_canvas.pack(fill=tk.BOTH, expand=True, pady=5)
        self.image_canvas.bind("<Button-1>", self.show_full_image)
        self.image_canvas.bind("<Enter>", lambda e: self.image_canvas.config(cursor="hand2"))
        self.image_canvas.bind("<Leave>", lambda e: self.image_canvas.config(cursor=""))
        hint_label = ttk.Label(top_section, text="💡 点击图片查看大图", font=("Arial", 9), foreground="gray")
        hint_label.pack()
        self.video_controls_frame = ttk.Frame(top_section)
        self.video_play_btn = ttk.Button(self.video_controls_frame, text="播放", command=self.toggle_video_play)
        self.video_play_btn.pack(side=tk.LEFT, padx=5)
        self.video_seek_var = tk.DoubleVar(value=0)
        self.video_seek = ttk.Scale(self.video_controls_frame, orient='horizontal', variable=self.video_seek_var, command=lambda v: self.on_media_seek(v))
        self.video_seek.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        self.video_time_label = ttk.Label(self.video_controls_frame, text="00:00 / 00:00")
        self.video_time_label.pack(side=tk.LEFT, padx=5)
        info_frame = ttk.LabelFrame(top_section, text="图片信息")
        info_frame.pack(fill=tk.X, pady=5)
        self.info_label = ttk.Label(info_frame, text="未选择图片", wraplength=700, font=("Arial", 10))
        self.info_label.pack(padx=5, pady=5)

        # 下半部分：分类与操作（垂直布局）
        bottom_container = ttk.Frame(self.left_paned)
        self.left_paned.add(bottom_container, weight=1)
        # 操作按钮区域 - 固定在bottom_container底部，不在滚动区域内
        button_frame = ttk.LabelFrame(bottom_container, text="操作 (快捷键: 空格=下一张)")
        # 分类信息区域（可滚动）
        classification_container = ttk.Frame(bottom_container)
        
        bottom_canvas, bottom_scrollbar, bottom_section = self._create_scrollable_frame(classification_container)

        bottom_window_id = bottom_canvas.find_all()[0] if bottom_canvas.find_all() else None

        def on_bottom_canvas_configure(event):
            min_height = 650
            target_height = max(event.height, min_height)
            bottom_canvas.itemconfig(bottom_window_id, width=event.width, height=target_height)
        bottom_canvas.bind('<Configure>', on_bottom_canvas_configure)

        bottom_canvas.pack(side="left", fill="both", expand=True)
        bottom_scrollbar.pack(side="right", fill="y")
        
        # 绑定鼠标滚轮事件（只在canvas区域内有效）
        def on_mousewheel(event):
            # 检查鼠标是否在canvas区域内
            if bottom_canvas.winfo_containing(event.x_root, event.y_root) == bottom_canvas:
                bottom_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        bottom_canvas.bind("<MouseWheel>", on_mousewheel)
        bottom_section.bind("<MouseWheel>", on_mousewheel)
        
        # 设置初始分割位置，确保下半部分有足够空间
        # 延迟设置，等待窗口渲染完成，多次尝试确保成功
        def set_initial_sash(attempt=0):
            try:
                self.left_paned.update_idletasks()
                height = self.left_paned.winfo_height()
                if height > 0:
                    sash_pos = int(height * 0.65)
                    self.left_paned.sashpos(0, sash_pos)
                    actual_pos = self.left_paned.sashpos(0)
                    if actual_pos is None or abs(actual_pos - sash_pos) > 10:
                        if attempt < 3:
                            self.root.after(100, lambda: set_initial_sash(attempt + 1))
                elif attempt < 5:
                    self.root.after(100, lambda: set_initial_sash(attempt + 1))
            except Exception:
                if attempt < 3:
                    self.root.after(100, lambda: set_initial_sash(attempt + 1))
        self.root.after(100, lambda: set_initial_sash(0))
        
        # 分类信息选择区域
        classification_frame = ttk.LabelFrame(bottom_section, text="分类信息")
        classification_frame.pack(fill=tk.BOTH, expand=True, pady=5)

        preset_frame = ttk.LabelFrame(classification_frame, text="预制选项")
        preset_frame.pack(fill=tk.X, expand=False, padx=5, pady=(5, 0))
        self.image_preset_combo = ttk.Combobox(
            preset_frame,
            textvariable=self.image_preset_var,
            state="readonly",
            width=28
        )
        self.image_preset_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5, pady=5)
        self.image_preset_combo.bind("<<ComboboxSelected>>", self.apply_selected_image_preset)
        ttk.Button(preset_frame, text="保存为预制", command=self.save_current_image_preset).pack(side=tk.LEFT, padx=5, pady=5)
        ttk.Button(preset_frame, text="覆盖当前预制", command=self.overwrite_current_image_preset).pack(side=tk.LEFT, padx=5, pady=5)
        ttk.Button(preset_frame, text="管理预制", command=self.open_image_preset_manager).pack(side=tk.LEFT, padx=5, pady=5)
        
        # 模特选择区域
        model_select_frame = ttk.LabelFrame(classification_frame, text="选择模特（单选）")
        model_select_frame.pack(fill=tk.BOTH, expand=False, padx=5, pady=5)
        
        self.model_canvas, model_scrollbar, self.model_scrollable_frame = self._create_scrollable_frame(model_select_frame)
        self.model_canvas.configure(height=80)

        self.model_window_id = self.model_canvas.find_all()[0] if self.model_canvas.find_all() else None

        def on_model_canvas_configure(event):
            self.model_canvas.itemconfig(self.model_window_id, width=event.width)
        self.model_canvas.bind('<Configure>', on_model_canvas_configure)

        self.model_canvas.pack(side="left", fill="both", expand=True, padx=5, pady=5)
        model_scrollbar.pack(side="right", fill="y")
        
        # 存储模特单选按钮变量（改为单选）
        self.model_var = tk.StringVar()  # 用于单选，存储选中的模特ID
        
        # 标签选择区域
        tag_select_frame = ttk.LabelFrame(classification_frame, text="选择标签（可多选）")
        tag_select_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=(12, 5))
        
        self.tag_canvas, tag_scrollbar, self.tag_scrollable_frame = self._create_scrollable_frame(tag_select_frame)
        self.tag_canvas.configure(height=560)

        self.tag_window_id = self.tag_canvas.find_all()[0] if self.tag_canvas.find_all() else None

        def on_tag_canvas_configure(event):
            self.tag_canvas.itemconfig(self.tag_window_id, width=event.width)
        self.tag_canvas.bind('<Configure>', on_tag_canvas_configure)

        self.tag_canvas.pack(side="left", fill="both", expand=True, padx=5, pady=5)
        tag_scrollbar.pack(side="right", fill="y")

        # 去除自适应高度的持续调整，交由pack(expand=True)自然填充，避免循环增长
        
        # 存储标签复选框变量
        self.tag_vars = {}
        
        # 先pack按钮区域（固定在底部），确保始终可见
        button_frame.pack(fill=tk.X, pady=(5, 0), side=tk.BOTTOM)
        
        # 然后pack分类信息区域（占用剩余空间）
        classification_container.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        
        # 保存按钮区域 - 更明显的样式
        save_button_frame = ttk.Frame(button_frame)
        save_button_frame.pack(fill=tk.X, padx=10, pady=10)
        
        # 保存按钮 — 统一执行：保存标签→移动文件→自动下一张
        self.save_image_button = tk.Button(
            save_button_frame,
            text="💾 保存并归档 (S)",
            command=self.save_image,
            bg="#4CAF50",
            fg="white",
            font=("Arial", 11, "bold"),
            relief=tk.RAISED,
            bd=3,
            cursor="hand2"
        )
        self.save_image_button.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, ipady=5)

        # 自动保存按钮
        self.auto_save_btn = tk.Button(
            save_button_frame,
            text="自动保存: 关",
            command=self._on_auto_save_btn_click,
            bg="#9E9E9E",
            fg="white",
            font=("Arial", 11, "bold"),
            relief=tk.RAISED,
            bd=3,
            cursor="hand2"
        )
        self.auto_save_btn.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, ipady=5)

        # 加入黑名单按钮
        blacklist_button = tk.Button(
            save_button_frame,
            text="🚫 丢弃到黑名单",
            command=self.add_to_blacklist,
            bg="#F44336",
            fg="white",
            font=("Arial", 11, "bold"),
            relief=tk.RAISED,
            bd=3,
            cursor="hand2"
        )
        blacklist_button.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, ipady=5)
        
        # 其他操作按钮
        other_button_frame = ttk.Frame(button_frame)
        other_button_frame.pack(fill=tk.X, padx=10, pady=5)
        
        ttk.Button(other_button_frame, text="上一张 (←)", command=self.load_previous).pack(side=tk.LEFT, padx=5)
        ttk.Button(other_button_frame, text="下一张 (→)", command=self.load_next).pack(side=tk.LEFT, padx=5)

        # 二筛模式专用：把当前列表剩余文件全部拉黑
        # 用 PIL 生成图片图标 + compound 组合，Tk 会可靠地把图片和文字垂直居中。
        self._blacklist_all_icon_img = self._create_blacklist_icon()
        self.blacklist_all_button = tk.Button(
            other_button_frame,
            image=self._blacklist_all_icon_img,
            text=" 拉黑剩余全部",
            compound="left",
            command=self.blacklist_all_secondary,
            bg="#F44336",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        # 默认隐藏，仅二筛模式显示
        
        # 右侧：文件列表（窄栏）
        right_frame = ttk.Frame(main_frame)
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False, padx=5)
        right_frame.config(width=250)
        
        # 文件列表
        list_frame = ttk.LabelFrame(right_frame, text="待处理图片列表")
        list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        # 文件列表
        list_container = ttk.Frame(list_frame)
        list_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        scrollbar = ttk.Scrollbar(list_container)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        self.file_listbox = tk.Listbox(list_container, yscrollcommand=scrollbar.set, font=("Arial", 10), exportselection=False)
        self.file_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.file_listbox.bind('<<ListboxSelect>>', self.on_file_select)
        scrollbar.config(command=self.file_listbox.yview)
        
        # 状态栏
        self.status_label = ttk.Label(self.root, text="就绪", relief=tk.SUNKEN, anchor=tk.W)
        self.status_label.pack(fill=tk.X, side=tk.BOTTOM)
        self.refresh_image_preset_controls()
    
    def bind_shortcuts(self):
        """绑定键盘快捷键 — 保留图片处理核心快捷键"""
        self.root.bind('<Key-space>', lambda e: self.load_next())
        self.root.bind('<Key-Left>', lambda e: self.load_previous())
        self.root.bind('<Key-Right>', lambda e: self.load_next())
        self.root.bind('<Control-a>', lambda e: self.load_previous())
        self.root.bind('<Control-A>', lambda e: self.load_previous())
        self.root.bind('<Control-d>', lambda e: self.load_next())
        self.root.bind('<Control-D>', lambda e: self.load_next())
        self.root.bind('<Key-s>', lambda e: self.save_image())
        self.root.bind('<Key-S>', lambda e: self.save_image())
        self.root.bind_all('<Control-MouseWheel>', self.on_global_preset_mousewheel, add='+')
        self.root.bind('<Configure>', lambda e: self.on_window_configure(e))
        self.root.focus_set()
    
    def on_window_configure(self, event):
        """窗口大小变化时的处理"""
        # 只在主窗口大小变化时处理（避免处理子组件的事件）
        if event.widget == self.root:
            # 延迟处理，避免频繁调用
            if hasattr(self, '_sash_check_scheduled'):
                self.root.after_cancel(self._sash_check_scheduled)
            self._sash_check_scheduled = self.root.after(200, self.maintain_sash_position)
    
    def select_source_folder(self):
        """选择源文件夹"""
        if getattr(self, 'secondary_mode', None) and self.secondary_mode.get():
            self.secondary_mode.set(False)
            if hasattr(self, 'save_image_button'):
                self.save_image_button.config(text="💾 保存并归档 (S)")
            if hasattr(self, 'blacklist_all_button'):
                self.blacklist_all_button.pack_forget()
        folder = filedialog.askdirectory(title="选择包含图片的文件夹")
        if folder:
            self.file_manager.set_source_folder(folder)
            self.source_folder_label.config(text=f"源: {os.path.basename(folder)}")
            self.scan_folder()
            # 自动加载第一张图片
            if self.image_files:
                self.load_image_by_index(0)
    
    def scan_folder(self):
        """扫描文件夹中的媒体文件（二筛模式下改为刷新“待处理”列表）"""
        if getattr(self, 'secondary_mode', None) and self.secondary_mode.get():
            self.load_secondary_list(auto_load=False)
            return
        files = self.file_manager.get_image_files()
        filtered = [p for p in files if not self.is_video_path(p)]
        # 自然序文件名（2.jpg 在 10.jpg 前面）：与批量导入、视频预览列表同一份实现
        self.image_files = _sorted_by_name(filtered)
        self.file_listbox.delete(0, tk.END)
        self.image_display_names = [os.path.basename(p) for p in self.image_files]
        for display_name in self.image_display_names:
            self.file_listbox.insert(tk.END, display_name)
        self.status_label.config(text=f"共 {len(self.image_files)} 个文件")
        self.current_image_index = -1

    def _find_tag_by_name(self, name):
        """按名称查找标签，返回标签 dict，找不到返回 None。"""
        try:
            tags = self.db.get_tags_with_category_name()
        except Exception:
            return None
        for tag in tags:
            if tag.get('name') == name:
                return tag
        return None

    def load_secondary_list(self, auto_load=True):
        """二筛模式：加载数据库里标签为“待处理”的图片，最多500个，按文件名排序。"""
        self.file_listbox.delete(0, tk.END)
        tag = self._find_tag_by_name('待处理')
        if not tag:
            self.image_files = []
            self.image_display_names = []
            self.current_image_index = -1
            self.current_image_path = None
            self.current_file_id = None
            self.image_canvas.delete("all")
            self.info_label.config(text="")
            self.source_folder_label.config(text="二筛: 待处理(未找到该标签)")
            self.status_label.config(text="未找到标签“待处理”")
            return
        try:
            rows = self.db.query_files_with_filters(
                tag_ids=[tag['id']],
                strict=False,
                offset=0,
                limit=500,
                order='name',
            )
        except Exception as e:
            self.image_files = []
            self.image_display_names = []
            self.current_image_index = -1
            self.source_folder_label.config(text="二筛: 待处理(加载失败)")
            self.status_label.config(text=f"加载二筛列表失败: {str(e)}")
            return
        files = []
        display_names = []
        for row in rows:
            path = row.get('file_path')
            if not path:
                continue
            path = resolve_abs(path)
            if os.path.splitext(path)[1].lower() in self.IMAGE_EXTENSIONS:
                files.append(path)
                display_names.append(
                    row.get('original_file_name') or row.get('file_name') or os.path.basename(path)
                )
        self.image_files = files
        self.image_display_names = display_names
        self.current_image_index = -1
        if not files:
            self.current_image_path = None
            self.current_file_id = None
            self.image_canvas.delete("all")
            self.info_label.config(text="")
        self.source_folder_label.config(text=f"二筛: 待处理 ({len(files)} 个)")
        self.status_label.config(text=f"二筛待处理共 {len(files)} 个文件")
        for display_name in self.image_display_names:
            self.file_listbox.insert(tk.END, display_name)
        if auto_load and self.image_files:
            self.load_image_by_index(0)

    def on_secondary_mode_toggle(self):
        """工具栏“二筛”复选框切换：开=加载待处理列表，关=恢复源文件夹列表。"""
        if hasattr(self, 'save_image_button'):
            if self.secondary_mode.get():
                self.save_image_button.config(text="💾 保存标签 (S)")
            else:
                self.save_image_button.config(text="💾 保存并归档 (S)")
        if hasattr(self, 'blacklist_all_button'):
            if self.secondary_mode.get():
                self.blacklist_all_button.pack(side=tk.LEFT, padx=5)
            else:
                self.blacklist_all_button.pack_forget()
        if self.secondary_mode.get():
            self.load_secondary_list(auto_load=True)
        else:
            self.current_image_path = None
            self.current_file_id = None
            self.current_image_index = -1
            self.image_canvas.delete("all")
            self.info_label.config(text="")
            source_folder = self.file_manager.get_source_folder()
            if source_folder:
                self.source_folder_label.config(text=f"源: {os.path.basename(source_folder)}")
                self.scan_folder()
                if self.image_files:
                    self.load_image_by_index(0)
            else:
                self.image_files = []
                self.image_display_names = []
                self.file_listbox.delete(0, tk.END)
                self.source_folder_label.config(text="未选择文件夹")
                self.status_label.config(text="二筛已关闭")

    def _refresh_secondary_and_load_next(self):
        """二筛保存后：从当前列表移除已处理文件，加载下一张。"""
        current_index = self.current_image_index
        if 0 <= current_index < len(self.image_files):
            self.image_files.pop(current_index)
            if 0 <= current_index < len(self.image_display_names):
                self.image_display_names.pop(current_index)
            self.file_listbox.delete(current_index)
            self.status_label.config(text=f"二筛待处理剩余 {len(self.image_files)} 个")
            self.source_folder_label.config(text=f"二筛: 待处理 ({len(self.image_files)} 个)")
        if not self.image_files:
            if self.auto_save_enabled.get():
                self._set_auto_save_enabled(False)
                self.status_label.config(text="二筛待处理列表已空，已自动关闭自动保存")
            else:
                self.status_label.config(text="二筛待处理列表已空")
            self.current_image_path = None
            self.current_file_id = None
            self.current_image_index = -1
            self.image_canvas.delete("all")
            self.info_label.config(text="")
            return
        next_index = current_index
        if next_index >= len(self.image_files):
            next_index = len(self.image_files) - 1
        if next_index >= 0:
            self.load_image_by_index(next_index)
        else:
            self.load_image_by_index(0)

    def _save_secondary(self, silent=False):
        """二筛模式保存：只修改数据库里的模特/标签关联，不计算MD5、不移动文件。"""
        if self._saving:
            if not silent:
                messagebox.showinfo("提示", "正在保存中，请稍候")
            return False
        if not self.current_image_path:
            if not silent:
                messagebox.showwarning("警告", "请先选择一张图片")
            return False
        if not self.current_file_id:
            if not silent:
                messagebox.showerror("错误", "二筛模式保存需要文件已存在数据库中")
            return False
        if not hasattr(self, 'model_var') or not hasattr(self, 'tag_vars'):
            if not silent:
                messagebox.showwarning("警告", "请先选择标签和模特")
            return False
        selected_model_id = self.model_var.get()
        if not selected_model_id:
            if not silent:
                messagebox.showwarning("警告", "请选择一个模特")
            return False
        selected_tag_ids = [tag_id for tag_id, var in self.tag_vars.items() if var.get()]

        self._saving = True
        try:
            self.db.set_file_models(self.current_file_id, [selected_model_id])
            self.db.set_file_tags(self.current_file_id, selected_tag_ids)
            self.last_selected_model_id = selected_model_id
            self.last_selected_tag_ids = selected_tag_ids
            self.status_label.config(text=f"✓ 二筛标签已更新！文件ID: {self.current_file_id}")
            if self.auto_next.get():
                self.refresh_and_load_next()
            return True
        except Exception as e:
            if not silent:
                messagebox.showerror("错误", f"保存标签失败:\n{str(e)}")
            self.status_label.config(text="保存标签失败")
            return False
        finally:
            self._saving = False

    def blacklist_all_secondary(self):
        """二筛模式：把当前列表剩余文件全部加入黑名单（移动至 data/bad 并删除数据库记录），完成后自动重新加载500条二筛数据。"""
        if not (getattr(self, 'secondary_mode', None) and self.secondary_mode.get()):
            messagebox.showwarning("提示", "当前不是二筛模式", parent=self.root)
            return
        files = list(self.image_files)
        names = list(self.image_display_names)
        if not files:
            messagebox.showinfo("提示", "当前二筛列表没有剩余文件", parent=self.root)
            return
        if not messagebox.askyesno(
            "确认全部拉黑",
            f"确定把当前二筛列表中的 {len(files)} 个文件全部加入黑名单吗？\n\n文件将移动到 data/bad 文件夹，并删除数据库记录。",
            parent=self.root,
        ):
            return

        bad_folder = os.path.join(get_data_root(), "bad")
        os.makedirs(bad_folder, exist_ok=True)

        success = 0
        failed = []

        for path, display in zip(files, names):
            try:
                file_id = None
                try:
                    record = self.db.get_file(path)
                    if record:
                        file_id = record['id']
                except Exception:
                    file_id = None

                if not os.path.exists(path):
                    raise FileNotFoundError("文件不存在")

                if os.path.normcase(os.path.dirname(os.path.normpath(path))) == os.path.normcase(os.path.normpath(bad_folder)):
                    pass
                else:
                    original_filename = os.path.basename(path)
                    target_path = os.path.join(bad_folder, original_filename)
                    if os.path.exists(target_path):
                        name, ext = os.path.splitext(original_filename)
                        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                        target_path = os.path.join(bad_folder, f"{name}_{timestamp}{ext}")
                    shutil.move(path, target_path)

                if file_id:
                    try:
                        self.db.delete_file(file_id)
                    except Exception as e:
                        raise RuntimeError(f"删除数据库记录失败: {e}")

                success += 1
            except Exception as e:
                failed.append(f"{display}: {e}")

        # 拉黑完成后，默认重新加载下一批二筛数据（最多500条）
        self.load_secondary_list(auto_load=True)

        if failed:
            messagebox.showwarning(
                "部分失败",
                f"成功拉黑 {success} 个，失败 {len(failed)} 个，已重新加载二筛数据：\n" + "\n".join(failed[:20]),
                parent=self.root,
            )
        else:
            messagebox.showinfo("完成", f"已全部拉黑，共 {success} 个文件，已重新加载二筛数据", parent=self.root)

    # ========== 批量导入 ==========

    def open_batch_import_dialog(self):
        """批量导入：一次性选好标签/模特，把整个文件夹按规则全部入库"""
        win = tk.Toplevel(self.root)
        win.title("批量导入")
        win.geometry("540x660")
        win.transient(self.root)
        win.grab_set()

        # ── 源文件夹 ──
        row = ttk.Frame(win)
        row.pack(fill=tk.X, padx=12, pady=(12, 4))
        ttk.Label(row, text="源文件夹:").pack(side=tk.LEFT)
        folder_var = tk.StringVar()
        folder_entry = ttk.Entry(row, textvariable=folder_var)
        folder_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def browse_folder():
            f = filedialog.askdirectory(title="选择要批量导入的文件夹", parent=win)
            if f:
                folder_var.set(f)
        ttk.Button(row, text="浏览…", command=browse_folder).pack(side=tk.LEFT)

        # ── 选项 ──
        opts = ttk.Frame(win)
        opts.pack(fill=tk.X, padx=12, pady=4)
        # 默认不递归、不去重；默认剪切（与单文件保存一致），MD5 重复的文件跳过时不移动，保留在源文件夹
        recursive_var = tk.BooleanVar(value=False)
        skip_var = tk.BooleanVar(value=False)
        move_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="递归子文件夹(默认关)", variable=recursive_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(opts, text="跳过已导入MD5(默认关)", variable=skip_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(opts, text="剪切源文件(默认)", variable=move_var).pack(side=tk.LEFT)

        # ── 模特（必选，与单文件保存一致：文件入库到 模特文件夹/序号子文件夹） ──
        mrow = ttk.Frame(win)
        mrow.pack(fill=tk.X, padx=12, pady=4)
        ttk.Label(mrow, text="模特(必选):").pack(side=tk.LEFT)
        models = self.db.get_active_models()
        model_map = {}
        for m in models:
            nm = m.get('name') or str(m.get('id'))
            if nm not in model_map:
                model_map[nm] = m['id']
        model_var = tk.StringVar()
        model_cb = ttk.Combobox(mrow, textvariable=model_var, state='readonly', width=26)
        model_cb['values'] = ["（请选择模特）"] + sorted(model_map.keys())
        model_cb.current(0)
        model_cb.pack(side=tk.LEFT, padx=6)

        # ── 标签选择（搜索 + 滚动区） ──
        # 标签一多，纯滚动列表就是"找得到也点得烦"；和「更改文件标签」对话框同一套：
        # 输入即过滤、只剩一条时回车直接勾上、底部实时显示已选数量。
        head_row = ttk.Frame(win)
        head_row.pack(fill=tk.X, padx=12, pady=(8, 2))
        ttk.Label(head_row, text="应用到所有文件的标签:").pack(side=tk.LEFT)
        tag_search_var = tk.StringVar(master=win, value="")
        tag_search = ttk.Entry(head_row, textvariable=tag_search_var, width=18)
        tag_search.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Label(head_row, text="搜索").pack(side=tk.RIGHT)
        tag_hint_var = tk.StringVar(master=win, value="")
        tag_frame = ttk.Frame(win)
        tag_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))
        canvas = tk.Canvas(tag_frame, highlightthickness=0)
        vsb = ttk.Scrollbar(tag_frame, orient='vertical', command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=inner, anchor='nw')
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        def _on_wheel(event):
            canvas.yview_scroll(int(-event.delta / 120), 'units')
        canvas.bind('<MouseWheel>', _on_wheel)
        inner.bind('<MouseWheel>', _on_wheel)

        tag_vars = {}
        tags = self.db.get_tags_with_category_name(only_active=True)
        # BooleanVar 建一次、跨过滤复用：搜到一半改搜索词，已勾的标签不会丢
        for t in tags:
            tag_vars[t['id']] = tk.BooleanVar(master=win, value=False)

        def selected_tag_names():
            return [t['name'] for t in tags if tag_vars[t['id']].get()]

        def update_tag_hint():
            try:
                tag_hint_var.set(tag_ui.selection_hint(selected_tag_names()))
            except tk.TclError:
                pass

        def render_tags(query=""):
            for child in inner.winfo_children():
                child.destroy()
            shown = tag_ui.filter_tags(tags, query)
            if not shown:
                ttk.Label(inner, text=f"没有匹配「{query.strip()}」的标签", foreground='#888')\
                    .pack(anchor='w', padx=8, pady=10)
                return
            for cat, items in tag_ui.group_tags(shown):
                ttk.Label(inner, text=cat).pack(anchor='w', padx=4, pady=(8, 2))
                for t in items:
                    ttk.Checkbutton(
                        inner, text=f"{t['name']} ({t.get('file_count', 0)})",
                        variable=tag_vars[t['id']], command=update_tag_hint,
                    ).pack(anchor='w', padx=18)

        render_tags()
        update_tag_hint()
        ttk.Label(win, textvariable=tag_hint_var, foreground="#3b7ddd").pack(anchor='w', padx=12, pady=(0, 4))

        tag_render_job = {"id": None}

        def schedule_tag_render(*_args):
            if tag_render_job["id"] is not None:
                try:
                    win.after_cancel(tag_render_job["id"])
                except Exception:
                    pass
            def do_render():
                tag_render_job["id"] = None
                render_tags(tag_search_var.get())
            try:
                tag_render_job["id"] = win.after(140, do_render)
            except tk.TclError:
                tag_render_job["id"] = None

        tag_search_var.trace_add("write", schedule_tag_render)

        def on_tag_search_key(event):
            if event.keysym not in ('Return', 'KP_Enter'):
                return None
            single = tag_ui.only_match(tag_ui.filter_tags(tags, tag_search_var.get()))
            if single is not None:
                var = tag_vars[single['id']]
                var.set(not var.get())
                update_tag_hint()
                tag_search_var.set("")
                render_tags("")
            return 'break'

        tag_search.bind('<KeyPress>', on_tag_search_key)

        # ── 进度 ──
        status_var = tk.StringVar(value="准备就绪")
        ttk.Label(win, textvariable=status_var).pack(anchor='w', padx=12)
        progress = ttk.Progressbar(win, maximum=100)
        progress.pack(fill=tk.X, padx=12, pady=(4, 10))

        # ── 按钮 ──
        btns = ttk.Frame(win)
        btns.pack(fill=tk.X, padx=12, pady=(0, 12))
        start_btn = ttk.Button(btns, text="开始导入")
        start_btn.pack(side=tk.LEFT, padx=5)

        # state['alive']：窗口是否还在。worker 用 root.after 回主线程刷 UI，
        # 已排队的回调在窗口销毁后仍会执行，往已销毁控件写值会抛 TclError。
        state = {'stop': False, 'alive': True}

        def on_close():
            # 必须真的把 stop 置位：否则关掉对话框后 daemon 线程会继续跑完整个文件夹，
            # 一边搬文件一边往已销毁的控件写值（TclError 的来源）。
            state['stop'] = True
            state['alive'] = False
            win.destroy()

        ttk.Button(btns, text="关闭", command=on_close).pack(side=tk.RIGHT, padx=5)
        # 右上角 X 也要走同一条取消路径
        win.protocol("WM_DELETE_WINDOW", on_close)

        def on_start():
            folder = folder_var.get().strip().strip('"')
            if not folder or not os.path.isdir(folder):
                messagebox.showwarning("提示", "请选择有效的源文件夹", parent=win)
                return
            model_id = model_map.get(model_var.get())
            if not model_id:
                messagebox.showwarning("提示", "请选择一个模特（与单文件保存一致，文件将入库到该模特的文件夹）", parent=win)
                return
            selected_tag_ids = [tid for tid, v in tag_vars.items() if v.get()]
            if not selected_tag_ids:
                if not messagebox.askyesno("确认", "未选择任何标签，仍要导入吗？", parent=win):
                    return
            start_btn.config(state='disabled')
            state['stop'] = False
            progress['value'] = 0
            threading.Thread(
                target=self._batch_import_worker,
                args=(folder, recursive_var.get(), skip_var.get(), move_var.get(), model_id, selected_tag_ids, win, status_var, progress, start_btn, state),
                daemon=True,
            ).start()

        start_btn.config(command=on_start)

    def _media_kind_for_path(self, path, ext_l):
        """保存/导入时自动识别媒体类型：优先文件内容，失败回退扩展名。"""
        try:
            info = detect_media_file(path)
            kind = (info or {}).get('kind') or MEDIA_KIND_UNKNOWN
        except Exception:
            kind = MEDIA_KIND_UNKNOWN
        if kind != MEDIA_KIND_UNKNOWN:
            return kind
        if ext_l in self.IMAGE_EXTENSIONS:
            return MEDIA_KIND_IMAGE
        if ext_l in self.VIDEO_EXTENSIONS:
            return MEDIA_KIND_VIDEO
        if ext_l in self.AUDIO_EXTENSIONS:
            return MEDIA_KIND_AUDIO
        return MEDIA_KIND_UNKNOWN

    def _resolve_good_subfolder(self, model_id, ext_l, media_kind=None):
        """目录规则：data/good/<模特ID>/<3位序号>/。

        实现在 backend/services/library_layout.py，与 Web 端(_resolve_model_subfolder)、
        视频预览面板共用同一份，避免"同一文件夹在不同入口装法不同"（见该模块 docstring）。
        """
        return resolve_good_subfolder(
            get_data_root(), model_id, media_kind=media_kind, ext_l=ext_l,
            image_extensions=self.IMAGE_EXTENSIONS,
            video_extensions=self.VIDEO_EXTENSIONS,
            audio_extensions=self.AUDIO_EXTENSIONS,
        )

    def _batch_import_worker(self, folder, recursive, skip_dupes, move_src, model_id, tag_ids, win, status_var, progress, start_btn, state):
        """后台线程：批量导入整个文件夹（不触碰 Tk，只通过 root.after 更新 UI）

        `state` 是调用方（open_batch_import_dialog）持有的共享 dict：
          - state['stop']  —— 用户在对话框点"关闭"/右上角 X 时置 True，循环据此中断；
          - state['alive'] —— 窗口是否还在，用来丢弃"窗口已销毁但回调已排队"的 UI 更新。
        """
        def _ui_post(fn):
            """包一层：窗口没了就什么都不做；控件已销毁导致的 TclError 也不再往上冒。"""
            def run():
                if not state.get('alive', True):
                    return
                try:
                    fn()
                except tk.TclError:
                    state['alive'] = False
            return run

        exts = self.IMAGE_EXTENSIONS | self.VIDEO_EXTENSIONS | self.AUDIO_EXTENSIONS
        try:
            # 按文件名**自然序**扫描：与普通处理列表的加载顺序完全一致。
            # 旧实现用 `sorted(names)`（纯字符串序，10.jpg 会排在 2.jpg 前面），
            # 入库顺序因此和用户在列表里看到的顺序对不上，数据看着"乱乱的"。
            files = scan_media_paths(folder, exts, recursive=recursive)
        except Exception as e:
            self.root.after(0, _ui_post(lambda: (status_var.set(f"扫描失败: {e}"), start_btn.config(state='normal'))))
            return

        total = len(files)
        if total == 0:
            self.root.after(0, _ui_post(lambda: (status_var.set("没有找到图片/视频/音频文件"), start_btn.config(state='normal'),
                                                messagebox.showinfo("批量导入", "该文件夹中没有可导入的媒体文件", parent=win))))
            return

        imported = skipped = errors = 0
        last_err = None

        def tick(i):
            # 快照计数器：imported/skipped/errors 由本线程持续累加，直接闭包捕获会在
            # 主线程执行回调时读到撕裂的值。顺带用默认参数把 i 固定在此刻。
            snapshot = (i, total, imported, skipped, errors)
            self.root.after(0, _ui_post(
                lambda s=snapshot: self._batch_import_progress(status_var, progress, s[0], s[1], s[2], s[3], s[4])
            ))

        for i, src in enumerate(files, 1):
            if state['stop']:
                break
            try:
                md5 = compute_md5(src)
                if skip_dupes and md5:
                    if self.db.get_file_by_md5(md5):
                        skipped += 1
                        if i % 5 == 0 or i == total:
                            tick(i)
                        continue
                _, ext = os.path.splitext(src)
                ext_l = ext.lower()
                file_size = os.path.getsize(src) if os.path.exists(src) else None
                # 保存时自动识别类型：优先按文件内容，识别失败再按扩展名
                media_kind = self._media_kind_for_path(src, ext_l)
                file_id = self.db.add_file(src, file_name=os.path.basename(src), file_size=file_size, md5_value=md5, media_kind=media_kind)
                if not file_id:
                    errors += 1
                    last_err = f"入库失败: {os.path.basename(src)}"
                    tick(i)
                    continue
                # 与单文件保存一致：入库到 data/good/<模特ID>/<001|002|…>/<id><ext>
                target_folder = self._resolve_good_subfolder(model_id, ext_l, media_kind=media_kind)
                new_name = f"{file_id}{ext_l}"
                new_path = os.path.join(target_folder, new_name)
                if os.path.exists(new_path):
                    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
                    new_name = f"{file_id}_{ts}{ext_l}"
                    new_path = os.path.join(target_folder, new_name)
                if move_src:
                    shutil.move(src, new_path)
                else:
                    shutil.copy2(src, new_path)
                self.db.update_file(file_id, file_path=new_path, file_name=new_name, file_size=os.path.getsize(new_path), media_kind=media_kind)
                if media_kind == MEDIA_KIND_IMAGE:
                    self.db.save_image_data(file_id, new_path, md5_value=md5)
                elif media_kind in (MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO):
                    self.db.save_video_data(file_id, new_path)
                    if media_kind == MEDIA_KIND_VIDEO:
                        thumb = os.path.join(target_folder, f"{file_id}_thumb.jpg")
                        if self._extract_first_frame_thumb(new_path, thumb):
                            self.db.update_file_thumbnail(file_id, thumb)
                elif ext_l in self.IMAGE_EXTENSIONS:
                    self.db.save_image_data(file_id, new_path, md5_value=md5)
                elif ext_l in self.VIDEO_EXTENSIONS | self.AUDIO_EXTENSIONS:
                    self.db.save_video_data(file_id, new_path)
                    if ext_l in self.VIDEO_EXTENSIONS:
                        thumb = os.path.join(target_folder, f"{file_id}_thumb.jpg")
                        if self._extract_first_frame_thumb(new_path, thumb):
                            self.db.update_file_thumbnail(file_id, thumb)
                self.db.set_file_models(file_id, [model_id])
                if tag_ids:
                    self.db.set_file_tags(file_id, tag_ids)
                imported += 1
            except Exception as e:
                errors += 1
                last_err = f"{os.path.basename(src)}: {e}"
            if i % 3 == 0 or i == total:
                tick(i)

        # 快照最终计数：finish 在主线程执行，不能再去读仍在被本线程改写的变量
        stopped = bool(state['stop'])
        done = (imported, skipped, errors, last_err)

        def finish():
            if stopped:
                # 被取消就别弹"导入完成"，否则用户会以为整个文件夹都导完了
                status_var.set(f"已取消：导入 {done[0]}，跳过 {done[1]}，失败 {done[2]}")
                start_btn.config(state='normal')
                return
            progress['value'] = 100
            status_var.set(f"完成：导入 {done[0]}，跳过 {done[1]}，失败 {done[2]}")
            start_btn.config(state='normal')
            messagebox.showinfo(
                "批量导入完成",
                f"导入 {done[0]} 个\n跳过(已存在) {done[1]} 个\n失败 {done[2]} 个" + (f"\n\n最后错误：{done[3]}" if done[3] else ""),
                parent=win,
            )
        self.root.after(0, _ui_post(finish))

    def _batch_import_progress(self, status_var, progress, i, total, imported, skipped, errors):
        status_var.set(f"({i}/{total}) 已导入 {imported} · 跳过 {skipped} · 失败 {errors}")
        progress['value'] = (i / total * 100) if total else 0

    def _extract_first_frame_thumb(self, video_path, out_path):
        """批量导入：提取视频首帧作为缩略图"""
        try:
            cap = cv2.VideoCapture(video_path)
            if not cap or not cap.isOpened():
                if cap:
                    cap.release()
                return None
            ok, frame = cap.read()
            cap.release()
            if not ok or frame is None:
                return None
            h, w = frame.shape[:2]
            max_w = 1280
            if max(w, h) > max_w:
                scale = max_w / max(w, h)
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            ok2, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            if not ok2:
                return None
            with open(out_path, 'wb') as f:
                f.write(buf.tobytes())
            return out_path
        except Exception:
            return None

    def refresh_and_load_next(self):
        """刷新待处理列表并自动加载下一张图片"""
        if getattr(self, 'secondary_mode', None) and self.secondary_mode.get():
            self._refresh_secondary_and_load_next()
            return
        # 保存当前索引
        current_index = self.current_image_index
        
        # 刷新列表（文件被移动后，会从列表中移除）
        self.scan_folder()
        
        # 如果列表为空，显示提示并清空显示
        if len(self.image_files) == 0:
            # 自动保存流程处理完所有文件后,自动关闭自动保存开关
            if self.auto_save_enabled.get():
                self._set_auto_save_enabled(False)
                self.status_label.config(text="待处理列表已为空,已自动关闭自动保存")
            else:
                self.status_label.config(text="待处理列表已为空")
            # 清空当前图片显示
            self.current_image_path = None
            self.current_file_id = None
            self.current_image_index = -1
            self.image_canvas.delete("all")
            self.info_label.config(text="")
            # 清空分类选择UI
            for widget in self.model_scrollable_frame.winfo_children():
                widget.destroy()
            for widget in self.tag_scrollable_frame.winfo_children():
                widget.destroy()
            self.model_var.set('')
            self.tag_vars.clear()
            return
        
        # 尝试加载下一张图片
        # 由于当前文件已被移除，原索引对应的就是下一张图片
        next_index = current_index
        
        # 如果原索引超出范围，说明是最后一张，加载最后一张
        if next_index >= len(self.image_files):
            next_index = len(self.image_files) - 1
        
        # 如果索引有效，加载该图片
        if next_index >= 0:
            self.load_image_by_index(next_index)
        else:
            # 如果索引无效，加载第一张
            if len(self.image_files) > 0:
                self.load_image_by_index(0)
    
    def load_image_by_index(self, index):
        """根据索引加载图片"""
        if 0 <= index < len(self.image_files):
            self.current_image_index = index
            self.load_image(self.image_files[index])
            # 更新列表选择
            self.file_listbox.selection_clear(0, tk.END)
            self.file_listbox.selection_set(index)
            self.file_listbox.see(index)
    
    def load_next(self):
        """加载下一张图片"""
        if self.current_image_index < len(self.image_files) - 1:
            self.load_image_by_index(self.current_image_index + 1)
        else:
            self.status_label.config(text="已经是最后一张")
    
    def load_previous(self):
        """加载上一张图片"""
        if self.current_image_index > 0:
            self.load_image_by_index(self.current_image_index - 1)
        else:
            self.status_label.config(text="已经是第一张")
    
    def on_file_select(self, event):
        """选择文件时的回调"""
        selection = self.file_listbox.curselection()
        if selection:
            index = selection[0]
            self.load_image_by_index(index)
    
    def load_image(self, image_path):
        """加载并显示预览"""
        self.current_image_path = image_path
        display_ready = False

        try:
            if self.is_video_path(image_path):
                self.destroy_video()
                self.destroy_gif()
                self.image_canvas.delete("all")
                cw = self.image_canvas.winfo_width() or 600
                ch = self.image_canvas.winfo_height() or 450
                self.image_canvas.create_text(cw//2, ch//2, text="该文件为视频，请到视频处理页操作", font=("Arial", 12))
                img = None
            elif self.is_gif_path(image_path):
                self.init_gif(image_path)
                img = self.get_preview_image(image_path)
            else:
                self.destroy_video()
                self.destroy_gif()
                img = self.get_preview_image(image_path)
            # 计算合适的显示尺寸
            canvas_width = self.image_canvas.winfo_width()
            canvas_height = self.image_canvas.winfo_height()
            if canvas_width <= 1:
                canvas_width = 600
            if canvas_height <= 1:
                canvas_height = 450
            if img is not None:
                # 检查预加载缓存（校验画布尺寸是否匹配，允许 10px 误差）
                cache_ok = (
                    self._preloaded_path == image_path
                    and self._preloaded_photo is not None
                    and abs(self._preloaded_canvas_w - canvas_width) <= 10
                    and abs(self._preloaded_canvas_h - canvas_height) <= 10
                )
                if cache_ok:
                    photo = self._preloaded_photo
                    self._preloaded_photo = None
                    self._preloaded_path = None
                    self._preloaded_index = -1
                    self._preloaded_canvas_w = 0
                    self._preloaded_canvas_h = 0
                else:
                    img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(img)
                self.image_canvas.delete("all")
                x = canvas_width // 2
                y = canvas_height // 2
                self.image_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
                self.image_canvas.image = photo
            # 走到这里说明预览/占位已成功渲染;之后的异常不属于“损坏图片”,不应触发自动跳过
            display_ready = True

            # 获取文件记录（不自动创建）
            file_record = self.db.get_file(image_path)
            if file_record:
                self.current_file_id = file_record['id']
            else:
                # 不自动创建，等待用户点击保存按钮
                self.current_file_id = None
            
            # 更新信息
            self.update_image_info()
            
            # 强制刷新界面，确保图片显示
            self.root.update_idletasks()
            
            # 确保PanedWindow的分割位置保持在合理位置（防止被压缩）
            # 延迟执行，确保界面完全渲染后再调整
            self.root.after(50, self.maintain_sash_position)
            self.root.after(200, self.maintain_sash_position)  # 双重保险
            
            # 确保焦点在窗口上以便使用快捷键
            # 更新状态栏
            self.status_label.config(text=f"进度: {self.current_image_index + 1} / {len(self.image_files)}")
            # 预加载下一张图片
            self.root.after(80, self._preload_next_image)
            self.root.focus_set()
            # 加载完成后尝试自动保存
            self.root.after(100, self._try_auto_save)

        except Exception as e:
            if not display_ready:
                # 损坏/缺失/无法解码的图片不再弹窗卡住流程,自动跳到下一张;
                # 自动保存/自动下一张场景下不会因为一张坏图中断整个批处理。
                self._skip_corrupt_image(image_path)
            else:
                messagebox.showerror("错误", f"处理预览失败: {str(e)}")

    def _skip_corrupt_image(self, image_path=None):
        """跳过无法加载的图片文件,自动加载下一张(避免损坏图片卡住自动处理)。"""
        try:
            base_name = os.path.basename(image_path or self.current_image_path or '')
        except Exception:
            base_name = ''
        next_index = self.current_image_index + 1
        total = len(self.image_files)
        if next_index < total:
            self.root.after(10, lambda idx=next_index: self.load_image_by_index(idx))
            if base_name:
                self.status_label.config(text=f"已跳过无法加载的文件: {base_name} ({next_index + 1}/{total})")
        else:
            if base_name:
                self.status_label.config(text=f"已跳过无法加载的文件: {base_name},已是最后一张")
            if self.auto_save_enabled.get():
                self._set_auto_save_enabled(False)
                self.status_label.config(text="剩余图片均无法加载,已自动关闭自动保存")

    def get_preview_image(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext in self.VIDEO_EXTENSIONS:
            cap = cv2.VideoCapture(path)
            ok, frame = cap.read()
            cap.release()
            if not ok or frame is None:
                raise RuntimeError("无法读取视频帧")
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            return Image.fromarray(rgb)
        if ext in self.AUDIO_EXTENSIONS:
            img = Image.new('RGB', (640, 360), '#eef6ff')
            d = ImageDraw.Draw(img)
            d.rectangle([(20,20),(620,340)], outline='#cfe2ff', width=2)
            d.text((320, 180), '♪', anchor='mm', fill='#2563eb', align='center')
            return img
        with Image.open(path) as img:
            return _apply_exif_orientation(img)

    def is_video_path(self, path):
        ext = os.path.splitext(path)[1].lower()
        return ext in self.VIDEO_EXTENSIONS | self.AUDIO_EXTENSIONS

    def is_gif_path(self, path):
        return os.path.splitext(path)[1].lower() == '.gif'

    def _preload_next_image(self):
        """预加载下一张图片到缓存，减少翻页延迟"""
        try:
            next_idx = self.current_image_index + 1
            if next_idx >= len(self.image_files):
                self._preloaded_photo = None
                self._preloaded_index = -1
                self._preloaded_path = None
                self._preloaded_canvas_w = 0
                self._preloaded_canvas_h = 0
                return
            next_path = self.image_files[next_idx]
            if self.is_video_path(next_path):
                self._preloaded_photo = None
                self._preloaded_index = -1
                self._preloaded_path = None
                self._preloaded_canvas_w = 0
                self._preloaded_canvas_h = 0
                return
            canvas_width = self.image_canvas.winfo_width()
            canvas_height = self.image_canvas.winfo_height()
            if canvas_width <= 1:
                canvas_width = 600
            if canvas_height <= 1:
                canvas_height = 450
            img = self.get_preview_image(next_path)
            img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
            self._preloaded_photo = ImageTk.PhotoImage(img)
            self._preloaded_index = next_idx
            self._preloaded_path = next_path
            self._preloaded_canvas_w = canvas_width
            self._preloaded_canvas_h = canvas_height
        except Exception:
            self._preloaded_photo = None
            self._preloaded_index = -1
            self._preloaded_path = None
            self._preloaded_canvas_w = 0
            self._preloaded_canvas_h = 0

    def _create_scrollable_frame(self, parent):
        canvas = tk.Canvas(parent)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        return canvas, scrollbar, inner

    def init_video(self, path):
        self.destroy_video()
        self.destroy_gif()
        self.video_cap = cv2.VideoCapture(path)
        self.video_total_frames = int(self.video_cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(self.video_cap.get(cv2.CAP_PROP_FPS) or 0.0)
        self.video_fps = fps if fps and fps > 0 else 25.0
        self.video_playing = False
        self.video_seek_var.set(0)
        self.video_seek.configure(from_=0, to=max(self.video_total_frames - 1, 0))
        self.video_play_btn.config(text="播放")
        self.video_time_label.config(text=self.format_time_label(0, self.video_total_frames, self.video_fps))
        self.video_controls_frame.pack(fill=tk.X, pady=5)
        self.video_is_video = True

    def destroy_video(self):
        if self.video_after_id:
            try:
                self.root.after_cancel(self.video_after_id)
            except Exception:
                pass
            self.video_after_id = None
        if self.video_cap:
            try:
                self.video_cap.release()
            except Exception:
                pass
            self.video_cap = None
        self.video_playing = False
        try:
            self.video_controls_frame.pack_forget()
        except Exception:
            pass
        self.video_is_video = False

    def init_gif(self, path):
        self.destroy_video()
        self.destroy_gif()
        try:
            img = Image.open(path)
        except Exception as e:
            raise RuntimeError(f"无法打开GIF: {e}")
        total = getattr(img, 'n_frames', 1)
        durations = []
        try:
            for i in range(total):
                img.seek(i)
                durations.append(int(img.info.get('duration', 100)))
            img.seek(0)
        except Exception:
            durations = [100] * total
            try:
                img.seek(0)
            except Exception:
                pass
        self.gif_img = img
        self.gif_total_frames = total
        self.gif_durations_ms = durations
        self.gif_current_index = 0
        self.gif_playing = False
        self.gif_is_gif = True
        self.video_seek_var.set(0)
        self.video_seek.configure(from_=0, to=max(total - 1, 0))
        self.video_play_btn.config(text="播放")
        self.video_time_label.config(text=self.format_time_label_ms(0, sum(self.gif_durations_ms)))
        self.video_controls_frame.pack(fill=tk.X, pady=5)

    def destroy_gif(self):
        if self.gif_after_id:
            try:
                self.root.after_cancel(self.gif_after_id)
            except Exception:
                pass
            self.gif_after_id = None
        if self.gif_img:
            try:
                self.gif_img.close()
            except Exception:
                pass
        self.gif_img = None
        self.gif_playing = False
        self.gif_total_frames = 0
        self.gif_durations_ms = []
        self.gif_current_index = 0
        self.gif_is_gif = False
        try:
            self.video_controls_frame.pack_forget()
        except Exception:
            pass

    def toggle_video_play(self):
        if self.video_is_video:
            self.video_playing = not self.video_playing
            self.video_play_btn.config(text="暂停" if self.video_playing else "播放")
            if self.video_playing:
                self.update_video_frame()
            else:
                if self.video_after_id:
                    try:
                        self.root.after_cancel(self.video_after_id)
                    except Exception:
                        pass
                    self.video_after_id = None
            return
        if self.gif_is_gif:
            self.gif_playing = not self.gif_playing
            self.video_play_btn.config(text="暂停" if self.gif_playing else "播放")
            if self.gif_playing:
                self.update_gif_frame()
            else:
                if self.gif_after_id:
                    try:
                        self.root.after_cancel(self.gif_after_id)
                    except Exception:
                        pass
                    self.gif_after_id = None

    def update_video_frame(self):
        if not self.video_cap:
            return
        ok, frame = self.video_cap.read()
        if not ok or frame is None:
            self.video_playing = False
            self.video_play_btn.config(text="播放")
            return
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(rgb)
        canvas_width = self.image_canvas.winfo_width() or 600
        canvas_height = self.image_canvas.winfo_height() or 450
        img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self.image_canvas.delete("all")
        x = canvas_width // 2
        y = canvas_height // 2
        self.image_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
        self.image_canvas.image = photo
        pos = int(self.video_cap.get(cv2.CAP_PROP_POS_FRAMES) or 0)
        self.video_seek_var.set(pos)
        self.video_time_label.config(text=self.format_time_label(pos, self.video_total_frames, self.video_fps))
        if self.video_playing:
            delay = int(1000 / self.video_fps) if self.video_fps > 0 else 40
            self.video_after_id = self.root.after(delay, self.update_video_frame)

    def update_gif_frame(self):
        if not self.gif_img:
            return
        idx = self.gif_current_index
        try:
            self.gif_img.seek(idx)
            frame = self.gif_img.copy()
        except Exception:
            self.gif_playing = False
            self.video_play_btn.config(text="播放")
            return
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGB")
        img = frame
        canvas_width = self.image_canvas.winfo_width() or 600
        canvas_height = self.image_canvas.winfo_height() or 450
        img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self.image_canvas.delete("all")
        x = canvas_width // 2
        y = canvas_height // 2
        self.image_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
        self.image_canvas.image = photo
        self.video_seek_var.set(idx)
        elapsed = sum(self.gif_durations_ms[:idx]) if self.gif_durations_ms else 0
        total = sum(self.gif_durations_ms) if self.gif_durations_ms else 0
        self.video_time_label.config(text=self.format_time_label_ms(elapsed, total))
        if self.gif_playing:
            if idx >= self.gif_total_frames - 1:
                self.gif_playing = False
                self.video_play_btn.config(text="播放")
                return
            delay = int(self.gif_durations_ms[idx]) if self.gif_durations_ms else 100
            self.gif_current_index = idx + 1
            self.gif_after_id = self.root.after(max(delay, 1), self.update_gif_frame)

    def on_video_seek(self, value):
        if not self.video_cap:
            return
        try:
            idx = int(float(value))
        except Exception:
            idx = 0
        self.video_cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, idx))
        ok, frame = self.video_cap.read()
        if not ok or frame is None:
            return
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(rgb)
        canvas_width = self.image_canvas.winfo_width() or 600
        canvas_height = self.image_canvas.winfo_height() or 450
        img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self.image_canvas.delete("all")
        x = canvas_width // 2
        y = canvas_height // 2
        self.image_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
        self.image_canvas.image = photo
        pos = int(self.video_cap.get(cv2.CAP_PROP_POS_FRAMES) or idx)
        self.video_seek_var.set(pos)
        self.video_time_label.config(text=self.format_time_label(pos, self.video_total_frames, self.video_fps))

    def on_gif_seek(self, value):
        if not self.gif_img:
            return
        try:
            idx = int(float(value))
        except Exception:
            idx = 0
        idx = max(0, min(idx, self.gif_total_frames - 1))
        self.gif_current_index = idx
        try:
            self.gif_img.seek(idx)
            frame = self.gif_img.copy()
        except Exception:
            return
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGB")
        img = frame
        canvas_width = self.image_canvas.winfo_width() or 600
        canvas_height = self.image_canvas.winfo_height() or 450
        img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self.image_canvas.delete("all")
        x = canvas_width // 2
        y = canvas_height // 2
        self.image_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
        self.image_canvas.image = photo
        self.video_seek_var.set(idx)
        elapsed = sum(self.gif_durations_ms[:idx]) if self.gif_durations_ms else 0
        total = sum(self.gif_durations_ms) if self.gif_durations_ms else 0
        self.video_time_label.config(text=self.format_time_label_ms(elapsed, total))

    def on_media_seek(self, value):
        if self.video_is_video:
            self.on_video_seek(value)
            return
        if self.gif_is_gif:
            self.on_gif_seek(value)
            return

    def format_time_label(self, pos_frames, total_frames, fps):
        def fmt(t):
            m = int(t // 60)
            s = int(t % 60)
            return f"{m:02d}:{s:02d}"
        cur = pos_frames / fps if fps > 0 else 0
        tot = total_frames / fps if fps > 0 else 0
        return f"{fmt(cur)} / {fmt(tot)}"

    def format_time_label_ms(self, elapsed_ms, total_ms):
        def fmt_ms(ms):
            s = int((ms // 1000) % 60)
            m = int((ms // 1000) // 60)
            return f"{m:02d}:{s:02d}"
        return f"{fmt_ms(elapsed_ms)} / {fmt_ms(total_ms)}"
    
    def show_full_image(self, event=None):
        """显示大图窗口"""
        if not self.current_image_path or not os.path.exists(self.current_image_path):
            messagebox.showwarning("警告", "当前没有可查看的图片")
            return
        
        try:
            # 创建新窗口
            full_image_window = tk.Toplevel(self.root)
            full_image_window.title(f"查看大图 - {os.path.basename(self.current_image_path)}")
            
            img = self.get_preview_image(self.current_image_path)
            original_width, original_height = img.size
            
            # 获取屏幕尺寸
            screen_width = full_image_window.winfo_screenwidth()
            screen_height = full_image_window.winfo_screenheight()
            
            # 计算合适的窗口尺寸（留出边距）
            max_width = int(screen_width * 0.9)
            max_height = int(screen_height * 0.9)
            
            # 如果图片比屏幕小，按原尺寸显示；否则按比例缩放
            if original_width <= max_width and original_height <= max_height:
                display_width = original_width
                display_height = original_height
            else:
                scale = min(max_width / original_width, max_height / original_height)
                display_width = int(original_width * scale)
                display_height = int(original_height * scale)
            
            # 设置窗口大小
            full_image_window.geometry(f"{display_width + 20}x{display_height + 60}")
            
            # 居中显示窗口
            x = (screen_width - display_width - 20) // 2
            y = (screen_height - display_height - 60) // 2
            full_image_window.geometry(f"{display_width + 20}x{display_height + 60}+{x}+{y}")
            
            # 创建Canvas显示图片
            canvas = tk.Canvas(full_image_window, width=display_width, height=display_height, bg="white")
            canvas.pack(padx=10, pady=10)
            
            # 缩放图片
            if display_width != original_width or display_height != original_height:
                img = img.resize((display_width, display_height), Image.Resampling.LANCZOS)
            
            # 显示图片
            photo = ImageTk.PhotoImage(img)
            canvas.create_image(display_width // 2, display_height // 2, image=photo, anchor=tk.CENTER)
            canvas.image = photo  # 保持引用
            
            # 添加信息标签
            info_text = f"尺寸: {original_width} x {original_height} 像素 | 文件: {os.path.basename(self.current_image_path)}"
            info_label = ttk.Label(full_image_window, text=info_text, font=("Arial", 9))
            info_label.pack(pady=5)
            
            # 添加关闭按钮
            close_button = ttk.Button(full_image_window, text="关闭 (ESC)", command=full_image_window.destroy)
            close_button.pack(pady=5)
            
            # 绑定ESC键关闭窗口
            full_image_window.bind("<Escape>", lambda e: full_image_window.destroy())
            full_image_window.focus_set()
            
        except Exception as e:
            messagebox.showerror("错误", f"打开大图失败: {str(e)}")

    def open_video_processor(self):
        if self.current_dialog is not None:
            try:
                self.current_dialog.lift()
                self.current_dialog.focus_force()
                return
            except Exception:
                self.current_dialog = None
        vp = tk.Toplevel(self.root)
        vp.title("视频处理")
        vp.geometry("1100x700")
        try:
            vp.state('zoomed')
        except Exception:
            try:
                sw = vp.winfo_screenwidth()
                sh = vp.winfo_screenheight()
                vp.geometry(f"{sw}x{sh}+0+0")
            except Exception:
                pass
        vp.transient(self.root)
        self.current_dialog = vp
        prev_source_folder = getattr(self.file_manager, 'source_folder', None)
        def on_close():
            self.current_dialog = None
            if self.video_preset_context and self.video_preset_context.get('window') == vp:
                self.video_preset_context = None
            vp.destroy()
            self.file_manager.set_source_folder(prev_source_folder)
        vp.protocol("WM_DELETE_WINDOW", on_close)
        self.file_manager.set_source_folder(None)

        main_frame = ttk.Frame(vp)
        main_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=10)

        left_frame = ttk.LabelFrame(main_frame, text="待处理视频")
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0,5))
        left_frame.config(width=320)
        try:
            left_frame.pack_propagate(False)
        except Exception:
            pass
        # 顶部源文件夹选择与刷新
        top_left_controls = ttk.Frame(left_frame)
        top_left_controls.pack(fill=tk.X, padx=5, pady=5)
        folder_label = ttk.Label(top_left_controls, text="未选择文件夹")
        folder_label.pack(side=tk.LEFT, padx=5)
        ttk.Button(top_left_controls, text="选择视频文件夹", command=lambda: choose_video_folder()).pack(side=tk.LEFT, padx=5)
        ttk.Button(top_left_controls, text="刷新列表", command=lambda: refresh_video_list()).pack(side=tk.LEFT, padx=5)
        # 搜索
        search_entry = ttk.Entry(left_frame)
        search_entry.pack(fill=tk.X, padx=5, pady=5)
        video_listbox = tk.Listbox(left_frame, exportselection=False)
        video_listbox.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        center_frame = ttk.LabelFrame(main_frame, text="选择缩略图（点击选择其中一张作为封面）")
        center_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)
        center_frame.config(width=520)
        try:
            center_frame.pack_propagate(False)
        except Exception:
            pass
        video_canvas = tk.Canvas(center_frame, bg="black", height=360)
        video_canvas.pack(fill=tk.X, padx=5, pady=(5,0))
        video_controls = ttk.Frame(center_frame)
        video_controls.pack(fill=tk.X, padx=5, pady=(0,5))
        video_play_btn = ttk.Button(video_controls, text="播放")
        video_play_btn.pack(side=tk.LEFT, padx=5)
        def open_with_system_player():
            sel = video_listbox.curselection()
            if not sel or sel[0] >= len(displayed_videos):
                messagebox.showwarning("警告", "请先选择一个视频")
                return
            path = displayed_videos[sel[0]]
            if not open_file_externally(path):
                messagebox.showerror("错误", "无法用系统播放器打开该视频")
        ttk.Button(video_controls, text="系统播放器打开", command=open_with_system_player).pack(side=tk.LEFT, padx=5)
        vp_video_seek_var = tk.DoubleVar(value=0)
        video_seek = ttk.Scale(video_controls, orient="horizontal", variable=vp_video_seek_var)
        video_seek.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        video_time_label = ttk.Label(video_controls, text="00:00 / 00:00")
        video_time_label.pack(side=tk.LEFT, padx=5)
        vp_state = {"cap": None, "total": 0, "fps": 0.0, "playing": False, "after_id": None, "seek_after_id": None}
        def vp_draw_frame(img):
            canvas_width = video_canvas.winfo_width() or 600
            canvas_height = video_canvas.winfo_height() or 360
            img.thumbnail((canvas_width - 20, canvas_height - 20), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            video_canvas.delete("all")
            x = canvas_width // 2
            y = canvas_height // 2
            video_canvas.create_image(x, y, image=photo, anchor=tk.CENTER)
            video_canvas.image = photo
        def vp_destroy_video():
            if vp_state["seek_after_id"]:
                try:
                    vp.after_cancel(vp_state["seek_after_id"])
                except Exception:
                    pass
                vp_state["seek_after_id"] = None
            if vp_state["after_id"]:
                try:
                    vp.after_cancel(vp_state["after_id"])
                except Exception:
                    pass
                vp_state["after_id"] = None
            if vp_state["cap"]:
                try:
                    vp_state["cap"].release()
                except Exception:
                    pass
                vp_state["cap"] = None
            vp_state["playing"] = False
            video_play_btn.config(text="播放")
        def vp_init_video(path):
            vp_destroy_video()
            cap = cv2.VideoCapture(path)
            vp_state["cap"] = cap
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            vp_state["total"] = total
            vp_state["fps"] = fps if fps and fps > 0 else 25.0
            vp_video_seek_var.set(0)
            try:
                video_seek.configure(from_=0, to=max(total - 1, 0))
            except Exception:
                pass
            video_play_btn.config(text="播放")
            video_time_label.config(text=self.format_time_label(0, total, vp_state["fps"]))
            if total > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = cap.read()
                if ok and frame is not None:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    img = Image.fromarray(rgb)
                    vp_draw_frame(img)
        def vp_update_frame():
            if not vp_state["cap"]:
                return
            ok, frame = vp_state["cap"].read()
            if not ok or frame is None:
                vp_state["playing"] = False
                video_play_btn.config(text="播放")
                return
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(rgb)
            vp_draw_frame(img)
            pos = int(vp_state["cap"].get(cv2.CAP_PROP_POS_FRAMES) or 0)
            vp_video_seek_var.set(pos)
            video_time_label.config(text=self.format_time_label(pos, vp_state["total"], vp_state["fps"]))
            if vp_state["playing"]:
                delay = int(1000 / vp_state["fps"]) if vp_state["fps"] > 0 else 40
                vp_state["after_id"] = vp.after(delay, vp_update_frame)
        def vp_toggle_play():
            vp_state["playing"] = not vp_state["playing"]
            video_play_btn.config(text="暂停" if vp_state["playing"] else "播放")
            if vp_state["playing"]:
                vp_update_frame()
            else:
                if vp_state["after_id"]:
                    try:
                        vp.after_cancel(vp_state["after_id"])
                    except Exception:
                        pass
                    vp_state["after_id"] = None
        def vp_on_seek(value):
            if not vp_state["cap"]:
                return
            try:
                pos = int(float(value))
            except Exception:
                pos = int(vp_video_seek_var.get() or 0)
            pos = max(0, min(vp_state["total"] - 1, pos))
            vp_video_seek_var.set(pos)
            if vp_state["seek_after_id"]:
                try:
                    vp.after_cancel(vp_state["seek_after_id"])
                except Exception:
                    pass
                vp_state["seek_after_id"] = None
            def do_seek(p=pos):
                if not vp_state["cap"]:
                    return
                vp_state["cap"].set(cv2.CAP_PROP_POS_FRAMES, p)
                if vp_state["playing"]:
                    video_time_label.config(text=self.format_time_label(p, vp_state["total"], vp_state["fps"]))
                else:
                    ok, frame = vp_state["cap"].read()
                    if ok and frame is not None:
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        img = Image.fromarray(rgb)
                        vp_draw_frame(img)
                        video_time_label.config(text=self.format_time_label(p, vp_state["total"], vp_state["fps"]))
                vp_state["seek_after_id"] = None
            vp_state["seek_after_id"] = vp.after(75, do_seek)
        video_seek.configure(command=lambda v: vp_on_seek(v))
        video_play_btn.configure(command=vp_toggle_play)
        thumbs_canvas = tk.Canvas(center_frame)
        thumbs_scroll_y = ttk.Scrollbar(center_frame, orient="vertical", command=thumbs_canvas.yview)
        thumbs_scroll_x = ttk.Scrollbar(center_frame, orient="horizontal", command=thumbs_canvas.xview)
        thumbs_inner = ttk.Frame(thumbs_canvas)
        thumbs_canvas.create_window((0,0), window=thumbs_inner, anchor="nw")
        thumbs_canvas.configure(yscrollcommand=thumbs_scroll_y.set, xscrollcommand=thumbs_scroll_x.set)
        thumbs_canvas.pack(fill=tk.BOTH, expand=True, padx=5, pady=(5,0))
        thumbs_scroll_y.pack(fill=tk.Y, side=tk.RIGHT, padx=0, pady=(5,0))
        thumbs_scroll_x.pack(fill=tk.X, side=tk.BOTTOM, padx=5, pady=(0,5))

        right_frame = ttk.LabelFrame(main_frame, text="分类信息")
        right_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5,0))

        preset_frame = ttk.LabelFrame(right_frame, text="预制选项")
        preset_frame.pack(fill=tk.X, padx=5, pady=5)
        video_preset_var = tk.StringVar(value="")
        video_preset_combo = ttk.Combobox(preset_frame, textvariable=video_preset_var, state="readonly", width=28)
        video_preset_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5, pady=5)
        video_preset_state = {"cache": {"items": [], "by_name": {}, "by_id": {}}}

        # 模特单选
        model_frame = ttk.LabelFrame(right_frame, text="选择模特（单选）")
        model_frame.pack(fill=tk.X, padx=5, pady=5)
        model_canvas, model_scrollbar, model_scrollable = self._create_scrollable_frame(model_frame)
        model_canvas.configure(height=44)
        model_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        model_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        selected_model = tk.StringVar()

        # 标签多选
        tag_frame = ttk.LabelFrame(right_frame, text="选择标签（多选）")
        tag_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        tag_canvas, tag_scrollbar, tag_scrollable = self._create_scrollable_frame(tag_frame)
        tag_canvas.configure(height=1120)
        tag_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tag_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        tag_vars = {}

        # 底部操作按钮（仅保留关闭）
        bottom_frame = ttk.Frame(vp)
        bottom_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=10)
        def refresh_thumbs():
            sel = video_listbox.curselection()
            if not sel:
                messagebox.showwarning("警告", "请先选择一个视频")
                return
            idx = sel[0]
            if idx >= len(displayed_videos):
                return
            path = displayed_videos[idx]
            generate_thumbnails(path)
        # 预览图下方工具栏（刷新/保存）
        thumbs_toolbar = ttk.Frame(center_frame)
        thumbs_toolbar.pack(fill=tk.X, padx=5, pady=(0,5))
        toolbar_top = ttk.Frame(thumbs_toolbar)
        toolbar_top.pack(fill=tk.X, pady=(0, 4))
        toolbar_bottom = ttk.Frame(thumbs_toolbar)
        toolbar_bottom.pack(fill=tk.X)
        toolbar_rows = get_video_processor_toolbar_layout()
        toolbar_frames = {
            key: toolbar_top for key in toolbar_rows[0]
        }
        toolbar_frames.update({
            key: toolbar_bottom for key in toolbar_rows[1]
        })

        refresh_btn = ttk.Button(toolbar_frames["refresh"], text="刷新预览图", command=refresh_thumbs)
        refresh_btn.pack(side=tk.LEFT, padx=5)
        ttk.Label(toolbar_frames["range"], text="范围(分钟)").pack(side=tk.LEFT, padx=(10,2))
        sample_range_var = tk.StringVar(value="5")
        sample_range_combo = ttk.Combobox(toolbar_frames["range"], textvariable=sample_range_var, values=["3","5","10"], width=4, state="readonly")
        sample_range_combo.pack(side=tk.LEFT, padx=(0,8))
        ttk.Label(toolbar_frames["start"], text="起点%").pack(side=tk.LEFT, padx=(10,2))
        start_pct_var = tk.StringVar(value="0")
        start_pct_combo = ttk.Combobox(toolbar_frames["start"], textvariable=start_pct_var, values=["0","5","10","15","20","30","40","50","60","70","80","90"], width=4, state="readonly")
        start_pct_combo.pack(side=tk.LEFT, padx=(0,8))
        ttk.Label(toolbar_frames["end"], text="终点%").pack(side=tk.LEFT, padx=(10,2))
        end_pct_var = tk.StringVar(value="100")
        end_pct_combo = ttk.Combobox(toolbar_frames["end"], textvariable=end_pct_var, values=["10","20","30","40","50","60","70","80","90","95","100"], width=4, state="readonly")
        end_pct_combo.pack(side=tk.LEFT, padx=(0,8))
        ttk.Label(toolbar_frames["count"], text="数量").pack(side=tk.LEFT, padx=(10,2))
        sample_count_var = tk.IntVar(value=18)
        sample_count_combo = ttk.Combobox(toolbar_frames["count"], textvariable=sample_count_var, values=[12,18,24,36,48,72], width=4, state="readonly")
        sample_count_combo.pack(side=tk.LEFT, padx=(0,8))
        ttk.Label(toolbar_frames["mode"], text="模式").pack(side=tk.LEFT, padx=(10,2))
        sample_mode_var = tk.StringVar(value="场景")
        sample_mode_combo = ttk.Combobox(toolbar_frames["mode"], textvariable=sample_mode_var, values=["均匀","场景"], width=6, state="readonly")
        sample_mode_combo.pack(side=tk.LEFT, padx=(0,8))
        save_btn = ttk.Button(toolbar_frames["save"], text="保存视频与缩略图")
        save_btn.pack(side=tk.LEFT, padx=5)
        stop_btn = ttk.Button(toolbar_frames["stop"], text="停止生成")
        stop_btn.pack(side=tk.LEFT, padx=5)
        auto_host_var = tk.BooleanVar(value=False)
        def toggle_auto_host():
            v = not bool(auto_host_var.get())
            auto_host_var.set(v)
            try:
                auto_btn.config(text=("取消托管" if v else "自动托管"))
            except Exception:
                pass
        auto_btn = ttk.Button(toolbar_frames["auto_host"], text="自动托管", command=toggle_auto_host)
        auto_btn.pack(side=tk.LEFT, padx=5)
        gen_label = ttk.Label(toolbar_frames["status"], text="")
        gen_label.pack(side=tk.LEFT, padx=8)
        cancel_btn = ttk.Button(bottom_frame, text="关闭", command=on_close)
        cancel_btn.pack(side=tk.RIGHT, padx=5)

        displayed_videos = []
        thumbs_photos = []
        thumbs_images = []
        thumb_widgets = []  # [{canvas: Canvas}]
        selected_thumb_index = {'idx': 0}
        gen_state = {"cap": None, "positions": [], "i": 0, "cancel": False, "after_id": None, "busy": False, "q": None, "thread": None, "done": False, "expected": 0, "received": 0, "run_id": 0}

        def refresh_video_preset_controls():
            cache = self._load_presets('video')
            video_preset_state["cache"] = cache
            names = [''] + [item['name'] for item in cache['items']]
            video_preset_combo['values'] = names
            if video_preset_var.get() not in cache['by_name']:
                video_preset_var.set('')

        def apply_selected_video_preset(event=None):
            name = (video_preset_var.get() or '').strip()
            if not name:
                return
            cache = video_preset_state["cache"] or self._load_presets('video')
            preset = cache['by_name'].get(name)
            if not preset:
                messagebox.showerror("错误", "未找到选中的视频预制", parent=vp)
                refresh_video_preset_controls()
                return
            try:
                full_preset = self.db.get_preset('video', preset['preset_id'])
                if not full_preset:
                    raise ValueError("预制不存在或已删除")
                self._apply_preset_tags_to_vars('video', full_preset, tag_vars=tag_vars)
                gen_label.config(text=f"已应用预制：{full_preset['name']}")
            except Exception as e:
                messagebox.showerror("错误", f"应用预制失败：\n{str(e)}", parent=vp)
                refresh_video_preset_controls()

        def on_video_preset_mousewheel(event):
            if not (event.state & 0x0004):
                return None
            step = -1 if event.delta > 0 else 1
            self._cycle_preset_selection(
                video_preset_var,
                'video',
                step,
                lambda: apply_selected_video_preset(),
                combo=video_preset_combo,
            )
            return "break"

        def save_current_video_preset():
            tag_ids = self._get_selected_tag_ids(tag_vars)
            if not tag_ids:
                messagebox.showwarning("警告", "请先勾选至少一个标签", parent=vp)
                return
            name = simpledialog.askstring("保存为预制", "请输入视频预制名称（50字内）:", parent=vp)
            if name is None:
                return
            try:
                preset_id = self.db.create_preset('video', name=name, sort_order=len(video_preset_state["cache"].get('items', [])), tags=tag_ids)
                refresh_video_preset_controls()
                preset = self.db.get_preset('video', preset_id)
                if preset:
                    video_preset_var.set(preset['name'])
                gen_label.config(text=f"视频预制已保存：{name.strip()}")
            except Exception as e:
                messagebox.showerror("错误", f"保存预制失败：\n{str(e)}", parent=vp)

        def overwrite_current_video_preset():
            try:
                updated = self._overwrite_selected_preset(
                    'video',
                    video_preset_var.get(),
                    self._get_selected_tag_ids(tag_vars),
                    parent=vp,
                    tag_vars=tag_vars,
                )
                if updated:
                    refresh_video_preset_controls()
                    video_preset_var.set(updated['name'])
                    gen_label.config(text=f"视频预制已覆盖：{updated['name']}")
            except Exception as e:
                messagebox.showerror("错误", f"覆盖预制失败：\n{str(e)}", parent=vp)

        ttk.Button(preset_frame, text="保存为预制", command=save_current_video_preset).pack(side=tk.LEFT, padx=5, pady=5)
        ttk.Button(preset_frame, text="覆盖当前预制", command=overwrite_current_video_preset).pack(side=tk.LEFT, padx=5, pady=5)
        ttk.Button(
            preset_frame,
            text="管理预制",
            command=lambda: self.open_preset_manager('video', parent=vp, on_change=refresh_video_preset_controls)
        ).pack(side=tk.LEFT, padx=5, pady=5)
        video_preset_combo.bind('<<ComboboxSelected>>', apply_selected_video_preset)
        self.video_preset_context = {
            "window": vp,
            "var": video_preset_var,
            "combo": video_preset_combo,
            "apply": lambda: apply_selected_video_preset(),
        }

        def load_models_tags():
            for w in model_scrollable.winfo_children():
                w.destroy()
            for w in tag_scrollable.winfo_children():
                w.destroy()
            models = self.db.get_active_models()
            for m in models:
                rb = ttk.Radiobutton(model_scrollable, text=m['name'], variable=selected_model, value=m['id'])
                rb.pack(anchor=tk.W, padx=5, pady=2)
            if self.last_selected_model_id:
                selected_model.set(self.last_selected_model_id)
            tags = self.db.get_tags_with_category_name(only_active=False)
            tag_vars.clear()
            groups = {}
            ordered_keys = []
            for t in tags:
                key = t.get('category_id') or 'UNCATEGORIZED'
                if key not in groups:
                    groups[key] = {'name': t.get('category_name') or '未分类', 'tags': []}
                    ordered_keys.append(key)
                groups[key]['tags'].append(t)
            max_cols = 8
            for key in ordered_keys:
                group = groups[key]
                section = ttk.LabelFrame(tag_scrollable, text=group['name'])
                section.pack(fill=tk.X, expand=False, padx=2, pady=2)
                for c in range(max_cols):
                    section.grid_columnconfigure(c, weight=1)
                for i, t in enumerate(group['tags']):
                    v = tk.BooleanVar()
                    if t['id'] in self.last_selected_tag_ids:
                        v.set(True)
                    tag_vars[t['id']] = v
                    cb = ttk.Checkbutton(section, text=t['name'], variable=v)
                    cb.grid(row=i // max_cols, column=i % max_cols, padx=2, pady=1, sticky="w")

        def refresh_video_list():
            video_listbox.delete(0, tk.END)
            displayed_videos.clear()
            files = self.file_manager.get_video_files()
            # 与图片列表、批量导入同一份自然序实现
            files = _sorted_by_name(files)
            s = search_entry.get().lower()
            for p in files:
                name = os.path.basename(p)
                if s and s not in (name.lower()+p.lower()):
                    continue
                video_listbox.insert(tk.END, name)
                displayed_videos.append(p)
            # 更新文件夹标签
            cur_folder = getattr(self.file_manager, 'source_folder', None)
            if cur_folder:
                folder_label.config(text=f"源文件夹: {os.path.basename(cur_folder)}")
            else:
                folder_label.config(text="未选择文件夹")

        def choose_video_folder():
            folder = filedialog.askdirectory(title="选择包含视频的文件夹")
            if folder:
                self.file_manager.set_source_folder(folder)
                folder_label.config(text=f"源文件夹: {os.path.basename(folder)}")
                refresh_video_list()

        def generate_thumbnails(path, count=12):
            # 重入保护：先取消上一轮的 after 回调并通知旧 worker 退出，
            # 避免新旧生成任务共享 gen_state 导致混帧/重复绘制
            if gen_state.get("after_id"):
                try:
                    vp.after_cancel(gen_state["after_id"])
                except Exception:
                    pass
                gen_state["after_id"] = None
            if gen_state.get("busy"):
                gen_state["cancel"] = True
            for w in thumbs_inner.winfo_children():
                w.destroy()
            thumbs_photos.clear()
            thumbs_images.clear()
            thumb_widgets.clear()
            gen_state["cancel"] = False
            gen_state["i"] = 0
            gen_state["busy"] = True
            gen_state["done"] = False
            gen_state["received"] = 0
            gen_state["q"] = queue.Queue(maxsize=8)
            gen_state["run_id"] = gen_state.get("run_id", 0) + 1
            my_run = gen_state["run_id"]
            # 音频文件无需生成缩略图，直接跳过
            try:
                ext = os.path.splitext(path)[1].lower()
            except Exception:
                ext = ""
            if ext in {'.mp3', '.m4a'}:
                gen_state["busy"] = False
                gen_state["done"] = True
                gen_state["received"] = 0
                refresh_btn.config(state=tk.NORMAL)
                stop_btn.config(state=tk.DISABLED)
                gen_label.config(text="音频文件无需生成缩略图")
                return
            refresh_btn.config(state=tk.DISABLED)
            stop_btn.config(state=tk.NORMAL)
            cap = cv2.VideoCapture(path)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total <= 0:
                try:
                    cap.release()
                except Exception:
                    pass
                gen_state["busy"] = False
                refresh_btn.config(state=tk.NORMAL)
                stop_btn.config(state=tk.DISABLED)
                gen_label.config(text="")
                return
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if not fps or fps <= 0:
                fps = 25.0
            try:
                cap.release()
            except Exception:
                pass
            fs = 0
            try:
                fs = os.path.getsize(path) if os.path.exists(path) else 0
            except Exception:
                fs = 0
            duration_sec = 0.0
            try:
                duration_sec = float(total) / float(fps) if fps > 0 else 0.0
            except Exception:
                duration_sec = 0.0
            try:
                sp = int(start_pct_var.get()) if start_pct_var.get() else 0
            except Exception:
                sp = 0
            try:
                ep = int(end_pct_var.get()) if end_pct_var.get() else 100
            except Exception:
                ep = 100
            sp = max(0, min(100, sp))
            ep = max(0, min(100, ep))
            if ep <= sp:
                ep = min(100, sp + 5)
            # 采样数量由 UI 指定
            try:
                desired_count = int(sample_count_var.get()) if sample_count_var.get() else count
            except Exception:
                desired_count = count
            desired_count = max(1, min(72, desired_count))
            mode = (sample_mode_var.get() or "场景").strip()
            cache_key = build_video_preview_cache_key(
                path,
                sp,
                ep,
                desired_count,
                mode,
            )
            try:
                import random
                seg_start = max(0, int(total * (sp / 100.0)))
                seg_end = min(total, int(total * (ep / 100.0)))
                margin = max(1, int(fps * 0.5))
                seg_start = min(seg_start + margin, max(0, seg_end - 1))
                seg_end = max(seg_start + 1, seg_end)
                usable = max(1, seg_end - seg_start - margin)
                c = desired_count
                step = max(1, int(usable / c))
                positions = []
                for i in range(c):
                    base = seg_start + i * step
                    jitter = max(1, int(step * 0.15))
                    pos = base + random.randint(-jitter, jitter)
                    positions.append(max(0, min(seg_end - 1, pos)))
            except Exception:
                seg_start = max(0, int(total * (sp / 100.0)))
                seg_end = min(total, int(total * (ep / 100.0)))
                positions = [max(seg_start, min(seg_end - 1, int(seg_start + (i/(desired_count+1)) * (seg_end - seg_start)))) for i in range(1, desired_count+1)]
            try:
                first_pos = 0
                positions = [first_pos] + [p for p in positions if p != first_pos]
                positions = positions[:desired_count]
            except Exception:
                pass
            canvas_w = 180
            canvas_h = 120
            cols = 4
            def draw_selection(canvas):
                canvas.delete('sel_border')
                canvas.create_rectangle(2, 2, canvas_w-2, canvas_h-2, outline='red', width=2, tags='sel_border')
            def clear_selection():
                for tw in thumb_widgets:
                    tw['canvas'].delete('sel_border')
            def make_thumb(idx, display_img, full_img):
                photo = ImageTk.PhotoImage(display_img)
                frame = tk.Frame(thumbs_inner, bd=0)
                r = idx // cols
                c = idx % cols
                frame.grid(row=r, column=c, padx=5, pady=5, sticky="n")
                c = tk.Canvas(frame, width=canvas_w, height=canvas_h, bg='white', highlightthickness=0)
                c.pack()
                c.create_image(canvas_w//2, canvas_h//2, image=photo, anchor=tk.CENTER)
                c.image = photo
                def on_click(e=None):
                    selected_thumb_index['idx'] = idx
                    clear_selection()
                    draw_selection(c)
                c.bind('<Button-1>', on_click)
                thumbs_photos.append(photo)
                thumbs_images.append(full_img)
                thumb_widgets.append({'canvas': c})
            cached_items = self.video_preview_cache.get(cache_key)
            if cached_items:
                for idx, display_img, full_img in cached_items:
                    make_thumb(idx, display_img, full_img)
                if thumbs_inner.winfo_children():
                    selected_thumb_index['idx'] = 0
                    if thumb_widgets:
                        draw_selection(thumb_widgets[0]['canvas'])
                try:
                    thumbs_inner.update_idletasks()
                    thumbs_canvas.configure(scrollregion=thumbs_canvas.bbox('all'))
                except Exception:
                    pass
                gen_state["busy"] = False
                gen_state["done"] = True
                gen_state["received"] = len(cached_items)
                refresh_btn.config(state=tk.NORMAL)
                stop_btn.config(state=tk.DISABLED)
                gen_label.config(text=f"已从缓存加载 {len(cached_items)} 张")
                return
            gen_state["positions"] = positions
            gen_state["expected"] = len(positions)
            gen_state["q"] = queue.Queue(maxsize=min(64, max(8, gen_state["expected"])))
            preview_results = []
            gen_label.config(text=f"生成中 0/{gen_state['expected']}")
            def finish():
                gen_state["cap"] = None
                gen_state["after_id"] = None
                gen_state["busy"] = False
                if thumbs_inner.winfo_children():
                    selected_thumb_index['idx'] = 0
                    if thumb_widgets:
                        draw_selection(thumb_widgets[0]['canvas'])
                try:
                    thumbs_inner.update_idletasks()
                    thumbs_canvas.configure(scrollregion=thumbs_canvas.bbox('all'))
                except Exception:
                    pass
                refresh_btn.config(state=tk.NORMAL)
                stop_btn.config(state=tk.DISABLED)
                gen_label.config(text="")
                if preview_results and not gen_state["cancel"]:
                    self.video_preview_cache.set(cache_key, list(preview_results))
                try:
                    if auto_host_var.get() and thumbs_images:
                        vp.after(0, lambda: (auto_host_var.get() and save_btn.invoke()))
                except Exception:
                    pass
            def worker():
                try:
                    local_cap = cv2.VideoCapture(path)
                    if not local_cap.isOpened():
                        try:
                            local_cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
                        except Exception:
                            pass
                    accepted = 0
                    prev_small = None
                    # 阈值随数量调整
                    min_diff = 10 if gen_state["expected"] > 18 else 12
                    for i, pos in enumerate(gen_state["positions"]):
                        if my_run != gen_state.get("run_id"):
                            break  # 已被新任务取代
                        if gen_state["cancel"]:
                            break
                        local_cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
                        ok, frame = local_cap.read()
                        retry_count = 0
                        while (not ok or frame is None) and retry_count < 2:
                            local_cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
                            ok, frame = local_cap.read()
                            retry_count += 1
                        if not ok or frame is None:
                            continue
                        try:
                            h, w = frame.shape[:2]
                            maxw = 1024
                            if w > maxw:
                                scale = maxw / float(w)
                                new_w = int(w * scale)
                                new_h = int(h * scale)
                                frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
                            if mode == "场景":
                                try:
                                    small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64,64), interpolation=cv2.INTER_AREA)
                                    if prev_small is None:
                                        accept = True
                                    else:
                                        diff = cv2.absdiff(small, prev_small)
                                        mean_diff = float(diff.mean())
                                        accept = mean_diff >= min_diff
                                    if accept:
                                        prev_small = small
                                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                                        pil_img = Image.fromarray(rgb)
                                        display_img, full_img = build_video_preview_images(
                                            pil_img,
                                            display_size=(canvas_w - 10, canvas_h - 10),
                                            full_max_width=1024,
                                        )
                                        gen_state["q"].put((i, display_img, full_img))
                                        accepted += 1
                                        if accepted >= gen_state["expected"]:
                                            break
                                    else:
                                        remaining_slots = gen_state["expected"] - accepted
                                        remaining_positions = gen_state["expected"] - (i + 1)
                                        if remaining_slots > remaining_positions:
                                            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                                            pil_img = Image.fromarray(rgb)
                                            display_img, full_img = build_video_preview_images(
                                                pil_img,
                                                display_size=(canvas_w - 10, canvas_h - 10),
                                                full_max_width=1024,
                                            )
                                            gen_state["q"].put((i, display_img, full_img))
                                            accepted += 1
                                            if accepted >= gen_state["expected"]:
                                                break
                                        else:
                                            continue
                                except Exception:
                                    # 回退均匀
                                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                                    pil_img = Image.fromarray(rgb)
                                    display_img, full_img = build_video_preview_images(
                                        pil_img,
                                        display_size=(canvas_w - 10, canvas_h - 10),
                                        full_max_width=1024,
                                    )
                                    gen_state["q"].put((i, display_img, full_img))
                            else:
                                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                                pil_img = Image.fromarray(rgb)
                                display_img, full_img = build_video_preview_images(
                                    pil_img,
                                    display_size=(canvas_w - 10, canvas_h - 10),
                                    full_max_width=1024,
                                )
                                gen_state["q"].put((i, display_img, full_img))
                        except Exception:
                            pass
                finally:
                    if my_run == gen_state.get("run_id"):
                        gen_state["done"] = True
                    try:
                        local_cap.release()
                    except Exception:
                        pass
            def consume():
                if my_run != gen_state.get("run_id"):
                    return  # 已被新任务取代，放弃本轮
                consumed = 0
                while consumed < 6:
                    try:
                        i, display_img, full_img = gen_state["q"].get_nowait()
                    except Exception:
                        break
                    if my_run != gen_state.get("run_id"):
                        return
                    make_thumb(i, display_img, full_img)
                    preview_results.append((i, display_img, full_img))
                    gen_state["received"] += 1
                    consumed += 1
                if my_run != gen_state.get("run_id"):
                    return
                if gen_state["cancel"] or (gen_state["done"] and gen_state["q"].empty()):
                    finish()
                    return
                gen_label.config(text=f"生成中 {gen_state['received']}/{gen_state['expected']}")
                gen_state["after_id"] = vp.after(30, consume)
            gen_state["thread"] = threading.Thread(target=worker, daemon=True)
            gen_state["thread"].start()
            consume()
        def stop_generate():
            gen_state["cancel"] = True
            stop_btn.config(command=stop_generate)
            gen_label.config(text="正在取消")
            stop_btn.config(state=tk.DISABLED)

        def on_select_video(event=None):
            sel = video_listbox.curselection()
            if not sel:
                return
            idx = sel[0]
            if idx >= len(displayed_videos):
                return
            path = displayed_videos[idx]
            vp_init_video(path)
            generate_thumbnails(path)

        def do_save():
            sel = video_listbox.curselection()
            if not sel:
                messagebox.showwarning("警告", "请先选择一个视频")
                return
            try:
                vp_destroy_video()
            except Exception:
                pass
            if not selected_model.get():
                messagebox.showwarning("警告", "请选择一个模特")
                return
            vid_path = displayed_videos[sel[0]]
            _, ext = os.path.splitext(vid_path)
            ext_l = ext.lower()
            media_kind = self._media_kind_for_path(vid_path, ext_l)
            if media_kind == MEDIA_KIND_UNKNOWN:
                if ext_l in self.AUDIO_EXTENSIONS:
                    media_kind = MEDIA_KIND_AUDIO
                elif ext_l in self.VIDEO_EXTENSIONS:
                    media_kind = MEDIA_KIND_VIDEO
            if not thumbs_images and media_kind != MEDIA_KIND_AUDIO:
                messagebox.showwarning("警告", "请先生成并选择缩略图")
                return
            model_id = selected_model.get()
            tag_ids = [tid for tid,var in tag_vars.items() if var.get()]
            # 主线程读取 Tk 变量（后台线程不得访问 Tk 解释器）
            preset_name = video_preset_var.get()
            # 主线程快照缩略图引用：保存期间用户可能重新生成缩略图（thumbs_images.clear()），
            # 后台线程再读列表会 IndexError，导致文件已移动但 DB 未更新
            thumb_snapshot = None
            if thumbs_images:
                idx = selected_thumb_index['idx']
                if idx < 0 or idx >= len(thumbs_images):
                    idx = 0
                thumb_snapshot = thumbs_images[idx]
            def save_worker():
                try:
                    file_size = os.path.getsize(vid_path) if os.path.exists(vid_path) else None
                    # 记录本次保存前该源文件是否已入库,异常兜底时只删本次新建的记录
                    pre_existing = bool(self.db.get_file(vid_path))
                    file_id = self.db.add_file(vid_path, file_name=os.path.basename(vid_path), file_size=file_size, media_kind=media_kind)
                    # 目录规则统一走 _resolve_good_subfolder。这里原本内联手抄了一份，且
                    # 只统计 self.VIDEO_EXTENSIONS —— 同一文件夹里若有 .mp3/.m4a，
                    # 与批量导入会得出不同的计数，导致滚动序号的时机不一致。
                    _, ext = os.path.splitext(vid_path)
                    target_folder = self._resolve_good_subfolder(model_id, ext.lower(), media_kind)
                    new_filename = f"{file_id}{ext}"
                    new_path = os.path.join(target_folder, new_filename)
                    if os.path.exists(new_path):
                        # 目标已存在(重复保存同一源文件):加时间戳后缀,不覆盖已有文件
                        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                        new_filename = f"{file_id}_{timestamp}{ext}"
                        new_path = os.path.join(target_folder, new_filename)
                    shutil.move(vid_path, new_path)
                    if thumb_snapshot is not None and media_kind == MEDIA_KIND_VIDEO:
                        full_img = thumb_snapshot
                        out_img = full_img.copy() if hasattr(full_img, 'copy') else full_img
                        if out_img is None:
                            out_img = thumb_snapshot
                        if out_img.mode not in ("RGB", "RGBA"):
                            out_img = out_img.convert("RGB")
                        max_w = 1280
                        if out_img.width > max_w or out_img.height > max_w:
                            out_img.thumbnail((max_w, max_w), Image.Resampling.LANCZOS)
                        thumb_filename = f"{file_id}_thumb.jpg"
                        thumb_path = os.path.join(target_folder, thumb_filename)
                        try:
                            out_img.save(thumb_path, format='JPEG', quality=90, optimize=True, progressive=True, subsampling=0)
                        except Exception:
                            out_img.save(thumb_path, format='JPEG', quality=90)
                        self.db.update_file_thumbnail(file_id, thumb_path)
                    self.db.update_file(file_id, file_path=new_path, file_name=new_filename, file_size=os.path.getsize(new_path), media_kind=media_kind)
                    try:
                        self.db.save_video_data(file_id, new_path)
                    except Exception:
                        pass
                    self.db.set_file_models(file_id, [model_id])
                    self.db.set_file_tags(file_id, tag_ids)
                    def after_success():
                        # 恢复预设标签等 Tk 变量操作必须在主线程执行
                        current_video_preset = self._restore_current_preset_tags(
                            'video',
                            preset_name=preset_name,
                            tag_vars=tag_vars,
                        )
                        if not current_video_preset:
                            self.last_selected_tag_ids = list(tag_ids)
                        self.last_selected_model_id = model_id
                        refresh_video_list()
                        if displayed_videos:
                            next_idx = sel[0]
                            if next_idx >= len(displayed_videos):
                                next_idx = len(displayed_videos) - 1
                            if next_idx >= 0:
                                try:
                                    video_listbox.selection_clear(0, tk.END)
                                    video_listbox.selection_set(next_idx)
                                    video_listbox.activate(next_idx)
                                    video_listbox.see(next_idx)
                                    on_select_video()
                                except Exception:
                                    pass
                        save_btn.config(state=tk.NORMAL)
                    vp.after(0, after_success)
                except Exception as e:
                    err_msg = str(e)
                    # 中途失败兜底:记录为本次新建且已入库时删除,避免残留指向无效路径的记录
                    # (move 已成功时视频文件保留在目标目录,可手动找回)
                    if file_id and not pre_existing:
                        try:
                            self.db.delete_file(file_id)
                        except Exception:
                            pass
                    def after_fail(msg=err_msg):
                        messagebox.showerror("错误", f"保存失败:\n{msg}")
                        save_btn.config(state=tk.NORMAL)
                    vp.after(0, after_fail)
            save_btn.config(state=tk.DISABLED)
            t = threading.Thread(target=save_worker, daemon=True)
            t.start()

        video_listbox.bind('<<ListboxSelect>>', on_select_video)
        search_entry.bind('<KeyRelease>', lambda e: refresh_video_list())
        save_btn.config(command=do_save)
        # Ctrl+S 快捷键保存（与按钮行为一致：保存进行中忽略重复触发）
        def on_save_shortcut(e):
            if str(save_btn['state']) == 'disabled':
                return 'break'
            do_save()
            return 'break'
        vp.bind('<Control-s>', on_save_shortcut)
        # 高亮选中样式
        style = ttk.Style(vp)
        style.configure('Selected.TFrame', bordercolor='blue')
        load_models_tags()
        refresh_video_preset_controls()
        # 初始化文件夹标签显示
        if getattr(self.file_manager, 'source_folder', None):
            folder_label.config(text=f"源文件夹: {os.path.basename(self.file_manager.source_folder)}")
        refresh_video_list()
        def on_close2():
            # 先停止后台缩略图生成：取消 consume 循环并通知 worker 线程退出，
            # 否则 worker 继续解码且 consume 在已销毁的 Toplevel 上 after() 会抛 TclError
            try:
                if gen_state.get("after_id"):
                    vp.after_cancel(gen_state["after_id"])
                    gen_state["after_id"] = None
                gen_state["cancel"] = True
                gen_state["busy"] = False
            except Exception:
                pass
            try:
                vp_destroy_video()
            except Exception:
                pass
            on_close()
        vp.protocol("WM_DELETE_WINDOW", on_close2)
        try:
            cancel_btn.config(command=on_close2)
        except Exception:
            pass
    
    def maintain_sash_position(self):
        """维护PanedWindow的分割位置，确保下半部分始终有足够的可见空间"""
        try:
            if not hasattr(self, 'left_paned'):
                return
            
            self.left_paned.update_idletasks()
            height = self.left_paned.winfo_height()
            
            if height <= 0:
                return
            
            # 获取当前sash位置
            try:
                current_pos = self.left_paned.sashpos(0)
            except Exception:
                current_pos = None
            
            # 计算最小sash位置（确保下半部分至少有35%的空间，至少400像素，保证按钮区域可见）
            min_bottom_height = max(400, int(height * 0.35))  # 下半部分最小高度（像素或35%）
            max_sash_pos = height - min_bottom_height  # sash的最大位置（超过这个位置，下半部分就太小了）
            
            # 如果sash位置无效、太大（下半部分太小）或太小（下半部分太大），调整到合理位置
            needs_adjustment = False
            if current_pos is None:
                needs_adjustment = True
            elif current_pos > max_sash_pos:
                # sash位置太大，下半部分太小
                needs_adjustment = True
            elif current_pos < int(height * 0.50):
                # sash位置太小，下半部分太大（虽然不常见，但也需要调整）
                needs_adjustment = True
            
            if needs_adjustment:
                # 设置目标位置：上半部分65%，下半部分35%
                target_pos = int(height * 0.65)
                target_pos = min(target_pos, max_sash_pos)
                target_pos = max(target_pos, 0)
                
                try:
                    self.left_paned.sashpos(0, target_pos)
                    # 验证设置是否成功
                    self.root.after(50, lambda: self.verify_sash_position(target_pos))
                except Exception as e:
                    # 如果设置失败，稍后重试
                    self.root.after(100, self.maintain_sash_position)
            # 不再维护左右分栏（已恢复垂直布局）
        except Exception as e:
            # 静默处理错误，避免影响主流程
            pass
    
    def verify_sash_position(self, expected_pos):
        try:
            if not hasattr(self, 'left_paned'):
                return
            actual_pos = self.left_paned.sashpos(0)
            if actual_pos is None or abs(actual_pos - expected_pos) > 20:
                self.maintain_sash_position()
        except Exception:
            pass
    
    def update_image_info(self):
        """更新图片信息显示"""
        if not self.current_image_path:
            return
        
        # 更新基本信息
        info_text = f"文件: {os.path.basename(self.current_image_path)}\n"
        info_text += f"路径: {self.current_image_path}\n"
        info_text += f"进度: {self.current_image_index + 1}/{len(self.image_files)}\n"
        
        # 如果文件记录存在，显示更多信息
        if self.current_file_id:
            file_record = self.db.get_file_by_id(self.current_file_id)
            if file_record:
                if file_record['file_size']:
                    size_mb = file_record['file_size'] / (1024 * 1024)
                    info_text += f"大小: {size_mb:.2f} MB\n"
                if file_record.get('file_type'):
                    info_text += f"类型: {file_record.get('file_type')}\n"
                try:
                    w = file_record.get('image_width')
                    h = file_record.get('image_height')
                    if w and h:
                        info_text += f"分辨率: {w}x{h}\n"
                except Exception:
                    pass
                try:
                    vw = file_record.get('video_width')
                    vh = file_record.get('video_height')
                    dur = file_record.get('duration_ms')
                    if vw and vh:
                        info_text += f"视频分辨率: {vw}x{vh}\n"
                    if dur:
                        info_text += f"时长: {self.format_time_label_ms(dur, dur)}\n"
                except Exception:
                    pass
        else:
            # 文件记录不存在，显示未保存状态
            info_text += "状态: 未保存到数据库\n"
        
        self.info_label.config(text=info_text)
        
        # 刷新分类选择UI
        self.refresh_classification_ui()
    
    def refresh_classification_ui(self):
        """刷新分类选择UI"""
        # 清除现有的复选框
        for widget in self.model_scrollable_frame.winfo_children():
            widget.destroy()
        for widget in self.tag_scrollable_frame.winfo_children():
            widget.destroy()
        
        # 清除单选按钮变量（不需要clear，因为使用StringVar）
        self.tag_vars.clear()
        
        if not self.current_image_path:
            return
        
        # 获取有效的模特和标签
        all_models = self.db.get_active_models()
        all_tags = self.db.get_tags_with_category_name(only_active=True)
        
        # 获取当前文件的分类（如果文件记录存在）
        # 二筛模式：不再读取该文件原来的标签，直接用记忆的新标签；模特仍读取当前记录便于保持
        secondary_mode = getattr(self, 'secondary_mode', None) and self.secondary_mode.get()
        current_model_id = None  # 改为单选，存储单个ID
        current_tag_ids = set()
        if self.current_file_id:
            current_models = self.db.get_file_models(self.current_file_id)
            if not secondary_mode:
                current_tags = self.db.get_file_tags(self.current_file_id)
                current_tag_ids = {t['id'] for t in current_tags}
            # 如果有模特，取第一个（单选）
            if current_models:
                current_model_id = current_models[0]['id']
        
        # 如果当前图片没有分类，使用上一次的选择
        if not current_model_id and self.last_selected_model_id:
            current_model_id = self.last_selected_model_id
        if not current_tag_ids and self.last_selected_tag_ids:
            current_tag_ids = set(self.last_selected_tag_ids)
        
        # 创建模特单选按钮（横向换行排列）
        max_cols = 4  # 每行最多显示4个
        # 先配置所有列的权重
        for c in range(max_cols):
            self.model_scrollable_frame.grid_columnconfigure(c, weight=1)
        
        row = 0
        col = 0
        for model in all_models:
            radiobutton = ttk.Radiobutton(
                self.model_scrollable_frame, 
                text=model['name'], 
                variable=self.model_var,
                value=model['id']
            )
            radiobutton.grid(row=row, column=col, padx=5, pady=2, sticky="w")
            
            # 设置默认选中
            if model['id'] == current_model_id:
                self.model_var.set(model['id'])
            
            col += 1
            if col >= max_cols:
                col = 0
                row += 1
        
        # 如果没有选中任何模特，且上一次有选择，则选中上一次的
        if not self.model_var.get() and self.last_selected_model_id:
            self.model_var.set(self.last_selected_model_id)
        
        max_cols = 8
        groups = {}
        ordered_keys = []
        for tag in all_tags:
            key = tag.get('category_id') or 'UNCATEGORIZED'
            if key not in groups:
                groups[key] = {'name': tag.get('category_name') or '未分类', 'tags': []}
                ordered_keys.append(key)
            groups[key]['tags'].append(tag)
        for key in ordered_keys:
            group = groups[key]
            section = ttk.LabelFrame(self.tag_scrollable_frame, text=group['name'])
            section.pack(fill=tk.X, expand=False, padx=2, pady=2)
            for c in range(max_cols):
                section.grid_columnconfigure(c, weight=1)
            for i, tag in enumerate(group['tags']):
                var = tk.BooleanVar()
                self.tag_vars[tag['id']] = var
                if tag['id'] in current_tag_ids:
                    var.set(True)
                cb = ttk.Checkbutton(section, text=tag['name'], variable=var)
                cb.grid(row=i // max_cols, column=i % max_cols, padx=2, pady=1, sticky="w")
        
        # 更新Canvas滚动区域
        self.root.update_idletasks()
        if hasattr(self, 'model_canvas'):
            self.model_canvas.configure(scrollregion=self.model_canvas.bbox("all"))
        if hasattr(self, 'tag_canvas'):
            self.tag_canvas.configure(scrollregion=self.tag_canvas.bbox("all"))
    
    def save_image(self, silent=False):
        """保存当前图片到数据库,成功返回 True,失败返回 False"""
        if self._saving:
            # 重入保护：自动保存的 after 回调与用户双击保存按钮可能并发触发
            if not silent:
                messagebox.showinfo("提示", "正在保存中，请稍候")
            return False
        if not self.current_image_path:
            if not silent:
                messagebox.showwarning("警告", "请先选择一张图片")
            return False

        # 二筛模式：只更新数据库标签/模特，不读取MD5、不移动文件
        if getattr(self, 'secondary_mode', None) and self.secondary_mode.get():
            return self._save_secondary(silent=silent)

        if not os.path.exists(self.current_image_path):
            if not silent:
                messagebox.showerror("错误", "图片文件不存在")
            return False

        # 检查是否选择了标签和模特
        if not hasattr(self, 'model_var') or not hasattr(self, 'tag_vars'):
            if not silent:
                messagebox.showwarning("警告", "请先选择标签和模特")
            return False

        # 获取选中的模特（单选）
        selected_model_id = self.model_var.get()
        if not selected_model_id:
            if not silent:
                messagebox.showwarning("警告", "请选择一个模特")
            return False
        selected_model_ids = [selected_model_id]  # 转换为列表以兼容后续代码
        
        # 获取选中的标签（可选）
        selected_tag_ids = [tag_id for tag_id, var in self.tag_vars.items() if var.get()]

        self._saving = True
        try:
            # 保存时自动识别类型：优先文件内容，失败回退扩展名
            _, _ext = os.path.splitext(self.current_image_path)
            _ext_l = _ext.lower()
            media_kind = self._media_kind_for_path(self.current_image_path, _ext_l)

            # 首次保存时计算一次MD5,同时传给 add_file 与 save_image_data,避免重复读取大文件
            md5_value = None
            if not self.current_file_id:
                md5_value = compute_md5(self.current_image_path)
                self.current_file_id = self.db.add_file(self.current_image_path, md5_value=md5_value, media_kind=media_kind)
            
            # 获取第一个选中的模特ID（用于创建文件夹）
            model_id = selected_model_ids[0]
            
            base_folder = os.path.join(get_data_root(), "good", str(model_id))
            os.makedirs(base_folder, exist_ok=True)
            subs = []
            try:
                subs = [n for n in os.listdir(base_folder) if os.path.isdir(os.path.join(base_folder, n)) and n.isdigit()]
            except Exception:
                subs = []
            if not subs:
                sub_name = "001"
            else:
                last = sorted(subs)[-1]
                last_folder = os.path.join(base_folder, last)
                try:
                    cnt = sum(1 for f in os.listdir(last_folder) if os.path.isfile(os.path.join(last_folder, f)) and os.path.splitext(f)[1].lower() in (self.IMAGE_EXTENSIONS | self.VIDEO_EXTENSIONS))
                except Exception:
                    cnt = 0
                if cnt >= 1000:
                    sub_name = f"{int(last)+1:03d}"
                else:
                    sub_name = last
            target_folder = os.path.join(base_folder, sub_name)
            os.makedirs(target_folder, exist_ok=True)
            
            # 获取原文件的扩展名
            _, ext = os.path.splitext(self.current_image_path)
            
            # 使用文件ID作为新的文件名
            new_filename = f"{self.current_file_id}{ext}"
            new_file_path = os.path.join(target_folder, new_filename)
            
            # 如果目标文件已存在，添加时间戳
            if os.path.exists(new_file_path) and new_file_path != self.current_image_path:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                new_filename = f"{self.current_file_id}_{timestamp}{ext}"
                new_file_path = os.path.join(target_folder, new_filename)
            
            # 如果文件不在目标位置，移动文件
            if self.current_image_path != new_file_path:
                # 如果目标文件已存在（同名但不同路径），先删除旧文件
                if os.path.exists(new_file_path):
                    os.remove(new_file_path)
                
                self.destroy_video()
                self.destroy_gif()
                # 移动文件到目标文件夹
                shutil.move(self.current_image_path, new_file_path)
                
                # 更新数据库中的文件路径和文件名
                self.db.update_file(self.current_file_id, file_path=new_file_path, file_name=new_filename, media_kind=media_kind)
                
                # 更新当前图片路径
                self.current_image_path = new_file_path
            else:
                # 文件已经在目标位置，确保数据库中的文件名正确
                self.db.update_file(self.current_file_id, file_name=new_filename, media_kind=media_kind)
            
            # 根据自动识别的类型写元数据；未知时按原图片流程兜底
            if media_kind == MEDIA_KIND_IMAGE:
                self.db.save_image_data(self.current_file_id, new_file_path, md5_value=md5_value)
            elif media_kind in (MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO):
                self.db.save_video_data(self.current_file_id, new_file_path)
            else:
                self.db.save_image_data(self.current_file_id, new_file_path, md5_value=md5_value)
            
            # 保存关联关系（使用 set 方法避免重复）
            self.db.set_file_models(self.current_file_id, selected_model_ids)
            self.db.set_file_tags(self.current_file_id, selected_tag_ids)
            
            # 保存后优先恢复当前预制的标签选择，以便下一张继续沿用该预制。
            # 预制恢复失败（如含已失效标签）不影响保存结果，单独兜底
            self.last_selected_model_id = selected_model_id
            try:
                restored = self._restore_current_preset_tags('image', preset_name=self.image_preset_var.get())
            except Exception:
                restored = False
            if not restored:
                self.last_selected_tag_ids = selected_tag_ids
            
            # 在状态栏显示保存成功信息
            self.status_label.config(text=f"✓ 图片已保存！文件ID: {self.current_file_id} | 保存位置: {new_file_path}")

            # 保存成功后，根据"自动下一张"开关决定是否加载下一张
            if self.auto_next.get():
                self.refresh_and_load_next()
            return True

        except Exception as e:
            if not silent:
                messagebox.showerror("错误", f"保存图片失败:\n{str(e)}")
            self.status_label.config(text="保存图片失败")
            return False
        finally:
            self._saving = False

    def _set_auto_save_enabled(self, enabled):
        """设置自动保存开关状态并持久化"""
        self.auto_save_enabled.set(enabled)
        self._update_auto_save_btn()
        self.db.set_auto_save_enabled(enabled)

    def _on_auto_save_btn_click(self):
        """自动保存按钮点击时切换状态并持久化"""
        enabled = not self.auto_save_enabled.get()
        if enabled:
            # 确认：开启后浏览到带标签+模特的文件会自动保存并移动，可能批量归档整个目录
            if not messagebox.askyesno("确认开启自动保存", "开启后，浏览到已选择模特和标签的文件时将自动保存并移动文件。\n确认开启吗？"):
                return
        self._set_auto_save_enabled(enabled)
        if enabled:
            self.status_label.config(text="自动保存已开启")
        else:
            self.status_label.config(text="自动保存已关闭")

    def _update_auto_save_btn(self):
        """更新自动保存按钮的外观"""
        if self.auto_save_enabled.get():
            self.auto_save_btn.config(text="自动保存: 开", bg="#2196F3")
        else:
            self.auto_save_btn.config(text="自动保存: 关", bg="#9E9E9E")

    def _try_auto_save(self):
        """加载图片后尝试自动保存（如果开关开启且条件满足）"""
        # 二筛模式要求手动逐个保存，不触发自动保存
        if getattr(self, 'secondary_mode', None) and self.secondary_mode.get():
            return
        if not self.auto_save_enabled.get():
            return
        if self._saving:
            return
        model_id = self.model_var.get()
        if not model_id:
            return
        has_tag = any(var.get() for var in self.tag_vars.values())
        if not has_tag:
            return
        if not self.current_image_path:
            return
        if self.current_dialog is not None:
            return
        self.status_label.config(text="自动保存中...")
        ok = self.save_image(silent=True)
        if not ok and self.auto_save_enabled.get():
            # 自动保存失败(常见于图片损坏/解码失败):不弹窗卡住批处理,跳过当前文件
            self.status_label.config(text="自动保存失败,已跳过当前文件")
            self._skip_corrupt_image(self.current_image_path)

    def add_to_blacklist(self):
        """将当前图片加入黑名单（移动到data/bad文件夹，不写入数据库）"""
        if not self.current_image_path:
            messagebox.showwarning("警告", "请先选择一张图片")
            return
        
        if not os.path.exists(self.current_image_path):
            messagebox.showerror("错误", "图片文件不存在")
            return
        
        # 确认操作
        result = messagebox.askyesno("确认", "确定要将此图片加入黑名单吗？\n文件将被移动到data/bad文件夹，且不会写入数据库。")
        if not result:
            return
        
        try:
            # 确保data/bad文件夹存在
            bad_folder = os.path.join(get_data_root(), "bad")
            os.makedirs(bad_folder, exist_ok=True)
            
            # 获取原文件名
            original_filename = os.path.basename(self.current_image_path)
            
            # 如果文件已经在bad文件夹中，不需要移动
            if os.path.dirname(self.current_image_path) == bad_folder:
                messagebox.showinfo("提示", "文件已在黑名单文件夹中")
                # 刷新列表并加载下一张
                self.refresh_and_load_next()
                return
            
            # 构建目标路径
            target_path = os.path.join(bad_folder, original_filename)
            
            # 如果目标文件已存在，添加时间戳
            if os.path.exists(target_path):
                name, ext = os.path.splitext(original_filename)
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                target_path = os.path.join(bad_folder, f"{name}_{timestamp}{ext}")
            
            # 移动文件到黑名单文件夹
            shutil.move(self.current_image_path, target_path)
            
            # 如果文件在数据库中，删除数据库记录
            if self.current_file_id:
                try:
                    self.db.delete_file(self.current_file_id)
                except Exception as e:
                    # 删除数据库记录失败不影响文件移动
                    print(f"删除数据库记录失败: {e}")
            
            # 在状态栏显示成功信息
            self.status_label.config(text=f"✓ 图片已加入黑名单！文件已移动到: {target_path}")
            
            # 刷新列表并自动加载下一张图片
            self.refresh_and_load_next()
            
        except Exception as e:
            messagebox.showerror("错误", f"加入黑名单失败:\n{str(e)}")
            self.status_label.config(text="加入黑名单失败")
    
    def open_model_manager(self):
        """打开模特管理窗口"""
        # 如果已有对话框打开，聚焦到已打开的对话框
        if self.current_dialog is not None:
            try:
                self.current_dialog.lift()
                self.current_dialog.focus_force()
                return
            except Exception:
                # 如果对话框已被销毁，清除引用
                self.current_dialog = None
        
        manager_window = tk.Toplevel(self.root)
        manager_window.title("模特管理")
        manager_window.geometry("1280x860")
        try:
            manager_window.minsize(1100, 700)
        except Exception:
            pass
        manager_window.transient(self.root)
        manager_window.grab_set()
        
        # 记录当前打开的对话框
        self.current_dialog = manager_window
        
        # 对话框关闭时清除引用并刷新分类UI
        def on_close():
            self.current_dialog = None
            manager_window.destroy()
            # 刷新主界面的分类选择UI（如果当前有图片）
            if self.current_image_path:
                self.refresh_classification_ui()
        
        manager_window.protocol("WM_DELETE_WINDOW", on_close)
        
        # 可调整布局：左右三栏可拖拽
        model_pane = ttk.PanedWindow(manager_window, orient=tk.HORIZONTAL)
        model_pane.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # 左侧：模特列表和操作
        left_frame = ttk.Frame(model_pane)
        model_pane.add(left_frame, weight=2)
        
        # 新增模特区域
        add_frame = ttk.LabelFrame(left_frame, text="新增模特")
        add_frame.pack(fill=tk.X, pady=5)
        
        add_input_frame = ttk.Frame(add_frame)
        add_input_frame.pack(fill=tk.X, padx=5, pady=5)
        
        add_entry = ttk.Entry(add_input_frame, font=("Arial", 10))
        add_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        add_entry.bind('<Return>', lambda e: add_model())
        
        def add_model():
            raw = add_entry.get().strip()
            if not raw:
                messagebox.showwarning("警告", "请输入模特名称")
                return
            names = [n.strip() for n in re.split(r"[\,\;\n\r\t\s]+", raw) if n.strip()]
            last_id = None
            try:
                for n in names:
                    last_id = self.db.add_model(n)
                add_entry.delete(0, tk.END)
                # 新模特按 sort_order 排在最后，滚到它并选中（select_id 不在筛选结果里时只是不选中）
                refresh_list(select_id=last_id, follow=True)
            except ValueError as e:
                messagebox.showwarning("警告", str(e))
        
        ttk.Button(add_input_frame, text="添加", command=add_model).pack(side=tk.LEFT, padx=5)
        
        # 搜索框
        search_frame = ttk.LabelFrame(left_frame, text="搜索")
        search_frame.pack(fill=tk.X, pady=5)
        
        search_entry = ttk.Entry(search_frame, font=("Arial", 10))
        search_entry.pack(fill=tk.X, padx=5, pady=5)
        active_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(search_frame, text="仅显示有效", variable=active_only_var, command=lambda: filter_list()).pack(anchor=tk.W, padx=5)
        search_entry.bind('<KeyRelease>', lambda e: filter_list())
        
        def filter_list(select_id=None, follow=False):
            """按搜索词/有效性过滤后用 refresh_listbox 重建列表（保留选中项与滚动位置）。"""
            search_text = search_entry.get().lower()
            displayed_models.clear()
            all_models, _type_names = collect_model_rows(self.db)
            if active_only_var.get():
                all_models = [m for m in all_models if bool(m.get('is_active', 1))]
            items = []
            for model in all_models:
                display_text = model_type_display(model)
                if not bool(model.get('is_active', 1)) and not active_only_var.get():
                    display_text += "（无效）"
                if not search_text or search_text in display_text.lower():
                    items.append((model['id'], display_text))
                    displayed_models.append(model)
            return refresh_listbox(model_listbox, items, selected_id=select_id, follow=follow)
        
        # 模特列表
        list_frame = ttk.LabelFrame(left_frame, text="模特列表")
        list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        list_container = ttk.Frame(list_frame)
        list_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        scrollbar = ttk.Scrollbar(list_container)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        model_listbox = tk.Listbox(list_container, yscrollcommand=scrollbar.set, font=("Arial", 11), exportselection=False)
        model_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        
        # 保存左侧列表的选择状态（需要在绑定之前定义）
        saved_model_selection = []
        # 存储当前显示的模型列表（用于通过索引获取ID）
        displayed_models = []
        
        def on_model_listbox_select(event=None):
            # 更新保存的选择状态
            selection = model_listbox.curselection()
            if selection:
                saved_model_selection[:] = list(selection)
            else:
                # 选中被清掉（清空列表 / 筛选后选中项消失）时同步清掉缓存下标，
                # 否则 get_selected_model_id() 会拿着旧下标指到列表里的另一个模特
                saved_model_selection.clear()
            on_model_select()
        
        def handle_model_listbox_event(event):
            """refresh_listbox 触发的选中变化不算用户点击，跳过重复刷新。"""
            if getattr(model_listbox, '_skip_select_once', False):
                model_listbox._skip_select_once = False
                return
            on_model_listbox_select(event)
        
        model_listbox.bind('<<ListboxSelect>>', handle_model_listbox_event)
        scrollbar.config(command=model_listbox.yview)
        
        # 填充列表
        def refresh_list(select_id=None, follow=False):
            return filter_list(select_id=select_id, follow=follow)
        
        refresh_list()
        
        # 操作按钮
        button_frame = ttk.Frame(left_frame)
        button_frame.pack(fill=tk.X, pady=5)
        
        def get_selected_model_id():
            """通过索引获取选中模特的ID（兼容失焦）"""
            selection = saved_model_selection if saved_model_selection else model_listbox.curselection()
            if not selection or not displayed_models:
                return None
            idx = selection[0]
            if 0 <= idx < len(displayed_models):
                return displayed_models[idx]['id']
            return None
        
        def filter_list_index():
            """当前选中项在 displayed_models 里的下标；未选中（或下标越界）返回 None。
            
            上移/下移必须走 saved_model_selection 而不是 model_listbox.curselection()：
            点按钮时 Listbox 已经失焦，curselection() 可能是空的。
            """
            selection = saved_model_selection if saved_model_selection else model_listbox.curselection()
            if not selection or not displayed_models:
                return None
            idx = selection[0]
            if 0 <= idx < len(displayed_models):
                return idx
            return None
        
        def edit_model():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            model = self.db.get_model(model_id)
            if not model:
                return
            
            new_name = simpledialog.askstring("编辑模特", f"请输入新名称 (当前: {model['name']}):")
            if new_name and new_name.strip():
                try:
                    self.db.update_model(model_id, new_name.strip())
                    # 用 id 而不是下标定位：改名只换文本，选中项不该跟着下标跑
                    refresh_list(select_id=model_id)
                    messagebox.showinfo("成功", f"已更新模特: {new_name}")
                except ValueError as e:
                    messagebox.showwarning("警告", str(e))
        
        def delete_model():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            model = self.db.get_model(model_id)
            if not model:
                return
            
            if messagebox.askyesno("确认", f"确定要删除模特 '{model['name']}' 吗？"):
                self.db.delete_model(model_id)
                refresh_list()
                tag_listbox.delete(0, tk.END)
                tag_info_label.config(text="未选择模特")
                preview_canvas.delete("all")
                preview_label.config(text="未选择模特")
                messagebox.showinfo("成功", f"已删除模特: {model['name']}")
                # 更新当前图片信息
                if self.current_file_id:
                    self.update_image_info()
        
        def move_model_up():
            """向上移动模特"""
            idx = filter_list_index()
            if idx is None:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            if idx == 0:
                messagebox.showinfo("提示", "已经是第一个")
                return
            if idx >= len(displayed_models):
                return
            model_id1 = displayed_models[idx]['id']
            model_id2 = displayed_models[idx - 1]['id']
            self.db.swap_model_order(model_id1, model_id2)
            # 必须传 follow=True：选中项要跟着这个模特走到新位置，并且 see() 到可见。
            # 只恢复选中不滚动的话，视图会停在"刷新后已被 Tk 归零"的位置 —— 也就是最高点。
            refresh_list(select_id=model_id1, follow=True)
        
        def move_model_down():
            """向下移动模特"""
            idx = filter_list_index()
            if idx is None:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            if idx >= len(displayed_models) - 1:
                messagebox.showinfo("提示", "已经是最后一个")
                return
            model_id1 = displayed_models[idx]['id']
            model_id2 = displayed_models[idx + 1]['id']
            self.db.swap_model_order(model_id1, model_id2)
            refresh_list(select_id=model_id1, follow=True)
        
        def on_sort_models_by_type():
            """一键按分类（模特类型）重排模特顺序，落库后刷新列表。"""
            try:
                models, _type_names = collect_model_rows(self.db)
            except Exception as e:
                messagebox.showerror("错误", f"读取模特失败: {str(e)}")
                return
            if not models:
                messagebox.showinfo("提示", "还没有模特")
                return
            type_orders = {}
            try:
                for type_row in self.db.get_all_model_types():
                    type_orders[type_row['id']] = type_row.get('sort_order')
            except Exception:
                type_orders = {}
            ordered = build_model_type_sort_key(models, type_orders)
            selected_id = get_selected_model_id()
            try:
                self.db.reorder_models_by_type([model_id for model_id, _text in ordered])
            except Exception as e:
                messagebox.showerror("错误", f"按分类排序失败: {str(e)}")
                return
            # 刷新即按新的 sort_order 重新取数，列表与库里的顺序不会各说各话
            refresh_list(select_id=selected_id, follow=True)
            grouped = len({m.get('model_type_id') for m in models if m.get('model_type_id')})
            self.status_label.config(text=f"✓ 已按分类排序 {len(ordered)} 个模特（{grouped} 个分类）")
        
        ttk.Button(button_frame, text="上移", command=move_model_up).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="下移", command=move_model_down).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="按分类排序", command=on_sort_models_by_type).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="编辑", command=edit_model).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="删除", command=delete_model).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="刷新", command=lambda: refresh_list()).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="关闭", command=manager_window.destroy).pack(side=tk.RIGHT, padx=5)
        
        # 中间：预览图和详细信息
        middle_frame = ttk.Frame(model_pane)
        model_pane.add(middle_frame, weight=1)
        middle_frame.config(width=250)
        
        # 预览图区域
        preview_frame = ttk.LabelFrame(middle_frame, text="预览图")
        preview_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        preview_canvas = tk.Canvas(preview_frame, bg="white", width=220, height=220)
        preview_canvas.pack(padx=5, pady=5)
        
        preview_label = ttk.Label(preview_frame, text="未选择模特", font=("Arial", 10))
        preview_label.pack(pady=5)
        type_label = ttk.Label(preview_frame, text="类型")
        type_label.pack(anchor=tk.W, padx=5)
        type_frame = ttk.Frame(preview_frame)
        type_frame.pack(fill=tk.X, padx=5, pady=5)
        model_type_id_var = tk.StringVar()
        type_combo = ttk.Combobox(type_frame, textvariable=model_type_id_var, state="readonly")
        type_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        def reload_model_types():
            try:
                rows = self.db.get_all_model_types()
            except Exception:
                rows = []
            type_combo._items = rows  # 附带原始数据
            type_combo._map = { r.get('name'): r.get('id') for r in rows }
            type_combo['values'] = [r.get('name') for r in rows]
        def add_new_type():
            name = simpledialog.askstring("新增类型", "请输入类型名称：")
            if not name:
                return
            try:
                self.db.add_model_type(name.strip())
                reload_model_types()
            except Exception as e:
                messagebox.showerror("错误", f"新增类型失败: {str(e)}")
        ttk.Button(type_frame, text="新增类型", command=add_new_type).pack(side=tk.RIGHT, padx=6)
        reload_model_types()
        desc_label = ttk.Label(preview_frame, text="简介")
        desc_label.pack(anchor=tk.W, padx=5)
        model_desc_text = tk.Text(preview_frame, height=5, wrap="word")
        model_desc_text.pack(fill=tk.X, padx=5, pady=5)
        
        # 预览图操作按钮
        preview_button_frame = ttk.Frame(preview_frame)
        preview_button_frame.pack(fill=tk.X, padx=5, pady=5)
        
        def set_preview_image():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return

            # 先从"该模特的已录入媒体"里随机挑（一次 10 条 + 换一批），也可以选本地图片；
            # 选中后自动弹正方框裁成正方形头像存库
            avatar_base64 = self.pick_preview_avatar(
                manager_window, title="设置模特头像", model_id=model_id,
                subtitle="从该模特已录入的图片/视频里挑一张，或从本地选择图片",
            )
            if not avatar_base64:
                return
            try:
                self.db.update_model_preview(model_id, avatar_base64)
                on_model_select()
                messagebox.showinfo("成功", "头像已更新")
            except Exception as e:
                messagebox.showerror("错误", f"更新预览图失败: {str(e)}")
        
        def remove_preview_image():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            
            if messagebox.askyesno("确认", "确定要删除预览图吗？"):
                try:
                    self.db.update_model_preview(model_id, None)
                    on_model_select()
                    messagebox.showinfo("成功", "预览图已删除")
                except Exception as e:
                    messagebox.showerror("错误", f"删除预览图失败: {str(e)}")
        
        ttk.Button(preview_button_frame, text="设置预览图", command=set_preview_image).pack(fill=tk.X, pady=2)
        ttk.Button(preview_button_frame, text="删除预览图", command=remove_preview_image).pack(fill=tk.X, pady=2)
        
        

        # 有效性切换按钮
        model_active_state = {'active': True}
        def update_model_active_btn():
            model_active_btn.config(text=("设为无效" if model_active_state['active'] else "设为有效"))
        def on_toggle_model_active():
            mid = get_selected_model_id()
            if not mid:
                return
            try:
                self.db.update_model_active(mid, not model_active_state['active'])
                model_active_state['active'] = not model_active_state['active']
                update_model_active_btn()
                on_model_select()
            except Exception as e:
                messagebox.showerror("错误", f"更新有效性失败: {str(e)}")
        def save_model_desc():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            desc = model_desc_text.get("1.0", tk.END).strip()
            try:
                self.db.update_model_description(model_id, desc)
                on_model_select()
                messagebox.showinfo("成功", "简介已保存")
            except Exception as e:
                messagebox.showerror("错误", f"保存简介失败: {str(e)}")
        ttk.Button(preview_frame, text="保存简介", command=save_model_desc).pack(fill=tk.X, pady=2)
        def save_model_type():
            model_id = get_selected_model_id()
            if not model_id:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            name = model_type_id_var.get().strip()
            type_id = None
            try:
                type_id = getattr(type_combo, '_map', {}).get(name)
            except Exception:
                type_id = None
            if name and not type_id:
                messagebox.showwarning("提示", "请从下拉列表中选择一个有效类型")
                return
            try:
                self.db.update_model_type_id(model_id, type_id)
                on_model_select()
                messagebox.showinfo("成功", "类型已保存")
            except Exception as e:
                messagebox.showerror("错误", f"保存类型失败: {str(e)}")
        ttk.Button(preview_frame, text="保存类型", command=save_model_type).pack(fill=tk.X, pady=2)
        model_active_btn = ttk.Button(preview_frame, text="设为无效", command=on_toggle_model_active)
        model_active_btn.pack(fill=tk.X, pady=2)
        
        # 右侧：标签关联管理
        right_frame = ttk.Frame(model_pane)
        model_pane.add(right_frame, weight=2)
        try:
            right_frame.config(width=360)
            right_frame.pack_propagate(False)
        except Exception:
            pass
        
        tag_info_label = ttk.Label(right_frame, text="未选择模特", font=("Arial", 12, "bold"))
        tag_info_label.pack(pady=5)
        
        # 标签列表显示/隐藏控制
        tag_display_frame = ttk.Frame(right_frame)
        tag_display_frame.pack(fill=tk.X, pady=2)
        tag_display_var = tk.BooleanVar(value=True)
        tag_display_check = ttk.Checkbutton(tag_display_frame, text="显示关联标签", variable=tag_display_var)
        tag_display_check.pack(side=tk.LEFT, padx=5)
        
        # 关联的标签列表
        tag_list_frame = ttk.LabelFrame(right_frame, text="关联的标签")
        tag_list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        def toggle_tag_display():
            if tag_display_var.get():
                tag_list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
            else:
                tag_list_frame.pack_forget()
        
        tag_display_var.trace('w', lambda *args: toggle_tag_display())
        
        tag_list_container = ttk.Frame(tag_list_frame)
        tag_list_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        tag_scrollbar = ttk.Scrollbar(tag_list_container)
        tag_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        tag_listbox = tk.Listbox(tag_list_container, yscrollcommand=tag_scrollbar.set, font=("Arial", 10), height=20, exportselection=False)
        tag_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tag_scrollbar.config(command=tag_listbox.yview)
        
        # 保存右侧列表的选择状态
        saved_tag_selection = []
        
        # 绑定双击事件以删除标签
        def on_tag_double_click(event):
            # 使用保存的左侧列表选择状态
            if not saved_model_selection:
                # 尝试从当前选择获取
                selection = model_listbox.curselection()
                if not selection:
                    messagebox.showwarning("警告", "请先选择一个模特")
                    return
                saved_model_selection[:] = list(selection)
            else:
                # 恢复保存的选择
                model_listbox.selection_clear(0, tk.END)
                for idx in saved_model_selection:
                    model_listbox.selection_set(idx)
            
            # 使用保存的右侧列表选择状态
            if not saved_tag_selection:
                # 尝试从当前选择获取
                tag_selection = tag_listbox.curselection()
                if not tag_selection:
                    messagebox.showwarning("警告", "请先选择一个标签")
                    return
                saved_tag_selection[:] = list(tag_selection)
            
            model_id = get_selected_model_id()
            if not model_id:
                return
            model = self.db.get_model(model_id)
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            
            # 添加确认对话框
            if messagebox.askyesno("确认", f"确定要从模特 '{model['name']}' 移除标签 '{tag['name']}' 吗？"):
                self.db.remove_model_tag(model_id, tag_id)
                on_model_select()
        
        tag_listbox.bind('<Double-Button-1>', on_tag_double_click)
        
        # 点击时同步选择状态（<<ListboxSelect>>在点击已选中项时不触发）
        def on_tag_listbox_click(event):
            tag_selection = tag_listbox.curselection()
            if tag_selection:
                saved_tag_selection[:] = list(tag_selection)
            tag_listbox.focus_set()
        
        tag_listbox.bind('<Button-1>', on_tag_listbox_click)
        
        # 绑定选择事件以保存右侧列表的选择状态
        def on_tag_listbox_select(event):
            selection = tag_listbox.curselection()
            if selection:
                saved_tag_selection[:] = list(selection)
        
        tag_listbox.bind('<<ListboxSelect>>', on_tag_listbox_select)
        
        # 管理标签关联
        tag_manage_frame = ttk.LabelFrame(right_frame, text="管理标签关联")
        tag_manage_frame.pack(fill=tk.X, pady=5)
        
        def on_model_select():
            # 优先使用保存的选择状态
            if saved_model_selection:
                selection = saved_model_selection
            else:
                selection = model_listbox.curselection()
            
            if not selection:
                tag_listbox.delete(0, tk.END)
                tag_info_label.config(text="未选择模特")
                preview_label.config(text="未选择模特")
                preview_canvas.delete("all")
                saved_model_selection.clear()
                return
            
            # 更新保存的选择状态
            saved_model_selection[:] = list(selection)
            
            model_id = get_selected_model_id()
            if not model_id:
                return
            model = self.db.get_model(model_id)
            if not model:
                return
            
            tag_info_label.config(text=f"模特: {model['name']}")
            preview_label.config(text=model['name'])
            model_desc_text.delete("1.0", tk.END)
            model_desc_text.insert(tk.END, model.get('description') or '')
            # 选择当前类型
            try:
                tid = model.get('model_type_id')
                rows = getattr(type_combo, '_items', [])
                name = ''
                if tid and rows:
                    for r in rows:
                        if r.get('id') == tid:
                            name = r.get('name') or ''
                            break
                if not name:
                    tname = model.get('model_type') or ''
                    # 如果旧文本存在且在列表中，选中；否则清空
                    if getattr(type_combo, '_map', None) and tname in type_combo._map:
                        name = tname
                model_type_id_var.set(name)
            except Exception:
                model_type_id_var.set('')
            try:
                model_active_state['active'] = bool(model.get('is_active', 1))
            except Exception:
                model_active_state['active'] = True
            update_model_active_btn()
            
            # 显示预览图
            preview_canvas.delete("all")
            if model.get('preview_image_path'):
                try:
                    img = self.load_image_from_base64(model['preview_image_path'])
                    if img:
                        img.thumbnail((200, 200), Image.Resampling.LANCZOS)
                        photo = ImageTk.PhotoImage(img)
                        preview_canvas.create_image(110, 110, image=photo, anchor=tk.CENTER)
                        preview_canvas.image = photo  # 保持引用
                    else:
                        preview_canvas.create_text(110, 110, text="预览图加载失败", fill="red")
                except Exception as e:
                    preview_canvas.create_text(110, 110, text="预览图加载失败", fill="red")
            else:
                preview_canvas.create_text(110, 110, text="无预览图", fill="gray")
            
            # 获取关联的标签
            tags = self.db.get_model_tags(model_id)
            tag_listbox.delete(0, tk.END)
            displayed_tags.clear()
            for tag in tags:
                tag_listbox.insert(tk.END, tag['name'])
                displayed_tags.append(tag)
        
        # 存储当前显示的标签列表（用于通过索引获取ID）
        displayed_tags = []
        
        def get_selected_tag_id():
            """通过索引获取选中标签的ID"""
            tag_selection = tag_listbox.curselection()
            if not tag_selection or not displayed_tags:
                return None
            idx = tag_selection[0]
            if 0 <= idx < len(displayed_tags):
                return displayed_tags[idx]['id']
            return None
        
        def add_tag_to_model():
            # 优先使用保存的选择状态
            if saved_model_selection:
                selection = saved_model_selection
            else:
                selection = model_listbox.curselection()
            
            if not selection:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            
            model_id = get_selected_model_id()
            if not model_id:
                return
            
            # 打开标签选择对话框
            all_tags = self.db.get_tags_with_category_name()
            current_tags = self.db.get_model_tags(model_id)
            current_tag_ids = {t['id'] for t in current_tags}
            
            tag_dialog = tk.Toplevel(manager_window)
            tag_dialog.title("选择标签")
            try:
                sw = tag_dialog.winfo_screenwidth()
                sh = tag_dialog.winfo_screenheight()
            except Exception:
                sw, sh = 1280, 800
            w = max(720, int(sw * 0.6))
            h = max(560, int(sh * 0.7))
            tag_dialog.geometry(f"{w}x{h}")
            tag_dialog.minsize(560, 480)
            tag_dialog.resizable(True, True)
            tag_dialog.transient(manager_window)
            tag_dialog.grab_set()

            # 使用复选框替代Listbox
            tag_frame = ttk.LabelFrame(tag_dialog, text="选择标签（可多选）")
            tag_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

            tag_canvas, tag_scrollbar, tag_scrollable_frame = self._create_scrollable_frame(tag_frame)
            tag_canvas.pack(side="left", fill="both", expand=True)
            tag_scrollbar.pack(side="right", fill="y")

            # 顶部搜索框
            search_frame2 = ttk.Frame(tag_dialog)
            search_frame2.pack(fill=tk.X, padx=10, pady=5)
            search_entry2 = ttk.Entry(search_frame2)
            search_entry2.pack(fill=tk.X)

            # 存储复选框变量
            tag_vars = {}
            def render_checks(filter_text: str = ""):
                for child in tag_scrollable_frame.winfo_children():
                    child.destroy()
                tag_vars.clear()
                ft = (filter_text or "").lower()
                groups = {}
                ordered_keys = []
                for t in all_tags:
                    key = t.get('category_id') or 'UNCATEGORIZED'
                    if key not in groups:
                        groups[key] = {'name': t.get('category_name') or '未分类', 'tags': []}
                        ordered_keys.append(key)
                    nm = t.get('name') or ''
                    cn = t.get('category_name') or ''
                    if ft and (ft not in nm.lower()) and (ft not in cn.lower()):
                        continue
                    groups[key]['tags'].append(t)
                max_cols = 6
                for key in ordered_keys:
                    group = groups[key]
                    if not group['tags']:
                        continue
                    section = ttk.LabelFrame(tag_scrollable_frame, text=group['name'])
                    section.pack(fill=tk.X, expand=False, padx=2, pady=2)
                    for c in range(max_cols):
                        section.grid_columnconfigure(c, weight=1)
                    for i, t in enumerate(group['tags']):
                        v = tk.BooleanVar()
                        tag_vars[t['id']] = v
                        if t['id'] in current_tag_ids:
                            v.set(True)
                        label_text = t['name']
                        cb = ttk.Checkbutton(section, text=label_text, variable=v)
                        cb.grid(row=i // max_cols, column=i % max_cols, padx=2, pady=1, sticky="w")
            render_checks()
            search_entry2.bind('<KeyRelease>', lambda e: render_checks(search_entry2.get()))
            
            def save_tag_association():
                # 获取选中的标签
                selected_tag_ids = [tag_id for tag_id, var in tag_vars.items() if var.get()]
                self.db.set_model_tags(model_id, selected_tag_ids)
                on_model_select()
                tag_dialog.destroy()
            
            button_frame2 = ttk.Frame(tag_dialog)
            button_frame2.pack(fill=tk.X, padx=10, pady=10)
            ttk.Button(button_frame2, text="确定", command=save_tag_association).pack(side=tk.LEFT, padx=5)
            ttk.Button(button_frame2, text="取消", command=tag_dialog.destroy).pack(side=tk.LEFT, padx=5)
        
        def remove_tag_from_model():
            # 优先使用保存的左侧列表选择状态
            if saved_model_selection:
                selection = saved_model_selection
            else:
                selection = model_listbox.curselection()
            
            if not selection:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            
            # 优先使用保存的右侧列表选择状态
            if saved_tag_selection:
                tag_selection = saved_tag_selection
            else:
                tag_selection = tag_listbox.curselection()
            
            if not tag_selection:
                messagebox.showwarning("警告", "请先选择一个标签")
                return
            
            model_id = get_selected_model_id()
            if not model_id:
                return
            model = self.db.get_model(model_id)
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            
            # 添加确认对话框
            if messagebox.askyesno("确认", f"确定要从模特 '{model['name']}' 移除标签 '{tag['name']}' 吗？"):
                self.db.remove_model_tag(model_id, tag_id)
                on_model_select()
        
        ttk.Button(tag_manage_frame, text="添加标签", command=add_tag_to_model).pack(fill=tk.X, padx=5, pady=5)
        ttk.Button(tag_manage_frame, text="移除标签", command=remove_tag_from_model).pack(fill=tk.X, padx=5, pady=5)
    
    def open_tag_manager(self):
        """打开标签管理窗口"""
        # 如果已有对话框打开，聚焦到已打开的对话框
        if self.current_dialog is not None:
            try:
                self.current_dialog.lift()
                self.current_dialog.focus_force()
                return
            except Exception:
                # 如果对话框已被销毁，清除引用
                self.current_dialog = None
        
        manager_window = tk.Toplevel(self.root)
        manager_window.title("标签管理")
        manager_window.geometry("1280x860")
        try:
            manager_window.minsize(1100, 700)
        except Exception:
            pass
        manager_window.transient(self.root)
        manager_window.grab_set()
        
        # 记录当前打开的对话框
        self.current_dialog = manager_window

        # 底部状态条（非阻塞反馈）。
        # 原来每个动作结束都弹一次 messagebox：「已更新标签」「已删除标签」「分类已保存」……
        # 一次整理标签要点掉十几个弹窗，还挡着列表。反馈应该看得见、但不打断。
        status_var = tk.StringVar(value="")
        status_label = ttk.Label(manager_window, textvariable=status_var, anchor=tk.W,
                                 foreground="#3b7ddd", padding=(8, 2))
        status_label.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=(0, 4))
        status_job = {"id": None}

        def set_status(text, error=False):
            """底部一行状态：4.2 秒后自动消失，出错用红色。"""
            try:
                status_var.set(str(text))
                status_label.configure(foreground="#b42318" if error else "#3b7ddd")
            except tk.TclError:
                return
            if status_job["id"] is not None:
                try:
                    manager_window.after_cancel(status_job["id"])
                except Exception:
                    pass
            def clear():
                try:
                    status_var.set("")
                except tk.TclError:
                    pass
                status_job["id"] = None
            try:
                status_job["id"] = manager_window.after(4200, clear)
            except tk.TclError:
                status_job["id"] = None

        def require_selection():
            """挑一个标签；没有选中时就地提示，不再弹模态警告。"""
            tag_id = get_selected_tag_id()
            if not tag_id:
                set_status("请先在列表里选一个标签", error=True)
            return tag_id

        # 对话框关闭时清除引用并刷新分类UI
        def on_close():
            self.current_dialog = None
            manager_window.destroy()
            # 刷新主界面的分类选择UI（如果当前有图片）
            if self.current_image_path:
                self.refresh_classification_ui()
        
        manager_window.protocol("WM_DELETE_WINDOW", on_close)
        
        # 可调整布局：左右三栏可拖拽
        tag_pane = ttk.PanedWindow(manager_window, orient=tk.HORIZONTAL)
        tag_pane.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # 左侧：标签列表和操作
        left_frame = ttk.Frame(tag_pane)
        tag_pane.add(left_frame, weight=2)
        
        # 新增标签区域
        add_frame = ttk.LabelFrame(left_frame, text="新增标签")
        add_frame.pack(fill=tk.X, pady=5)
        
        add_input_frame = ttk.Frame(add_frame)
        add_input_frame.pack(fill=tk.X, padx=5, pady=5)
        
        add_entry = ttk.Entry(add_input_frame, font=("Arial", 10))
        add_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        category_combo_add = ttk.Combobox(add_input_frame, state="readonly", width=16)
        category_combo_add.pack(side=tk.LEFT, padx=5)
        def refresh_add_categories():
            cats = self.db.get_all_tag_categories()
            category_combo_add['values'] = ["无"] + [c['name'] for c in cats]
            if not category_combo_add.get():
                category_combo_add.set("无")
            return cats
        refresh_add_categories()
        add_entry.bind('<Return>', lambda e: add_tag())
        
        def add_tag():
            name = add_entry.get().strip()
            if not name:
                set_status("请输入标签名称", error=True)
                add_entry.focus_set()
                return
            cats = refresh_add_categories()
            sel = category_combo_add.get()
            cid = None
            if sel and sel != "无":
                cur = next((c for c in cats if c['name']==sel), None)
                cid = cur['id'] if cur else None
            try:
                new_id = self.db.add_tag(name, category_id=cid)
                add_entry.delete(0, tk.END)
                # 新建的标签可能落在筛选条件之外（分类/搜索框），refresh_listbox 找不到它时
                # 只是不选中，不会报错
                refresh_list(select_id=new_id, follow=True)
                set_status(f"已添加标签：{name}")
            except ValueError as e:
                set_status(str(e), error=True)
                add_entry.focus_set()
        
        ttk.Button(add_input_frame, text="添加", command=add_tag).pack(side=tk.LEFT, padx=5)
        
        # 搜索框
        search_frame = ttk.LabelFrame(left_frame, text="搜索")
        search_frame.pack(fill=tk.X, pady=5)
        
        search_entry = ttk.Entry(search_frame, font=("Arial", 10))
        search_entry.pack(fill=tk.X, padx=5, pady=5)
        category_filter_combo = ttk.Combobox(search_frame, state="readonly")
        category_filter_combo.pack(fill=tk.X, padx=5, pady=5)
        # 排序：分类顺序（=库里 sort_order） / 使用最多 / 名称（拼音）
        # 「使用最多」是整理标签时最需要的一眼：数量为 0 的标签可以直接清理，
        # 而它们原本散落在分类里，只能一条条点开看。
        sort_row = ttk.Frame(search_frame)
        sort_row.pack(fill=tk.X, padx=5, pady=(0, 5))
        ttk.Label(sort_row, text="排序").pack(side=tk.LEFT)
        sort_order_var = tk.StringVar(value=tag_ui.SORT_LABELS[tag_ui.ORDER_BY_FIELD])
        sort_combo = ttk.Combobox(sort_row, state="readonly", textvariable=sort_order_var,
                                  values=list(tag_ui.SORT_LABELS.values()))
        sort_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(5, 0))
        active_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(search_frame, text="仅显示有效", variable=active_only_var, command=lambda: filter_list()).pack(anchor=tk.W, padx=5)
        def refresh_category_filter():
            cats = self.db.get_all_tag_categories()
            category_filter_combo['values'] = ["全部"] + [c['name'] for c in cats]
            if not category_filter_combo.get():
                category_filter_combo.set("全部")
            return cats
        refresh_category_filter()
        search_entry.bind('<KeyRelease>', lambda e: filter_list())
        category_filter_combo.bind('<<ComboboxSelected>>', lambda e: filter_list())
        sort_combo.bind('<<ComboboxSelected>>', lambda e: filter_list())
        # 上移/下移按钮在列表之后才创建；这里先占位，filter_list 会按排序方式启用/禁用它们
        reorder_buttons = []

        def current_sort_order():
            """下拉框文案 → tag_ui 的排序键（未知值退回分类顺序）。"""
            label = sort_order_var.get()
            for key, text in tag_ui.SORT_LABELS.items():
                if text == label:
                    return key
            return tag_ui.ORDER_BY_FIELD

        def filter_list(select_id=None, follow=False):
            """按搜索词/分类/有效性过滤后用 refresh_listbox 重建列表（保留选中项与滚动位置）。"""
            search_text = search_entry.get().lower()
            displayed_tags.clear()
            only_active = bool(active_only_var.get())
            all_tags = self.db.get_tags_with_category_name(only_active=only_active)
            cats = self.db.get_all_tag_categories()
            sel = category_filter_combo.get()
            cid = None
            if sel and sel != "全部":
                cur = next((c for c in cats if c['name']==sel), None)
                cid = cur['id'] if cur else None
            scoped = [t for t in all_tags if not cid or t.get('category_id') == cid]
            matched = tag_ui.filter_tags(scoped, search_text)
            ordered = tag_ui.sort_tags(matched, current_sort_order())
            items = []
            for tag in ordered:
                items.append((tag['id'], tag_ui.tag_row_label(tag)))
                displayed_tags.append(tag)
            if not items and search_text.strip():
                set_status(f"没有匹配「{search_entry.get().strip()}」的标签")
            refresh_listbox(tag_listbox, items, selected_id=select_id, follow=follow)
            # 只按分类顺序时上移/下移才有意义（否则是拿两个不相邻的 sort_order 互换）
            reorderable = tag_ui.can_reorder(current_sort_order())
            for btn in reorder_buttons:
                try:
                    btn.state(["!disabled"] if reorderable else ["disabled"])
                except Exception:
                    pass
            return None
        
        # 标签列表
        list_frame = ttk.LabelFrame(left_frame, text="标签列表")
        list_frame.pack(fill=tk.BOTH, expand=True, pady=5)

        list_container = ttk.Frame(list_frame)
        list_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        scrollbar = ttk.Scrollbar(list_container)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        tag_listbox = tk.Listbox(list_container, yscrollcommand=scrollbar.set, font=("Arial", 11), exportselection=False)
        tag_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 保存左侧列表的选择状态（需要在绑定之前定义）
        saved_tag_selection = []
        # 存储当前显示的标签列表（用于通过索引获取ID）
        displayed_tags = []
        
        def on_tag_listbox_select(event=None):
            # 更新保存的选择状态
            selection = tag_listbox.curselection()
            if selection:
                saved_tag_selection[:] = list(selection)
            else:
                # 选中被清掉时同步清掉缓存下标，避免 get_selected_tag_id() 指到别的标签
                saved_tag_selection.clear()
            on_tag_select()
        
        def handle_tag_listbox_event(event):
            """refresh_listbox 触发的选中变化不算用户点击，跳过重复刷新。"""
            if getattr(tag_listbox, '_skip_select_once', False):
                tag_listbox._skip_select_once = False
                return
            on_tag_listbox_select(event)
        
        tag_listbox.bind('<<ListboxSelect>>', handle_tag_listbox_event)
        scrollbar.config(command=tag_listbox.yview)
        
        # 填充列表
        def refresh_list(select_id=None, follow=False):
            return filter_list(select_id=select_id, follow=follow)
        
        refresh_list()
        
        # 操作按钮
        button_frame = ttk.Frame(left_frame)
        button_frame.pack(fill=tk.X, pady=5)
        
        def get_selected_tag_id():
            """通过索引获取选中标签的ID"""
            selection = saved_tag_selection if saved_tag_selection else tag_listbox.curselection()
            if not selection or not displayed_tags:
                return None
            idx = selection[0]
            if 0 <= idx < len(displayed_tags):
                return displayed_tags[idx]['id']
            return None
        
        def filter_list_index():
            """当前选中标签在 displayed_tags 里的下标；未选中返回 None（走缓存下标，兼容失焦）。"""
            selection = saved_tag_selection if saved_tag_selection else tag_listbox.curselection()
            if not selection or not displayed_tags:
                return None
            idx = selection[0]
            if 0 <= idx < len(displayed_tags):
                return idx
            return None
        
        def edit_tag():
            tag_id = require_selection()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            if not tag:
                return
            
            new_name = simpledialog.askstring("编辑标签", f"请输入新名称 (当前: {tag['name']}):")
            if new_name and new_name.strip():
                try:
                    self.db.update_tag(tag_id, new_name.strip())
                    refresh_list(select_id=tag_id)   # 按 id 定位：改名后选中的还是这个标签
                    set_status(f"已更新标签：{new_name.strip()}")
                except ValueError as e:
                    set_status(str(e), error=True)
        
        def delete_tag():
            tag_id = require_selection()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            if not tag:
                return
            
            if messagebox.askyesno("确认", f"确定要删除标签 '{tag['name']}' 吗？", parent=manager_window):
                self.db.delete_tag(tag_id)
                refresh_list()
                model_listbox.delete(0, tk.END)
                model_info_label.config(text="未选择标签")
                preview_canvas.delete("all")
                preview_label.config(text="未选择标签")
                set_status(f"已删除标签：{tag['name']}")
                # 更新当前图片信息
                if self.current_file_id:
                    self.update_image_info()
        
        def move_tag_up():
            """向上移动标签"""
            if not tag_ui.can_reorder(current_sort_order()):
                set_status("只有「分类顺序」排序下才能上下移动", error=True)
                return
            idx = filter_list_index()
            if idx is None:
                set_status("请先在列表里选一个标签", error=True)
                return
            if idx == 0:
                set_status("已经是第一个")
                return
            if idx >= len(displayed_tags):
                return
            tag_id1 = displayed_tags[idx]['id']
            tag_id2 = displayed_tags[idx - 1]['id']
            self.db.swap_tag_order(tag_id1, tag_id2)
            # follow=True：视图跟着这个标签走到新位置，别停在刷新前的位置（会看起来像跳回顶部）
            refresh_list(select_id=tag_id1, follow=True)
        
        def move_tag_down():
            """向下移动标签"""
            if not tag_ui.can_reorder(current_sort_order()):
                set_status("只有「分类顺序」排序下才能上下移动", error=True)
                return
            idx = filter_list_index()
            if idx is None:
                set_status("请先在列表里选一个标签", error=True)
                return
            if idx >= len(displayed_tags) - 1:
                set_status("已经是最后一个")
                return
            tag_id1 = displayed_tags[idx]['id']
            tag_id2 = displayed_tags[idx + 1]['id']
            self.db.swap_tag_order(tag_id1, tag_id2)
            refresh_list(select_id=tag_id1, follow=True)
        
        move_up_btn = ttk.Button(button_frame, text="上移", command=move_tag_up)
        move_up_btn.pack(side=tk.LEFT, padx=5)
        move_down_btn = ttk.Button(button_frame, text="下移", command=move_tag_down)
        move_down_btn.pack(side=tk.LEFT, padx=5)
        # 记下这两个按钮，filter_list 里按「排序方式」启用/禁用（按数量/名称排序时它们无意义）
        reorder_buttons.extend([move_up_btn, move_down_btn])
        ttk.Button(button_frame, text="编辑", command=edit_tag).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="删除", command=delete_tag).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="刷新", command=lambda: refresh_list()).pack(side=tk.LEFT, padx=5)
        def open_tag_category_manager():
            win = tk.Toplevel(manager_window)
            win.title("标签分类管理")
            win.geometry("500x500")
            left = ttk.Frame(win)
            left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, pady=5)
            addf = ttk.LabelFrame(left, text="新增分类")
            addf.pack(fill=tk.X, pady=5)
            addinp = ttk.Frame(addf)
            addinp.pack(fill=tk.X, padx=5, pady=5)
            add_entry2 = ttk.Entry(addinp, font=("Arial", 10))
            add_entry2.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
            def add_cat():
                n = add_entry2.get().strip()
                if not n:
                    messagebox.showwarning("警告", "请输入分类名称")
                    return
                try:
                    self.db.add_tag_category(n)
                    add_entry2.delete(0, tk.END)
                    refresh_cat_list()
                except ValueError as e:
                    messagebox.showwarning("警告", str(e))
            ttk.Button(addinp, text="添加", command=add_cat).pack(side=tk.LEFT, padx=5)
            listf = ttk.LabelFrame(left, text="分类列表")
            listf.pack(fill=tk.BOTH, expand=True, pady=5)
            listc = ttk.Frame(listf)
            listc.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
            sbar = ttk.Scrollbar(listc)
            sbar.pack(side=tk.RIGHT, fill=tk.Y)
            cat_listbox = tk.Listbox(listc, yscrollcommand=sbar.set, font=("Arial", 11), exportselection=False)
            cat_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sbar.config(command=cat_listbox.yview)
            displayed_categories = []
            def refresh_cat_list():
                cat_listbox.delete(0, tk.END)
                displayed_categories.clear()
                for c in self.db.get_all_tag_categories():
                    cat_listbox.insert(tk.END, c['name'])
                    displayed_categories.append(c)
            refresh_cat_list()
            def get_selected_category_id():
                sel = cat_listbox.curselection()
                if not sel or not displayed_categories:
                    return None
                idx = sel[0]
                if 0 <= idx < len(displayed_categories):
                    return displayed_categories[idx]['id']
                return None
            def move_cat_up():
                sel = cat_listbox.curselection()
                if not sel:
                    messagebox.showwarning("警告", "请先选择一个分类")
                    return
                idx = sel[0]
                if idx <= 0:
                    messagebox.showinfo("提示", "已经是第一个")
                    return
                cur = displayed_categories[idx]
                prev = displayed_categories[idx - 1]
                cur_order = cur.get('sort_order') or 0
                prev_order = prev.get('sort_order') or 0
                self.db.update_tag_category_sort_order(cur['id'], prev_order)
                self.db.update_tag_category_sort_order(prev['id'], cur_order)
                refresh_cat_list()
                cat_listbox.selection_set(idx - 1)
            def move_cat_down():
                sel = cat_listbox.curselection()
                if not sel:
                    messagebox.showwarning("警告", "请先选择一个分类")
                    return
                idx = sel[0]
                if idx >= len(displayed_categories) - 1:
                    messagebox.showinfo("提示", "已经是最后一个")
                    return
                cur = displayed_categories[idx]
                nxt = displayed_categories[idx + 1]
                cur_order = cur.get('sort_order') or 0
                next_order = nxt.get('sort_order') or 0
                self.db.update_tag_category_sort_order(cur['id'], next_order)
                self.db.update_tag_category_sort_order(nxt['id'], cur_order)
                refresh_cat_list()
                cat_listbox.selection_set(idx + 1)
            def edit_cat():
                sel = cat_listbox.curselection()
                if not sel:
                    messagebox.showwarning("警告", "请先选择一个分类")
                    return
                cid = get_selected_category_id()
                if not cid:
                    return
                cur = next((c for c in displayed_categories if c['id']==cid), None)
                if not cur:
                    return
                new_name = simpledialog.askstring("编辑分类", f"请输入新名称 (当前: {cur['name']}):")
                if new_name and new_name.strip():
                    try:
                        self.db.update_tag_category(cid, name=new_name.strip())
                        refresh_cat_list()
                        messagebox.showinfo("成功", f"已更新分类: {new_name}")
                    except Exception as e:
                        messagebox.showwarning("警告", str(e))
            def toggle_cat_active():
                cid = get_selected_category_id()
                if not cid:
                    messagebox.showwarning("警告", "请先选择一个分类")
                    return
                cur = next((c for c in displayed_categories if c['id']==cid), None)
                if not cur:
                    return
                is_active = 0 if cur.get('is_active',1) else 1
                self.db.update_tag_category(cid, is_active=bool(is_active))
                refresh_cat_list()
            def delete_cat():
                cid = get_selected_category_id()
                if not cid:
                    messagebox.showwarning("警告", "请先选择一个分类")
                    return
                if messagebox.askyesno("确认", "确定要删除该分类吗？"):
                    self.db.delete_tag_category(cid)
                    refresh_cat_list()
            bf = ttk.Frame(left)
            bf.pack(fill=tk.X, pady=5)
            ttk.Button(bf, text="上移", command=move_cat_up).pack(side=tk.LEFT, padx=5)
            ttk.Button(bf, text="下移", command=move_cat_down).pack(side=tk.LEFT, padx=5)
            ttk.Button(bf, text="编辑", command=edit_cat).pack(side=tk.LEFT, padx=5)
            ttk.Button(bf, text="切换有效性", command=toggle_cat_active).pack(side=tk.LEFT, padx=5)
            ttk.Button(bf, text="删除", command=delete_cat).pack(side=tk.LEFT, padx=5)
            ttk.Button(bf, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=5)
        ttk.Button(button_frame, text="分类管理", command=open_tag_category_manager).pack(side=tk.LEFT, padx=5)
        # 用 on_close 而不是 destroy：它会把 self.current_dialog 清空，
        # 否则下次打开时 self.current_dialog 仍指向已销毁的窗口
        ttk.Button(button_frame, text="关闭", command=on_close).pack(side=tk.RIGHT, padx=5)

        # ── 键盘操作 ────────────────────────────────────────────────
        # 整理标签的循环是「找到 → 改名 / 改分类 / 删掉」，全程在列表和搜索框之间来回。
        # 让这个循环不用摸鼠标：F2/回车 编辑、Delete 删除、Ctrl+F 搜索、Esc 清搜索再关窗。
        def _is_text_widget(widget):
            return isinstance(widget, (ttk.Entry, tk.Entry, tk.Text, ttk.Combobox, tk.Spinbox))

        def on_manager_key(event):
            focus = manager_window.focus_get()
            keysym = event.keysym
            if keysym == 'Escape':
                # Esc 一级一级往回退：先清掉正在输入的框，再清搜索，最后才关窗口。
                # 直接关窗会连带丢掉刚敲了一半的标签名。
                # 只清单行输入框（Entry），不碰「简介」那个多行 Text —— 那是正文，误清会丢内容。
                if isinstance(focus, (ttk.Entry, tk.Entry)):
                    try:
                        if focus.get():
                            focus.delete(0, tk.END)
                            set_status("已清空输入")
                            return 'break'
                    except Exception:
                        pass
                if search_entry.get():
                    search_entry.delete(0, tk.END)
                    filter_list()
                    set_status("已清空搜索")
                else:
                    on_close()
                return 'break'
            if keysym == 'F2' or (keysym == 'Return' and not _is_text_widget(focus)):
                edit_tag()
                return 'break'
            if keysym == 'Delete' and not _is_text_widget(focus):
                delete_tag()
                return 'break'
            if keysym.lower() == 'f' and (event.state & 0x4):
                search_entry.focus_set()
                search_entry.select_range(0, tk.END)
                return 'break'
            return None

        manager_window.bind('<KeyPress>', on_manager_key)
        # 双击一行 = 编辑（列表里最自然的"打开"手势）
        tag_listbox.bind('<Double-Button-1>', lambda e: edit_tag())
        
        # 中间：预览图和详细信息
        middle_frame = ttk.Frame(tag_pane)
        tag_pane.add(middle_frame, weight=1)
        middle_frame.config(width=250)
        
        # 预览图区域
        preview_frame = ttk.LabelFrame(middle_frame, text="预览图")
        preview_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        preview_canvas = tk.Canvas(preview_frame, bg="white", width=220, height=220)
        preview_canvas.pack(padx=5, pady=5)
        
        preview_label = ttk.Label(preview_frame, text="未选择标签", font=("Arial", 10))
        preview_label.pack(pady=5)
        desc_label2 = ttk.Label(preview_frame, text="简介")
        desc_label2.pack(anchor=tk.W, padx=5)
        tag_desc_text = tk.Text(preview_frame, height=5, wrap="word")
        tag_desc_text.pack(fill=tk.X, padx=5, pady=5)
        cat_frame = ttk.Frame(preview_frame)
        cat_frame.pack(fill=tk.X, padx=5, pady=5)
        ttk.Label(cat_frame, text="所属分类").pack(side=tk.LEFT)
        category_combo = ttk.Combobox(cat_frame, state="readonly")
        category_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        def refresh_category_options():
            cats = self.db.get_all_tag_categories()
            names = ["无"] + [c['name'] for c in cats]
            category_combo['values'] = names
            return cats
        current_categories = refresh_category_options()
        def save_tag_category():
            tid = get_selected_tag_id()
            if not tid:
                return
            name = category_combo.get()
            if not name or name == "无":
                self.db.set_tag_category(tid, None)
                refresh_list(select_id=tid, follow=True)
                set_status("分类已保存：无")
                return
            cats = self.db.get_all_tag_categories()
            found = next((c for c in cats if c['name']==name), None)
            if found:
                self.db.set_tag_category(tid, found['id'])
                refresh_list(select_id=tid, follow=True)
                set_status(f"分类已保存：{found['name']}")
            else:
                set_status("未找到选中的分类名称，无法保存", error=True)
        ttk.Button(preview_frame, text="保存分类", command=save_tag_category).pack(fill=tk.X, pady=2)
        
        # 预览图操作按钮
        preview_button_frame = ttk.Frame(preview_frame)
        preview_button_frame.pack(fill=tk.X, padx=5, pady=5)
        
        def set_preview_image():
            tag_id = require_selection()
            if not tag_id:
                return

            # 与模特头像同一套流程：先在该标签的已录入媒体里随机挑，再进正方框裁切
            preview_base64 = self.pick_preview_avatar(
                manager_window, title="设置标签预览图", tag_id=tag_id,
                subtitle="从该标签已录入的图片/视频里挑一张，或从本地选择图片",
            )
            if not preview_base64:
                return
            try:
                self.db.update_tag_preview(tag_id, preview_base64)
                on_tag_select()
                set_status("预览图已更新")
            except Exception as e:
                set_status(f"更新预览图失败: {str(e)}", error=True)
        
        def remove_preview_image():
            tag_id = require_selection()
            if not tag_id:
                return
            
            if messagebox.askyesno("确认", "确定要删除预览图吗？", parent=manager_window):
                try:
                    self.db.update_tag_preview(tag_id, None)
                    on_tag_select()
                    set_status("预览图已删除")
                except Exception as e:
                    set_status(f"删除预览图失败: {str(e)}", error=True)
        
        ttk.Button(preview_button_frame, text="设置预览图", command=set_preview_image).pack(fill=tk.X, pady=2)
        ttk.Button(preview_button_frame, text="删除预览图", command=remove_preview_image).pack(fill=tk.X, pady=2)
        # 标签有效性切换按钮
        tag_active_state = {'active': True}
        def update_tag_active_btn():
            tag_active_btn.config(text=("设为无效" if tag_active_state['active'] else "设为有效"))
        def on_toggle_tag_active():
            tid = require_selection()
            if not tid:
                return
            try:
                new_state = not tag_active_state['active']
                self.db.update_tag_active(tid, new_state)
                tag_active_state['active'] = new_state
                update_tag_active_btn()
                on_tag_select()
                set_status("标签已设为有效" if new_state else "标签已设为无效")
            except Exception as e:
                set_status(f"更新有效性失败: {str(e)}", error=True)
        def save_tag_desc():
            tag_id = require_selection()
            if not tag_id:
                return
            desc = tag_desc_text.get("1.0", tk.END).strip()
            try:
                self.db.update_tag_description(tag_id, desc)
                on_tag_select()
                set_status("简介已保存")
            except Exception as e:
                set_status(f"保存简介失败: {str(e)}", error=True)
        ttk.Button(preview_frame, text="保存简介", command=save_tag_desc).pack(fill=tk.X, pady=2)
        tag_active_btn = ttk.Button(preview_frame, text="设为无效", command=on_toggle_tag_active)
        tag_active_btn.pack(fill=tk.X, pady=2)
        
        # 右侧：模特关联管理
        right_frame = ttk.Frame(tag_pane)
        tag_pane.add(right_frame, weight=2)
        try:
            right_frame.config(width=360)
            right_frame.pack_propagate(False)
        except Exception:
            pass
        
        model_info_label = ttk.Label(right_frame, text="未选择标签", font=("Arial", 12, "bold"))
        model_info_label.pack(pady=5)
        
        # 模特列表显示/隐藏控制
        model_display_frame = ttk.Frame(right_frame)
        model_display_frame.pack(fill=tk.X, pady=2)
        model_display_var = tk.BooleanVar(value=True)
        model_display_check = ttk.Checkbutton(model_display_frame, text="显示关联模特", variable=model_display_var)
        model_display_check.pack(side=tk.LEFT, padx=5)
        
        # 关联的模特列表
        model_list_frame = ttk.LabelFrame(right_frame, text="关联的模特")
        model_list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        def toggle_model_display():
            if model_display_var.get():
                model_list_frame.pack(fill=tk.BOTH, expand=True, pady=5)
            else:
                model_list_frame.pack_forget()
        
        model_display_var.trace('w', lambda *args: toggle_model_display())
        
        model_list_container = ttk.Frame(model_list_frame)
        model_list_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        model_scrollbar = ttk.Scrollbar(model_list_container)
        model_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        model_listbox = tk.Listbox(model_list_container, yscrollcommand=model_scrollbar.set, font=("Arial", 10), exportselection=False)
        model_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        model_scrollbar.config(command=model_listbox.yview)
        
        # 保存右侧列表的选择状态
        saved_model_selection = []
        
        # 绑定双击事件以删除模特
        def on_model_double_click(event):
            # 使用保存的左侧列表选择状态
            if not saved_tag_selection:
                # 尝试从当前选择获取
                selection = tag_listbox.curselection()
                if not selection:
                    messagebox.showwarning("警告", "请先选择一个标签")
                    return
                saved_tag_selection[:] = list(selection)
            else:
                # 恢复保存的选择
                tag_listbox.selection_clear(0, tk.END)
                for idx in saved_tag_selection:
                    tag_listbox.selection_set(idx)
            
            # 使用保存的右侧列表选择状态
            if not saved_model_selection:
                # 尝试从当前选择获取
                model_selection = model_listbox.curselection()
                if not model_selection:
                    messagebox.showwarning("警告", "请先选择一个模特")
                    return
                saved_model_selection[:] = list(model_selection)
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            
            model_id = get_selected_model_id_from_list()
            if not model_id:
                return
            model = self.db.get_model(model_id)
            
            # 添加确认对话框
            if messagebox.askyesno("确认", f"确定要从标签 '{tag['name']}' 移除模特 '{model['name']}' 吗？"):
                self.db.remove_model_tag(model_id, tag_id)
                on_tag_select()
        
        model_listbox.bind('<Double-Button-1>', on_model_double_click)
        
        # 点击时同步选择状态（<<ListboxSelect>>在点击已选中项时不触发）
        def on_model_listbox_click(event):
            model_selection = model_listbox.curselection()
            if model_selection:
                saved_model_selection[:] = list(model_selection)
            model_listbox.focus_set()
        
        model_listbox.bind('<Button-1>', on_model_listbox_click)
        
        # 绑定选择事件以保存右侧列表的选择状态
        def on_model_listbox_select(event):
            selection = model_listbox.curselection()
            if selection:
                saved_model_selection[:] = list(selection)
        
        model_listbox.bind('<<ListboxSelect>>', on_model_listbox_select)
        
        # 管理模特关联
        model_manage_frame = ttk.LabelFrame(right_frame, text="管理模特关联")
        model_manage_frame.pack(fill=tk.X, pady=5)
        
        # 存储当前显示的模特列表（用于通过索引获取ID）
        displayed_models = []
        
        def get_selected_model_id_from_list():
            """通过索引获取选中模特的ID（从关联模特列表）"""
            model_selection = model_listbox.curselection()
            if not model_selection or not displayed_models:
                return None
            idx = model_selection[0]
            if 0 <= idx < len(displayed_models):
                return displayed_models[idx]['id']
            return None
        
        def on_tag_select():
            # 优先使用保存的选择状态
            if saved_tag_selection:
                selection = saved_tag_selection
            else:
                selection = tag_listbox.curselection()
            
            if not selection:
                model_listbox.delete(0, tk.END)
                displayed_models.clear()
                model_info_label.config(text="未选择标签")
                preview_label.config(text="未选择标签")
                preview_canvas.delete("all")
                saved_tag_selection.clear()
                return
            
            # 更新保存的选择状态
            saved_tag_selection[:] = list(selection)
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            if not tag:
                return
            
            model_info_label.config(text=f"标签: {tag['name']}")
            preview_label.config(text=tag['name'])
            tag_desc_text.delete("1.0", tk.END)
            tag_desc_text.insert(tk.END, tag.get('description') or '')
            try:
                tag_active_state['active'] = bool(tag.get('is_active', 1))
            except Exception:
                tag_active_state['active'] = True
            update_tag_active_btn()
            try:
                cats = refresh_category_options()
                cid = tag.get('category_id')
                if cid:
                    nm = next((c['name'] for c in cats if c['id']==cid), None)
                    category_combo.set(nm or "无")
                else:
                    category_combo.set("无")
            except Exception:
                pass
            
            # 显示预览图
            preview_canvas.delete("all")
            if tag.get('preview_image_path'):
                try:
                    img = self.load_image_from_base64(tag['preview_image_path'])
                    if img:
                        img.thumbnail((200, 200), Image.Resampling.LANCZOS)
                        photo = ImageTk.PhotoImage(img)
                        preview_canvas.create_image(110, 110, image=photo, anchor=tk.CENTER)
                        preview_canvas.image = photo  # 保持引用
                    else:
                        preview_canvas.create_text(110, 110, text="预览图加载失败", fill="red")
                except Exception as e:
                    preview_canvas.create_text(110, 110, text="预览图加载失败", fill="red")
            else:
                preview_canvas.create_text(110, 110, text="无预览图", fill="gray")
            
            # 获取关联的模特（需要查询model_tags表）
            conn = self.db.get_connection()
            cursor = conn.cursor()
            cursor.execute('''
                SELECT m.* FROM models m
                INNER JOIN model_tags mt ON m.id = mt.model_id
                WHERE mt.tag_id = ?
                ORDER BY m.sort_order, m.name
            ''', (tag_id,))
            models = [dict(row) for row in cursor.fetchall()]
            conn.close()
            
            model_listbox.delete(0, tk.END)
            displayed_models.clear()
            for model in models:
                model_listbox.insert(tk.END, model['name'])
                displayed_models.append(model)
        
        def add_model_to_tag():
            # 优先使用保存的选择状态
            if saved_tag_selection:
                selection = saved_tag_selection
            else:
                selection = tag_listbox.curselection()
            
            if not selection:
                messagebox.showwarning("警告", "请先选择一个标签")
                return
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            
            # 获取已关联的模特
            conn = self.db.get_connection()
            cursor = conn.cursor()
            cursor.execute('''
                SELECT m.id FROM models m
                INNER JOIN model_tags mt ON m.id = mt.model_id
                WHERE mt.tag_id = ?
            ''', (tag_id,))
            current_model_ids = {row['id'] for row in cursor.fetchall()}
            conn.close()
            
            # 打开模特选择对话框
            all_models = self.db.get_all_models()
            
            model_dialog = tk.Toplevel(manager_window)
            model_dialog.title("选择模特（只能选择已有模特）")
            model_dialog.geometry("350x500")
            model_dialog.transient(manager_window)
            model_dialog.grab_set()
            
            # 使用复选框替代Listbox
            model_frame = ttk.LabelFrame(model_dialog, text="选择模特（可多选）")
            model_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            
            model_canvas, model_scrollbar, model_scrollable_frame = self._create_scrollable_frame(model_frame)
            model_canvas.configure(height=350)
            model_canvas.pack(side="left", fill="both", expand=True)
            model_scrollbar.pack(side="right", fill="y")

            # 存储复选框变量
            model_vars = {}
            for model in all_models:
                var = tk.BooleanVar()
                model_vars[model['id']] = var
                if model['id'] in current_model_ids:
                    var.set(True)
                
                checkbutton = ttk.Checkbutton(
                    model_scrollable_frame, 
                    text=model['name'], 
                    variable=var
                )
                checkbutton.pack(anchor="w", padx=5, pady=2)
            
            def save_model_association():
                # 获取选中的模特
                selected_model_ids = [model_id for model_id, var in model_vars.items() if var.get()]
                # 为每个选中的模特添加标签关联
                for model_id in selected_model_ids:
                    self.db.add_model_tag(model_id, tag_id)
                on_tag_select()
                model_dialog.destroy()
            
            button_frame2 = ttk.Frame(model_dialog)
            button_frame2.pack(fill=tk.X, padx=10, pady=10)
            ttk.Button(button_frame2, text="确定", command=save_model_association).pack(side=tk.LEFT, padx=5)
            ttk.Button(button_frame2, text="取消", command=model_dialog.destroy).pack(side=tk.LEFT, padx=5)
        
        def remove_model_from_tag():
            # 优先使用保存的左侧列表选择状态
            if saved_tag_selection:
                selection = saved_tag_selection
            else:
                selection = tag_listbox.curselection()
            
            if not selection:
                messagebox.showwarning("警告", "请先选择一个标签")
                return
            
            # 优先使用保存的右侧列表选择状态
            if saved_model_selection:
                model_selection = saved_model_selection
            else:
                model_selection = model_listbox.curselection()
            
            if not model_selection:
                messagebox.showwarning("警告", "请先选择一个模特")
                return
            
            tag_id = get_selected_tag_id()
            if not tag_id:
                return
            tag = self.db.get_tag(tag_id)
            
            model_id = get_selected_model_id_from_list()
            if not model_id:
                return
            model = self.db.get_model(model_id)
            
            # 添加确认对话框
            if messagebox.askyesno("确认", f"确定要从标签 '{tag['name']}' 移除模特 '{model['name']}' 吗？"):
                self.db.remove_model_tag(model_id, tag_id)
                on_tag_select()
        
        ttk.Button(model_manage_frame, text="添加模特", command=add_model_to_tag).pack(fill=tk.X, padx=5, pady=5)
        ttk.Button(model_manage_frame, text="移除模特", command=remove_model_from_tag).pack(fill=tk.X, padx=5, pady=5)
    
    def open_tag_edit_dialog(self, file_id, parent, title="更改文件标签", on_saved=None, show_next_button=False):
        """打开单个文件的标签编辑对话框，逻辑与文件回显里的“更改标签”一致。

        on_saved(file_id, selected_tag_ids, next_file) 在保存成功后回调；
        show_next_button=True 时额外显示“保存并下一张”按钮（预留）。
        """
        try:
            all_tags = self.db.get_tags_with_category_name()
            current_tags = self.db.get_file_tags(file_id)
        except Exception as e:
            messagebox.showerror("错误", f"读取标签失败:\n{str(e)}", parent=parent)
            return
        current_tag_ids = {t['id'] for t in current_tags}

        tag_dialog = tk.Toplevel(parent)
        tag_dialog.title(title)
        tag_dialog.geometry("660x720")
        tag_dialog.transient(parent)
        tag_dialog.grab_set()

        tag_frame = ttk.LabelFrame(tag_dialog, text="选择标签（可多选）")
        tag_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # ── 搜索框：标签一多，靠眼睛在六列复选框里找就是不现实 ──────────
        # 输入 → 只剩匹配项；只剩一条时按回车直接勾上，并把搜索框清空等下一个词，
        # 于是"给一张图打三四个标签"变成：搜 → 回车 → 搜 → 回车 → Ctrl+回车保存。
        search_row = ttk.Frame(tag_frame)
        search_row.pack(fill=tk.X, padx=6, pady=(6, 2))
        search_var = tk.StringVar(master=tag_dialog, value="")
        search_entry = ttk.Entry(search_row, textvariable=search_var)
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # 每个标签一个 BooleanVar：建立一次、跨过滤复用，
        # 所以"搜到一半改了筛选"不会把已经勾好的选择丢掉
        tag_vars = {tag['id']: tk.BooleanVar(master=tag_dialog, value=tag['id'] in current_tag_ids)
                    for tag in all_tags}
        columns = 6

        hint_var = tk.StringVar(master=tag_dialog, value="")
        ttk.Label(tag_frame, textvariable=hint_var, anchor=tk.W, foreground="#3b7ddd")\
            .pack(fill=tk.X, padx=6, pady=(0, 4))

        def selected_names():
            return [tag['name'] for tag in all_tags if tag_vars[tag['id']].get()]

        def update_hint():
            try:
                hint_var.set(tag_ui.selection_hint(selected_names()))
            except tk.TclError:
                pass

        tag_canvas, tag_scrollbar, tag_scrollable_frame = self._create_scrollable_frame(tag_frame)
        tag_canvas.configure(height=470)
        tag_canvas.bind("<MouseWheel>", lambda e: tag_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        tag_scrollable_frame.bind("<MouseWheel>", lambda e: tag_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        tag_canvas.pack(side="left", fill="both", expand=True)
        tag_scrollbar.pack(side="right", fill="y")

        def render(query=""):
            """按搜索词重建复选框（分类分组顺序沿用数据库，未分类垫底）。"""
            for child in tag_scrollable_frame.winfo_children():
                child.destroy()
            shown = tag_ui.filter_tags(all_tags, query)
            if not shown:
                ttk.Label(tag_scrollable_frame, text=f"没有匹配「{query.strip()}」的标签",
                          foreground="#888").pack(padx=12, pady=22)
                return
            for label, rows in tag_ui.group_tags(shown):
                section = ttk.LabelFrame(tag_scrollable_frame, text=f"{label}（{len(rows)}）")
                section.pack(fill=tk.X, expand=False, padx=2, pady=2)
                for c in range(columns):
                    section.grid_columnconfigure(c, weight=1)
                for i, tag in enumerate(rows):
                    ttk.Checkbutton(
                        section, text=tag['name'], variable=tag_vars[tag['id']],
                        command=update_hint,
                    ).grid(row=i // columns, column=i % columns, sticky="w", padx=2, pady=1)

        # 边输边过滤，但 140ms 内不重建（几百个复选框逐键重建会明显卡手）
        render_job = {"id": None}

        def schedule_render(*_args):
            if render_job["id"] is not None:
                try:
                    tag_dialog.after_cancel(render_job["id"])
                except Exception:
                    pass
            def do_render():
                render_job["id"] = None
                render(search_var.get())
            try:
                render_job["id"] = tag_dialog.after(140, do_render)
            except tk.TclError:
                render_job["id"] = None

        search_var.trace_add("write", schedule_render)

        render("")
        update_hint()

        def scroll_to_first_selected():
            """打开时把视图落在第一个已选标签上（一个文件常有十来个标签）。"""
            checked = [i for i, tag in enumerate(all_tags) if tag_vars[tag['id']].get()]
            if not checked:
                return
            total = max(len(all_tags) - 1, 1)
            try:
                tag_canvas.update_idletasks()
                tag_canvas.yview_moveto(max(0.0, (checked[0] / total) - 0.06))
            except tk.TclError:
                pass

        try:
            tag_dialog.after(30, scroll_to_first_selected)
        except tk.TclError:
            pass

        def save_tag_changes(next_file=False):
            selected_tag_ids = [tag_id for tag_id, var in tag_vars.items() if var.get()]
            try:
                self.db.set_file_tags(file_id, selected_tag_ids)
                if on_saved is not None:
                    on_saved(file_id, selected_tag_ids, bool(next_file))
                tag_dialog.destroy()
                # 保存后不再弹「标签已更新」：对话框关闭 + 列表刷新本身就是反馈，
                # 连续给多张图打标签时，这个弹窗每张都要点一次。
            except Exception as e:
                messagebox.showerror("错误", f"更新标签失败:\n{str(e)}", parent=tag_dialog)

        def on_search_key(event):
            if event.keysym in ('Return', 'KP_Enter'):
                hits = tag_ui.filter_tags(all_tags, search_var.get())
                single = tag_ui.only_match(hits)
                if single is not None:
                    # 只有一条命中时才"回车即勾选"；多义时不替用户猜
                    var = tag_vars[single['id']]
                    var.set(not var.get())
                    update_hint()
                    search_var.set("")
                    render("")
                return 'break'
            if event.keysym == 'Escape':
                tag_dialog.destroy()
                return 'break'
            return None

        search_entry.bind('<KeyPress>', on_search_key)

        def on_dialog_key(event):
            focus = tag_dialog.focus_get()
            if event.keysym == 'Escape':
                tag_dialog.destroy()
                return 'break'
            if event.keysym in ('Return', 'KP_Enter') and focus is not search_entry:
                save_tag_changes(False)
                return 'break'
            return None

        tag_dialog.bind('<KeyPress>', on_dialog_key)

        button_frame = ttk.Frame(tag_dialog)
        button_frame.pack(fill=tk.X, padx=10, pady=10)
        ttk.Button(button_frame, text="确定", command=lambda: save_tag_changes(False)).pack(side=tk.LEFT, padx=5)
        if show_next_button:
            ttk.Button(button_frame, text="保存并下一张", command=lambda: save_tag_changes(True)).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="取消", command=tag_dialog.destroy).pack(side=tk.LEFT, padx=5)
        ttk.Label(button_frame, text="回车 保存 · Esc 取消 · 搜索框回车勾选唯一结果",
                  foreground="#888").pack(side=tk.RIGHT, padx=6)

        try:
            search_entry.focus_set()
        except tk.TclError:
            pass

    def open_file_browser(self):
        """打开文件回显窗口"""
        # 如果已有对话框打开，聚焦到已打开的对话框
        if self.current_dialog is not None:
            try:
                self.current_dialog.lift()
                self.current_dialog.focus_force()
                return
            except Exception:
                # 如果对话框已被销毁，清除引用
                self.current_dialog = None
        
        browser_window = tk.Toplevel(self.root)
        browser_window.title("文件回显 - 已处理文件列表")
        browser_window.geometry("1400x800")
        browser_window.transient(self.root)
        
        # 记录当前打开的对话框
        self.current_dialog = browser_window
        
        # 对话框关闭时清除引用
        def on_close():
            self.current_dialog = None
            browser_window.destroy()
        
        browser_window.protocol("WM_DELETE_WINDOW", on_close)
        
        # 顶部工具栏
        toolbar_frame = ttk.Frame(browser_window)
        toolbar_frame.pack(fill=tk.X, padx=5, pady=5)
        
        ttk.Button(toolbar_frame, text="刷新", command=lambda: refresh_file_list()).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar_frame, text="重复文件处理", command=lambda: open_duplicate_dialog()).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar_frame, text="关闭", command=on_close).pack(side=tk.RIGHT, padx=5)
        
        # 搜索框
        search_frame = ttk.Frame(toolbar_frame)
        search_frame.pack(side=tk.LEFT, padx=10)
        ttk.Label(search_frame, text="搜索:").pack(side=tk.LEFT, padx=5)
        search_entry = ttk.Entry(search_frame, width=30)
        search_entry.pack(side=tk.LEFT, padx=5)
        
        # 主内容区域
        main_container = ttk.Frame(browser_window)
        main_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        # 左侧：文件列表
        left_frame = ttk.Frame(main_container)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=False, padx=5)
        left_frame.config(width=600)
        try:
            left_frame.pack_propagate(False)
        except Exception:
            pass
        
        list_label = ttk.Label(left_frame, text="文件列表", font=("Arial", 12, "bold"))
        list_label.pack(pady=5)
        
        list_container = ttk.Frame(left_frame)
        list_container.pack(fill=tk.BOTH, expand=True)
        
        list_scrollbar = ttk.Scrollbar(list_container)
        list_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        file_listbox = tk.Listbox(list_container, yscrollcommand=list_scrollbar.set, font=("Arial", 10), exportselection=False)
        file_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        list_scrollbar.config(command=file_listbox.yview)
        
        # 右侧：文件详情
        right_frame = ttk.Frame(main_container)
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=5)
        
        # 文件预览图
        preview_frame = ttk.LabelFrame(right_frame, text="文件预览")
        preview_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        preview_canvas = tk.Canvas(preview_frame, bg="white", width=600, height=400)
        preview_canvas.pack(padx=5, pady=5)
        
        # 文件操作按钮区域
        action_frame = ttk.Frame(right_frame)
        action_frame.pack(fill=tk.X, pady=5)
        
        # 加入黑名单按钮
        blacklist_button = tk.Button(
            action_frame,
            text="🚫 加入黑名单",
            command=lambda: add_to_blacklist_from_browser(),
            bg="#F44336",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        blacklist_button.pack(side=tk.LEFT, padx=5, ipadx=10, ipady=5)
        
        # 更改标签按钮
        change_tags_button = tk.Button(
            action_frame,
            text="🏷️ 更改标签",
            command=lambda: change_file_tags(),
            bg="#FF9800",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        change_tags_button.pack(side=tk.LEFT, padx=5, ipadx=10, ipady=5)
        
        rename_button = tk.Button(
            action_frame,
            text="✏️ 更改源文件名",
            command=lambda: change_original_file_name(),
            bg="#3F51B5",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        rename_button.pack(side=tk.LEFT, padx=5, ipadx=10, ipady=5)
        change_thumb_button = tk.Button(
            action_frame,
            text="🖼️ 更改预览图",
            command=lambda: change_file_thumbnail(),
            bg="#3F51B5",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        change_thumb_button.pack(side=tk.LEFT, padx=5, ipadx=10, ipady=5)
        enlarge_button = tk.Button(
            action_frame,
            text="🔍 放大查看",
            command=lambda: open_full_image(),
            bg="#009688",
            fg="white",
            font=("Arial", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
            cursor="hand2"
        )
        enlarge_button.pack(side=tk.LEFT, padx=5, ipadx=10, ipady=5)
        
        # 文件信息
        info_frame = ttk.LabelFrame(right_frame, text="文件信息")
        info_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        # 创建信息显示区域（使用Text widget以支持多行和滚动）
        # 使用NORMAL状态以便选中文本，但通过事件阻止编辑
        info_text = tk.Text(info_frame, height=20, wrap=tk.WORD, font=("Arial", 10))
        info_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        # 不设置为DISABLED，以便用户可以选中文本进行复制
        
        # 存储当前选择的文件索引，用于在失去焦点后恢复选择
        current_selected_index = [None]
        
        def save_selection():
            """保存当前列表选择状态"""
            selection = file_listbox.curselection()
            if selection:
                current_selected_index[0] = selection[0]
        
        def restore_selection():
            """恢复列表选择状态"""
            if current_selected_index[0] is not None:
                file_listbox.selection_set(current_selected_index[0])
                file_listbox.see(current_selected_index[0])
        
        def prevent_edit(event):
            """阻止编辑信息框内容（只读）"""
            return "break"
        
        def on_info_text_focus_in(event):
            """信息框获得焦点时，保存列表选择状态"""
            save_selection()
        
        def on_info_text_focus_out(event):
            """信息框失去焦点时，恢复列表焦点和选择状态"""
            restore_selection()
            if current_selected_index[0] is not None:
                file_listbox.focus_set()
        
        # 阻止编辑：绑定所有可能修改内容的事件
        info_text.bind("<Key>", prevent_edit)
        info_text.bind("<Button-2>", prevent_edit)  # 中键粘贴
        info_text.bind("<Button-3>", prevent_edit)  # 右键菜单
        info_text.bind("<Control-v>", prevent_edit)  # Ctrl+V
        info_text.bind("<Control-V>", prevent_edit)
        
        # 绑定焦点事件：允许信息框获得焦点以便复制，但保持列表选择状态
        info_text.bind("<FocusIn>", on_info_text_focus_in)
        info_text.bind("<FocusOut>", on_info_text_focus_out)
        
        # 存储文件数据
        displayed_files = []

        def format_file_size(size_bytes):
            """格式化文件大小"""
            if size_bytes is None:
                return "未知"
            for unit in ['B', 'KB', 'MB', 'GB']:
                if size_bytes < 1024.0:
                    return f"{size_bytes:.2f} {unit}"
                size_bytes /= 1024.0
            return f"{size_bytes:.2f} TB"
        
        page_state = {'offset': 0, 'limit': 200, 'loading': False}

        def append_files(files):
            for file in files:
                file_path = file.get('file_path')
                file_name = file.get('original_file_name') or file.get('file_name') or os.path.basename(file_path or '')
                file_id = file['id']
                models = []
                try:
                    models = self.db.get_file_models(file_id)
                except Exception:
                    models = []
                if models:
                    model_names = [m['name'] for m in models]
                    display_text = f"{', '.join(model_names)}-{file_name}"
                else:
                    display_text = file_name
                file_listbox.insert(tk.END, display_text)
                displayed_files.append(file)

        def refresh_file_list():
            """刷新文件列表（分页加载）"""
            file_listbox.delete(0, tk.END)
            displayed_files.clear()
            page_state['offset'] = 0
            page_state['loading'] = True
            search_text = search_entry.get().strip()
            try:
                files = self.db.get_files_page(offset=page_state['offset'], limit=page_state['limit'], search_text=search_text)
            except Exception:
                files = []
            append_files(files)
            page_state['offset'] += len(files)
            page_state['loading'] = False

        def _get_duplicate_latest_files():
            conn = self.db.get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT md5, COUNT(*) as c, MIN(created_at) as earliest
                FROM files
                WHERE md5 IS NOT NULL AND md5 != ''
                GROUP BY md5
                HAVING c > 1
            """)
            groups = [dict(r) for r in cursor.fetchall()]
            duplicates = []
            for g in groups:
                md5 = g.get('md5')
                if not md5:
                    continue
                cursor.execute("""
                    SELECT * FROM files WHERE md5 = ? ORDER BY created_at ASC
                """, (md5,))
                rows = [dict(r) for r in cursor.fetchall()]
                if not rows:
                    continue
                # 裸查询出口补解析（DB 存 data/ 相对路径）
                for r in rows:
                    if r.get('file_path'):
                        r['file_path'] = resolve_abs(r['file_path'])
                    if r.get('thumbnail_path'):
                        r['thumbnail_path'] = resolve_abs(r['thumbnail_path'])
                keep = rows[0]
                keep_id = keep.get('id')
                keep_name = keep.get('original_file_name') or keep.get('file_name') or os.path.basename(keep.get('file_path') or '')
                keep_time = keep.get('created_at') or ''
                for r in rows[1:]:
                    r['_dup_keep_id'] = keep_id
                    r['_dup_keep_name'] = keep_name
                    r['_dup_keep_time'] = keep_time
                    duplicates.append(r)
            conn.close()
            duplicates.sort(key=lambda x: x.get('created_at') or '', reverse=True)
            return duplicates

        def _dup_display_text(file):
            name = file.get('original_file_name') or file.get('file_name') or os.path.basename(file.get('file_path') or '')
            keep_name = file.get('_dup_keep_name') or ''
            ct = file.get('created_at') or ''
            keep_time = file.get('_dup_keep_time') or ''
            try:
                models = self.db.get_file_models(file.get('id'))
            except Exception:
                models = []
            mnames = ", ".join([m.get('name') for m in models if m.get('name')]) if models else ""
            parts = [ct, name]
            if mnames:
                parts.insert(1, mnames)
            if keep_name:
                parts.append(f"保留：{keep_name} {keep_time}")
            return " | ".join([p for p in parts if p])

        def _remove_file_record_only(file):
            try:
                self.db.delete_file(file.get('id'))
                return True
            except Exception:
                return False

        def _move_to_bad_and_delete(file):
            file_path = file.get('file_path')
            file_id = file.get('id')
            bad_folder = os.path.join(get_data_root(), "bad")
            os.makedirs(bad_folder, exist_ok=True)
            thumb_path = file.get('thumbnail_path')
            if file_path and os.path.exists(file_path):
                original_filename = file.get('original_file_name') or file.get('file_name') or os.path.basename(file_path)
                target_path = os.path.join(bad_folder, original_filename)
                if os.path.exists(target_path):
                    name, ext = os.path.splitext(original_filename)
                    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    target_path = os.path.join(bad_folder, f"{name}_{timestamp}{ext}")
                shutil.move(file_path, target_path)
            try:
                if thumb_path and os.path.exists(thumb_path):
                    thumb_name = os.path.basename(thumb_path)
                    thumb_target = os.path.join(bad_folder, thumb_name)
                    if os.path.exists(thumb_target):
                        tname, text = os.path.splitext(thumb_name)
                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        thumb_target = os.path.join(bad_folder, f"{tname}_{ts}{text}")
                    shutil.move(thumb_path, thumb_target)
            except Exception:
                pass
            try:
                if file_id:
                    self.db.delete_file(file_id)
            except Exception:
                return False
            return True

        def open_duplicate_dialog():
            duplicates = _get_duplicate_latest_files()
            if not duplicates:
                messagebox.showinfo("提示", "未找到重复文件")
                return
            dlg = tk.Toplevel(browser_window)
            dlg.title("重复文件处理")
            dlg.geometry("900x700")
            dlg.transient(browser_window)
            dlg.grab_set()
            top = ttk.Frame(dlg)
            top.pack(fill=tk.X, padx=10, pady=8)
            ttk.Label(top, text=f"重复文件 {len(duplicates)} 条（已保留每组最早记录）").pack(side=tk.LEFT)
            list_frame = ttk.Frame(dlg)
            list_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
            canvas, scrollbar, inner = self._create_scrollable_frame(list_frame)
            canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            dup_vars = {}
            for f in duplicates:
                var = tk.IntVar(value=1)
                dup_vars[f.get('id')] = var
                cb = ttk.Checkbutton(inner, text=_dup_display_text(f), variable=var)
                cb.pack(anchor=tk.W, padx=6, pady=2)
            btns = ttk.Frame(dlg)
            btns.pack(fill=tk.X, padx=10, pady=8)
            def _select_all(v):
                for var in dup_vars.values():
                    var.set(v)
            ttk.Button(btns, text="全选", command=lambda: _select_all(1)).pack(side=tk.LEFT, padx=5)
            ttk.Button(btns, text="全不选", command=lambda: _select_all(0)).pack(side=tk.LEFT, padx=5)
            def _collect_selected():
                ids = {fid for fid, var in dup_vars.items() if var.get() == 1}
                return [f for f in duplicates if f.get('id') in ids]
            def _process_remove_only():
                selected = _collect_selected()
                if not selected:
                    messagebox.showwarning("提示", "请先选择要处理的文件")
                    return
                ok = 0
                for f in selected:
                    if _remove_file_record_only(f):
                        ok += 1
                messagebox.showinfo("完成", f"已删除记录 {ok} 条")
                dlg.destroy()
                refresh_file_list()
            def _process_blacklist():
                selected = _collect_selected()
                if not selected:
                    messagebox.showwarning("提示", "请先选择要处理的文件")
                    return
                if not messagebox.askyesno("确认", f"确定将选中 {len(selected)} 条加入黑名单并删除记录吗？"):
                    return
                ok = 0
                for f in selected:
                    if _move_to_bad_and_delete(f):
                        ok += 1
                messagebox.showinfo("完成", f"已处理 {ok} 条")
                dlg.destroy()
                refresh_file_list()
            ttk.Button(btns, text="仅删除记录", command=_process_remove_only).pack(side=tk.RIGHT, padx=5)
            ttk.Button(btns, text="加入黑名单并删除", command=_process_blacklist).pack(side=tk.RIGHT, padx=5)

        def load_more_if_needed(event=None):
            if page_state['loading']:
                return
            # 当滚动到底部附近时加载更多
            size = file_listbox.size()
            if size == 0:
                return
            # 滚动到底部时加载更多（nearest() 只能取可见行号，数据超过一屏时恒不成立，改用 yview fraction）
            try:
                bottom_fraction = file_listbox.yview()[1]
            except Exception:
                bottom_fraction = 0.0
            if bottom_fraction >= 0.99:
                page_state['loading'] = True
                search_text = search_entry.get().strip()
                try:
                    more = self.db.get_files_page(offset=page_state['offset'], limit=page_state['limit'], search_text=search_text)
                except Exception:
                    more = []
                append_files(more)
                page_state['offset'] += len(more)
                page_state['loading'] = False

        # 悬浮预览（小图）
        preview_tip = {'win': None, 'img': None}

        def hide_preview_tip():
            if preview_tip['win'] is not None:
                try:
                    preview_tip['win'].destroy()
                except Exception:
                    pass
                preview_tip['win'] = None
                preview_tip['img'] = None

        def show_preview_tip_for_index(idx, x_root, y_root):
            hide_preview_tip()
            if idx < 0 or idx >= len(displayed_files):
                return
            file = displayed_files[idx]
            path = file.get('thumbnail_path') or file.get('file_path')
            if not path or not os.path.exists(path):
                return
            try:
                img = self.get_preview_image(path)
                img.thumbnail((220, 160), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(img)
                tip = tk.Toplevel(browser_window)
                tip.overrideredirect(True)
                tip.attributes('-topmost', True)
                lbl = tk.Label(tip, image=photo, bd=1, relief=tk.SOLID)
                lbl.pack()
                tip.geometry(f"+{x_root+16}+{y_root+16}")
                preview_tip['win'] = tip
                preview_tip['img'] = photo
            except Exception:
                pass

        def on_list_motion(event):
            try:
                idx = file_listbox.nearest(event.y)
                show_preview_tip_for_index(idx, event.x_root, event.y_root)
            except Exception:
                pass

        def on_list_leave(event):
            hide_preview_tip()
        
        def on_file_select(event=None):
            """当选择文件时更新详情显示"""
            selection = file_listbox.curselection()
            # 保存当前选择状态
            if selection:
                current_selected_index[0] = selection[0]
            if not selection or not displayed_files:
                preview_canvas.delete("all")
                info_text.config(state=tk.NORMAL)
                info_text.delete(1.0, tk.END)
                info_text.config(state=tk.NORMAL)  # 保持NORMAL状态以便选中文本
                return
            
            idx = selection[0]
            if idx >= len(displayed_files):
                return

            file = displayed_files[idx]
            file_path = file['file_path']
            file_id = file['id']
            
            # 显示预览图
            preview_canvas.delete("all")
            if os.path.exists(file_path):
                try:
                    img = self.get_preview_image(file_path)
                    # 更新画布以确保获取正确的大小
                    preview_canvas.update_idletasks()
                    # 计算缩放比例以适应画布
                    canvas_width = preview_canvas.winfo_width() or 600
                    canvas_height = preview_canvas.winfo_height() or 400
                    
                    # 留出一些边距
                    max_width = canvas_width - 20
                    max_height = canvas_height - 20
                    
                    img_width, img_height = img.size
                    scale = min(max_width / img_width, max_height / img_height, 1.0)
                    new_width = int(img_width * scale)
                    new_height = int(img_height * scale)
                    
                    img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(img)
                    preview_canvas.create_image(canvas_width // 2, canvas_height // 2, image=photo, anchor=tk.CENTER)
                    preview_canvas.image = photo  # 保持引用
                except Exception as e:
                    preview_canvas.update_idletasks()
                    canvas_width = preview_canvas.winfo_width() or 600
                    canvas_height = preview_canvas.winfo_height() or 400
                    preview_canvas.create_text(canvas_width // 2, canvas_height // 2, 
                                             text=f"预览图加载失败\n{str(e)}", fill="red", font=("Arial", 12))
            else:
                preview_canvas.update_idletasks()
                canvas_width = preview_canvas.winfo_width() or 600
                canvas_height = preview_canvas.winfo_height() or 400
                preview_canvas.create_text(canvas_width // 2, canvas_height // 2, 
                                         text="文件不存在", fill="gray", font=("Arial", 12))
            
            # 显示文件信息
            info_text.config(state=tk.NORMAL)
            info_text.delete(1.0, tk.END)
            
            info_lines = []
            info_lines.append(f"文件名: {file['file_name']}")
            info_lines.append(f"原文件名: {file.get('original_file_name') or '无'}")
            info_lines.append(f"文件路径: {file_path}")
            info_lines.append(f"文件大小: {format_file_size(file.get('file_size'))}")
            if file.get('file_type'):
                info_lines.append(f"文件类型: {file.get('file_type')}")
            info_lines.append(f"创建时间: {file.get('created_at', '未知')}")
            info_lines.append(f"更新时间: {file.get('updated_at', '未知')}")
            info_lines.append("")
            
            # 获取并显示模特信息
            models = self.db.get_file_models(file_id)
            if models:
                model_names = [m['name'] for m in models]
                info_lines.append(f"所属模特: {', '.join(model_names)}")
            else:
                info_lines.append("所属模特: 无")
            
            file_tags = self.db.get_file_tags(file_id)
            model_tags = []
            for m in models:
                try:
                    model_tags.extend(self.db.get_model_tags(m['id']))
                except Exception:
                    pass
            seen = set()
            merged_names = []
            for t in (file_tags + model_tags):
                tid = t.get('id')
                if tid is not None and tid in seen:
                    continue
                seen.add(tid)
                merged_names.append(t.get('name') or '')
            if merged_names:
                info_lines.append(f"所属标签: {', '.join(merged_names)}")
            else:
                info_lines.append("所属标签: 无")
            
            info_text.insert(1.0, "\n".join(info_lines))
            info_text.config(state=tk.NORMAL)  # 保持NORMAL状态以便选中文本
        
        def change_original_file_name():
            selection = file_listbox.curselection()
            if not selection or not displayed_files:
                messagebox.showwarning("警告", "请先选择一个文件")
                return
            idx = selection[0]
            if idx >= len(displayed_files):
                return
            file = displayed_files[idx]
            file_id = file['id']
            current_name = file.get('original_file_name') or file.get('file_name') or ''
            new_name = simpledialog.askstring("更改源文件名", "请输入新的源文件名：", initialvalue=current_name, parent=browser_window)
            if new_name is None:
                return
            new_name = new_name.strip()
            if not new_name:
                messagebox.showwarning("警告", "源文件名不能为空")
                return
            try:
                self.db.update_original_file_name(file_id, new_name)
                file['original_file_name'] = new_name
                try:
                    models = self.db.get_file_models(file_id)
                except Exception:
                    models = []
                if models:
                    model_names = [m['name'] for m in models]
                    display_text = f"{', '.join(model_names)}-{new_name}"
                else:
                    display_text = new_name
                file_listbox.delete(idx)
                file_listbox.insert(idx, display_text)
                file_listbox.selection_set(idx)
                file_listbox.activate(idx)
                file_listbox.see(idx)
                on_file_select()
                messagebox.showinfo("成功", "源文件名已更新")
            except Exception as e:
                messagebox.showerror("错误", f"更新失败:\n{str(e)}")
        
        def add_to_blacklist_from_browser():
            """从文件回显页面将文件加入黑名单"""
            selection = file_listbox.curselection()
            if not selection or not displayed_files:
                messagebox.showwarning("警告", "请先选择一个文件")
                return
            
            idx = selection[0]
            if idx >= len(displayed_files):
                return
            file = displayed_files[idx]
            file_path = file['file_path']
            file_id = file['id']
            
            if not os.path.exists(file_path):
                messagebox.showerror("错误", "文件不存在")
                return
            
            # 确认操作
            result = messagebox.askyesno("确认", f"确定要将此文件加入黑名单吗？\n文件: {file['file_name']}\n\n文件将被移动到data/bad文件夹，并从数据库中删除。")
            if not result:
                return
            
            try:
                # 确保data/bad文件夹存在
                bad_folder = os.path.join(get_data_root(), "bad")
                os.makedirs(bad_folder, exist_ok=True)
                
                # 获取原文件名（优先使用original_file_name，如果没有则使用file_name）
                original_filename = file.get('original_file_name') or file['file_name']
                # 获取缩略图路径（如果有）
                thumb_path = file.get('thumbnail_path')
                
                # 如果文件已经在bad文件夹中，不需要移动
                if os.path.dirname(file_path) == bad_folder:
                    messagebox.showinfo("提示", "文件已在黑名单文件夹中")
                    # 同步将预览图片加入黑名单（如果存在且不在bad文件夹）
                    try:
                        if thumb_path and os.path.exists(thumb_path):
                            thumb_name = os.path.basename(thumb_path)
                            thumb_target = os.path.join(bad_folder, thumb_name)
                            if os.path.exists(thumb_target):
                                tname, text = os.path.splitext(thumb_name)
                                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                                thumb_target = os.path.join(bad_folder, f"{tname}_{ts}{text}")
                            if os.path.dirname(thumb_path) != bad_folder:
                                shutil.move(thumb_path, thumb_target)
                    except Exception:
                        pass
                    # 删除数据库记录
                    try:
                        self.db.delete_file(file_id)
                        messagebox.showinfo("成功", "已从数据库中删除文件记录")
                        refresh_file_list()
                    except Exception as e:
                        messagebox.showerror("错误", f"删除数据库记录失败:\n{str(e)}")
                    return
                
                # 构建目标路径
                target_path = os.path.join(bad_folder, original_filename)
                
                # 如果目标文件已存在，添加时间戳
                if os.path.exists(target_path):
                    name, ext = os.path.splitext(original_filename)
                    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    target_path = os.path.join(bad_folder, f"{name}_{timestamp}{ext}")
                
                # 移动文件到黑名单文件夹
                shutil.move(file_path, target_path)
                # 同步移动预览图片到黑名单（如果存在）
                try:
                    if thumb_path and os.path.exists(thumb_path):
                        thumb_name = os.path.basename(thumb_path)
                        thumb_target = os.path.join(bad_folder, thumb_name)
                        if os.path.exists(thumb_target):
                            tname, text = os.path.splitext(thumb_name)
                            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                            thumb_target = os.path.join(bad_folder, f"{tname}_{ts}{text}")
                        shutil.move(thumb_path, thumb_target)
                except Exception:
                    pass
                
                # 删除数据库记录
                try:
                    self.db.delete_file(file_id)
                except Exception as e:
                    messagebox.showerror("错误", f"删除数据库记录失败:\n{str(e)}")
                    return
                
                messagebox.showinfo("成功", f"文件已加入黑名单！\n文件已移动到: {target_path}")
                
                # 刷新文件列表
                refresh_file_list()
                
                # 如果列表不为空，自动选择第一项
                if file_listbox.size() > 0:
                    file_listbox.selection_set(0)
                    file_listbox.see(0)
                    on_file_select()
                else:
                    # 清空显示
                    preview_canvas.delete("all")
                    info_text.config(state=tk.NORMAL)
                    info_text.delete(1.0, tk.END)
                    info_text.config(state=tk.NORMAL)
                
            except Exception as e:
                messagebox.showerror("错误", f"加入黑名单失败:\n{str(e)}")
        
        def change_file_tags():
            """在文件回显页面更改文件的标签（复用统一标签编辑对话框）"""
            selection = file_listbox.curselection()
            if not selection or not displayed_files:
                messagebox.showwarning("警告", "请先选择一个文件")
                return
            
            idx = selection[0]
            if idx >= len(displayed_files):
                return
            
            file = displayed_files[idx]

            def on_saved(file_id, tag_ids, next_file):
                on_file_select()

            self.open_tag_edit_dialog(
                file['id'],
                browser_window,
                title="更改文件标签",
                on_saved=on_saved
            )

        def change_file_thumbnail():
            selection = file_listbox.curselection()
            if not selection or not displayed_files:
                messagebox.showwarning("警告", "请先选择一个文件")
                return
            idx = selection[0]
            if idx >= len(displayed_files):
                return
            file = displayed_files[idx]
            file_id = file['id']
            file_path = file['file_path']
            ext = os.path.splitext(file_path)[1].lower()
            if ext not in self.VIDEO_EXTENSIONS:
                messagebox.showinfo("提示", "当前仅支持为视频文件更改预览图")
                return
            dlg = tk.Toplevel(browser_window)
            dlg.title("更改预览图")
            dlg.geometry("800x600")
            dlg.transient(browser_window)
            dlg.grab_set()
            thumbs_canvas, thumbs_scroll_y, thumbs_inner = self._create_scrollable_frame(dlg)
            thumbs_canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10,0))
            thumbs_scroll_y.pack(fill=tk.Y, side=tk.RIGHT, padx=0, pady=(10,0))
            btns = ttk.Frame(dlg)
            btns.pack(fill=tk.X, padx=10, pady=10)
            thumbs_photos = []
            thumbs_images = []
            thumb_widgets = []
            selected_idx = {'i': 0}
            def draw_selection(canvas, w=200, h=130):
                canvas.delete('sel_border')
                canvas.create_rectangle(2, 2, w-2, h-2, outline='red', width=2, tags='sel_border')
            def clear_selection():
                for tw in thumb_widgets:
                    tw['canvas'].delete('sel_border')
            def make_thumbs(path, count=18):
                for w in thumbs_inner.winfo_children():
                    w.destroy()
                thumbs_photos.clear()
                thumbs_images.clear()
                thumb_widgets.clear()
                cap = cv2.VideoCapture(path)
                total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if total <= 0:
                    cap.release()
                    return
                try:
                    import random
                    margin = max(1, int(total * 0.03))
                    usable = max(1, total - margin * 2)
                    segment = max(1, usable // (count + 1))
                    positions = []
                    for i in range(1, count + 1):
                        base = margin + i * segment
                        jitter = max(1, segment // 3)
                        pos = base + random.randint(-jitter, jitter)
                        pos = max(0, min(total - 1, pos))
                        positions.append(pos)
                except Exception:
                    positions = [max(0, min(total - 1, int((i/(count+1)) * total))) for i in range(1, count+1)]
                canvas_w = 200
                canvas_h = 130
                cols = 4
                for i, pos in enumerate(positions):
                    cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    pil_img = Image.fromarray(rgb)
                    view_img = pil_img.copy()
                    view_img.thumbnail((canvas_w-10, canvas_h-10), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(view_img)
                    f = tk.Frame(thumbs_inner)
                    r = i // cols
                    c = i % cols
                    f.grid(row=r, column=c, padx=8, pady=8, sticky='n')
                    can = tk.Canvas(f, width=canvas_w, height=canvas_h, bg='white', highlightthickness=0)
                    can.pack()
                    can.create_image(canvas_w//2, canvas_h//2, image=photo, anchor=tk.CENTER)
                    can.image = photo
                    def on_click(e=None, ii=i, cc=can):
                        selected_idx['i'] = ii
                        clear_selection()
                        draw_selection(cc, canvas_w, canvas_h)
                    can.bind('<Button-1>', on_click)
                    thumbs_photos.append(photo)
                    thumbs_images.append(pil_img)
                    thumb_widgets.append({'canvas': can})
                cap.release()
                if thumb_widgets:
                    selected_idx['i'] = 0
                    draw_selection(thumb_widgets[0]['canvas'], canvas_w, canvas_h)
                try:
                    thumbs_inner.update_idletasks()
                    thumbs_canvas.configure(scrollregion=thumbs_canvas.bbox('all'))
                except Exception:
                    pass
            def refresh():
                make_thumbs(file_path)
            def save_selected():
                if not thumbs_images:
                    messagebox.showwarning("警告", "请先生成预览图")
                    return
                i = selected_idx['i']
                if i < 0 or i >= len(thumbs_images):
                    i = 0
                full_img = thumbs_images[i]
                out_img = full_img.copy()
                max_w = 1280
                if out_img.width > max_w or out_img.height > max_w:
                    out_img.thumbnail((max_w, max_w), Image.Resampling.LANCZOS)
                target_folder = os.path.dirname(file_path)
                thumb_filename = f"{file_id}_thumb.jpg"
                thumb_path = os.path.join(target_folder, thumb_filename)
                try:
                    out_img.save(thumb_path, format='JPEG', quality=90, optimize=True, progressive=True, subsampling=0)
                except Exception:
                    out_img.save(thumb_path, format='JPEG', quality=90)
                try:
                    self.db.update_file_thumbnail(file_id, thumb_path)
                    on_file_select()
                    messagebox.showinfo("成功", "预览图已更新！")
                    dlg.destroy()
                except Exception as e:
                    messagebox.showerror("错误", f"更新失败:\n{str(e)}")
            ttk.Button(btns, text="刷新预览图", command=refresh).pack(side=tk.LEFT, padx=5)
            ttk.Button(btns, text="保存为封面", command=save_selected).pack(side=tk.LEFT, padx=5)
            ttk.Button(btns, text="取消", command=dlg.destroy).pack(side=tk.RIGHT, padx=5)
            refresh()
        def open_full_image():
            selection = file_listbox.curselection()
            if not selection or not displayed_files:
                messagebox.showwarning("警告", "请先选择一个文件")
                return
            idx = selection[0]
            if idx >= len(displayed_files):
                return
            file = displayed_files[idx]
            file_path = file['file_path']
            if not os.path.exists(file_path):
                messagebox.showerror("错误", "文件不存在")
                return
            try:
                img = self.get_preview_image(file_path)
            except Exception as e:
                messagebox.showerror("错误", f"打开大图失败: {str(e)}")
                return
            win = tk.Toplevel(browser_window)
            win.title(f"查看大图 - {os.path.basename(file_path)}")
            screen_width = win.winfo_screenwidth()
            screen_height = win.winfo_screenheight()
            original_width, original_height = img.size
            max_width = int(screen_width * 0.9)
            max_height = int(screen_height * 0.9)
            if original_width <= max_width and original_height <= max_height:
                display_width = original_width
                display_height = original_height
            else:
                scale = min(max_width / original_width, max_height / original_height)
                display_width = int(original_width * scale)
                display_height = int(original_height * scale)
                img = img.resize((display_width, display_height), Image.Resampling.LANCZOS)
            win.geometry(f"{display_width + 20}x{display_height + 60}")
            x = (screen_width - display_width - 20) // 2
            y = (screen_height - display_height - 60) // 2
            win.geometry(f"{display_width + 20}x{display_height + 60}+{x}+{y}")
            canvas = tk.Canvas(win, width=display_width, height=display_height, bg="white")
            canvas.pack(padx=10, pady=10)
            photo = ImageTk.PhotoImage(img)
            canvas.create_image(display_width // 2, display_height // 2, image=photo, anchor=tk.CENTER)
            canvas.image = photo
            info_text = f"尺寸: {original_width} x {original_height} 像素 | 文件: {os.path.basename(file_path)}"
            info_label = ttk.Label(win, text=info_text, font=("Arial", 9))
            info_label.pack(pady=5)
            close_button = ttk.Button(win, text="关闭 (ESC)", command=win.destroy)
            close_button.pack(pady=5)
            win.bind("<Escape>", lambda e: win.destroy())
            win.focus_set()

        
        file_listbox.bind('<<ListboxSelect>>', on_file_select)
        file_listbox.bind('<Configure>', load_more_if_needed)
        file_listbox.bind('<MouseWheel>', load_more_if_needed)
        file_listbox.bind('<Motion>', on_list_motion)
        file_listbox.bind('<Leave>', on_list_leave)
        search_entry.bind('<KeyRelease>', lambda e: refresh_file_list())
        
        # 初始加载
        refresh_file_list()
        
        # 如果列表不为空，自动选择第一项
        if file_listbox.size() > 0:
            file_listbox.selection_set(0)
            file_listbox.see(0)
            on_file_select()
    
    def open_export_dialog(self):
        """打开导出对话框"""
        # 如果已有对话框打开，聚焦到已打开的对话框
        if self.current_dialog is not None:
            try:
                self.current_dialog.lift()
                self.current_dialog.focus_force()
                return
            except Exception:
                # 如果对话框已被销毁，清除引用
                self.current_dialog = None
        
        export_window = tk.Toplevel(self.root)
        export_window.title("导出文件")
        export_window.geometry("800x500")
        export_window.transient(self.root)
        try:
            export_window.state('zoomed')
        except Exception:
            pass
        
        # 记录当前打开的对话框
        self.current_dialog = export_window
        
        # 对话框关闭时清除引用
        def on_close():
            self.current_dialog = None
            export_window.destroy()
        
        export_window.protocol("WM_DELETE_WINDOW", on_close)
        
        # 主容器
        main_frame = ttk.Frame(export_window)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 创建左右两个选择区域
        selection_frame = ttk.Frame(main_frame)
        selection_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        auto_refresh_var = tk.IntVar(value=1)
        
        # 模特选择区域（左侧）
        model_container = ttk.LabelFrame(selection_frame, text="选择模特（可多选）")
        model_container.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
        
        model_canvas, model_scrollbar, model_scrollable_frame = self._create_scrollable_frame(model_container)

        # 加载模特列表
        models = self.db.get_all_models()
        model_vars = {}  # {id: IntVar}
        model_dict = {}  # {name: id}
        for model in models:
            model_id = model['id']
            model_name = model['name']
            model_dict[model_name] = model_id
            var = tk.IntVar()
            model_vars[model_id] = var
            checkbox = ttk.Checkbutton(model_scrollable_frame, text=model_name, variable=var, command=lambda: (auto_refresh_var.get() and reload_files()))
            checkbox.pack(anchor=tk.W, padx=5, pady=2)
        
        # 绑定鼠标滚轮事件到canvas
        def on_mousewheel_model(event):
            if model_canvas.winfo_containing(event.x_root, event.y_root):
                model_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        model_canvas.bind("<MouseWheel>", on_mousewheel_model)
        model_scrollable_frame.bind("<MouseWheel>", on_mousewheel_model)
        
        model_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        model_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 标签选择区域（右侧）
        tag_container = ttk.LabelFrame(selection_frame, text="选择标签（可多选）")
        tag_container.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0))
        
        tag_canvas, tag_scrollbar, tag_scrollable_frame = self._create_scrollable_frame(tag_container)

        # 加载标签列表
        tags = self.db.get_tags_with_category_name()
        tag_vars = {}
        tag_dict = {}
        groups = {}
        ordered_keys = []
        for tag in tags:
            key = tag.get('category_id') or 'UNCATEGORIZED'
            if key not in groups:
                groups[key] = {'name': tag.get('category_name') or '未分类', 'tags': []}
                ordered_keys.append(key)
            groups[key]['tags'].append(tag)
        max_cols = 8
        for key in ordered_keys:
            group = groups[key]
            section = ttk.LabelFrame(tag_scrollable_frame, text=group['name'])
            section.pack(fill=tk.X, expand=False, padx=2, pady=2)
            for c in range(max_cols):
                section.grid_columnconfigure(c, weight=1)
            for i, tag in enumerate(group['tags']):
                tag_id = tag['id']
                tag_name = tag['name']
                tag_dict[tag_name] = tag_id
                var = tk.IntVar()
                tag_vars[tag_id] = var
                cb = ttk.Checkbutton(section, text=tag_name, variable=var, command=lambda: (auto_refresh_var.get() and reload_files()))
                cb.grid(row=i // max_cols, column=i % max_cols, padx=2, pady=1, sticky="w")
        
        # 绑定鼠标滚轮事件到canvas
        def on_mousewheel_tag(event):
            if tag_canvas.winfo_containing(event.x_root, event.y_root):
                tag_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        tag_canvas.bind("<MouseWheel>", on_mousewheel_tag)
        tag_scrollable_frame.bind("<MouseWheel>", on_mousewheel_tag)
        
        tag_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tag_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        file_container = ttk.LabelFrame(main_frame, text="文件列表（默认全选）")
        file_container.pack(fill=tk.BOTH, expand=True, pady=5)
        file_controls = ttk.Frame(file_container)
        file_controls.pack(fill=tk.X, padx=5, pady=5)
        model_name_var = tk.StringVar()
        ttk.Label(file_controls, text="模特名").pack(side=tk.LEFT, padx=(0, 4))
        model_name_entry = ttk.Entry(file_controls, textvariable=model_name_var, width=16)
        model_name_entry.pack(side=tk.LEFT, padx=4)
        model_name_entry.bind('<Return>', lambda e: reload_files())
        ttk.Checkbutton(file_controls, text="自动刷新", variable=auto_refresh_var).pack(side=tk.LEFT, padx=6)
        file_vars = {}
        filtered_files_data = []
        file_canvas, file_scrollbar, file_scrollable_frame = self._create_scrollable_frame(file_container)
        def reload_files():
            nonlocal filtered_files_data
            selected_model_ids = [model_id for model_id, var in model_vars.items() if var.get() == 1]
            selected_tag_ids = [tag_id for tag_id, var in tag_vars.items() if var.get() == 1]
            model_name_q = (model_name_var.get() or '').strip().lower()
            all_files = self.db.get_all_files_with_relations()
            filtered = []
            for info in all_files:
                f = info['file']
                ms = info['models']
                ts = info['tags']
                mids = {m['id'] for m in ms}
                tids = {t['id'] for t in ts}
                mm = True
                tm = True
                if selected_model_ids:
                    mm = any(m in mids for m in selected_model_ids)
                if model_name_q:
                    mm = mm and any(model_name_q in (m.get('name') or '').lower() for m in ms)
                if selected_tag_ids:
                    tm = any(t in tids for t in selected_tag_ids)
                if mm and tm:
                    filtered.append(info)
            filtered_files_data = filtered
            for child in file_scrollable_frame.winfo_children():
                try:
                    child.destroy()
                except Exception:
                    pass
            file_vars.clear()
            for info in filtered_files_data:
                f = info['file']
                name = f.get('original_file_name') or f.get('file_name') or os.path.basename(f['file_path'])
                var = tk.IntVar(value=1)
                file_vars[f['id']] = var
                ttk.Checkbutton(file_scrollable_frame, text=name, variable=var).pack(anchor=tk.W, padx=5, pady=2)
        def select_all_files():
            for var in file_vars.values():
                var.set(1)
        def select_none_files():
            for var in file_vars.values():
                var.set(0)
        ttk.Button(file_controls, text="刷新文件列表", command=reload_files).pack(side=tk.LEFT, padx=5)
        ttk.Button(file_controls, text="全选", command=select_all_files).pack(side=tk.LEFT, padx=5)
        ttk.Button(file_controls, text="全不选", command=select_none_files).pack(side=tk.LEFT, padx=5)
        def on_mousewheel_file(event):
            if file_canvas.winfo_containing(event.x_root, event.y_root):
                file_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        file_canvas.bind("<MouseWheel>", on_mousewheel_file)
        file_scrollable_frame.bind("<MouseWheel>", on_mousewheel_file)
        file_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        file_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        options_frame = ttk.Frame(main_frame)
        options_frame.pack(fill=tk.X, pady=5)
        compress_var = tk.StringVar(value="folder")
        ttk.Radiobutton(options_frame, text="最快（不压缩，文件夹）", variable=compress_var, value="folder").pack(side=tk.LEFT, padx=5)
        ttk.Radiobutton(options_frame, text="标准（压缩zip）", variable=compress_var, value="zip").pack(side=tk.LEFT, padx=5)
        deduplicate_var = tk.IntVar(value=1)
        ttk.Checkbutton(options_frame, text="避免重复写入", variable=deduplicate_var).pack(side=tk.LEFT, padx=15)
        ttk.Label(file_scrollable_frame, text="请选择模特/标签后点击“刷新文件列表”加载").pack(anchor=tk.W, padx=5, pady=6)
        
        # 按钮区域
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill=tk.X, pady=10)
        
        def do_export():
            """执行导出"""
            # 获取选中的模特和标签（可以同时选择）
            selected_model_ids = [model_id for model_id, var in model_vars.items() if var.get() == 1]
            selected_tag_ids = [tag_id for tag_id, var in tag_vars.items() if var.get() == 1]
            selected_file_ids = [fid for fid, var in file_vars.items() if var.get() == 1]
            
            if not selected_model_ids and not selected_tag_ids and not selected_file_ids:
                messagebox.showwarning("警告", "请至少选择条件或在文件列表选择文件")
                return
            
            mode = compress_var.get()
            save_path = None
            if mode == "folder":
                base_dir = filedialog.askdirectory(title="选择导出文件夹")
                if not base_dir:
                    return
                ts = datetime.now().strftime("%Y%m%d%H%M%S")
                save_path = os.path.join(base_dir, ts)
                idx = 1
                while os.path.exists(save_path):
                    save_path = os.path.join(base_dir, f"{ts}_{idx}")
                    idx += 1
                os.makedirs(save_path, exist_ok=True)
            else:
                zip_filename = datetime.now().strftime("%Y%m%d%H%M%S") + ".zip"
                save_path = filedialog.asksaveasfilename(
                    title="保存导出文件",
                    defaultextension=".zip",
                    filetypes=[("ZIP文件", "*.zip"), ("所有文件", "*.*")],
                    initialfile=zip_filename
                )
            
            if not save_path:
                return  # 用户取消了保存
            
            # 执行导出
            try:
                self.export_files(
                    selected_model_ids,
                    selected_tag_ids,
                    save_path,
                    file_ids=selected_file_ids if selected_file_ids else None,
                    compression=mode,
                    deduplicate=bool(deduplicate_var.get())
                )
                messagebox.showinfo("成功", f"导出完成！\n文件已保存到：\n{save_path}")
                on_close()
            except Exception as e:
                messagebox.showerror("错误", f"导出失败：\n{str(e)}")
        
        ttk.Button(button_frame, text="导出", command=do_export).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="取消", command=on_close).pack(side=tk.LEFT, padx=5)
    
    def export_files(self, model_ids, tag_ids, zip_path, file_ids=None, compression="folder", deduplicate=True):
        all_files = self.db.get_all_files_with_relations()
        filtered_files = []
        if file_ids:
            ids = set(file_ids)
            for info in all_files:
                f = info['file']
                if f.get('id') in ids:
                    filtered_files.append(info)
        else:
            for file_info in all_files:
                file = file_info['file']
                file_models = file_info['models']
                file_tags = file_info['tags']
                file_model_ids = {m['id'] for m in file_models}
                file_tag_ids = {t['id'] for t in file_tags}
                model_match = True
                tag_match = True
                if model_ids:
                    model_match = any(model_id in file_model_ids for model_id in model_ids)
                if tag_ids:
                    tag_match = any(tag_id in file_tag_ids for tag_id in tag_ids)
                if model_match and tag_match:
                    filtered_files.append(file_info)
        if not filtered_files:
            raise Exception("没有找到符合条件的文件")
        zipf_ctx = None
        if compression in ("zip", "deflated"):
            zipf_ctx = zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=1)
        elif compression in ("stored", "zip_stored"):
            zipf_ctx = zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_STORED)
        else:
            os.makedirs(zip_path, exist_ok=True)
        def write_file(path, arcname):
            if zipf_ctx:
                zipf_ctx.write(path, arcname)
            else:
                dst = os.path.join(zip_path, arcname)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(path, dst)
        with (zipf_ctx if zipf_ctx else open(os.devnull, 'w')):
            names = set()
            for file_info in filtered_files:
                file = file_info['file']
                file_models = file_info['models']
                file_tags = file_info['tags']
                original_file_name = file.get('original_file_name') or file.get('file_name') or os.path.basename(file['file_path'])
                if model_ids and tag_ids:
                    if deduplicate:
                        m = None
                        t = None
                        for mm in file_models:
                            if mm['id'] in set(model_ids):
                                m = mm
                                break
                        for tt in file_tags:
                            if tt['id'] in set(tag_ids):
                                t = tt
                                break
                        if m and t:
                            model_name = m['name']
                            tag_name = t['name']
                            base, ext = os.path.splitext(original_file_name)
                            arc_dir = os.path.join(model_name, tag_name)
                            arcname = os.path.join(arc_dir, original_file_name)
                            counter = 1
                            while arcname in names:
                                arcname = os.path.join(arc_dir, f"{base}_{counter}{ext}")
                                counter += 1
                            if os.path.exists(file['file_path']):
                                write_file(file['file_path'], arcname)
                                names.add(arcname)
                    else:
                        for model in file_models:
                            if model['id'] in model_ids:
                                model_name = model['name']
                                for tag in file_tags:
                                    if tag['id'] in tag_ids:
                                        tag_name = tag['name']
                                        base, ext = os.path.splitext(original_file_name)
                                        arc_dir = os.path.join(model_name, tag_name)
                                        arcname = os.path.join(arc_dir, original_file_name)
                                        counter = 1
                                        while arcname in names:
                                            arcname = os.path.join(arc_dir, f"{base}_{counter}{ext}")
                                            counter += 1
                                        if os.path.exists(file['file_path']):
                                            write_file(file['file_path'], arcname)
                                            names.add(arcname)
                elif model_ids:
                    written = False
                    for model in file_models:
                        if model['id'] in model_ids and not written:
                            model_name = model['name']
                            base, ext = os.path.splitext(original_file_name)
                            arc_dir = model_name
                            arcname = os.path.join(arc_dir, original_file_name)
                            counter = 1
                            while arcname in names:
                                arcname = os.path.join(arc_dir, f"{base}_{counter}{ext}")
                                counter += 1
                            if os.path.exists(file['file_path']):
                                write_file(file['file_path'], arcname)
                                names.add(arcname)
                                written = True
                elif tag_ids:
                    written = False
                    for tag in file_tags:
                        if tag['id'] in tag_ids and not written:
                            tag_name = tag['name']
                            base, ext = os.path.splitext(original_file_name)
                            arc_dir = tag_name
                            arcname = os.path.join(arc_dir, original_file_name)
                            counter = 1
                            while arcname in names:
                                arcname = os.path.join(arc_dir, f"{base}_{counter}{ext}")
                                counter += 1
                            if os.path.exists(file['file_path']):
                                write_file(file['file_path'], arcname)
                                names.add(arcname)
                                written = True
                else:
                    base, ext = os.path.splitext(original_file_name)
                    arcname = original_file_name
                    counter = 1
                    while arcname in names:
                        arcname = f"{base}_{counter}{ext}"
                        counter += 1
                    if os.path.exists(file['file_path']):
                        write_file(file['file_path'], arcname)
                        names.add(arcname)


def main():
    root = tk.Tk()
    try:
        root.state('zoomed')
    except Exception:
        pass
    try:
        root.lift()
        root.attributes('-topmost', True)
        root.after(400, lambda: root.attributes('-topmost', False))
    except Exception:
        pass
    app = ImageClassifierApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
