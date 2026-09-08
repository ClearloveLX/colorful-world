"""批量更换模特端点测试：更新 file_models + 物理文件从旧模特文件夹移到新模特文件夹。"""

import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import backend.server as server
from backend.data.database import Database


class BulkChangeModelTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_env = os.environ.get('CW_DATA_ROOT')
        os.environ['CW_DATA_ROOT'] = self.temp_dir.name
        self.db = Database(db_path=os.path.join(self.temp_dir.name, "test_bcm.db"), background_count_repair=False)
        self.original_db = server.db
        self.original_data_root = server.DATA_ROOT
        server.db = self.db
        server.DATA_ROOT = self.temp_dir.name
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f"/api/password/validate?code={code}")

        self.old_model_id = self.db.add_model("旧模特")
        self.new_model_id = self.db.add_model("新模特")

        self.media_a = os.path.join(self.temp_dir.name, "good", self.old_model_id, "001", "a.jpg")
        os.makedirs(os.path.dirname(self.media_a), exist_ok=True)
        with open(self.media_a, "wb") as f:
            f.write(b"fake-a")
        self.id_a = self.db.add_file(self.media_a)
        self.db.update_file(self.id_a, file_path=self.media_a)
        self.db.set_file_models(self.id_a, [self.old_model_id])

    def tearDown(self):
        server.db = self.original_db
        server.DATA_ROOT = self.original_data_root
        if self.old_env is None:
            os.environ.pop('CW_DATA_ROOT', None)
        else:
            os.environ['CW_DATA_ROOT'] = self.old_env
        self.temp_dir.cleanup()

    def _post(self, file_ids, new_model_id=None, **extra):
        return self.client.post(
            "/api/files/bulk/models",
            json={
                "file_ids": file_ids,
                "new_model_id": new_model_id or self.new_model_id,
                **extra,
            },
        )

    def test_requires_auth(self):
        client = TestClient(server.app)
        resp = client.post("/api/files/bulk/models", json={
            "file_ids": [self.id_a],
            "new_model_id": self.new_model_id,
        })
        self.assertEqual(resp.status_code, 401)

    def test_moves_file_to_new_model_folder_and_updates_db(self):
        resp = self._post([self.id_a])
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["updated"], 1)
        self.assertEqual(data["moved"], 1)
        self.assertEqual(data["errors"], 0)

        row = self.db.get_file_by_id(self.id_a)
        self.assertEqual(row["file_path"], os.path.join("data", "good", self.new_model_id, "001", "a.jpg"))
        models = self.db.get_file_models(self.id_a)
        self.assertEqual([m["id"] for m in models], [self.new_model_id])
        self.assertFalse(os.path.exists(self.media_a))
        self.assertTrue(os.path.exists(os.path.join(self.temp_dir.name, "good", self.new_model_id, "001", "a.jpg")))

    def test_old_model_filter_skips_unrelated_files(self):
        self.media_b = os.path.join(self.temp_dir.name, "good", self.old_model_id, "001", "b.jpg")
        with open(self.media_b, "wb") as f:
            f.write(b"fake-b")
        self.id_b = self.db.add_file(self.media_b)
        self.db.update_file(self.id_b, file_path=self.media_b)
        # b.jpg 不关联旧模特
        third_model_id = self.db.add_model("第三模特")
        self.db.set_file_models(self.id_b, [third_model_id])

        resp = self._post([self.id_a, self.id_b], old_model_id=self.old_model_id)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["updated"], 1)
        self.assertEqual(resp.json()["skipped"], 1)

        row_a = self.db.get_file_by_id(self.id_a)
        self.assertEqual(row_a["file_path"], os.path.join("data", "good", self.new_model_id, "001", "a.jpg"))
        row_b = self.db.get_file_by_id(self.id_b)
        self.assertEqual(row_b["file_path"], os.path.join("data", "good", self.old_model_id, "001", "b.jpg"))
        self.assertEqual([m["id"] for m in self.db.get_file_models(self.id_b)], [third_model_id])
        self.assertTrue(os.path.exists(self.media_b))


    def test_old_model_change_preserves_other_models(self):
        other_model_id = self.db.add_model("其他模特")
        self.db.set_file_models(self.id_a, [self.old_model_id, other_model_id])

        resp = self._post([self.id_a], old_model_id=self.old_model_id)
        self.assertEqual(resp.status_code, 200)
        models = self.db.get_file_models(self.id_a)
        ids = {m["id"] for m in models}
        self.assertIn(self.new_model_id, ids)
        self.assertNotIn(self.old_model_id, ids)
        self.assertIn(other_model_id, ids)


    def test_model_ids_list_sets_all_new_models(self):
        other_new = self.db.add_model("另一个新模特")
        resp = self.client.post("/api/files/bulk/models", json={
            "file_ids": [self.id_a],
            "model_ids": [self.new_model_id, other_new],
        })
        self.assertEqual(resp.status_code, 200)
        ids = {m["id"] for m in self.db.get_file_models(self.id_a)}
        self.assertEqual(ids, {self.new_model_id, other_new})


    def test_traversal_path_is_rejected(self):
        # DATA_ROOT 之外的真实文件
        outside = os.path.abspath(os.path.join(self.temp_dir.name, "..", "escape_target.jpg"))
        with open(outside, "wb") as f:
            f.write(b"escape-me")
        try:
            rel_traversal = os.path.join("data", "..", "..", os.path.basename(outside))
            fid = self.db.add_file(rel_traversal)
            self.db.set_file_models(fid, [self.old_model_id])
            resp = self._post([fid])
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["errors"], 1)
            self.assertEqual([m["id"] for m in self.db.get_file_models(fid)], [self.old_model_id])
            self.assertTrue(os.path.exists(outside))
        finally:
            os.remove(outside)

    def test_missing_file_still_updates_model(self):
        os.remove(self.media_a)
        resp = self._post([self.id_a])
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["updated"], 1)
        self.assertEqual(data["moved"], 0)
        self.assertEqual(data["errors"], 0)
        models = self.db.get_file_models(self.id_a)
        self.assertEqual([m["id"] for m in models], [self.new_model_id])

    def test_move_files_false_only_updates_association(self):
        resp = self._post([self.id_a], move_files=False)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["updated"], 1)
        self.assertEqual(resp.json()["moved"], 0)

        row = self.db.get_file_by_id(self.id_a)
        self.assertEqual(row["file_path"], os.path.join("data", "good", self.old_model_id, "001", "a.jpg"))
        self.assertTrue(os.path.exists(self.media_a))
        models = self.db.get_file_models(self.id_a)
        self.assertEqual([m["id"] for m in models], [self.new_model_id])

    def test_missing_new_model_returns_404(self):
        resp = self._post([self.id_a], new_model_id="missing")
        self.assertEqual(resp.status_code, 404)

    def test_duplicate_target_name_gets_timestamp(self):
        target_dir = os.path.join(self.temp_dir.name, "good", self.new_model_id, "001")
        os.makedirs(target_dir, exist_ok=True)
        with open(os.path.join(target_dir, "a.jpg"), "wb") as f:
            f.write(b"existing")

        resp = self._post([self.id_a])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["updated"], 1)
        files = os.listdir(target_dir)
        self.assertEqual(len([n for n in files if n.startswith("a_") and n.endswith(".jpg")]), 1)

    def test_moves_thumbnail_with_file(self):
        thumb = os.path.join(self.temp_dir.name, "good", self.old_model_id, "001", "a_thumb.jpg")
        with open(thumb, "wb") as f:
            f.write(b"thumb")
        self.db.update_file_thumbnail(self.id_a, thumb)

        resp = self._post([self.id_a])
        self.assertEqual(resp.status_code, 200)
        row = self.db.get_file_by_id(self.id_a)
        self.assertEqual(row["thumbnail_path"], os.path.join("data", "good", self.new_model_id, "001", "a_thumb.jpg"))
        self.assertFalse(os.path.exists(thumb))
        self.assertTrue(os.path.exists(os.path.join(self.temp_dir.name, "good", self.new_model_id, "001", "a_thumb.jpg")))


if __name__ == "__main__":
    unittest.main()
