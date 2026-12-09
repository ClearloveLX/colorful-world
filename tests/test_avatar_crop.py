"""方形头像裁切的纯几何 / 编码测试。

覆盖 `backend/services/avatar_crop.py`：正方框永远是正方形、永远在图内，
拖动手柄时锚点不动，以及最终裁出来的**确实是用户框住的那块像素**
（用双色测试图验证，几何算错会直接反映成颜色错误）。
"""
import base64
import io
import unittest

from PIL import Image

from backend.services.avatar_crop import (
    DEFAULT_AVATAR_SIZE,
    HANDLE_NAMES,
    MIN_SQUARE_SIZE,
    box_to_source,
    centered_square,
    clamp_square,
    crop_square,
    encode_square_base64,
    fit_display_size,
    flatten_to_rgb,
    hit_test,
    select_all_square,
    update_drag,
    zoom_square,
)


def make_two_tone_image(width=200, height=100):
    """左半红右半蓝：裁左边应该得到红，裁右边应该得到蓝。"""
    img = Image.new("RGB", (width, height), (255, 0, 0))
    for x in range(width // 2, width):
        for y in range(height):
            img.putpixel((x, y), (0, 0, 255))
    return img


class FitDisplaySizeTestCase(unittest.TestCase):
    def test_wide_image_is_limited_by_width(self):
        scale, w, h = fit_display_size(2000, 1000, 800, 600)
        self.assertAlmostEqual(scale, 0.4, places=6)
        self.assertEqual((w, h), (800, 400))

    def test_tall_image_is_limited_by_height(self):
        scale, w, h = fit_display_size(1000, 4000, 800, 600)
        self.assertAlmostEqual(scale, 0.15, places=6)
        self.assertEqual((w, h), (150, 600))

    def test_small_image_is_never_upscaled(self):
        scale, w, h = fit_display_size(120, 80, 800, 600)
        self.assertEqual((scale, w, h), (1.0, 120, 80))

    def test_degenerate_size_does_not_divide_by_zero(self):
        scale, w, h = fit_display_size(0, 0, 800, 600)
        self.assertEqual((w, h), (1, 1))
        self.assertEqual(scale, 1.0)


class ClampSquareTestCase(unittest.TestCase):
    def test_keeps_square_and_pushes_inside(self):
        self.assertEqual(clamp_square(-50, -50, 200, 500, 400), (0, 0, 200))
        self.assertEqual(clamp_square(450, 350, 200, 500, 400), (300, 200, 200))

    def test_size_is_capped_to_short_side(self):
        x, y, size = clamp_square(0, 0, 900, 500, 400)
        self.assertEqual(size, 400)
        self.assertEqual((x, y), (0, 0))

    def test_min_size_does_not_overflow_tiny_image(self):
        # 图比 MIN_SQUARE_SIZE 还小：保持请求的边长，不强行放大到 min_size 顶出图外
        x, y, size = clamp_square(0, 0, 5, 20, 10)
        self.assertEqual((x, y, size), (0, 0, 5))
        self.assertLessEqual(y + size, 10)

    def test_min_size_enforced_on_normal_image(self):
        _, _, size = clamp_square(10, 10, 1, 500, 400)
        self.assertEqual(size, MIN_SQUARE_SIZE)


class CenteredSquareTestCase(unittest.TestCase):
    def test_default_box_is_square_and_inside(self):
        x, y, size = centered_square(1000, 600)
        self.assertEqual(size, int(round(600 * 0.82)))
        self.assertEqual(x, (1000 - size) // 2)
        self.assertEqual(y, (600 - size) // 2)

    def test_select_all_is_largest_square(self):
        self.assertEqual(select_all_square(1000, 600), (200, 0, 600))
        self.assertEqual(select_all_square(600, 1000), (0, 200, 600))


class HitTestTestCase(unittest.TestCase):
    BOX = (100, 100, 200)  # 100..300

    def test_corners(self):
        self.assertEqual(hit_test(self.BOX, 100, 100), "nw")
        self.assertEqual(hit_test(self.BOX, 300, 100), "ne")
        self.assertEqual(hit_test(self.BOX, 100, 300), "sw")
        self.assertEqual(hit_test(self.BOX, 300, 300), "se")

    def test_edges(self):
        self.assertEqual(hit_test(self.BOX, 200, 100), "n")
        self.assertEqual(hit_test(self.BOX, 200, 300), "s")
        self.assertEqual(hit_test(self.BOX, 100, 200), "w")
        self.assertEqual(hit_test(self.BOX, 300, 200), "e")

    def test_inside_is_move_and_outside_is_none(self):
        self.assertEqual(hit_test(self.BOX, 200, 200), "move")
        self.assertIsNone(hit_test(self.BOX, 20, 20))
        self.assertIsNone(hit_test(self.BOX, 340, 200))

    def test_corner_wins_over_edge_on_tiny_box(self):
        # 边长 24 的框，角与边的命中区完全重叠，必须仍然返回角
        self.assertEqual(hit_test((100, 100, MIN_SQUARE_SIZE), 100, 100), "nw")
        self.assertEqual(hit_test((100, 100, MIN_SQUARE_SIZE), 124, 124), "se")


class UpdateDragTestCase(unittest.TestCase):
    def test_move_tracks_pointer_delta(self):
        box = (100, 100, 200)
        moved = update_drag(box, "move", (150, 150), (180, 190), 800, 600)
        self.assertEqual(moved, (130, 140, 200))

    def test_move_is_clamped_at_edges(self):
        box = (100, 100, 200)
        self.assertEqual(update_drag(box, "move", (150, 150), (-900, -900), 800, 600), (0, 0, 200))
        self.assertEqual(update_drag(box, "move", (150, 150), (900, 900), 800, 600), (600, 400, 200))

    def test_move_returns_to_origin_when_pointer_returns(self):
        box = (100, 100, 200)
        once = update_drag(box, "move", (150, 150), (400, 400), 800, 600)
        back = update_drag(box, "move", (150, 150), (150, 150), 800, 600)
        self.assertNotEqual(once, box)
        self.assertEqual(back, box)

    def test_se_handle_keeps_nw_corner_fixed(self):
        box = (100, 100, 200)
        x, y, size = update_drag(box, "se", (300, 300), (400, 360), 800, 600)
        self.assertEqual((x, y), (100, 100))
        self.assertEqual(size, 300)  # 取两个方向里较大的那个

    def test_nw_handle_keeps_se_corner_fixed(self):
        box = (100, 100, 200)
        x, y, size = update_drag(box, "nw", (100, 100), (40, 60), 800, 600)
        self.assertEqual((x + size, y + size), (300, 300))  # 锚点纹丝不动
        self.assertEqual(size, 260)  # 取两个方向里较大的那个（x: 300-40）

    def test_n_handle_keeps_bottom_fixed_and_square(self):
        box = (100, 100, 200)
        x, y, size = update_drag(box, "n", (200, 100), (200, 20), 800, 600)
        self.assertEqual(x, 100)
        self.assertEqual(y + size, 300)
        self.assertEqual(size, 280)

    def test_w_handle_keeps_right_fixed(self):
        box = (100, 100, 200)
        x, y, size = update_drag(box, "w", (100, 200), (60, 200), 800, 600)
        self.assertEqual(x + size, 300)
        self.assertEqual(size, 240)

    def test_resize_never_leaves_image(self):
        box = (100, 100, 200)
        for handle in HANDLE_NAMES:
            for pointer in ((9999, 9999), (-9999, -9999), (0, 0), (5000, 0)):
                x, y, size = update_drag(box, handle, (200, 200), pointer, 640, 480)
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + size, 640)
                self.assertLessEqual(y + size, 480)

    def test_resize_stops_at_min_size_instead_of_flipping(self):
        box = (100, 100, 200)
        # 反向拖过锚点：只缩到最小边长，绝不翻到锚点另一侧
        self.assertEqual(update_drag(box, "se", (300, 300), (-500, -500), 800, 600), (100, 100, MIN_SQUARE_SIZE))
        self.assertEqual(update_drag(box, "se", (300, 300), (100, 100), 800, 600), (100, 100, MIN_SQUARE_SIZE))
        # 锚点在任何收缩程度下都不动
        x, y, size = update_drag(box, "se", (300, 300), (150, 150), 800, 600)
        self.assertEqual((x, y), (100, 100))

    def test_unknown_mode_is_a_noop(self):
        box = (100, 100, 200)
        self.assertEqual(update_drag(box, "nope", (0, 0), (500, 500), 800, 600), box)

    def test_drag_stays_square_for_every_handle(self):
        box = (100, 100, 200)
        for handle in HANDLE_NAMES:
            x, y, size = update_drag(box, handle, (200, 200), (260, 310), 800, 600)
            self.assertEqual(size, x + size - x)
            self.assertGreater(size, 0)


class ZoomSquareTestCase(unittest.TestCase):
    def test_zoom_keeps_center(self):
        box = (100, 100, 200)  # 中心 (200, 200)
        x, y, size = zoom_square(box, 1.5, 800, 600)
        self.assertEqual(size, 300)
        self.assertEqual((x + size / 2, y + size / 2), (200, 200))

    def test_zoom_in_is_capped_by_image(self):
        _, _, size = zoom_square((0, 0, 400), 10.0, 800, 600)
        self.assertEqual(size, 600)

    def test_zoom_out_stops_at_min_size(self):
        _, _, size = zoom_square((0, 0, 200), 0.001, 800, 600)
        self.assertEqual(size, MIN_SQUARE_SIZE)

    def test_zoom_stays_inside_image(self):
        x, y, size = zoom_square((600, 400, 200), 2.0, 800, 600)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + size, 800)
        self.assertLessEqual(y + size, 600)


class BoxToSourceTestCase(unittest.TestCase):
    def test_scaled_mapping(self):
        # 4000×3000 的图缩到 800×600 显示（scale=0.2）
        self.assertEqual(box_to_source((100, 50, 200), 0.2, 4000, 3000), (500, 250, 1000))

    def test_identity_scale(self):
        self.assertEqual(box_to_source((10, 20, 30), 1.0, 4000, 3000), (10, 20, 30))

    def test_square_is_never_wider_than_short_side(self):
        _x, _y, size = box_to_source((0, 0, 9999), 1.0, 4000, 3000)
        self.assertEqual(size, 3000)

    def test_out_of_range_box_is_pushed_back(self):
        x, y, size = box_to_source((9999, 9999, 100), 1.0, 4000, 3000)
        self.assertEqual((x + size, y + size), (4000, 3000))

    def test_bad_scale_falls_back_to_identity(self):
        self.assertEqual(box_to_source((10, 20, 30), 0, 100, 100), (10, 20, 30))


class EncodeTestCase(unittest.TestCase):
    def test_roundtrip_is_a_square_jpeg(self):
        img = make_two_tone_image()
        data = encode_square_base64(img, (0, 0, 100))
        raw = base64.b64decode(data)
        self.assertTrue(raw.startswith(b"\xff\xd8"))  # JPEG SOI
        decoded = Image.open(io.BytesIO(raw))
        self.assertEqual(decoded.format, "JPEG")
        self.assertEqual(decoded.size, (DEFAULT_AVATAR_SIZE, DEFAULT_AVATAR_SIZE))

    def test_crops_the_region_the_user_selected(self):
        img = make_two_tone_image(200, 100)  # 左红右蓝
        left = Image.open(io.BytesIO(base64.b64decode(encode_square_base64(img, (0, 0, 100), out_size=64))))
        right = Image.open(io.BytesIO(base64.b64decode(encode_square_base64(img, (100, 0, 100), out_size=64))))
        self.assertGreater(left.getpixel((32, 32))[0], 200)
        self.assertLess(left.getpixel((32, 32))[2], 60)
        self.assertGreater(right.getpixel((32, 32))[2], 200)
        self.assertLess(right.getpixel((32, 32))[0], 60)

    def test_display_box_is_mapped_through_scale(self):
        # 显示 200×100（scale=0.25）上框右侧 100px → 原图 400×200 的右半部分（蓝）
        img = make_two_tone_image(400, 200)
        source_box = box_to_source((100, 0, 100), 0.25, 400, 200)
        decoded = Image.open(io.BytesIO(base64.b64decode(encode_square_base64(img, source_box, out_size=32))))
        self.assertGreater(decoded.getpixel((16, 16))[2], 200)
        self.assertLess(decoded.getpixel((16, 16))[0], 60)

    def test_upscales_small_crop_to_avatar_size(self):
        img = make_two_tone_image(40, 40)
        data = encode_square_base64(img, (0, 0, 20), out_size=DEFAULT_AVATAR_SIZE)
        decoded = Image.open(io.BytesIO(base64.b64decode(data)))
        self.assertEqual(decoded.size, (DEFAULT_AVATAR_SIZE, DEFAULT_AVATAR_SIZE))

    def test_out_of_range_box_does_not_raise(self):
        img = make_two_tone_image(200, 100)
        for box in ((-500, -500, 50), (5000, 5000, 500), (0, 0, 10 ** 9)):
            self.assertTrue(encode_square_base64(img, box, out_size=32))

    def test_transparent_png_is_flattened_onto_white(self):
        img = Image.new("RGBA", (60, 60), (255, 0, 0, 0))
        self.assertEqual(flatten_to_rgb(img).mode, "RGB")
        decoded = Image.open(io.BytesIO(base64.b64decode(encode_square_base64(img, (0, 0, 60), out_size=32))))
        self.assertEqual(decoded.mode, "RGB")
        self.assertGreater(decoded.getpixel((16, 16))[0], 240)
        self.assertGreater(decoded.getpixel((16, 16))[1], 240)

    def test_palette_gif_frame_is_supported(self):
        img = Image.new("P", (60, 60), 0)
        self.assertEqual(crop_square(img, (0, 0, 60), out_size=32).mode, "P")
        data = encode_square_base64(img, (0, 0, 60), out_size=32)
        self.assertTrue(base64.b64decode(data))


if __name__ == "__main__":
    unittest.main()
