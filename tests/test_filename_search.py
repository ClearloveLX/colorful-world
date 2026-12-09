import os
import tempfile
import unittest

from backend.data.database import Database


class FilenameSearchTestCase(unittest.TestCase):
    """搜索必须只按「文件名」匹配，且大小写不敏感。

    背景：此前 `name` 会同时匹配 file_name + original_file_name + file_path。
    file_name 是入库时生成的 UUID 哈希名（实测 20 万条无一例外），永远不可能命中；
    file_path 含 data/good/<模特ID>/001 目录段，搜 "001" 会把整个子目录全捞出来。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test_search.db")
        self.db = Database(db_path=self.db_path, background_count_repair=False)
        self._seq = 0

    def tearDown(self):
        # Database 每次 get_connection() 都是短连接并自行关闭，这里只需清目录
        self.temp_dir.cleanup()

    def _add(self, file_path, file_name=None, original_file_name=None):
        self._seq += 1
        fid = self.db.add_file(file_path, file_name=file_name)
        if original_file_name is not None:
            # add_file 会把传入的 file_name 也写进 original_file_name，
            # 这里直接改库来构造"哈希名 + 可读原名"的真实形态
            # get_connection() 返回的裸连接必须自己关：泄漏的连接会让 Windows
            # 占住临时库文件，tearDown 的 cleanup() 直接 WinError 32。
            conn = self.db.get_connection()
            try:
                conn.execute("UPDATE files SET original_file_name = ? WHERE id = ?", (original_file_name, fid))
                conn.commit()
            finally:
                conn.close()
        return fid

    def _names(self, term):
        rows = self.db.query_files_with_filters(name=term, limit=100, order="recent")
        return sorted(r["id"] for r in rows)

    def test_matches_original_filename_only(self):
        a = self._add("data/good/m1/001/aaaa.jpg", file_name="aaaa.jpg", original_file_name="azami-fgo-01.jpg")
        b = self._add("data/good/m1/001/bbbb.jpg", file_name="bbbb.jpg", original_file_name="unrelated-02.jpg")
        self.assertEqual(self._names("azami"), [a])
        self.assertNotIn(b, self._names("azami"))

    def test_ignores_directory_segments_in_path(self):
        # "001" 只出现在目录里 → 不应命中（这正是旧实现最容易被吐槽的行为）
        a = self._add("data/good/m1/001/aaaa.jpg", file_name="aaaa.jpg", original_file_name="plain-name.jpg")
        b = self._add("data/good/m1/002/bbbb.jpg", file_name="bbbb.jpg", original_file_name="shot-001.jpg")
        self.assertEqual(self._names("001"), [b])
        self.assertNotIn(a, self._names("001"))

    def test_never_matches_the_stored_hash_name(self):
        a = self._add("data/good/m1/001/dead00beef.jpg", file_name="dead00beef.jpg",
                      original_file_name="hello-world.jpg")
        # 用哈希名去搜不该命中（除非它恰好是文件名的一部分）
        self.assertEqual(self._names("dead00beef"), [])
        self.assertEqual(self._names("hello"), [a])

    def test_is_case_insensitive_and_substring(self):
        a = self._add("data/good/m1/001/x.jpg", file_name="x.jpg", original_file_name="Azami-FGO_YuMeiRen.jpg")
        for term in ("azami", "AZAMI", "fgo", "yumeiren".upper(), "mei"):
            self.assertEqual(self._names(term), [a], f"term={term}")

    def test_matches_unicode_names(self):
        a = self._add("data/good/m1/001/y.jpg", file_name="y.jpg", original_file_name="小月儿-写真-01.jpg")
        self.assertEqual(self._names("小月儿"), [a])
        self.assertEqual(self._names("写真"), [a])
        self.assertEqual(self._names("不存在"), [])

    def test_surrounding_whitespace_is_ignored(self):
        a = self._add("data/good/m1/001/z.jpg", file_name="z.jpg", original_file_name="trimmed-name.jpg")
        self.assertEqual(self._names("  trimmed  "), [a])

    def test_falls_back_to_file_name_when_original_is_missing(self):
        a = self._add("data/good/m1/001/legacy.jpg", file_name="legacy.jpg")
        conn = self.db.get_connection()
        try:
            conn.execute("UPDATE files SET original_file_name = NULL WHERE id = ?", (a,))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self._names("legacy"), [a])

    def test_empty_name_returns_everything(self):
        a = self._add("data/good/m1/001/a.jpg", file_name="a.jpg", original_file_name="alpha.jpg")
        b = self._add("data/good/m1/001/b.jpg", file_name="b.jpg", original_file_name="beta.jpg")
        self.assertEqual(self._names(""), sorted([a, b]))
        self.assertEqual(self._names("   "), sorted([a, b]))

    def test_combines_with_media_kind_filter(self):
        a = self._add("data/good/m1/001/a.jpg", file_name="a.jpg", original_file_name="shared-name.jpg")
        b = self._add("data/good/m1/001/b.mp4", file_name="b.mp4", original_file_name="shared-name.mp4")
        rows = self.db.query_files_with_filters(name="shared-name", media_kind="video", limit=100)
        self.assertEqual([r["id"] for r in rows], [b])
        rows = self.db.query_files_with_filters(name="shared-name", media_kind="image", limit=100)
        self.assertEqual([r["id"] for r in rows], [a])


if __name__ == "__main__":
    unittest.main()
