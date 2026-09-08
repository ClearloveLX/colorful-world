"""随机首屏缓存：同 seed 无筛选时首页结果命中进程内缓存（刷新秒开）。"""
import os
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

import backend.server as server
from backend.data.database import Database


class RandomPage1CacheTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(db_path=os.path.join(self.temp_dir.name, "test_media_cache.db"), background_count_repair=False)
        self.original_db = server.db
        server.db = self.db
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f"/api/password/validate?code={code}")
        # 插入少量测试文件（query 需要 media_kind/created_at 等字段）
        import sqlite3
        con = sqlite3.connect(self.db.db_path) if hasattr(self.db, 'db_path') else sqlite3.connect(os.path.join(self.temp_dir.name, "test_media_cache.db"))
        for i in range(20):
            fid = f"{i:032x}"
            con.execute(
                "INSERT INTO files (id,file_path,file_name,file_size,file_type,thumbnail_path,"
                "image_width,image_height,media_kind,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (fid, os.path.join(self.temp_dir.name, f"{i}.jpg"), f"{i}.jpg", 1000, "jpg",
                 None, 100, 100, "image", "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
            )
        con.commit()
        con.close()
        server._RANDOM_PAGE1_CACHE.clear()

    def tearDown(self):
        server._RANDOM_PAGE1_CACHE.clear()
        server.db = self.original_db
        self.temp_dir.cleanup()

    def _random_page(self, seed: int):
        return self.client.get("/api/media", params={"order": "random", "seed": seed, "page": 1, "page_size": 30})

    def test_same_seed_hits_cache_and_returns_identical_page(self):
        r1 = self._random_page(20260901)
        self.assertEqual(r1.status_code, 200)
        items1 = r1.json()["items"]
        self.assertEqual(len(items1), 20)
        t0 = time.time()
        r2 = self._random_page(20260901)
        dt = (time.time() - t0) * 1000
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["items"], items1)
        # 命中内存缓存后应显著快于全表 RANDOM() 排序（20 行库放宽阈值，主要防回归）
        self.assertLess(dt, 200, f"second same-seed request took {dt:.0f}ms, cache miss?")

    def test_different_seed_not_cached_together(self):
        r1 = self._random_page(20260901)
        r2 = self._random_page(20260902)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(server._RANDOM_PAGE1_CACHE), 2)

    def test_filtered_request_bypasses_cache(self):
        # 带筛选时不读也不写缓存
        r = self.client.get("/api/media", params={"order": "random", "seed": 20260901, "page": 1, "name": "zzz"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(20260901, server._RANDOM_PAGE1_CACHE)
        # 无筛选同 seed 正常写入缓存
        self._random_page(20260901)
        self.assertIn(20260901, server._RANDOM_PAGE1_CACHE)


if __name__ == "__main__":
    unittest.main()
