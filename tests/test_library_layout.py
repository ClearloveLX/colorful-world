"""`data/good/<模特ID>/<NNN>/` 目录规则的回归测试。

这条规则决定 20 万个文件落在哪个文件夹，之前有三份副本且已经漂移
（内联那份只统计 VIDEO_EXTENSIONS）。现在统一在
backend/services/library_layout.py，这里锁死行为。
"""
import os
import tempfile
import unittest

from backend.services.library_layout import (
    SUBFOLDER_LIMIT_AV,
    SUBFOLDER_LIMIT_IMAGE,
    is_av_domain,
    resolve_good_subfolder,
)


class IsAvDomainTestCase(unittest.TestCase):
    def test_kind_wins(self):
        self.assertTrue(is_av_domain('video', '.jpg'))
        self.assertTrue(is_av_domain('audio', '.jpg'))
        self.assertFalse(is_av_domain('image', '.mp4'))

    def test_falls_back_to_extension_when_kind_unknown(self):
        # 类型识别不出来时，扩展名是唯一信号：不能把 .mp4 按图片口径(1000)计数
        self.assertTrue(is_av_domain(None, '.mp4'))
        self.assertTrue(is_av_domain(None, '.MP3'))
        self.assertTrue(is_av_domain('unknown', '.m4a'))
        self.assertFalse(is_av_domain(None, '.jpg'))
        self.assertFalse(is_av_domain('unknown', '.png'))
        self.assertFalse(is_av_domain(None, ''))


class ResolveGoodSubfolderTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, folder, name):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), 'w') as fh:
            fh.write('x')

    def _sub(self, model_id, media_kind=None, ext_l=''):
        return os.path.basename(resolve_good_subfolder(
            self.root, model_id, media_kind=media_kind, ext_l=ext_l))

    def test_creates_001_for_new_model(self):
        folder = resolve_good_subfolder(self.root, 'm1', media_kind='image', ext_l='.jpg')
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(os.path.basename(folder), '001')
        self.assertEqual(folder, os.path.join(self.root, 'good', 'm1', '001'))

    def test_reuses_last_subfolder_until_full(self):
        folder = os.path.join(self.root, 'good', 'm1', '001')
        for i in range(SUBFOLDER_LIMIT_AV - 1):
            self._touch(folder, f'f{i}.mp4')
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '001')
        self._touch(folder, 'last.mp4')  # 现在正好 500 个
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '002')

    def test_rolls_over_and_keeps_three_digit_padding(self):
        self._touch(os.path.join(self.root, 'good', 'm1', '009'), 'a.mp4')
        # 009 未满 -> 继续用 009
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '009')
        # 塞满 009 -> 010（不是 10）
        folder = os.path.join(self.root, 'good', 'm1', '009')
        for i in range(SUBFOLDER_LIMIT_AV):
            self._touch(folder, f'x{i}.mp4')
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '010')

    def test_image_and_video_use_different_limits(self):
        """图片 1000 / 视频音频 500 —— 这是两边漂移的点。"""
        self.assertEqual(SUBFOLDER_LIMIT_IMAGE, 1000)
        self.assertEqual(SUBFOLDER_LIMIT_AV, 500)

    def test_audio_counts_against_the_av_limit(self):
        """回归：视频预览面板保存时曾只统计 VIDEO_EXTENSIONS，
        导致同目录下的 .mp3/.m4a 不被计入，与批量导入的滚动时机不一致。"""
        folder = os.path.join(self.root, 'good', 'm1', '001')
        for i in range(SUBFOLDER_LIMIT_AV - 1):
            self._touch(folder, f'a{i}.mp3')  # 全是音频
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '001')  # 499 个，还没满
        self._touch(folder, 'last.m4a')                            # 500 个
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '002',
                         '音频必须计入视频/音频口径的 500 上限')

    def test_image_domain_counts_images_and_videos(self):
        """图片口径的计数含视频（历史行为，勿改成纯 IMAGE_EXTENSIONS）。"""
        folder = os.path.join(self.root, 'good', 'm1', '001')
        for i in range(SUBFOLDER_LIMIT_IMAGE - 1):
            self._touch(folder, f'v{i}.mp4')
        self.assertEqual(self._sub('m1', 'image', '.jpg'), '001')
        self._touch(folder, 'last.mp4')
        self.assertEqual(self._sub('m1', 'image', '.jpg'), '002')

    def test_ignores_non_numeric_and_files(self):
        base = os.path.join(self.root, 'good', 'm1')
        self._touch(base, 'loose.mp4')          # 直接躺在 base 里的文件不算子文件夹
        os.makedirs(os.path.join(base, 'thumbnails'), exist_ok=True)
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '001')

    def test_mixed_subfolders_pick_highest_numeric(self):
        for name in ('001', '003', '002'):
            self._touch(os.path.join(self.root, 'good', 'm1', name), 'a.mp4')
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '003')

    def test_unreadable_subfolder_is_treated_as_empty(self):
        """目录读不出来时按 0 计数：宁可复用也不要跳号。"""
        folder = os.path.join(self.root, 'good', 'm1', '001')
        os.makedirs(folder, exist_ok=True)
        self.assertEqual(self._sub('m1', 'video', '.mp4'), '001')


if __name__ == '__main__':
    unittest.main()
