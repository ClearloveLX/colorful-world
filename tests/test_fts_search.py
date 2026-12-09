"""文件名全文检索（FTS5 + trigram）的回归测试。

搜索从 `LIKE '%子串%'`（B-tree 索引无效、每次全表读 20 万行文件名）换成
FTS5 trigram 索引后快了约 400 倍（tmpfs 纯 CPU：0.080s → 0.0002s）。
换掉索引就必须证明三件事，缺一不可：

1. **等价**：FTS 路径与 LIKE 路径对同一批查询返回同一批 id；
2. **不漂移**：任何写入方（含 main.py 里的裸 SQL）之后索引都要跟上 —— 这正是
   选择"外部内容表 + 触发器"而不是"在十几个 Python 写路径里手工同步"的原因；
3. **可退回**：不支持 FTS5 的 sqlite3 上，搜索必须仍然可用（走 LIKE）。
"""
import os
import sqlite3
import tempfile
import unittest

import backend.data.database as D
from backend.data.database import Database, fts_search_available


@unittest.skipUnless(fts_search_available(), '当前 sqlite3 不支持 FTS5/trigram')
class FtsSearchTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, 'fts.db')
        self.db = Database(db_path=self.db_path, background_count_repair=False)
        # 覆盖：中文、大小写、无 original_file_name 时回退到 file_name
        self.names = {
            'azami_001.jpg': self.db.add_file('/src/a1.jpg', file_name='azami_001.jpg'),
            'Azami_Portrait.PNG': self.db.add_file('/src/a2.jpg', file_name='Azami_Portrait.PNG'),
            '婚纱-01.mp4': self.db.add_file('/src/b1.mp4', file_name='婚纱-01.mp4'),
            '自拍 003.jpeg': self.db.add_file('/src/b2.jpeg', file_name='自拍 003.jpeg'),
            'IMG_20240101.jpg': self.db.add_file('/src/c1.jpg', file_name='IMG_20240101.jpg'),
        }
        for display, fid in self.names.items():
            self.db.update_original_file_name(fid, display)
        # 没有 original_file_name 的一条：只能靠 file_name 命中
        self.fallback_id = self.db.add_file('/src/d1.jpg', file_name='onlyhashname.jpg')

    def tearDown(self):
        self.temp_dir.cleanup()

    # ── helpers ────────────────────────────────────────────────────────────
    def _search(self, term, use_index):
        original = self.db._search_index_ready
        try:
            self.db._search_index_ready = use_index
            rows = self.db.query_files_with_filters(offset=0, limit=100, order='recent', name=term)
        finally:
            self.db._search_index_ready = original
        return sorted(r['id'] for r in rows)

    def _assert_paths_agree(self, term):
        indexed = self._search(term, True)
        like = self._search(term, False)
        self.assertEqual(indexed, like, f'FTS 与 LIKE 结果不一致: {term!r}')
        return indexed

    # ── 1. 等价 ────────────────────────────────────────────────────────────
    def test_fts_and_like_agree_across_patterns(self):
        for term in ('azami', 'AZAMI', 'Azami', '婚纱', '自拍', 'IMG', 'img',
                     '20240101', '_001', 'onlyhash', 'jpg', '不存在的名字'):
            self._assert_paths_agree(term)

    def test_indexes_are_actually_used(self):
        """等价测试在"永远走 LIKE"时也会通过，所以单独确认索引真的建起来了。"""
        self.assertTrue(self.db._search_index_ready)
        # 不能写成 self.db.get_connection().execute(...)：游标持有连接引用形成引用环，
        # refcount 回收不及时，连接会一直占住 fts.db，tearDown 的 cleanup() 就 WinError 32。
        conn = self.db.get_connection()
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
        finally:
            conn.close()
        self.assertIn('files_fts', tables)
        for trig in ('files_fts_ai', 'files_fts_ad', 'files_fts_au'):
            self.assertIn(trig, tables, f'缺少同步触发器 {trig}')

    def test_short_queries_stay_on_the_like_path(self):
        """trigram 按 3 字符切分，1~2 字符用不了索引、实测比 LIKE 还慢，必须留在 LIKE。"""
        for term, expect_fts in (('a', False), ('az', False), ('自', False), ('自拍', False),
                                 ('aza', True), ('azami', True), ('自拍 0', True)):
            sql, _ = self.db._build_file_filter_clauses(name=term)
            used_fts = any('files_fts' in c for c in sql)
            self.assertEqual(used_fts, expect_fts, f'{term!r} 走错了路径')
        # 短查询的结果必须仍然正确
        self.assertEqual(self._search('自拍', True), self._search('自拍', False))

    def test_substring_and_case_insensitivity(self):
        hit = self._assert_paths_agree('zami')
        self.assertIn(self.names['azami_001.jpg'], hit)
        self.assertIn(self.names['Azami_Portrait.PNG'], hit)
        self.assertEqual(self._assert_paths_agree('azami'), self._assert_paths_agree('AZAMI'))

    def test_falls_back_to_file_name_when_original_missing(self):
        self.assertIn(self.fallback_id, self._assert_paths_agree('onlyhash'))

    def test_never_matches_file_path_segments(self):
        """搜索只能命中文件名，绝不能命中 data/good/<模特>/001/... 目录段。"""
        fid = self.db.add_file('/src/good/MODELID/001/xyz.jpg', file_name='xyz.jpg')
        self.db.update_original_file_name(fid, 'xyz.jpg')
        self.assertNotIn(fid, self._assert_paths_agree('MODELID'))
        self.assertNotIn(fid, self._assert_paths_agree('001'))

    # ── 2. 不漂移（触发器）─────────────────────────────────────────────────
    def test_index_follows_insert(self):
        fid = self.db.add_file('/src/new.jpg', file_name='brand_new_file.jpg')
        self.db.update_original_file_name(fid, 'brand_new_file.jpg')
        self.assertIn(fid, self._assert_paths_agree('brand_new'))

    def test_index_follows_rename(self):
        fid = self.names['azami_001.jpg']
        self.db.update_original_file_name(fid, 'renamed_completely.jpg')
        self.assertIn(fid, self._assert_paths_agree('renamed_completely'))
        self.assertNotIn(fid, self._assert_paths_agree('azami_001'),
                         '改名后旧名字不应再命中')

    def test_index_follows_delete(self):
        fid = self.names['婚纱-01.mp4']
        self.assertIn(fid, self._assert_paths_agree('婚纱'))
        self.db.delete_file(fid)
        self.assertNotIn(fid, self._assert_paths_agree('婚纱'))

    def test_index_follows_raw_sql_writers(self):
        """触发器存在的意义：main.py 等地方用裸 SQL 写 files 时索引也不会漂移。"""
        conn = self.db.get_connection()
        try:
            conn.execute(
                "INSERT INTO files (id, file_path, file_name, original_file_name, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ('rawsqlid', '/src/raw.jpg', 'raw.jpg', 'raw_sql_written.jpg',
                 '2026-01-01T00:00:00', '2026-01-01T00:00:00'),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertIn('rawsqlid', self._assert_paths_agree('raw_sql_written'))
        # 裸 SQL 改名同样要跟上
        conn = self.db.get_connection()
        try:
            conn.execute("UPDATE files SET original_file_name = ? WHERE id = ?",
                         ('raw_renamed.jpg', 'rawsqlid'))
            conn.commit()
        finally:
            conn.close()
        self.assertIn('rawsqlid', self._assert_paths_agree('raw_renamed'))
        self.assertNotIn('rawsqlid', self._assert_paths_agree('raw_sql_written'))

    def test_rebuild_repairs_a_dropped_index(self):
        """索引被外部破坏（例如整表被删）后，重开应能自愈。

        不能对外部内容表用 'delete-all'（那是 contentless 表专用的），
        所以直接 DROP 掉整个 FTS 表来模拟真实损坏。
        """
        conn = self.db.get_connection()
        try:
            conn.execute('DROP TABLE files_fts')
            conn.commit()
        finally:
            conn.close()

        db2 = Database(db_path=self.db_path, background_count_repair=False)
        self.assertTrue(db2._search_index_ready)
        # 只断言 count 是不够的：外部内容表的 count 数的是内容表，索引为空时它照样是 6。
        # 唯一有意义的断言是"重建后真的搜得到"。
        hits = [r['id'] for r in db2.query_files_with_filters(
            offset=0, limit=10, order='recent', name='azami')]
        self.assertIn(self.names['azami_001.jpg'], hits)

    def test_explicit_rebuild_keeps_results(self):
        """深修复入口：重建后搜索结果不变。"""
        before = self._search('azami', True)
        self.assertTrue(self.db.rebuild_search_index())
        self.assertEqual(self._search('azami', True), before)

    # ── 3. 可退回 ──────────────────────────────────────────────────────────
    def test_like_path_works_when_index_unavailable(self):
        original = self.db._search_index_ready
        try:
            self.db._search_index_ready = False
            self.assertIn(self.names['婚纱-01.mp4'], self._search('婚纱', False))
            self.assertNotIn(self.names['婚纱-01.mp4'], self._search('azami', False))
        finally:
            self.db._search_index_ready = original

    def test_database_without_fts_still_initialises(self):
        """模拟 sqlite3 不支持 FTS5：不加列、不建表，但库必须能正常建起来并搜索。"""
        original = D._FTS_AVAILABLE_CACHE
        try:
            D._FTS_AVAILABLE_CACHE = False
            path = os.path.join(self.temp_dir.name, 'nofts.db')
            db = Database(db_path=path, background_count_repair=False)
            self.assertFalse(db._search_index_ready)
            cols = None
            conn = db.get_connection()
            try:
                cols = [r[1] for r in conn.execute('PRAGMA table_xinfo(files)')]
            finally:
                conn.close()
            self.assertNotIn('search_name', cols, '不支持 FTS 时不应加生成列')
            fid = db.add_file('/src/x.jpg', file_name='plain_search_target.jpg')
            db.update_original_file_name(fid, 'plain_search_target.jpg')
            hits = [r['id'] for r in db.query_files_with_filters(
                offset=0, limit=10, order='recent', name='search_target')]
            self.assertIn(fid, hits)
        finally:
            D._FTS_AVAILABLE_CACHE = original

    def test_reopening_is_idempotent(self):
        """重开不能重复 ALTER 生成列（table_info 不返回生成列，必须用 table_xinfo）。"""
        for _ in range(3):
            db = Database(db_path=self.db_path, background_count_repair=False)
            self.assertTrue(db._search_index_ready)
        self.assertIn(self.names['azami_001.jpg'], self._search('azami', True))


if __name__ == '__main__':
    unittest.main()
