# -*- coding: utf-8 -*-
"""scripts/tag_model_files.py 的测试：纯函数 + 真库端到端（临时库，不碰线上数据）。"""
import contextlib
import importlib.util
import io
import os
import tempfile
import unittest

from backend.data.database import Database

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = importlib.util.spec_from_file_location(
    "tag_model_files", os.path.join(ROOT, "scripts", "tag_model_files.py")
)
tag_model_files = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tag_model_files)


def silent(fn, *args, **kwargs):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = fn(*args, **kwargs)
    return code, buf.getvalue()


class SplitTagArgsTests(unittest.TestCase):
    def test_repeated_flags_are_merged_in_order(self):
        self.assertEqual(tag_model_files.split_tag_args(["婚礼", "白纱"]), ["婚礼", "白纱"])

    def test_comma_forms_are_split(self):
        self.assertEqual(tag_model_files.split_tag_args(["婚礼,白纱"]), ["婚礼", "白纱"])
        self.assertEqual(tag_model_files.split_tag_args(["婚礼，白纱"]), ["婚礼", "白纱"])

    def test_duplicates_and_blank_are_dropped(self):
        self.assertEqual(tag_model_files.split_tag_args([None, " A , ,A", "B "]), ["A", "B"])

    def test_empty_input(self):
        self.assertEqual(tag_model_files.split_tag_args([]), [])
        self.assertEqual(tag_model_files.split_tag_args(None), [])


class ChunksTests(unittest.TestCase):
    def test_splits_into_batches(self):
        self.assertEqual(list(tag_model_files.chunks(list(range(5)), 2)), [[0, 1], [2, 3], [4]])

    def test_empty_input_yields_nothing(self):
        self.assertEqual(list(tag_model_files.chunks([], 10)), [])

    def test_non_positive_size_returns_everything(self):
        rows = [1, 2, 3]
        self.assertEqual(list(tag_model_files.chunks(rows, 0)), [rows])


class SuggestTests(unittest.TestCase):
    def test_suggests_close_names(self):
        hits = tag_model_files.suggest_names("ComfyUI自製", ["ComfyUI自制", "ComfyUI", "别的"])
        self.assertIn("ComfyUI", hits)

    def test_no_suggestions_when_nothing_is_close(self):
        self.assertEqual(tag_model_files.suggest_names("zzzz", ["婚礼", "白纱"]), [])


class FormatRowsTests(unittest.TestCase):
    def test_sorted_by_count_and_capped(self):
        rows = [
            {"name": "少", "category": "场景", "count": 1},
            {"name": "多", "category": "服装", "count": 90},
        ]
        lines = tag_model_files.format_count_rows(rows, limit=1)
        self.assertEqual(lines[0], "  多  ·  服装  (90)")
        self.assertIn("还有 1 项", lines[1])

    def test_uncategorized_is_labelled(self):
        lines = tag_model_files.format_count_rows([{"name": "夜景", "category": "", "count": 3}])
        self.assertIn("未分类", lines[0])

    def test_progress_line(self):
        self.assertEqual(tag_model_files.progress_line(0, 0), "写入 0/1 (0%)")
        self.assertEqual(tag_model_files.progress_line(1, 4), "写入 1/4 (25%)")


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tag_script_test_")
        self.db_path = os.path.join(self.tmp, "test.db")
        self.db = Database(self.db_path, background_count_repair=False)
        self.model_id = self.db.add_model("ComfyUI自制")
        self.tag_id = self.db.add_tag("ComfyUI")
        self.file_ids = []
        for i in range(5):
            path = os.path.join(self.tmp, f"f{i}.jpg")
            with open(path, "wb") as fh:
                fh.write(b"\xff\xd8\xff\xe0" + bytes([i]) * 32)
            fid = self.db.add_file(path, f"f{i}.jpg", file_size=os.path.getsize(path))
            self.db.add_file_model(fid, self.model_id)
            self.file_ids.append(fid)

    def _run(self, *extra):
        code, out = silent(tag_model_files.main, [
            "--model", "ComfyUI自制", "--tag", "ComfyUI", "--db", self.db_path, *extra,
        ])
        return code, out

    def test_dry_run_reports_without_writing(self):
        code, out = self._run("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("待新增 5 条", out)
        self.assertEqual(self.db.get_file_tags(self.file_ids[0]), [])

    def test_tags_every_file_of_the_model_and_counts_once(self):
        code, out = self._run("--no-backup")
        self.assertEqual(code, 0)
        self.assertIn("完成：新增关联 5 条", out)
        for fid in self.file_ids:
            names = [t["name"] for t in self.db.get_file_tags(fid)]
            self.assertEqual(names, ["ComfyUI"])
        tag = next(t for t in self.db.get_tags_with_category_name() if t["name"] == "ComfyUI")
        self.assertEqual(tag["file_count"], 5)

    def test_second_run_is_idempotent(self):
        self._run("--no-backup")
        code, out = self._run("--no-backup")
        self.assertEqual(code, 0)
        self.assertIn("没有需要新增的关联", out)
        tag = next(t for t in self.db.get_tags_with_category_name() if t["name"] == "ComfyUI")
        self.assertEqual(tag["file_count"], 5)

    def test_create_tag_flag(self):
        code, out = silent(tag_model_files.main, [
            "--model", "ComfyUI自制", "--tag", "全新标签", "--create-tag",
            "--db", self.db_path, "--no-backup",
        ])
        self.assertEqual(code, 0)
        self.assertIn("创建标签", out)
        self.assertTrue(any(t["name"] == "全新标签" for t in self.db.get_tags_with_category_name()))

    def test_missing_names_fail_loudly_without_writing(self):
        with self.assertRaises(SystemExit) as ctx:
            silent(tag_model_files.main, [
                "--model", "不存在的模特", "--tag", "ComfyUI", "--db", self.db_path,
            ])
        self.assertIn("找不到模特", str(ctx.exception))

    def test_list_tags_does_not_require_model_or_tag(self):
        code, out = silent(tag_model_files.main, ["--list-tags", "--db", self.db_path])
        self.assertEqual(code, 0)
        self.assertIn("标签", out)


if __name__ == "__main__":
    unittest.main()
