"""时长范围筛选（min_duration_ms / max_duration_ms）的回归测试。

重点锁死「只填上限时，没有时长信息的媒体不得混进结果」：
files.duration_ms 对图片 / 未探测到时长的文件是 NULL。如果直接用
`COALESCE(duration_ms, 0) <= ?`，图片会被当作 0ms 全部放行，
用户按「时长 ≤ 30 秒」筛出来的会是一片图片 —— 这正是要防的回归。
"""
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import backend.server as server
from backend.data.database import Database


class DurationFilterTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, 'duration.db'),
            background_count_repair=False,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def _add(self, name, duration_ms=None):
        fid = self.db.add_file(f'/src/{name}', file_name=name)
        if duration_ms is not None:
            # get_connection() 的裸连接必须自己关，否则 Windows 会占住临时库文件
            conn = self.db.get_connection()
            try:
                conn.execute('UPDATE files SET duration_ms = ? WHERE id = ?', (duration_ms, fid))
                conn.commit()
            finally:
                conn.close()
        return fid

    def _ids(self, **kw):
        rows = self.db.query_files_with_filters(limit=100, order='recent', **kw)
        return sorted(r['id'] for r in rows)

    def test_no_duration_filter_returns_everything(self):
        ids = [self._add('a.jpg'), self._add('b.mp4', 10_000)]
        self.assertEqual(self._ids(), sorted(ids))

    def test_min_only_excludes_shorter_clips(self):
        short = self._add('short.mp4', 5_000)
        mid = self._add('mid.mp4', 30_000)
        long = self._add('long.mp4', 120_000)
        ids = self._ids(min_duration_ms=30_000)
        self.assertEqual(ids, sorted([mid, long]))
        self.assertNotIn(short, ids)

    def test_max_only_excludes_untimed_media(self):
        # 核心回归：图片（duration_ms = NULL）绝不能被"上限"放行
        image = self._add('photo.jpg')
        short = self._add('short.mp4', 5_000)
        long = self._add('long.mp4', 120_000)
        ids = self._ids(max_duration_ms=30_000)
        self.assertEqual(ids, [short])
        self.assertNotIn(image, ids)
        self.assertNotIn(long, ids)

    def test_both_bounds_are_inclusive(self):
        self._add('too-short.mp4', 1_000)
        b = self._add('b.mp4', 10_000)
        self._add('too-long.mp4', 60_000)
        self.assertEqual(self._ids(min_duration_ms=10_000, max_duration_ms=10_000), [b])

    def test_zero_min_keeps_zero_length_but_still_excludes_null(self):
        image = self._add('photo.jpg')
        zero = self._add('zero.mp4', 0)
        ids = self._ids(min_duration_ms=0)
        self.assertEqual(ids, [zero])
        self.assertNotIn(image, ids)

    def test_duration_filter_combines_with_media_kind(self):
        image = self._add('photo.jpg')
        video = self._add('clip.mp4', 20_000)
        self.assertEqual(self._ids(min_duration_ms=1_000, media_kind='video'), [video])
        self.assertEqual(self._ids(media_kind='image'), [image])

    def test_cursor_pagination_respects_duration_filter(self):
        expected = []
        for i in range(6):
            expected.append(self._add(f'clip{i}.mp4', 10_000 + i * 1_000))
        self._add('too-short.mp4', 500)

        seen = []
        cursor = None
        while True:
            rows = self.db.query_files_with_filters(
                limit=2, order='duration', cursor=cursor, min_duration_ms=5_000,
            )
            if not rows:
                break
            seen.extend(r['id'] for r in rows)
            last = rows[-1]
            cursor = f"{int(last['duration_ms'])}|{last['created_at']}|{last['id']}"
        self.assertEqual(sorted(seen), sorted(expected))

    def test_rank_respects_duration_filter(self):
        short = self._add('short.mp4', 1_000)
        mid = self._add('mid.mp4', 10_000)
        long = self._add('long.mp4', 60_000)
        # duration 降序：long(60s) → mid(10s) → short(1s)
        self.assertEqual(self.db.get_file_rank(long, order='duration', min_duration_ms=2_000), 0)
        self.assertEqual(self.db.get_file_rank(mid, order='duration', min_duration_ms=2_000), 1)
        # short 被时长筛选排除 → 不属于当前筛选结果集
        self.assertIsNone(self.db.get_file_rank(short, order='duration', min_duration_ms=2_000))

    def test_duration_filter_and_sort_together(self):
        self._add('a.mp4', 5_000)
        b = self._add('b.mp4', 15_000)
        c = self._add('c.mp4', 90_000)
        rows = self.db.query_files_with_filters(limit=100, order='duration', min_duration_ms=6_000)
        self.assertEqual([r['id'] for r in rows], [c, b])


class DurationFilterApiTestCase(unittest.TestCase):
    """/api/media 与 /api/media/{id}/position 的时长参数必须真正生效。

    额外锁死「随机首屏进程内缓存不能吞掉时长筛选」：`_RANDOM_PAGE1_CACHE`
    只缓存**无任何筛选**的随机第一页，漏加时长判断就会把全量结果当成筛选结果返回。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(db_path=os.path.join(self.temp_dir.name, 'duration_api.db'))
        self.original_db = server.db
        server.db = self.db
        self.client = TestClient(server.app)
        code = self.db.get_current_access_password()
        self.client.get(f'/api/password/validate?code={code}')
        self._seq = 0
        self.image = self._add('photo.jpg')
        self.short = self._add('short.mp4', 5_000)
        self.long = self._add('long.mp4', 120_000)

    def tearDown(self):
        server.db = self.original_db
        self.temp_dir.cleanup()

    def _add(self, name, duration_ms=None):
        self._seq += 1
        fid = self.db.add_file(
            file_path=os.path.join(self.temp_dir.name, name),
            file_name=name,
            file_size=100 + self._seq,
        )
        if duration_ms is not None:
            conn = self.db.get_connection()
            try:
                conn.execute('UPDATE files SET duration_ms = ? WHERE id = ?', (duration_ms, fid))
                conn.commit()
            finally:
                conn.close()
        return fid

    def _media_ids(self, **params):
        response = self.client.get('/api/media', params={'page_size': 50, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return sorted(item['id'] for item in response.json()['items'])

    def test_api_filters_by_duration_range(self):
        self.assertEqual(self._media_ids(min_duration_ms=60_000), [self.long])
        self.assertEqual(self._media_ids(max_duration_ms=60_000), [self.short])
        self.assertEqual(
            self._media_ids(min_duration_ms=1_000, max_duration_ms=60_000), [self.short],
        )

    def test_api_excludes_untimed_media_for_max_bound(self):
        self.assertNotIn(self.image, self._media_ids(max_duration_ms=600_000))

    def test_api_duration_filter_survives_random_page1_cache(self):
        unfiltered = self._media_ids(order='random', seed=12345)
        filtered = self._media_ids(order='random', seed=12345, min_duration_ms=60_000)
        self.assertEqual(filtered, [self.long])
        self.assertNotEqual(unfiltered, filtered)

    def test_position_endpoint_respects_duration_filter(self):
        params = {'order': 'duration', 'min_duration_ms': 60_000, 'page_size': 1}
        hit = self.client.get(f'/api/media/{self.long}/position', params=params)
        self.assertEqual(hit.status_code, 200)
        self.assertEqual(hit.json()['page'], 1)
        missed = self.client.get(f'/api/media/{self.short}/position', params=params)
        self.assertEqual(missed.status_code, 404)


if __name__ == '__main__':
    unittest.main()
