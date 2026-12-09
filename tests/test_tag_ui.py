# -*- coding: utf-8 -*-
"""标签界面纯逻辑的回归测试（不碰 Tkinter：本机没有 tkinter）。"""
import unittest

from backend.services import tag_ui


TAGS = [
    {"id": "t1", "name": "婚礼", "category_name": "场景", "file_count": 12, "sort_order": 1},
    {"id": "t2", "name": "白纱", "category_name": "服装", "file_count": 400, "sort_order": 1},
    {"id": "t3", "name": "街拍", "category_name": "场景", "file_count": 0, "sort_order": 2},
    {"id": "t4", "name": "夜景", "category_name": None, "file_count": 7, "sort_order": 1},
]


class TagRowLabelTests(unittest.TestCase):
    def test_label_carries_category_and_count(self):
        self.assertEqual(tag_ui.tag_row_label(TAGS[0]), "婚礼 · 场景  (12)")

    def test_uncategorized_tags_show_no_dangling_separator(self):
        self.assertEqual(tag_ui.tag_row_label(TAGS[3]), "夜景  (7)")

    def test_count_can_be_hidden(self):
        self.assertEqual(tag_ui.tag_row_label(TAGS[0], show_count=False), "婚礼 · 场景")

    def test_missing_count_does_not_print_none(self):
        self.assertEqual(tag_ui.tag_row_label({"name": "花絮"}), "花絮")

    def test_name_with_parentheses_stays_readable(self):
        # 名字自带括号时数量用两个空格隔开，避免和名字里的数字连成一片
        self.assertEqual(
            tag_ui.tag_row_label({"name": "花絮(2)", "file_count": 5}),
            "花絮(2)  (5)",
        )


class SortTests(unittest.TestCase):
    def test_default_keeps_database_order(self):
        self.assertEqual([t["id"] for t in tag_ui.sort_tags(TAGS)], ["t1", "t2", "t3", "t4"])

    def test_count_order_puts_most_used_first(self):
        self.assertEqual(
            [t["id"] for t in tag_ui.sort_tags(TAGS, "count")], ["t2", "t1", "t4", "t3"]
        )

    @unittest.skipUnless(tag_ui.pinyin_collation_available(), "本机没有中文排序规则")
    def test_name_order_follows_pinyin_on_chinese_locales(self):
        """「名称」排序必须按拼音：白纱(bai) < 婚礼(hun) < 街拍(jie) < 夜景(ye)。"""
        ids = [t["id"] for t in tag_ui.sort_tags(TAGS, "name")]
        self.assertEqual(ids, ["t2", "t1", "t3", "t4"])

    def test_name_order_is_deterministic_without_collation(self):
        first = [t["id"] for t in tag_ui.sort_tags(TAGS, "name")]
        second = [t["id"] for t in tag_ui.sort_tags(list(reversed(TAGS)), "name")]
        self.assertEqual(first, second)

    def test_sort_does_not_mutate_input(self):
        before = [t["id"] for t in TAGS]
        tag_ui.sort_tags(TAGS, "count")
        self.assertEqual([t["id"] for t in TAGS], before)

    def test_only_category_order_may_reorder(self):
        self.assertTrue(tag_ui.can_reorder("default"))
        self.assertFalse(tag_ui.can_reorder("count"))
        self.assertFalse(tag_ui.can_reorder("name"))


class SearchTests(unittest.TestCase):
    def test_matches_name_category_and_description(self):
        self.assertEqual([t["id"] for t in tag_ui.filter_tags(TAGS, "白纱")], ["t2"])
        self.assertEqual([t["id"] for t in tag_ui.filter_tags(TAGS, "场景")], ["t1", "t3"])
        with_desc = dict(TAGS[3], description="江边的霓虹")
        self.assertEqual([t["id"] for t in tag_ui.filter_tags([with_desc], "霓虹")], ["t4"])

    def test_blank_query_returns_everything(self):
        self.assertEqual(len(tag_ui.filter_tags(TAGS, "   ")), 4)

    def test_never_matches_ids(self):
        self.assertEqual(tag_ui.filter_tags(TAGS, "t1"), [])


class GroupTests(unittest.TestCase):
    def test_groups_follow_first_seen_order_and_uncategorized_last(self):
        groups = tag_ui.group_tags(TAGS)
        self.assertEqual([g[0] for g in groups], ["场景", "服装", "未分类"])
        self.assertEqual([t["id"] for t in groups[0][1]], ["t1", "t3"])
        self.assertEqual([t["id"] for t in groups[2][1]], ["t4"])

    def test_groups_are_not_duplicated(self):
        labels = [g[0] for g in tag_ui.group_tags(TAGS)]
        self.assertEqual(len(labels), len(set(labels)))


class QuickPickTests(unittest.TestCase):
    def test_one_hit_can_be_applied_with_enter(self):
        self.assertEqual(tag_ui.only_match(tag_ui.filter_tags(TAGS, "白纱"))["id"], "t2")

    def test_ambiguous_and_empty_queries_are_not_guessed(self):
        self.assertIsNone(tag_ui.only_match(tag_ui.filter_tags(TAGS, "场景")))
        self.assertIsNone(tag_ui.only_match([]))


class SelectionTests(unittest.TestCase):
    def test_toggle_adds_then_removes_keeping_order(self):
        sel = tag_ui.toggle_selection([], "t1")
        sel = tag_ui.toggle_selection(sel, "t2")
        self.assertEqual(sel, ["t1", "t2"])
        self.assertEqual(tag_ui.toggle_selection(sel, "t1"), ["t2"])

    def test_toggle_is_idempotent_for_duplicates_in_input(self):
        self.assertEqual(tag_ui.toggle_selection(["t1", "t1"], "t2"), ["t1", "t2"])

    def test_summary_truncates_with_remainder(self):
        self.assertEqual(tag_ui.summarize_selection([]), "")
        self.assertEqual(tag_ui.summarize_selection(["婚礼"]), "婚礼")
        self.assertEqual(
            tag_ui.summarize_selection(["婚礼", "白纱", "街拍", "夜景"]), "婚礼、白纱、街拍 +1"
        )

    def test_selection_hint(self):
        self.assertEqual(tag_ui.selection_hint([]), "未选标签")
        self.assertEqual(tag_ui.selection_hint(["婚礼", "夜景"]), "已选 2 项：婚礼、夜景")


if __name__ == "__main__":
    unittest.main()
