"""批量导入的扫描顺序 —— 必须与普通处理列表的加载顺序一致。

背景（这是一个"数据进去就乱了"的 bug）：批量导入原来用 `sorted(names)`（纯字符串序），
于是 `10.jpg` 排在 `2.jpg` 前面、`IMG_10` 排在 `IMG_2` 前面；而普通处理的列表用的是
资源管理器式自然序。两边不一致，导进去的文件 ID（逐个生成）与序号子文件夹就与用户在
列表里看到的顺序对不上。

顺序规则现在只有一份实现：`backend/services/file_order.py`。
本文件验证它本身，以及 `main.scan_media_paths()`（批量导入的扫描入口）：
  · 非递归就是一个文件夹的自然序（与普通列表逐项相同）
  · 递归时整个文件夹树一个序列（不按子目录分组）
  · 扩展名大小写不敏感、目录不算文件、找不到的目录不抛异常
"""
import os
import tempfile
import unittest

from backend.services.file_order import (
    fallback_natural_cmp,
    natural_order_cmp,
    path_basename,
    sorted_paths_by_name,
)
from main import scan_media_paths

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp'}
VIDEO_AUDIO_EXTS = {'.mp4', '.mov', '.mkv', '.mp3', '.m4a'}
ALL_EXTS = IMAGE_EXTS | VIDEO_AUDIO_EXTS


def names(paths):
    return [path_basename(p) for p in paths]


class NaturalCompareTests(unittest.TestCase):
    """兜底比较器本身：非 Windows 也要有自然序（Windows 走注入的 StrCmpLogicalW）"""

    def sort(self, items):
        import functools
        return sorted(items, key=functools.cmp_to_key(fallback_natural_cmp))

    def test_numbers_compare_by_value(self):
        self.assertEqual(self.sort(['10.jpg', '2.jpg', '1.jpg']),
                         ['1.jpg', '2.jpg', '10.jpg'])

    def test_long_number_runs(self):
        self.assertEqual(self.sort(['p100.mp4', 'p20.mp4', 'p9.mp4']),
                         ['p9.mp4', 'p20.mp4', 'p100.mp4'])

    def test_more_leading_zeros_first(self):
        """实测 Windows：StrCmpLogicalW('1.jpg','01.jpg') > 0，NTFS 目录序也是 001, 01, 1"""
        self.assertEqual(self.sort(['1.jpg', '01.jpg', '001.jpg']),
                         ['001.jpg', '01.jpg', '1.jpg'])
        self.assertEqual(self.sort(['02.mp4', '2.mp4']), ['02.mp4', '2.mp4'])

    def test_leading_zero_rule_when_extensions_differ(self):
        """前导零按"数字段"比，不是按整个文件名长度（否则这里会判反）"""
        self.assertEqual(self.sort(['01.mp4', '1.jpg']), ['01.mp4', '1.jpg'])
        self.assertEqual(self.sort(['001.mp4', '01.jpg']), ['001.mp4', '01.jpg'])

    def test_case_insensitive_prefix_then_number(self):
        """大写 IMG_ 与 img_2：前缀忽略大小写后 'img_2' < 'img_10'（不是按 10 < 2）"""
        self.assertEqual(self.sort(['IMG_10.jpg', 'img_2.jpg']),
                         ['img_2.jpg', 'IMG_10.jpg'])

    def test_mixed_prefixes(self):
        got = self.sort(['a2.jpg', 'a10.jpg', 'B1.jpg', 'b2.jpg'])
        self.assertEqual(got, ['a2.jpg', 'a10.jpg', 'B1.jpg', 'b2.jpg'])

    def test_digit_chunk_sorts_before_text_chunk(self):
        self.assertLess(fallback_natural_cmp('1a', 'a1'), 0)

    def test_equal_strings_are_zero(self):
        self.assertEqual(fallback_natural_cmp('x.jpg', 'x.jpg'), 0)

    def test_case_only_difference_is_deterministic(self):
        """Windows 对只差大小写的名字报"相等"（顺序随输入变），我们给出确定顺序"""
        result = self.sort(['IMG_1.jpg', 'img_1.jpg'])
        self.assertEqual(self.sort(['img_1.jpg', 'IMG_1.jpg']), result)
        self.assertEqual(result, ['IMG_1.jpg', 'img_1.jpg'])

    def test_same_case_names_never_compare_unequal(self):
        # 与自身比较必须是 0，否则排序结果会随输入顺序变化
        for name in ('IMG_1.jpg', 'img_1.jpg', '001.jpg', '模特2.jpg', 'a'):
            self.assertEqual(fallback_natural_cmp(name, name), 0)

    def test_unicode_names_do_not_crash(self):
        self.assertEqual(self.sort(['模特10.jpg', '模特2.jpg']),
                         ['模特2.jpg', '模特10.jpg'])


@unittest.skipUnless(os.name == 'nt', "对照的是 Windows 的 StrCmpLogicalW")
class MatchesWindowsLogicalSortTests(unittest.TestCase):
    """兜底实现必须与生产用的 Windows 比较器得出同一顺序（逐对拍）

    只用真实会出现的文件名形态（有序号、带前导零、大小写混排、中文前缀）。
    大小写只差时 Windows 返回"相等"、我们给确定顺序，这一类按兼容处理。
    """

    def test_pairwise_agreement(self):
        import itertools

        from main import _win_logical_cmp

        def variants(prefix, lo, hi):
            out = []
            for i in range(lo, hi + 1):
                for ext in ('.jpg', '.mp4'):
                    out += [f'{prefix}{i}{ext}', f'{prefix}{i:02d}{ext}', f'{prefix}{i:03d}{ext}']
            return out

        samples = (variants('', 1, 12) + variants('IMG_', 1, 12) + variants('DSC', 1, 12)
                   + variants('模特', 1, 12) + ['a.jpg', 'B.jpg', 'b.jpg', 'x.png', 'x.jpg'])
        mismatches = []
        for a, b in itertools.combinations(samples, 2):
            win = _win_logical_cmp(a, b)
            fallback = fallback_natural_cmp(a, b)
            if win == 0 and a.lower() == b.lower():
                continue  # 大小写平局：Windows 不定义顺序，我们定义
            if (win > 0) != (fallback > 0) or (win == 0) != (fallback == 0):
                mismatches.append((a, b, win, fallback))
        self.assertEqual(mismatches[:5], [], f"{len(mismatches)} 对顺序不一致")


class InjectedComparatorTests(unittest.TestCase):
    def test_injected_comparator_is_used(self):
        calls = []

        def fake(a, b):
            calls.append((a, b))
            return fallback_natural_cmp(a, b)

        cmp = natural_order_cmp(fake)
        self.assertLess(cmp('2.jpg', '10.jpg'), 0)
        self.assertTrue(calls, "注入的比较器必须真的被调用")

    def test_broken_injected_comparator_falls_back(self):
        def boom(a, b):
            raise RuntimeError('no Shlwapi here')

        cmp = natural_order_cmp(boom)
        self.assertLess(cmp('2.jpg', '10.jpg'), 0, "平台比较器不可用时必须退回兜底自然序")

    def test_no_injection_uses_fallback(self):
        self.assertIs(natural_order_cmp(), fallback_natural_cmp)


class SortedPathsTests(unittest.TestCase):
    def test_flat_folder_natural_order(self):
        paths = [r'C:\src\10.jpg', r'C:\src\2.jpg', r'C:\src\1.jpg']
        self.assertEqual(names(sorted_paths_by_name(paths)),
                         ['1.jpg', '2.jpg', '10.jpg'])

    def test_directories_do_not_group_files(self):
        """递归时整个树一个序列（用户选的方案），子目录不会把顺序打散"""
        paths = [
            r'C:\src\b\1.jpg',
            r'C:\src\a\10.jpg',
            r'C:\src\a\2.jpg',
            r'C:\src\b\3.jpg',
        ]
        self.assertEqual(names(sorted_paths_by_name(paths)),
                         ['1.jpg', '2.jpg', '3.jpg', '10.jpg'])

    def test_same_name_in_two_folders_is_deterministic(self):
        paths = [r'C:\src\b\1.jpg', r'C:\src\a\1.jpg']
        first = sorted_paths_by_name(paths)
        second = sorted_paths_by_name(list(reversed(paths)))
        self.assertEqual(first, second, "同名文件的顺序不能随输入顺序变化")
        self.assertEqual(names(first), ['1.jpg', '1.jpg'])

    def test_empty_and_single(self):
        self.assertEqual(sorted_paths_by_name([]), [])
        self.assertEqual(sorted_paths_by_name([r'C:\a\1.jpg']), [r'C:\a\1.jpg'])

    def test_forward_slash_paths(self):
        self.assertEqual(names(sorted_paths_by_name(['/src/10.jpg', '/src/2.jpg'])),
                         ['2.jpg', '10.jpg'])

    def test_broken_comparator_does_not_raise(self):
        def boom(a, b):
            raise ValueError('bad')

        paths = [r'C:\src\10.jpg', r'C:\src\2.jpg']
        # 排序过程本身不能把异常抛给调用方（导入不能因为排序挂掉）
        self.assertEqual(len(sorted_paths_by_name(paths, boom)), 2)


class ScanMediaPathsTests(unittest.TestCase):
    """批量导入的扫描入口：顺序 == 普通处理列表的加载顺序"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *relative_paths):
        for rel in relative_paths:
            full = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'wb') as fh:
                fh.write(b'x')

    def test_flat_scan_is_natural_order(self):
        self.write('10.jpg', '2.jpg', '1.jpg', 'IMG_3.png')
        found = scan_media_paths(self.root, ALL_EXTS)
        self.assertEqual(names(found), ['1.jpg', '2.jpg', '10.jpg', 'IMG_3.png'])

    def test_scan_matches_the_normal_list_order(self):
        """普通处理列表用的就是同一个排序函数，这里正面对拍一次"""
        self.write(*[f'{i}.jpg' for i in range(1, 13)])
        normal_list = sorted_paths_by_name(
            [os.path.join(self.root, f'{i}.jpg') for i in range(1, 13)],
            natural_order_cmp(),
        )
        self.assertEqual(scan_media_paths(self.root, IMAGE_EXTS), normal_list)

    def test_untouched_by_filename_case(self):
        self.write('b.JPG', 'A.jpg', 'c.JpG')
        found = scan_media_paths(self.root, ALL_EXTS)
        self.assertEqual(names(found), ['A.jpg', 'b.JPG', 'c.JpG'])

    def test_extension_filter_is_case_insensitive(self):
        self.write('a.JPG', 'b.MP4', 'c.txt', 'd')
        self.assertEqual(names(scan_media_paths(self.root, IMAGE_EXTS)), ['a.JPG'])
        self.assertEqual(names(scan_media_paths(self.root, ALL_EXTS)), ['a.JPG', 'b.MP4'])

    def test_non_recursive_ignores_subfolders(self):
        self.write('1.jpg', 'sub/2.jpg')
        self.assertEqual(names(scan_media_paths(self.root, ALL_EXTS)), ['1.jpg'])

    def test_recursive_scans_whole_tree_in_one_sequence(self):
        self.write('1.jpg', 'sub/b_2.jpg', 'sub/b_10.jpg', 'other/3.jpg')
        self.assertEqual(names(scan_media_paths(self.root, ALL_EXTS, recursive=True)),
                         ['1.jpg', '3.jpg', 'b_2.jpg', 'b_10.jpg'])

    def test_empty_folder(self):
        self.assertEqual(scan_media_paths(self.root, ALL_EXTS), [])
        self.assertEqual(scan_media_paths(self.root, ALL_EXTS, recursive=True), [])

    def test_missing_folder_returns_empty_instead_of_raising(self):
        missing = os.path.join(self.root, 'nope')
        self.assertEqual(scan_media_paths(missing, ALL_EXTS), [])
        self.assertEqual(scan_media_paths(missing, ALL_EXTS, recursive=True), [])

    def test_returns_absolute_paths_that_exist(self):
        self.write('1.jpg')
        found = scan_media_paths(self.root, ALL_EXTS)
        self.assertEqual(len(found), 1)
        self.assertTrue(os.path.isabs(found[0]))
        self.assertTrue(os.path.isfile(found[0]))

    def test_duplicate_extension_in_set_is_harmless(self):
        self.write('1.jpg')
        self.assertEqual(len(scan_media_paths(self.root, {'.jpg', '.JPG'})), 1)


if __name__ == '__main__':
    unittest.main()
