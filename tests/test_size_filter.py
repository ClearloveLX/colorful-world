"""文件大小范围筛选（min_size_bytes / max_size_bytes）的回归测试。

重点锁死与时长筛选同源的两条语义：

1. **只填上限时，大小未知的媒体不得混进结果**。`files.file_size` 对
   「入库时源文件已不存在 / stat 失败」的记录是 NULL；如果写成
   `COALESCE(file_size, 0) <= ?`，这些记录会被当成 0 字节全部放行，
   用户按「大小 ≤ 1 MB」筛出来的会是一批来历不明的文件。
2. **边界是闭区间**，且 0 是一个合法下限（0 只排除 NULL，不排除 0 字节文件）。

另外锁死两个"会绕过筛选"的分支：`query_files_with_filters` 里
`order='random'` 的「每模特最多 2 张」捷径（它跑的是一条不带 WHERE 的裸 JOIN），
以及 `/api/media` 的随机首屏进程内缓存 `_RANDOM_PAGE1_CACHE`。
"""
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import backend.server as server
from backend.data.database import Database

KB = 1024
MB = 1024 * 1024
GB = 1024 * 1024 * 1024


class SizeFilterTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, 'size.db'),
            background_count_repair=False,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def _add(self, name, size=None):
        """size=None → 路径不存在且不给大小，落库就是 NULL（大小未知）。"""
        return self.db.add_file(f'/src/{name}', file_name=name, file_size=size)

    def _ids(self, **kw):
        rows = self.db.query_files_with_filters(limit=100, order='recent', **kw)
        return sorted(r['id'] for r in rows)

    def test_no_size_filter_returns_everything(self):
        ids = [self._add('a.jpg'), self._add('b.mp4', 5 * MB)]
        self.assertEqual(self._ids(), sorted(ids))

    def test_min_only_excludes_smaller_files(self):
        small = self._add('small.jpg', 200 * KB)
        mid = self._add('mid.jpg', 2 * MB)
        big = self._add('big.mp4', 900 * MB)
        ids = self._ids(min_size_bytes=MB)
        self.assertEqual(ids, sorted([mid, big]))
        self.assertNotIn(small, ids)

    def test_max_only_excludes_unknown_size_media(self):
        # 核心回归：file_size = NULL 的记录绝不能被"上限"放行
        unknown = self._add('mystery.jpg')
        small = self._add('small.jpg', 100 * KB)
        big = self._add('big.mp4', 900 * MB)
        ids = self._ids(max_size_bytes=MB)
        self.assertEqual(ids, [small])
        self.assertNotIn(unknown, ids)
        self.assertNotIn(big, ids)

    def test_both_bounds_are_inclusive(self):
        self._add('too-small.jpg', MB - 1)
        b = self._add('exact.jpg', MB)
        self._add('too-big.jpg', MB + 1)
        self.assertEqual(self._ids(min_size_bytes=MB, max_size_bytes=MB), [b])

    def test_zero_min_keeps_zero_byte_file_but_still_excludes_null(self):
        unknown = self._add('mystery.jpg')
        empty = self._add('empty.jpg', 0)
        ids = self._ids(min_size_bytes=0)
        self.assertEqual(ids, [empty])
        self.assertNotIn(unknown, ids)

    def test_gb_scale_bounds(self):
        # 前端 GB 单位换算后就是这个量级（1024 进制，与卡片显示一致）
        self._add('clip-500m.mp4', 500 * MB)
        big = self._add('clip-2g.mp4', 2 * GB)
        self.assertEqual(self._ids(min_size_bytes=GB), [big])

    def test_size_filter_combines_with_media_kind(self):
        image = self._add('photo.jpg', 3 * MB)
        video = self._add('clip.mp4', 300 * MB)
        self.assertEqual(self._ids(min_size_bytes=MB, media_kind='video'), [video])
        self.assertEqual(self._ids(media_kind='image'), [image])

    def test_size_filter_combines_with_heat(self):
        hot = self._add('hot.jpg', 5 * MB)
        self._add('cold.jpg', 5 * MB)
        conn = self.db.get_connection()
        try:
            conn.execute('UPDATE files SET heat_value = 9 WHERE id = ?', (hot,))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self._ids(min_size_bytes=MB, min_heat=5), [hot])

    def test_random_order_without_seed_still_respects_size_filter(self):
        """order='random' 的「每模特最多 2 张」捷径跑的是不带 WHERE 的裸 JOIN，
        大小筛选必须让它失效，否则随机模式下筛选会被整段绕过。"""
        small = self._add('small.jpg', 100 * KB)
        self._add('big.mp4', 900 * MB)
        rows = self.db.query_files_with_filters(limit=100, order='random', max_size_bytes=MB)
        self.assertEqual([r['id'] for r in rows], [small])

    def test_random_order_with_seed_respects_size_filter(self):
        small = self._add('small.jpg', 100 * KB)
        self._add('big.mp4', 900 * MB)
        rows = self.db.query_files_with_filters(limit=100, order='random', seed=12345, max_size_bytes=MB)
        self.assertEqual([r['id'] for r in rows], [small])

    def test_cursor_pagination_respects_size_filter(self):
        expected = []
        for i in range(6):
            expected.append(self._add(f'clip{i}.mp4', (10 + i) * MB))
        self._add('too-small.jpg', 100 * KB)

        seen = []
        cursor = None
        while True:
            rows = self.db.query_files_with_filters(
                limit=2, order='duration', cursor=cursor, min_size_bytes=5 * MB,
            )
            if not rows:
                break
            seen.extend(r['id'] for r in rows)
            last = rows[-1]
            cursor = f"{int(last['duration_ms'] or 0)}|{last['created_at']}|{last['id']}"
        self.assertEqual(sorted(seen), sorted(expected))

    def test_rank_respects_size_filter(self):
        small = self._add('small.jpg', 100 * KB)
        mid = self._add('mid.jpg', 5 * MB)
        big = self._add('big.mp4', 900 * MB)
        # recent 降序：插入顺序决定 created_at，rank 只验证"是否在结果集中"
        self.assertIsNotNone(self.db.get_file_rank(big, order='recent', min_size_bytes=MB))
        self.assertIsNotNone(self.db.get_file_rank(mid, order='recent', min_size_bytes=MB))
        # small 被大小筛选排除 → 不属于当前筛选结果集
        self.assertIsNone(self.db.get_file_rank(small, order='recent', min_size_bytes=MB))
        # 大小未知的记录同样不在"有上限"的结果集里
        unknown = self._add('mystery.jpg')
        self.assertIsNone(self.db.get_file_rank(unknown, order='recent', max_size_bytes=GB))


class SizeFilterApiTestCase(unittest.TestCase):
    """/api/media 与 /api/media/{id}/position 的大小参数必须真正生效。"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, 'size_api.db'),
            # 关掉启动兜底的后台标签计数重算：它会另开连接写 app_settings，
            # 临时目录清理时偶尔还占着文件（Windows: WinError 32）。
            background_count_repair=False,
        )
        self.original_db = server.db
        server.db = self.db
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f'/api/password/validate?code={code}')
        self.unknown = self._add('mystery.jpg', None)
        self.small = self._add('small.jpg', 100 * KB)
        self.big = self._add('big.mp4', 900 * MB)

    def tearDown(self):
        server.db = self.original_db
        self.temp_dir.cleanup()

    def _add(self, name, size):
        return self.db.add_file(
            file_path=os.path.join(self.temp_dir.name, name),
            file_name=name,
            file_size=size,
        )

    def _media_ids(self, **params):
        response = self.client.get('/api/media', params={'page_size': 50, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return sorted(item['id'] for item in response.json()['items'])

    def test_api_filters_by_size_range(self):
        self.assertEqual(self._media_ids(min_size_bytes=MB), [self.big])
        self.assertEqual(self._media_ids(max_size_bytes=MB), [self.small])
        self.assertEqual(
            self._media_ids(min_size_bytes=1, max_size_bytes=MB), [self.small],
        )

    def test_api_excludes_unknown_size_media_for_max_bound(self):
        self.assertNotIn(self.unknown, self._media_ids(max_size_bytes=GB))

    def test_api_size_filter_survives_random_page1_cache(self):
        unfiltered = self._media_ids(order='random', seed=97531)
        filtered = self._media_ids(order='random', seed=97531, min_size_bytes=MB)
        self.assertEqual(filtered, [self.big])
        self.assertNotEqual(unfiltered, filtered)

    def test_api_size_filter_changes_true_random_cache_key(self):
        # 真随机缓存按筛选条件分桶；大小筛选不进 key 的话，
        # 「≤1MB」与「≥1GB」会共用同一个黑名单，互相把对方的结果吃掉。
        base = dict(model_ids=[], tag_ids=[], exclude_tag_ids=[], strict=True,
                    min_heat=None, max_heat=None, min_duration_ms=None, max_duration_ms=None,
                    name=None, media_kind=None)
        key_small = server._build_true_random_cache_key(min_size_bytes=None, max_size_bytes=MB, **base)
        key_big = server._build_true_random_cache_key(min_size_bytes=GB, max_size_bytes=None, **base)
        self.assertNotEqual(key_small, key_big)

    def test_position_endpoint_respects_size_filter(self):
        params = {'order': 'recent', 'min_size_bytes': MB, 'page_size': 1}
        hit = self.client.get(f'/api/media/{self.big}/position', params=params)
        self.assertEqual(hit.status_code, 200)
        self.assertEqual(hit.json()['page'], 1)
        missed = self.client.get(f'/api/media/{self.small}/position', params=params)
        self.assertEqual(missed.status_code, 404)


if __name__ == '__main__':
    unittest.main()
