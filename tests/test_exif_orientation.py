import io
import unittest

from PIL import Image

from main import _apply_exif_orientation


def _make_oriented_jpeg(orientation=6):
    """200x100 上红下蓝的测试图，写入 EXIF Orientation 标签后存为 JPEG。

    手机/相机竖拍照片像素通常是横着存的（此处模拟：真实正立应为 100x200 竖图），
    靠 EXIF Orientation=6 告诉看图软件"显示时顺时针转90°"。
    """
    img = Image.new("RGB", (200, 100))
    for y in range(100):
        for x in range(200):
            img.putpixel((x, y), (255, 0, 0) if y < 50 else (0, 0, 255))
    exif = Image.Exif()
    exif[274] = orientation
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    buf.seek(0)
    return buf


class ExifOrientationTests(unittest.TestCase):
    def test_orientation6_is_transposed_to_upright(self):
        buf = _make_oriented_jpeg(6)
        with Image.open(buf) as raw:
            # 原始像素确实是横着的（PIL 默认不应用 EXIF —— 旧代码直接显示它就"向左转90°"）
            self.assertEqual(raw.size, (200, 100))
            out = _apply_exif_orientation(raw)
        # 修复后：竖拍照片按正确的方向显示
        self.assertEqual(out.size, (100, 200))
        # 上红下蓝 → 顺时针转正后应为左蓝右红
        w, h = out.size
        tl = out.getpixel((0, 0))
        tr = out.getpixel((w - 1, 0))
        self.assertGreater(tl[2], 200)
        self.assertLess(tl[0], 50)
        self.assertGreater(tr[0], 200)
        self.assertLess(tr[2], 50)

    def test_image_without_orientation_tag_unchanged(self):
        buf = io.BytesIO()
        Image.new("RGB", (200, 100), "white").save(buf, format="JPEG")
        buf.seek(0)
        with Image.open(buf) as raw:
            out = _apply_exif_orientation(raw)
        self.assertEqual(out.size, (200, 100))
        px = out.getpixel((0, 0))
        self.assertGreater(min(px), 240)  # 白色应保持白色（不是黑/红）

    def test_orientation8_transposed_opposite_direction(self):
        buf = _make_oriented_jpeg(8)
        with Image.open(buf) as raw:
            out = _apply_exif_orientation(raw)
        self.assertEqual(out.size, (100, 200))
        # Orientation=8 需要逆时针转90°（顺时针转270°）：上红下蓝 → 左红右蓝
        w, h = out.size
        tl = out.getpixel((0, 0))
        tr = out.getpixel((w - 1, 0))
        self.assertGreater(tl[0], 200)
        self.assertLess(tl[2], 50)
        self.assertGreater(tr[2], 200)
        self.assertLess(tr[0], 50)

    def test_result_is_independent_of_closed_source(self):
        # 返回的图片必须与源文件句柄无关（get_preview_image 在 with 块里使用）
        buf = _make_oriented_jpeg(6)
        with Image.open(buf) as raw:
            out = _apply_exif_orientation(raw)
        del raw
        self.assertEqual(out.size, (100, 200))
        self.assertEqual(out.getpixel((0, 0)), out.getpixel((0, 0)))


if __name__ == "__main__":
    unittest.main()
