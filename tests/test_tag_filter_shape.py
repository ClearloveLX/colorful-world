"""标签筛选的两种查询形状必须等价。

背景：`_build_file_filter_clauses` 对标签筛选有两种形状——
  - 逐行相关 EXISTS（旧）：成本与标签选择性无关，始终全表扫 20 万行；
  - 从标签侧驱动 `f.id IN (SELECT ...)`（新）：成本与命中数成正比。
实测交叉点约 6~7 万命中，因此按 `tags.file_count` 估出的上界在
`TAG_DRIVE_FROM_TAG_MAX_FILES` 以内时走新形状。

这里锁死两件事，缺一不可：
1. **等价**：两种形状在 strict/loose × 单/多标签 × 带/不带模特筛选 × 带/不带排除标签
   的矩阵下必须返回同一批 id（含"通过模特继承"的标签语义）；
2. **真的会切换**：否则等价测试在"永远走旧形状"时也会通过，性能优化等于没做。
"""
import os
import tempfile
import unittest

import backend.data.database as D
from backend.data.database import Database


class TagFilterShapeTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, 'tagshape.db'),
            background_count_repair=False,
        )
        # 两个模特，标签 A 由 M1 继承、标签 B 由 M2 继承
        self.m1 = self.db.add_model('模特1')
        self.m2 = self.db.add_model('模特2')
        self.tag_a = self.db.add_tag('标签A')
        self.tag_b = self.db.add_tag('标签B')
        self.tag_c = self.db.add_tag('标签C')

        self.f = {}
        for name in ('f1', 'f2', 'f3', 'f4', 'f5', 'f6'):
            self.f[name] = self.db.add_file(f'/src/{name}.jpg', file_name=f'{name}.jpg', file_size=10)

        # 数据布局（刻意让"直标"和"继承"分开，避免互相污染）：
        #   f1 -> M1 + 直标A            命中 A（直标）
        #   f2 -> M2 + 直标B            命中 B（直标），不含 A
        #   f3 -> M1                    命中 A（继承）
        #   f4 -> 无模特 + 直标A、直标B   命中 A 和 B
        #   f5 -> 无模特                无任何标签
        #   f6 -> M2                    命中 B（继承）
        self.db.set_file_models(self.f['f1'], [self.m1])
        self.db.set_file_models(self.f['f2'], [self.m2])
        self.db.set_file_models(self.f['f3'], [self.m1])
        self.db.set_file_models(self.f['f6'], [self.m2])

        self.db.add_file_tag(self.f['f1'], self.tag_a)
        self.db.add_file_tag(self.f['f2'], self.tag_b)
        self.db.add_file_tag(self.f['f4'], self.tag_a)
        self.db.add_file_tag(self.f['f4'], self.tag_b)
        self.db.add_model_tag(self.m1, self.tag_a)
        self.db.add_model_tag(self.m2, self.tag_b)

        # 以权威口径重算一次计数，保证 _tag_match_upper_bound 拿到正确的 file_count
        self.db.recalc_tag_file_counts()

    def tearDown(self):
        self.temp_dir.cleanup()

    # ── helpers ────────────────────────────────────────────────────────────
    def _ids(self, **kw):
        rows = self.db.query_files_with_filters(offset=0, limit=100, order='recent', **kw)
        return sorted(r['id'] for r in rows)

    def _both_shapes(self, **kw):
        original = D.TAG_DRIVE_FROM_TAG_MAX_FILES
        try:
            D.TAG_DRIVE_FROM_TAG_MAX_FILES = 0          # 强制旧形状
            old = self._ids(**kw)
            D.TAG_DRIVE_FROM_TAG_MAX_FILES = 10 ** 9    # 强制新形状
            new = self._ids(**kw)
        finally:
            D.TAG_DRIVE_FROM_TAG_MAX_FILES = original
        return old, new

    def _assert_shapes_agree(self, **kw):
        old, new = self._both_shapes(**kw)
        self.assertEqual(old, new, f'两种形状结果不一致: {kw}')
        return old

    # ── 语义 ───────────────────────────────────────────────────────────────
    def test_direct_and_inherited_tags_are_both_matched(self):
        got = set(self._assert_shapes_agree(tag_ids=[self.tag_a]))
        # f1 直标、f4 直标、f3 通过 M1 继承
        self.assertEqual(got, {self.f['f1'], self.f['f3'], self.f['f4']})

    def test_strict_requires_every_tag(self):
        got = set(self._assert_shapes_agree(tag_ids=[self.tag_a, self.tag_b], strict=True))
        self.assertEqual(got, {self.f['f4']})

    def test_loose_matches_any_tag(self):
        got = set(self._assert_shapes_agree(tag_ids=[self.tag_a, self.tag_b], strict=False))
        # f1/f3 命中 A，f2/f6 命中 B，f4 两个都命中；f5 无标签
        self.assertEqual(got, {self.f['f1'], self.f['f2'], self.f['f3'], self.f['f4'], self.f['f6']})

    def test_excluded_tags_cover_inherited_ones(self):
        got = set(self._assert_shapes_agree(tag_ids=[self.tag_a], exclude_tag_ids=[self.tag_b]))
        # f4 同时直标 A 和 B -> 被排除；剩下 f1（直标A）、f3（继承A）
        self.assertEqual(got, {self.f['f1'], self.f['f3']})

    def test_model_filter_combined_with_tag(self):
        got = set(self._assert_shapes_agree(model_ids=[self.m2], tag_ids=[self.tag_b]))
        # M2 名下：f2（直标B）、f6（继承B）
        self.assertEqual(got, {self.f['f2'], self.f['f6']})

    def test_tag_that_matches_nothing(self):
        self.assertEqual(self._assert_shapes_agree(tag_ids=[self.tag_c]), [])

    def test_unknown_tag_id_is_handled(self):
        self.assertEqual(self._assert_shapes_agree(tag_ids=['no-such-tag']), [])

    # ── 切换与估算 ─────────────────────────────────────────────────────────
    def test_small_estimate_actually_switches_shape(self):
        """等价测试在"永远走旧形状"时也会通过，所以这里直接检查生成的 SQL。"""
        cursor = self.db.get_connection().cursor()
        try:
            estimate = self.db._tag_match_upper_bound(cursor, [self.tag_a], True)
            self.assertIsNotNone(estimate)
            new_sql, new_params = self.db._build_file_filter_clauses(
                tag_ids=[self.tag_a], strict=True, tag_estimate=estimate)
            old_sql, old_params = self.db._build_file_filter_clauses(
                tag_ids=[self.tag_a], strict=True, tag_estimate=None)
        finally:
            cursor.connection.close()

        self.assertTrue(any('f.id IN' in c for c in new_sql), '小集合必须走从标签侧驱动')
        self.assertFalse(any('f.id IN' in c for c in old_sql), '无估算时必须保持旧形状')
        self.assertEqual(len(new_params), len(old_params) + 1, 'strict 新形状多一个 HAVING 计数参数')
        self.assertIn(len([self.tag_a]), new_params)

    def test_large_estimate_falls_back_to_old_shape(self):
        sql, _ = self.db._build_file_filter_clauses(
            tag_ids=[self.tag_a], strict=True, tag_estimate=10 ** 9)
        self.assertFalse(any('f.id IN' in c for c in sql), '超过阈值必须退回旧形状')

    def test_estimate_is_upper_bound(self):
        cursor = self.db.get_connection().cursor()
        try:
            # 标签A 命中 f1/f3/f4 = 3；标签B 命中 f2/f4/f6 = 3
            self.assertEqual(self.db._tag_match_upper_bound(cursor, [self.tag_a], True), 3)
            self.assertEqual(self.db._tag_match_upper_bound(cursor, [self.tag_a], False), 3)
            self.assertEqual(self.db._tag_match_upper_bound(cursor, [self.tag_a, self.tag_b], True), 3)
            self.assertEqual(self.db._tag_match_upper_bound(cursor, [self.tag_a, self.tag_b], False), 6)
            # 有不认识的标签 -> None（保守回退）
            self.assertIsNone(self.db._tag_match_upper_bound(cursor, [self.tag_a, 'nope'], True))
            self.assertIsNone(self.db._tag_match_upper_bound(cursor, [], True))
        finally:
            cursor.connection.close()

    def test_exclude_only_does_not_use_tag_drive(self):
        """只排除、不包含标签时没有驱动键，必须保持原样。"""
        sql, _ = self.db._build_file_filter_clauses(
            exclude_tag_ids=[self.tag_a], tag_estimate=1)
        self.assertFalse(any('f.id IN' in c for c in sql))


if __name__ == '__main__':
    unittest.main()
