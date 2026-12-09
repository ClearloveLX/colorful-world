"""seed 洗牌分页的回归测试。

背景：`query_files_with_filters` 原来在 Python 里把所有匹配行的 id 拉出来、
逐行算 MD5 再整体 sort。带筛选时 server 的首屏缓存不生效，于是无限滚动的
**每一页**都要重排整个结果集。现在改成 SQL 侧确定性整数散列排序
（`SEEDED_SHUFFLE_KEY_SQL`）。这里锁死替换后必须仍然成立的性质：

1. 同 seed + 同筛选 ⇒ 同一顺序（可复现，翻页一致）；
2. 跨页不重复、不漏项（散列在 mod 2^32 下是双射）；
3. 不同 seed ⇒ 不同顺序；
4. heat + seed 仍然先按热度排。
"""
import os
import tempfile
import unittest

from backend.data.database import Database, _seed_to_int, _seed_to_multiplier


class SeededRandomPaginationTestCase(unittest.TestCase):
    TOTAL = 50
    PAGE = 7

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, 'seeded.db'),
            background_count_repair=False,
        )
        self.ids = []
        for i in range(self.TOTAL):
            fid = self.db.add_file(
                f'/src/f{i:03d}.jpg', file_name=f'f{i:03d}.jpg', file_size=100 + i,
            )
            self.ids.append(fid)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _page(self, offset, seed, limit=None, **kw):
        rows = self.db.query_files_with_filters(
            offset=offset, limit=limit or self.PAGE, order='random', seed=seed, **kw
        )
        return [r['id'] for r in rows]

    def _full_order(self, seed, **kw):
        seen = []
        offset = 0
        while True:
            page = self._page(offset, seed, **kw)
            if not page:
                break
            seen.extend(page)
            offset += len(page)
        return seen

    def test_same_seed_is_reproducible(self):
        self.assertEqual(self._page(0, 20260101), self._page(0, 20260101))

    def test_pages_do_not_overlap(self):
        p1 = self._page(0, 20260101)
        p2 = self._page(self.PAGE, 20260101)
        self.assertEqual(len(set(p1) & set(p2)), 0, '相邻两页不允许出现重复项')

    def test_full_traversal_covers_every_row_exactly_once(self):
        """散列是双射 ⇒ 逐页翻完必须不重不漏。这是无限滚动最容易坏的地方。"""
        seen = self._full_order(20260101)
        self.assertEqual(len(seen), self.TOTAL, f'应翻出 {self.TOTAL} 条，实际 {len(seen)}')
        self.assertEqual(len(set(seen)), self.TOTAL, '出现重复项')
        self.assertEqual(set(seen), set(self.ids), '有记录从未被翻出')

    def test_different_seeds_give_different_orders(self):
        a = self._full_order(20260101)
        b = self._full_order(20260202)
        self.assertNotEqual(a, b, '不同 seed 应该是不同的顺序')

    def test_seed_accepts_non_numeric_values(self):
        """seed 理论上可能是字符串；非数字也要确定性，而不是抛错。"""
        self.assertEqual(_seed_to_int('abc'), _seed_to_int('abc'))
        self.assertNotEqual(_seed_to_int('abc'), _seed_to_int('abd'))
        self.assertEqual(self._page(0, 'abc'), self._page(0, 'abc'))
        self.assertEqual(len(self._full_order(20260101)), self.TOTAL)

    def test_seed_is_normalized_mod_2_32(self):
        self.assertEqual(_seed_to_int(5), _seed_to_int(5 + (1 << 32)))

    def test_shuffle_multiplier_is_always_odd(self):
        """乘数必须是奇数，否则 mod 2^31 乘法不可逆 → key 会碰撞 → 翻页重复/漏项。"""
        for seed in (0, 1, 2, 3, 20260101, 1789310090, 2 ** 40, 2 ** 31, 'abc'):
            self.assertEqual(_seed_to_multiplier(seed) % 2, 1, f'seed={seed} 的乘数不是奇数')

    def test_shuffle_multiplier_differs_across_seeds(self):
        """seed 必须影响**乘数**：只把 seed 加到 key 上不改变排序，会让"换一批"失效。"""
        self.assertNotEqual(_seed_to_multiplier(20260101), _seed_to_multiplier(20260202))

    def test_offset_beyond_end_is_empty(self):
        self.assertEqual(self._page(self.TOTAL + 10, 20260101), [])

    def test_heat_with_seed_still_sorts_by_heat_first(self):
        for idx, fid in enumerate(self.ids):
            self.db.increment_file_heat(fid, idx)  # heat = 0..49

        rows = self.db.query_files_with_filters(offset=0, limit=10, order='heat', seed=20260101)
        heats = [r['heat_value'] for r in rows]
        self.assertEqual(heats, sorted(heats, reverse=True), 'heat 降序必须优先于随机键')

        # 同热度区间的相对顺序仍然由 seed 决定，并且可复现
        again = [r['id'] for r in self.db.query_files_with_filters(
            offset=0, limit=10, order='heat', seed=20260101)]
        self.assertEqual([r['id'] for r in rows], again)

    def test_heat_with_seed_paginates_without_overlap(self):
        for idx, fid in enumerate(self.ids):
            self.db.increment_file_heat(fid, idx)
        first = [r['id'] for r in self.db.query_files_with_filters(
            offset=0, limit=self.PAGE, order='heat', seed=20260101)]
        second = [r['id'] for r in self.db.query_files_with_filters(
            offset=self.PAGE, limit=self.PAGE, order='heat', seed=20260101)]
        self.assertEqual(len(set(first) & set(second)), 0)

    def test_heat_asc_orders_ascending(self):
        for idx, fid in enumerate(self.ids):
            self.db.increment_file_heat(fid, idx)
        rows = self.db.query_files_with_filters(offset=0, limit=10, order='heat_asc', seed=20260101)
        heats = [r['heat_value'] for r in rows]
        self.assertEqual(heats, sorted(heats))

    def test_seed_still_respects_filters(self):
        """下推 SQL 之后筛选条件不能被 ORDER BY 覆盖掉。"""
        model_id = self.db.add_model('测试模特')
        subset = self.ids[:5]
        for fid in subset:
            self.db.set_file_models(fid, [model_id])

        rows = self.db.query_files_with_filters(
            model_ids=[model_id], offset=0, limit=20, order='random', seed=20260101)
        got = {r['id'] for r in rows}
        self.assertEqual(got, set(subset), '筛选后只能出现该模特名下的文件')

    def test_order_random_without_seed_applies_per_model_limit(self):
        """无 seed、无筛选时走「每模特最多 2 张」分支。

        本用例里所有文件都没有模特，于是全部落进 '__none__' 这一组、被压到 2 条。
        这是既有行为（真实库里每个文件都有模特，所以线上不会只剩 2 条），在此显式钉住。
        """
        rows = self.db.query_files_with_filters(offset=0, limit=5, order='random')
        self.assertEqual(len(rows), 2)

    def test_order_random_without_seed_respects_per_model_diversity(self):
        a = self.db.add_model('模特A')
        b = self.db.add_model('模特B')
        for i, fid in enumerate(self.ids):
            self.db.set_file_models(fid, [a if i % 2 == 0 else b])
        rows = self.db.query_files_with_filters(offset=0, limit=10, order='random')
        self.assertEqual(len(rows), 4, '两个模特各最多 2 条')


if __name__ == '__main__':
    unittest.main()
