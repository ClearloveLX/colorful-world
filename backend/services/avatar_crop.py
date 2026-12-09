"""正方形头像裁切：纯几何计算 + 编码，**不依赖 Tkinter**。

`main.py` 的"设置预览图"对话框（`SquareCropDialog`）是这里唯一的调用者：
用户选一张图 → 显示等比缩放后的预览 → 拖一个正方框（可移动、可缩放）→
确认后按框裁切、缩放成正方形、编码成 base64 JPEG 存进数据库（`models.preview_image_path`
存的就是 base64 文本，不是文件路径）。

几何逻辑（`hit_test` / `update_drag` / `zoom_square` / `box_to_source`）全部是纯函数，
可以直接单元测试，不需要显示器 —— 见 `tests/test_avatar_crop.py`。

坐标系有两套，别混：
  · **显示坐标**（display）：画布上的像素，框的大小就是用户看到的大小；
  · **原图坐标**（source）：真实图片像素，真正裁切用的是这一套。
  两者之间只差一个统一的比例 `scale`（`fit_display_size` 的返回值），
  所以正方框在两套坐标里都是正方形，`box_to_source()` 是唯一的换算入口。
"""
from __future__ import annotations

import base64
import io

from PIL import Image

# 头像输出边长（正方形）。头像在 Web 端按 18~20px 圆形显示，512 足够清晰又不会撑大数据库。
DEFAULT_AVATAR_SIZE = 512

# 正方框最小边长（原图像素）。太小既点不中手柄也没意义。
MIN_SQUARE_SIZE = 24

# 手柄命中半径（显示像素）。手柄画出来的方块是 HANDLE_DRAW_SIZE，
# 但命中范围要更大一点，否则必须精确压在 9px 的方块上才能拖动。
HANDLE_HIT_SLOP = 11
HANDLE_DRAW_SIZE = 9

# 八个手柄：四角 + 四边。
HANDLE_NAMES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")

# 手柄 → 固定锚点。拖 'se' 时 nw 角不动，拖 'n' 时下边不动，以此类推：
# 锚点那一侧永远钉住，另一边跟着鼠标走，这是所有图片裁切工具的通用手感。
_HANDLE_ANCHOR = {
    "nw": ("right", "bottom"),
    "n": ("left", "bottom"),
    "ne": ("left", "bottom"),
    "e": ("left", "top"),
    "se": ("left", "top"),
    "s": ("left", "top"),
    "sw": ("right", "top"),
    "w": ("right", "top"),
}

# 各手柄"往外拖"的方向（用于把鼠标位移换算成"框该多大"，符号必须对，
# 否则鼠标往回拉时框会先翻转到锚点另一侧）。
_HANDLE_GROW = {
    "nw": ((-1, "x"), (-1, "y")),
    "n": ((-1, "y"),),
    "ne": ((1, "x"), (-1, "y")),
    "e": ((1, "x"),),
    "se": ((1, "x"), (1, "y")),
    "s": ((1, "y"),),
    "sw": ((-1, "x"), (1, "y")),
    "w": ((-1, "x"),),
}


def fit_display_size(width, height, max_width, max_height):
    """等比缩放到 max_width × max_height 之内，返回 (scale, 显示宽, 显示高)。

    **不放大**（scale ≤ 1）：小图按原始像素显示，用户看到的框边界和存进库里的
    像素一一对应，不会出现"预览很清晰、存下来很糊"的错觉。
    """
    width = max(1, int(width))
    height = max(1, int(height))
    max_width = max(1, int(max_width))
    max_height = max(1, int(max_height))
    scale = min(max_width / float(width), max_height / float(height), 1.0)
    return scale, max(1, int(round(width * scale))), max(1, int(round(height * scale)))


def clamp_square(x, y, size, width, height, min_size=MIN_SQUARE_SIZE):
    """把正方框夹进图片范围：先定边长（≤ 短边），再挪位置（不越界）。"""
    width = max(1, int(width))
    height = max(1, int(height))
    limit = min(width, height)

    size = int(round(float(size)))
    size = min(max(size, 1), limit)
    # 图比 MIN_SQUARE_SIZE 还小时不强行放大到 min_size，否则框会超出图片。
    if min_size and limit >= int(min_size):
        size = max(size, int(min_size))

    x = int(round(float(x)))
    y = int(round(float(y)))
    x = min(max(x, 0), width - size)
    y = min(max(y, 0), height - size)
    return x, y, size


def centered_square(width, height, ratio=0.82, min_size=MIN_SQUARE_SIZE):
    """默认框：居中、边长取短边的 ratio（留一点边让人看清上下文）。"""
    width = max(1, int(width))
    height = max(1, int(height))
    size = int(round(min(width, height) * float(ratio)))
    x = (width - size) // 2
    y = (height - size) // 2
    return clamp_square(x, y, size, width, height, min_size)


def hit_test(box, px, py, slop=HANDLE_HIT_SLOP):
    """判断点 (px, py) 落在哪里：手柄名 / 'move'（框内移动）/ None（框外）。

    先判四角再判四边：框很小时角与边的命中区必然重叠，角的优先级更高。
    """
    x, y, size = box
    right = x + size
    bottom = y + size
    if not (x - slop <= px <= right + slop and y - slop <= py <= bottom + slop):
        return None

    near_left = abs(px - x) <= slop
    near_right = abs(px - right) <= slop
    near_top = abs(py - y) <= slop
    near_bottom = abs(py - bottom) <= slop

    if near_left and near_top:
        return "nw"
    if near_right and near_top:
        return "ne"
    if near_left and near_bottom:
        return "sw"
    if near_right and near_bottom:
        return "se"
    if near_left:
        return "w"
    if near_right:
        return "e"
    if near_top:
        return "n"
    if near_bottom:
        return "s"
    if x < px < right and y < py < bottom:
        return "move"
    return None


def update_drag(box, mode, start_pointer, pointer, width, height, min_size=MIN_SQUARE_SIZE):
    """把一次拖动换算成新框。

    box / start_pointer 都是**按下鼠标那一刻**的值（不是上一次 mousemove 的结果），
    这样拖动过程不会累积浮点误差，鼠标回到起点时框也精确回到原位。

    mode: 'move' 或 HANDLE_NAMES 之一。
    """
    x, y, size = clamp_square(box[0], box[1], box[2], width, height, min_size)
    if mode == "move":
        dx = pointer[0] - start_pointer[0]
        dy = pointer[1] - start_pointer[1]
        return clamp_square(x + dx, y + dy, size, width, height, min_size)

    if mode not in _HANDLE_ANCHOR:
        return x, y, size

    anchor_x_mode, anchor_y_mode = _HANDLE_ANCHOR[mode]
    anchor_x = x + size if anchor_x_mode == "right" else x
    anchor_y = y + size if anchor_y_mode == "bottom" else y

    # 锚点到该方向图边的距离决定了框最多能长多大（保证缩放中永不越界）。
    max_w = anchor_x if anchor_x_mode == "right" else width - anchor_x
    max_h = anchor_y if anchor_y_mode == "bottom" else height - anchor_y
    max_size = max(1, min(max_w, max_h))

    # 取各方向"往外拖"的正向距离中最大的那个：角手柄往任一方向拉都能变大，
    # 拖过头（负值）只会停在 min_size，不会翻到锚点另一侧。
    requested = []
    for sign, axis in _HANDLE_GROW[mode]:
        if axis == "x":
            requested.append((pointer[0] - anchor_x) * sign)
        else:
            requested.append((pointer[1] - anchor_y) * sign)
    want = max(requested) if requested else size

    size = int(round(min(max(want, min(min_size, max_size)), max_size)))
    new_x = anchor_x - size if anchor_x_mode == "right" else anchor_x
    new_y = anchor_y - size if anchor_y_mode == "bottom" else anchor_y
    return clamp_square(new_x, new_y, size, width, height, min_size)


def zoom_square(box, factor, width, height, min_size=MIN_SQUARE_SIZE):
    """以框中心为不动点缩放（滚轮 / +/-）。中心不跳，视觉上最稳。"""
    x, y, size = box
    center_x = x + size / 2.0
    center_y = y + size / 2.0
    size = int(round(size * float(factor)))
    size = min(max(size, 1), min(int(width), int(height)))
    if min_size and min(int(width), int(height)) >= int(min_size):
        size = max(size, int(min_size))
    new_x = int(round(center_x - size / 2.0))
    new_y = int(round(center_y - size / 2.0))
    return clamp_square(new_x, new_y, size, width, height, min_size)


def select_all_square(width, height):
    """把框放到能放的最大正方形（通常是短边那条），并居中。"""
    return centered_square(width, height, ratio=1.0)


def box_to_source(box, scale, src_width, src_height):
    """显示坐标 → 原图坐标。返回 (左, 上, 边长)，两套坐标下都是正方形。"""
    scale = float(scale or 0)
    if scale <= 0:
        scale = 1.0
    src_width = max(1, int(src_width))
    src_height = max(1, int(src_height))

    size = int(round(box[2] / scale))
    size = min(max(size, 1), min(src_width, src_height))
    x = int(round(box[0] / scale))
    y = int(round(box[1] / scale))
    x = min(max(x, 0), src_width - size)
    y = min(max(y, 0), src_height - size)
    return x, y, size


def flatten_to_rgb(image):
    """JPEG 不支持透明通道，透明像素压到白底（保持和 Web 端白卡片一致的观感）。"""
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return image.convert("RGB")


def crop_square(image, source_box, out_size=DEFAULT_AVATAR_SIZE):
    """按原图坐标裁出正方形并缩放到 out_size × out_size。"""
    src_width, src_height = image.size
    x, y, size = box_to_source(source_box, 1.0, src_width, src_height)
    cropped = image.crop((x, y, x + size, y + size))
    out_size = int(out_size or 0)
    if out_size > 0 and cropped.size != (out_size, out_size):
        cropped = cropped.resize((out_size, out_size), Image.Resampling.LANCZOS)
    return cropped


def encode_square_base64(image, source_box, out_size=DEFAULT_AVATAR_SIZE, quality=90):
    """裁切 → 正方形缩放 → base64 JPEG 字符串。

    必须是 JPEG：`backend/server.py:_to_data_url()` 给裸 base64 补的前缀写死了
    `data:image/jpeg;base64,`，存 PNG 会被浏览器按错误的 MIME 类型解析。
    """
    out = flatten_to_rgb(crop_square(image, source_box, out_size=out_size))
    buffer = io.BytesIO()
    out.save(
        buffer,
        format="JPEG",
        quality=int(quality),
        optimize=True,
        progressive=True,
        subsampling=0,
    )
    return base64.b64encode(buffer.getvalue()).decode("ascii")
