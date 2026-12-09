"""标签预览图接口测试：`/api/tags` 返回 URL 形式 + `/api/tags/{id}/preview` 返回字节。

设计要点（见 docs/superpowers/specs/2026-09-14-preview-picker-and-tag-avatars-design.md）：
标签预览**不进列表 JSON**，只返回一个独立端点地址，浏览器按标签各自缓存；
换过预览图后 `?v=` 变化，长缓存不会导致看到旧图。
"""
import base64
import io
import os
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image

import backend.server as server
from backend.data.database import Database


def make_jpeg(color=(200, 30, 30), size=(32, 32)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG")
    return buffer.getvalue()


def make_png(color=(30, 200, 30), size=(24, 24)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class TagPreviewApiTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(db_path=os.path.join(self.temp_dir.name, "test_tag_preview.db"),
                           background_count_repair=False)
        self.original_db = server.db
        self.original_data_root = server.DATA_ROOT
        server.db = self.db
        server.DATA_ROOT = self.temp_dir.name
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f"/api/password/validate?code={code}")

        self.tag_with = self.db.add_tag("有预览")
        self.tag_without = self.db.add_tag("没预览")

    def tearDown(self):
        server.db = self.original_db
        server.DATA_ROOT = self.original_data_root
        self.temp_dir.cleanup()

    def _set_preview(self, tag_id, payload):
        self.db.update_tag_preview(tag_id, base64.b64encode(payload).decode("ascii"))
        return self.db.get_tag(tag_id)

    # ---------- /api/tags ----------

    def test_tags_without_preview_return_null(self):
        rows = {t["id"]: t for t in self.client.get("/api/tags").json()}
        self.assertIn("preview_image_path", rows[self.tag_without])
        self.assertIsNone(rows[self.tag_without]["preview_image_path"])

    def test_tags_with_preview_return_endpoint_url(self):
        self._set_preview(self.tag_with, make_jpeg())
        rows = {t["id"]: t for t in self.client.get("/api/tags").json()}
        url = rows[self.tag_with]["preview_image_path"]
        self.assertTrue(url.startswith(f"/api/tags/{self.tag_with}/preview?v="), url)

    def test_list_payload_does_not_embed_base64(self):
        # 这是本设计的核心：列表接口里绝不能出现几万字符的 base64
        self._set_preview(self.tag_with, make_jpeg(size=(600, 600)))
        raw = self.client.get("/api/tags").text
        self.assertNotIn(base64.b64encode(make_jpeg(size=(600, 600))).decode("ascii")[:60], raw)
        self.assertLess(len(raw), 4000, "标签列表响应体不该被预览图撑大")

    def test_version_changes_when_preview_is_replaced(self):
        self._set_preview(self.tag_with, make_jpeg())
        first = {t["id"]: t for t in self.client.get("/api/tags").json()}[self.tag_with]["preview_image_path"]
        self._set_preview(self.tag_with, make_jpeg(color=(30, 30, 200)))
        second = {t["id"]: t for t in self.client.get("/api/tags").json()}[self.tag_with]["preview_image_path"]
        self.assertNotEqual(first, second, "换图后 URL 必须变，否则浏览器会一直用缓存")

    # ---------- /api/tags/{id}/preview ----------

    def test_preview_returns_image_bytes(self):
        payload = make_jpeg()
        self._set_preview(self.tag_with, payload)
        resp = self.client.get(f"/api/tags/{self.tag_with}/preview")
        self.assertEqual(200, resp.status_code)
        self.assertEqual(payload, resp.content)
        self.assertEqual("image/jpeg", resp.headers["content-type"])

    def test_preview_sets_immutable_cache(self):
        self._set_preview(self.tag_with, make_jpeg())
        resp = self.client.get(f"/api/tags/{self.tag_with}/preview")
        cache = resp.headers.get("cache-control", "")
        self.assertIn("max-age=", cache)
        self.assertIn("immutable", cache)

    def test_preview_detects_png_content(self):
        self._set_preview(self.tag_with, make_png())
        resp = self.client.get(f"/api/tags/{self.tag_with}/preview")
        self.assertEqual(200, resp.status_code)
        self.assertEqual("image/png", resp.headers["content-type"])

    def test_preview_404_without_image(self):
        self.assertEqual(404, self.client.get(f"/api/tags/{self.tag_without}/preview").status_code)

    def test_preview_404_for_unknown_tag(self):
        self.assertEqual(404, self.client.get("/api/tags/does-not-exist/preview").status_code)

    def test_preview_404_for_garbage_stored_value(self):
        self.db.update_tag_preview(self.tag_with, "这不是图片也不是base64!!!")
        self.assertEqual(404, self.client.get(f"/api/tags/{self.tag_with}/preview").status_code)

    def test_preview_accepts_wrapped_base64(self):
        # 历史数据里可能是 encodebytes 折行的 base64，容忍换行
        payload = make_jpeg()
        wrapped = base64.encodebytes(payload).decode("ascii")
        self.db.update_tag_preview(self.tag_with, wrapped)
        resp = self.client.get(f"/api/tags/{self.tag_with}/preview")
        self.assertEqual(200, resp.status_code)
        self.assertEqual(payload, resp.content)

    def test_preview_supports_legacy_file_path_value(self):
        # 历史数据里 preview_image_path 可能是文件路径（update_tag_preview 也接受路径）
        path = os.path.join(self.temp_dir.name, "legacy.jpg")
        with open(path, "wb") as handle:
            handle.write(make_jpeg())
        tag_id = self.db.add_tag("旧数据")
        with self.db.transaction() as conn:
            conn.execute("UPDATE tags SET preview_image_path = ?, updated_at = ? WHERE id = ?",
                         (path, "2026-09-14T00:00:00", tag_id))
        resp = self.client.get(f"/api/tags/{tag_id}/preview")
        self.assertEqual(200, resp.status_code)
        self.assertTrue(resp.content.startswith(b"\xff\xd8\xff"))

    def test_preview_requires_auth(self):
        self._set_preview(self.tag_with, make_jpeg())
        anonymous = TestClient(server.app)
        self.assertEqual(401, anonymous.get(f"/api/tags/{self.tag_with}/preview").status_code)

    def test_models_endpoint_untouched(self):
        # 模特那边仍走 data URL（本次不改动既有行为）
        self.db.update_model_preview(self.db.add_model("模特A"), base64.b64encode(make_jpeg()).decode("ascii"))
        rows = self.client.get("/api/models").json()
        self.assertTrue(any(str(m.get("preview_image_path") or "").startswith("data:image/") for m in rows))


if __name__ == "__main__":
    unittest.main()
