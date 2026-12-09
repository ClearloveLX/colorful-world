"""simple_server 安全加固回归测试：黑名单后缀与回环绑定。"""
import os
import tempfile
import unittest

from backend.simple_server import _is_blacklisted, filter_media_items


def _item(file_id, original_name, file_name='uuidhash', path='data/good/m1/001/x.jpg',
          heat=0, model_ids=(), tag_ids=(), duration_ms=None, file_size=None):
    return {
        'file': {
            'id': file_id,
            'original_file_name': original_name,
            'file_name': file_name,
            'file_path': path,
            'heat_value': heat,
            'duration_ms': duration_ms,
            'file_size': file_size,
        },
        'models': [{'id': m, 'name': m} for m in model_ids],
        'tags': [{'id': t, 'name': t} for t in tag_ids],
    }


class SimpleServerNameFilterTestCase(unittest.TestCase):
    """name 筛选必须只匹配文件名 —— 与 database._build_file_filter_clauses 同一语义。

    历史回归：这里曾经同时匹配 file_path，于是搜 "001" 会命中
    `data/good/<模特ID>/001/...` 目录下的**全部**文件（实测 19543 个无关文件）。
    """

    def setUp(self):
        self.items = [
            _item('1', 'azami_001.jpg', path='data/good/m1/001/a.jpg'),
            _item('2', '完全无关.png', path='data/good/m1/001/b.png'),
            _item('3', '婚纱-01.mp4', path='data/good/m2/002/c.mp4'),
            _item('4', None, file_name='deadbeefcafe', path='data/good/m1/001/d.jpg'),
        ]

    def _ids(self, **kw):
        return [i['file']['id'] for i in filter_media_items(self.items, **kw)]

    def test_matches_filename_case_insensitively(self):
        self.assertEqual(self._ids(name_q='AZAMI'), ['1'])

    def test_matches_unicode_filename(self):
        self.assertEqual(self._ids(name_q='婚纱'), ['3'])

    def test_does_not_match_directory_segments(self):
        """搜 001 只能命中文件名里含 001 的，不能命中目录段。"""
        self.assertEqual(self._ids(name_q='001'), ['1'])

    def test_does_not_match_uuid_hash_name_when_original_present(self):
        # 'uuidhash' 是 '1' 的 file_name（入库时生成的哈希名）。卡片/灯箱显示的是
        # original_file_name，所以拿哈希名去搜必须搜不到 —— 否则搜索与显示不一致。
        self.assertEqual(self._ids(name_q='uuidhash'), [])

    def test_falls_back_to_file_name_when_original_missing(self):
        self.assertEqual(self._ids(name_q='deadbeef'), ['4'])

    def test_empty_name_returns_everything(self):
        self.assertEqual(len(self._ids(name_q='')), 4)
        self.assertEqual(len(filter_media_items(self.items)), 4)

    def test_heat_and_relation_filters_still_work(self):
        items = [
            _item('1', 'a.jpg', heat=5, model_ids=('m1',), tag_ids=('t1',)),
            _item('2', 'b.jpg', heat=50, model_ids=('m2',), tag_ids=('t2',)),
        ]
        self.assertEqual([i['file']['id'] for i in filter_media_items(items, min_heat=10)], ['2'])
        self.assertEqual([i['file']['id'] for i in filter_media_items(items, max_heat=10)], ['1'])
        self.assertEqual([i['file']['id'] for i in filter_media_items(items, model_ids=['m1'])], ['1'])
        self.assertEqual([i['file']['id'] for i in filter_media_items(items, tag_ids=['t2'])], ['2'])


class SimpleServerDurationFilterTestCase(unittest.TestCase):
    """simple_server 的时长筛选必须与 database._build_file_filter_clauses 同语义。

    这里同样不能漏掉「无时长的媒体不参与时长筛选」：否则只填上限时，
    图片（duration_ms=None）会被放行，与主服务的 SQL 结果不一致。
    """

    def setUp(self):
        self.items = [
            _item('1', 'photo.jpg'),                       # 无时长
            _item('2', 'short.mp4', duration_ms=5_000),
            _item('3', 'mid.mp4', duration_ms=30_000),
            _item('4', 'long.mp4', duration_ms=120_000),
        ]

    def _ids(self, **kw):
        return [i['file']['id'] for i in filter_media_items(self.items, **kw)]

    def test_min_bound(self):
        self.assertEqual(self._ids(min_duration_ms=30_000), ['3', '4'])

    def test_max_bound_excludes_untimed_media(self):
        self.assertEqual(self._ids(max_duration_ms=30_000), ['2', '3'])

    def test_range_bounds_are_inclusive(self):
        self.assertEqual(self._ids(min_duration_ms=5_000, max_duration_ms=30_000), ['2', '3'])

    def test_no_bound_returns_everything_including_untimed(self):
        self.assertEqual(self._ids(), ['1', '2', '3', '4'])


class SimpleServerSizeFilterTestCase(unittest.TestCase):
    """simple_server 的大小筛选必须与 database._build_file_filter_clauses 同语义。

    同样不能漏掉「大小未知的媒体不参与大小筛选」：否则只填上限时，
    file_size=None 的记录会被放行，与主服务的 SQL 结果不一致。
    """

    def setUp(self):
        self.items = [
            _item('1', 'mystery.jpg'),                            # 大小未知
            _item('2', 'small.jpg', file_size=100 * 1024),
            _item('3', 'mid.jpg', file_size=5 * 1024 * 1024),
            _item('4', 'big.mp4', file_size=900 * 1024 * 1024),
        ]

    def _ids(self, **kw):
        return [i['file']['id'] for i in filter_media_items(self.items, **kw)]

    def test_min_bound(self):
        self.assertEqual(self._ids(min_size_bytes=1024 * 1024), ['3', '4'])

    def test_max_bound_excludes_unknown_size_media(self):
        self.assertEqual(self._ids(max_size_bytes=1024 * 1024), ['2'])

    def test_range_bounds_are_inclusive(self):
        self.assertEqual(
            self._ids(min_size_bytes=100 * 1024, max_size_bytes=5 * 1024 * 1024), ['2', '3'],
        )

    def test_no_bound_returns_everything_including_unknown(self):
        self.assertEqual(self._ids(), ['1', '2', '3', '4'])

    def test_zero_min_excludes_only_unknown(self):
        self.assertEqual(self._ids(min_size_bytes=0), ['2', '3', '4'])


class SimpleServerBlacklistTestCase(unittest.TestCase):
    def test_blacklists_database_and_backup_files(self):
        for name in ("image_classifier.db", "image_classifier.sqlite", "backup.sqlite3",
                     "image_classifier.db-wal", "image_classifier.db-shm", "archive.bak",
                     "DATA/IMAGES.DB"):
            self.assertTrue(_is_blacklisted(name), f"{name} 应被黑名单拦截")

    def test_allows_media_files(self):
        for name in ("sample.jpg", "video.mp4", "audio.mp3", "sub/dir/photo.PNG", "x.webm"):
            self.assertFalse(_is_blacklisted(name), f"{name} 不应被拦截")

    def test_blacklist_is_case_insensitive(self):
        self.assertTrue(_is_blacklisted("IMAGE_CLASSIFIER.DB"))
        self.assertFalse(_is_blacklisted("photo.DB.JPG"))  # 仅后缀结尾，非子串


if __name__ == "__main__":
    unittest.main()
