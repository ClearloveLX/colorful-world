"""缩略图缓存的正确性：EXIF 转正、draft 不改变结果、源文件覆盖后自动重建。

背景（这是本文件要钉住的三个真实缺陷）：
- 缓存 key 只是路径的 sha1，不含 mtime，所以覆盖同名文件后旧缩略图会永远留下；
- 响应头是 immutable 一年，浏览器端靠 URL 上的 ?v= 失效，服务端靠 mtime 比对重建，
  两者缺一不可；
- 优化（draft / 跳过 exif_transpose）不能改变输出，尤其是竖拍照片的方向。
"""

import io
import os
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from backend import server
from backend.data.database import Database


def _oriented_jpeg_bytes(orientation=6, size=(200, 100)):
    """上红下蓝 + EXIF Orientation 的 JPEG 字节。

    与 tests/test_exif_orientation.py 同一个构造：像素横着存，靠 Orientation
    告诉看图软件"显示时顺时针转 90°"，转正后应为左蓝右红的竖图。
    """
    img = Image.new("RGB", size)
    for y in range(size[1]):
        for x in range(size[0]):
            img.putpixel((x, y), (255, 0, 0) if y < size[1] // 2 else (0, 0, 255))
    exif = Image.Exif()
    exif[274] = orientation
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


class ThumbnailCacheTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, "test_thumb_cache.db"),
            background_count_repair=False,
        )
        self.original_db = server.db
        self.original_data_root = server.DATA_ROOT
        server.db = self.db
        server.DATA_ROOT = self.temp_dir.name
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f"/api/password/validate?code={code}")

        self.img_path = os.path.join(self.temp_dir.name, "photo.jpg")
        Image.new("RGB", (800, 600), (120, 90, 60)).save(self.img_path, "JPEG")
        self.url = f"/api/thumb?path={self._b64(self.img_path)}"

    def tearDown(self):
        server.db = self.original_db
        server.DATA_ROOT = self.original_data_root
        self.temp_dir.cleanup()

    def _b64(self, p: str) -> str:
        import base64

        return base64.urlsafe_b64encode(p.encode("utf-8")).decode("ascii").rstrip("=")

    def _thumb_files(self):
        d = os.path.join(self.temp_dir.name, ".thumbs")
        if not os.path.isdir(d):
            return []
        return [os.path.join(d, n) for n in os.listdir(d)]

    def _only_thumb(self) -> str:
        files = self._thumb_files()
        self.assertEqual(len(files), 1, f"期望恰好一个缩略图，实际 {files}")
        return files[0]

    def _push_mtime_forward(self, path: str, seconds: float = 10.0) -> None:
        """把 mtime 推到未来，避免文件系统时间戳精度让测试变 flaky。"""
        future = time.time() + seconds
        os.utime(path, (future, future))

    # ---------- 重建语义 ----------

    def test_source_unchanged_reuses_cached_thumbnail(self):
        self.client.get(self.url)
        thumb = self._only_thumb()
        before = os.path.getmtime(thumb)
        time.sleep(0.02)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        # 没有重新生成：os.replace 会刷新 mtime，mtime 不变即证明走了缓存
        self.assertEqual(os.path.getmtime(thumb), before)

    def test_overwriting_source_regenerates_thumbnail(self):
        first = self.client.get(self.url)
        self.assertEqual(first.status_code, 200)

        # 同名覆盖成另一种颜色，并把 mtime 推新
        Image.new("RGB", (800, 600), (10, 200, 30)).save(self.img_path, "JPEG")
        self._push_mtime_forward(self.img_path)

        second = self.client.get(self.url)
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(
            first.content, second.content,
            "源文件被覆盖后仍返回旧缩略图——mtime 失效检测没生效",
        )

    def test_future_dated_source_is_not_regenerated_every_time(self):
        """源文件 mtime 在未来时（相机时钟错、备份还原）不能退化成每次请求都重建。

        没有这个保护的话 src_mtime > thumb_mtime 永远成立，一屏大图每次刷新
        都要重算一遍，白白烧 CPU。
        """
        future = time.time() + 86400
        os.utime(self.img_path, (future, future))
        self.client.get(self.url)
        thumb = self._only_thumb()
        before = os.path.getmtime(thumb)
        time.sleep(0.02)
        self.client.get(self.url)
        self.assertEqual(os.path.getmtime(thumb), before, "未来时间戳导致每次都重建")

    def test_stale_source_that_cannot_be_decoded_keeps_old_thumbnail(self):
        first = self.client.get(self.url)
        self.assertEqual(first.status_code, 200)

        # 源文件损坏但 mtime 更新 → 重建会失败，此时必须继续用旧图而不是 404
        with open(self.img_path, "wb") as f:
            f.write(b"this is not an image")
        self._push_mtime_forward(self.img_path)

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, first.content)

    def test_missing_source_and_missing_thumb_is_404(self):
        os.remove(self.img_path)
        # 文件不存在 → _validate_file_path 直接 404
        self.assertEqual(self.client.get(self.url).status_code, 404)

    # ---------- EXIF 方向（不能因为跳过 exif_transpose 而回归）----------

    def test_thumbnail_respects_exif_orientation(self):
        path = os.path.join(self.temp_dir.name, "portrait.jpg")
        with open(path, "wb") as f:
            f.write(_oriented_jpeg_bytes(orientation=6))
        resp = self.client.get(f"/api/thumb?path={self._b64(path)}")
        self.assertEqual(resp.status_code, 200)

        with Image.open(io.BytesIO(resp.content)) as out:
            # 原始像素是 200x100 横图，Orientation=6 转正后必须是 100x200 竖图
            self.assertEqual(out.size, (100, 200))
            w, h = out.size
            tl = out.convert("RGB").getpixel((0, 0))
            tr = out.convert("RGB").getpixel((w - 1, 0))
            # 上红下蓝顺时针转 90° → 左蓝右红
            self.assertGreater(tl[2], 150)
            self.assertLess(tl[0], 100)
            self.assertGreater(tr[0], 150)
            self.assertLess(tr[2], 100)

    def test_thumbnail_without_orientation_tag_is_not_transposed(self):
        path = os.path.join(self.temp_dir.name, "landscape.jpg")
        Image.new("RGB", (200, 100), (255, 255, 255)).save(path, "JPEG")
        resp = self.client.get(f"/api/thumb?path={self._b64(path)}")
        self.assertEqual(resp.status_code, 200)
        with Image.open(io.BytesIO(resp.content)) as out:
            self.assertEqual(out.size, (200, 100))
            self.assertGreater(min(out.convert("RGB").getpixel((0, 0))), 240)

    def test_draft_never_reduces_below_requested_size(self):
        """draft 请求边长 = 目标边长，所以解出来的图两个维度都 ≥ 目标。

        600x400 这张是关键用例：若 draft 降到 1/2 就只剩 300x200，比目标 480 还小，
        后续 thumbnail() 不会把它放大回去 —— 缩略图会永久变糊。
        """
        path = os.path.join(self.temp_dir.name, "mid.jpg")
        Image.new("RGB", (600, 400), (200, 40, 40)).save(path, "JPEG")
        resp = self.client.get(f"/api/thumb?path={self._b64(path)}")
        self.assertEqual(resp.status_code, 200)
        with Image.open(io.BytesIO(resp.content)) as out:
            # 正常缩到长边 480；绝不该是 300x200
            self.assertEqual(out.size, (480, 320))

    def test_small_image_is_not_upscaled(self):
        path = os.path.join(self.temp_dir.name, "small.jpg")
        Image.new("RGB", (400, 300), (40, 200, 40)).save(path, "JPEG")
        resp = self.client.get(f"/api/thumb?path={self._b64(path)}")
        self.assertEqual(resp.status_code, 200)
        with Image.open(io.BytesIO(resp.content)) as out:
            self.assertEqual(out.size, (400, 300))

    def test_thumbnail_long_side_is_capped(self):
        path = os.path.join(self.temp_dir.name, "huge.jpg")
        Image.new("RGB", (2000, 1000), (40, 40, 200)).save(path, "JPEG")
        resp = self.client.get(f"/api/thumb?path={self._b64(path)}")
        self.assertEqual(resp.status_code, 200)
        with Image.open(io.BytesIO(resp.content)) as out:
            self.assertEqual(max(out.size), server._THUMB_MAX_PIXELS)
            self.assertEqual(out.size, (480, 240))


class CoverVersionTestCase(unittest.TestCase):
    """/api/media 必须把源文件 mtime 作为 cover_version 交给前端。

    这是 immutable 长缓存能安全工作的另一半：没有它，覆盖同名文件后浏览器
    永远拿旧图（服务端就算重建了缩略图，浏览器也不会来取）。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, "test_cover_version.db"),
            background_count_repair=False,
        )
        self.original_db = server.db
        self.original_data_root = server.DATA_ROOT
        server.db = self.db
        server.DATA_ROOT = self.temp_dir.name
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f"/api/password/validate?code={code}")

        self.img = os.path.join(self.temp_dir.name, "good", "m1", "001", "a.jpg")
        os.makedirs(os.path.dirname(self.img), exist_ok=True)
        Image.new("RGB", (300, 200), (10, 20, 30)).save(self.img, "JPEG")
        self.file_id = self.db.add_file(self.img, media_kind="image")

    def tearDown(self):
        server.db = self.original_db
        server.DATA_ROOT = self.original_data_root
        self.temp_dir.cleanup()

    def _item(self):
        resp = self.client.get("/api/media?page=1&page_size=50")
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["items"]
        match = [i for i in items if i["id"] == self.file_id]
        self.assertTrue(match, f"没在 /api/media 里找到刚插入的文件，items={len(items)}")
        return match[0]

    def test_image_without_stored_cover_exposes_source_mtime(self):
        item = self._item()
        self.assertIsNone(item["thumbnail_path"])
        self.assertEqual(item["cover_version"], int(os.path.getmtime(self.img)))

    def test_cover_version_follows_source_mtime(self):
        """必须现算，不能被 TTL 缓存挡住——否则覆盖文件后刷新页面仍拿到旧版本号。"""
        before = self._item()["cover_version"]
        future = time.time() + 100
        os.utime(self.img, (future, future))
        after = self._item()["cover_version"]
        self.assertNotEqual(before, after)
        self.assertEqual(after, int(future))

    def test_video_with_stored_cover_skips_cover_version(self):
        """有库内封面时不走 /api/thumb，不该白付一次 stat。"""
        cover = os.path.join(self.temp_dir.name, "good", "m1", "001", "cover.jpg")
        Image.new("RGB", (300, 200), (200, 200, 200)).save(cover, "JPEG")
        vid = os.path.join(self.temp_dir.name, "good", "m1", "001", "v.mp4")
        with open(vid, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42")
        vid_id = self.db.add_file(vid, media_kind="video")
        self.db.update_file_thumbnail(vid_id, cover)

        resp = self.client.get("/api/media?page=1&page_size=50")
        items = resp.json()["items"]
        match = [i for i in items if i["id"] == vid_id]
        self.assertTrue(match)
        self.assertIsNotNone(match[0]["thumbnail_path"])
        self.assertIsNone(match[0]["cover_version"])


class CleanThumbsGuardTestCase(unittest.TestCase):
    """清理脚本的防误删闸门。

    数据根配错时（CW_DATA_ROOT 指向别处），库里所有路径解析出的 key 都对不上，
    孤儿占比接近 100% —— 没有闸门的话一次 --apply 就清空整个缩略图缓存。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.db_path = os.path.join(self.root, "guard.db")
        Database(db_path=self.db_path, background_count_repair=False)
        self.thumb_dir = os.path.join(self.root, ".thumbs")
        os.makedirs(self.thumb_dir, exist_ok=True)
        for i in range(3):
            with open(os.path.join(self.thumb_dir, f"deadbeef{i}.jpg"), "wb") as f:
                f.write(b"x")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _run(self, extra):
        import sys

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from tools import clean_thumbs

        return clean_thumbs.main(
            ["--data-root", self.root, "--db", self.db_path, "--quiet", *extra]
        )

    def test_dry_run_deletes_nothing(self):
        self.assertEqual(self._run([]), 0)
        self.assertEqual(len(os.listdir(self.thumb_dir)), 3)

    def test_apply_refuses_when_orphan_ratio_is_absurd(self):
        # 空库 + 3 个对不上的缩略图 = 100% 孤儿 → 必须拒绝
        self.assertEqual(self._run(["--apply"]), 1)
        self.assertEqual(len(os.listdir(self.thumb_dir)), 3, "闸门没拦住，文件被删了")

    def test_force_overrides_the_guard(self):
        self.assertEqual(self._run(["--apply", "--force"]), 0)
        self.assertEqual(len(os.listdir(self.thumb_dir)), 0)

    def test_valid_thumbnails_are_kept(self):
        """真的能对上的缩略图必须留下——这钉住的是 key 算法不能漂移。"""
        import sys

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from tools.clean_thumbs import thumb_key

        src = os.path.join(self.root, "good", "m1", "001", "keep.jpg")
        os.makedirs(os.path.dirname(src), exist_ok=True)
        Image.new("RGB", (60, 40), (1, 2, 3)).save(src, "JPEG")
        keep_name = thumb_key(src, self.root) + ".jpg"
        with open(os.path.join(self.thumb_dir, keep_name), "wb") as f:
            f.write(b"keep")

        db = Database(db_path=self.db_path, background_count_repair=False)
        db.add_file(src, media_kind="image")

        self.assertEqual(self._run(["--apply", "--force"]), 0)
        remaining = os.listdir(self.thumb_dir)
        self.assertEqual(remaining, [keep_name], "有效缩略图被误删了")


class ThumbKeyEquivalenceTestCase(unittest.TestCase):
    """tools/clean_thumbs.py 重算的 key 必须与 server.get_thumb 的算法逐字节一致。

    一旦分叉，清理脚本会把**有效**缩略图当孤儿删掉，而且不会有任何报错。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_data_root = server.DATA_ROOT
        server.DATA_ROOT = self.temp_dir.name

    def tearDown(self):
        server.DATA_ROOT = self.original_data_root
        self.temp_dir.cleanup()

    def _server_key(self, abs_path: str) -> str:
        import hashlib

        return hashlib.sha1(
            os.path.normcase(os.path.abspath(abs_path)).encode("utf-8")
        ).hexdigest()

    def test_matches_server_key_for_relative_and_absolute_paths(self):
        import sys

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from tools.clean_thumbs import thumb_key

        root = self.temp_dir.name
        abs_case = os.path.join(root, "good", "m1", "001", "abc.jpg")
        rel_case = os.path.join("data", "good", "m1", "001", "abc.jpg")

        self.assertEqual(thumb_key(abs_case, root), self._server_key(abs_case))
        self.assertEqual(
            thumb_key(rel_case, root),
            self._server_key(os.path.join(root, "good", "m1", "001", "abc.jpg")),
        )

    def test_relative_path_with_forward_slashes_matches(self):
        import sys

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from tools.clean_thumbs import thumb_key

        root = self.temp_dir.name
        fwd = "data/good/m1/001/abc.jpg"
        back = os.path.join("data", "good", "m1", "001", "abc.jpg")
        self.assertEqual(thumb_key(fwd, root), thumb_key(back, root))


if __name__ == "__main__":
    unittest.main()
