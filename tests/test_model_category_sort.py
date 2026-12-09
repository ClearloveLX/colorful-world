"""模特「按分类排序」+ 列表刷新不跳顶（BUG 回归）。

两块内容：

1. 分类排序：`build_model_type_sort_key()` 的顺序规则（类型按 model_types.sort_order、
   未分类垫底、同类内按名称自然序），以及 `Database.reorder_models_by_type()` 真的把
   顺序落进 models.sort_order。
2. 列表刷新：`refresh_listbox()` 必须
     · 重建列表后不把视图丢回最高点（Tk 的 delete(0, END) 会把 yview 归零，
       而 selection_set() 不滚动 —— 这就是"上移/下移后画面跳到最高点"的根因）；
     · 上移/下移后选中项跟着这个模特走到新位置并且可见；
     · 刷新本身不算用户点击（跳过重复的 on_xxx_select()）。

真实 Tk 的行为由本文件末尾的子进程用例验证：假 Listbox 只能证明"我们调了 see()"，
真实 Tk 才能证明"see() 之后选中的那一行真的在可视区里"。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from main import (
    build_model_type_sort_key,
    find_listbox_index,
    model_type_display,
    refresh_listbox,
    sorted_models_by_type,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeListbox:
    """极简 Listbox 替身：带"可视行数"概念，足够验证选中项是否落在可视区。

    不做 Tk 的像素计算，只用 yview()[0] 当作首行行号 / 总行数 —— 这正是
    refresh_listbox 里唯一依赖的语义。
    """

    def __init__(self, items=(), visible=10):
        self._items = [text for _id, text in items]
        self._ids = [item_id for item_id, _text in items]
        self._selection = set()
        self._top = 0.0
        self.visible = visible
        self._skip_select_once = False

    # --- 被 refresh_listbox 调用的接口 ---
    def curselection(self):
        return tuple(sorted(self._selection))

    def yview(self):
        total = max(1, len(self._items))
        return (self._top / total, min(1.0, (self._top + self.visible) / total))

    def yview_moveto(self, fraction):
        total = max(1, len(self._items))
        self._top = max(0.0, float(fraction) * total)

    def delete(self, first, last=None):
        if first == 0 and last == "end":
            self._items = []
            self._ids = []
            self._selection.clear()

    def insert(self, index, text):
        self._items.append(text)

    def size(self):
        return len(self._items)

    def get(self, index):
        return self._items[index]

    def selection_clear(self, first, last=None):
        self._selection.clear()

    def selection_set(self, index):
        self._selection.add(index)

    def see(self, index):
        if index < self._top:
            self._top = float(index)
        elif index >= self._top + self.visible:
            self._top = float(index - self.visible + 1)

    # --- 断言辅助 ---
    @property
    def texts(self):
        return list(self._items)

    def visible_slice(self):
        return self._items[int(self._top):int(self._top) + self.visible]

    def selected_text(self):
        selection = self.curselection()
        return self._items[selection[0]] if selection else None


def make_items(count=40, prefix="模特"):
    return [(f"id{i:03d}", f"{prefix}{i:03d}") for i in range(count)]


class RefreshListboxTests(unittest.TestCase):
    """上移/下移后画面不许跳回最高点"""

    def scrolled_box(self, items, select_index, visible=10):
        box = FakeListbox(items, visible=visible)
        box.selection_set(select_index)
        box.see(select_index)
        self.assertGreater(box.yview()[0], 0.0, "前置条件：视图应已滚离最高点")
        return box

    def test_following_item_keeps_it_visible(self):
        items = make_items(40)
        box = self.scrolled_box(items, 20)
        # 场景同上移一位：列表内容不变时下标不动，选中的还是同一个 id
        new_index = refresh_listbox(box, items, selected_id="id020", follow=True)
        self.assertEqual(new_index, 20)
        self.assertEqual(box.selected_text(), "模特020")
        self.assertIn("模特020", box.visible_slice(), "上移后选中的模特必须还在画面里")

    def test_move_up_shifts_selection_with_the_item(self):
        """真正的移动场景：被移动的那一项在列表里换了位置，选中项要跟着它走"""
        items = make_items(40)
        box = self.scrolled_box(items, 20)
        # 把第 20 项和第 19 项换位（等价于 swap_model_order 之后重新取数）
        moved = list(items)
        moved[19], moved[20] = moved[20], moved[19]
        new_index = refresh_listbox(box, moved, selected_id="id020", follow=True)
        self.assertEqual(new_index, 19)
        self.assertEqual(box.selected_text(), "模特020")
        self.assertIn("模特020", box.visible_slice())

    def test_view_does_not_jump_to_top_after_move(self):
        items = make_items(40)
        box = self.scrolled_box(items, 30)
        refresh_listbox(box, items, selected_id="id030", follow=True)
        self.assertGreater(
            box.yview()[0], 0.0,
            "刷新后视图回到最高点 —— 这就是要修的 BUG",
        )
        self.assertIn("模特030", box.visible_slice())

    def test_refresh_without_selection_keeps_scroll_position(self):
        items = make_items(40)
        box = FakeListbox(items, visible=10)
        box.yview_moveto(0.5)
        before = box.yview()[0]
        self.assertIsNone(refresh_listbox(box, items))
        self.assertAlmostEqual(box.yview()[0], before, places=6, msg="无选中项时刷新不该移动画面")

    def test_missing_id_falls_back_to_top_without_crash(self):
        items = make_items(40)
        box = self.scrolled_box(items, 20)
        self.assertIsNone(refresh_listbox(box, items, selected_id="不存在"))
        self.assertEqual(box.curselection(), ())

    def test_empty_list_is_safe(self):
        box = FakeListbox(make_items(5), visible=10)
        box.selection_set(2)
        self.assertIsNone(refresh_listbox(box, [], selected_id="id002"))
        self.assertEqual(box.size(), 0)
        self.assertEqual(box.curselection(), ())

    def test_refresh_keeps_same_item_selected_when_order_changes(self):
        """列表顺序变了（分类排序/改名）时，选中的还是同一个模特，而不是同一个下标"""
        items = make_items(6)
        box = FakeListbox(items)
        box.selection_set(1)          # 选中 id001
        reordered = [items[3], items[0], items[1], items[2], items[4], items[5]]
        new_index = refresh_listbox(box, reordered)
        self.assertEqual(new_index, 2)
        self.assertEqual(box.selected_text(), "模特001")

    def test_refresh_marks_event_to_skip(self):
        box = FakeListbox(make_items(5))
        refresh_listbox(box, make_items(5))
        self.assertTrue(box._skip_select_once, "刷新应打静音标志，避免重复触发 on_xxx_select()")

    def test_skip_flag_can_be_disabled(self):
        box = FakeListbox(make_items(5))
        refresh_listbox(box, make_items(5), skip_select_event=False)
        self.assertFalse(box._skip_select_once)


class SortKeyTests(unittest.TestCase):
    """分类排序的顺序规则（按 "id" 排序，与显示名无关）"""

    def setUp(self):
        self.types = {"t1": 1, "t2": 2}

    def test_groups_by_type_then_name_within_type(self):
        models = [
            {"id": "b", "name": "B", "model_type_id": "t2"},
            {"id": "a", "name": "A", "model_type_id": "t1"},
            {"id": "c", "name": "C", "model_type_id": "t1"},
        ]
        ordered = build_model_type_sort_key(models, self.types)
        self.assertEqual([model_id for model_id, _text in ordered], ["a", "c", "b"])
        self.assertEqual([text for _id, text in ordered], ["A", "C", "B"])

    def test_uncategorized_goes_last(self):
        models = [
            {"id": "b", "name": "无分类B", "model_type_id": None},
            {"id": "a", "name": "有分类", "model_type_id": "t2"},
            {"id": "c", "name": "无分类A", "model_type": "文本兜底"},
        ]
        ordered = build_model_type_sort_key(models, self.types)
        self.assertEqual([model_id for model_id, _text in ordered], ["a", "c", "b"])

    def test_unknown_type_order_falls_back_and_stays_deterministic(self):
        models = [
            {"id": "a", "name": "A", "model_type_id": "t1"},
            {"id": "b", "name": "B", "model_type_id": "缺失分类"},
            {"id": "c", "name": "C", "model_type_id": "t2"},
        ]
        ordered = build_model_type_sort_key(models, self.types)
        self.assertEqual([model_id for model_id, _text in ordered], ["a", "c", "b"])

    def test_type_order_none_sorts_before_uncategorized(self):
        models = [
            {"id": "a", "name": "A", "model_type_id": "t1"},
            {"id": "b", "name": "B", "model_type_id": None},
        ]
        ordered = build_model_type_sort_key(models, {"t1": None})
        self.assertEqual([model_id for model_id, _text in ordered], ["a", "b"])

    def test_natural_name_order_inside_same_type(self):
        models = [
            {"id": "10", "name": "模特10", "model_type_id": "t1"},
            {"id": "2", "name": "模特2", "model_type_id": "t1"},
        ]
        ordered = build_model_type_sort_key(models, self.types)
        self.assertEqual([model_id for model_id, _text in ordered], ["2", "10"])

    def test_missing_name_does_not_crash(self):
        models = [
            {"id": "a", "model_type_id": "t1"},
            {"id": "b", "name": None, "model_type_id": "t1"},
        ]
        ordered = build_model_type_sort_key(models, self.types)
        self.assertEqual(len(ordered), 2)

    def test_empty_input(self):
        self.assertEqual(build_model_type_sort_key([], self.types), [])
        self.assertEqual(sorted_models_by_type([]), [])


class ModelDisplayTests(unittest.TestCase):
    def test_appends_type_name(self):
        self.assertEqual(
            model_type_display({"name": "小美", "model_type_name": "写真"}),
            "小美 · 写真",
        )

    def test_without_type_is_bare_name(self):
        self.assertEqual(model_type_display({"name": "小美", "model_type_name": ""}), "小美")
        self.assertEqual(model_type_display({"name": "小美"}), "小美")

    def test_legacy_text_type_still_shown(self):
        self.assertEqual(
            model_type_display({"name": "小美", "model_type": "旧文本类型"}),
            "小美 · 旧文本类型",
        )


class FindIndexTests(unittest.TestCase):
    def test_finds_and_misses(self):
        items = [("a", "A"), ("b", "B")]
        self.assertEqual(find_listbox_index(items, "b"), 1)
        self.assertIsNone(find_listbox_index(items, "z"))
        self.assertIsNone(find_listbox_index(items, None))
        self.assertIsNone(find_listbox_index([], None))


class DatabaseReorderTests(unittest.TestCase):
    """reorder_models_by_type() 真把顺序写进 models.sort_order"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        from backend.data.database import Database
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, "test_model_sort.db"),
            background_count_repair=False,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def order(self):
        return [m['name'] for m in self.db.get_all_models()]

    def test_writes_explicit_order(self):
        ids = [self.db.add_model(name) for name in ("A", "B", "C")]
        updated = self.db.reorder_models_by_type([ids[2], ids[0], ids[1]])
        self.assertEqual(updated, 3)
        self.assertEqual(self.order(), ["C", "A", "B"])
        rows = {m['id']: m['sort_order'] for m in self.db.get_all_models()}
        self.assertEqual([rows[ids[2]], rows[ids[0]], rows[ids[1]]], [1, 2, 3])

    def test_is_idempotent(self):
        ids = [self.db.add_model(name) for name in ("A", "B", "C")]
        order = [ids[1], ids[2], ids[0]]
        self.db.reorder_models_by_type(order)
        first = self.order()
        self.db.reorder_models_by_type(order)
        self.assertEqual(self.order(), first)

    def test_empty_and_garbage_do_not_touch_db(self):
        self.db.add_model("A")
        self.db.add_model("B")
        before = self.order()
        self.assertEqual(self.db.reorder_models_by_type([]), 0)
        self.assertEqual(self.db.reorder_models_by_type(None), 0)
        self.assertEqual(self.db.reorder_models_by_type(["", None, 0]), 0)
        self.assertEqual(self.order(), before)
        self.assertEqual([m['sort_order'] for m in self.db.get_all_models()], [1, 2])

    def test_unknown_ids_are_counted_but_harmless(self):
        ids = [self.db.add_model(name) for name in ("A", "B")]
        self.db.reorder_models_by_type([ids[1], "没这个id", ids[0]])
        self.assertEqual(self.order(), ["B", "A"])

    def test_desktop_sorted_order_matches_reorder_output(self):
        """build_model_type_sort_key 的顺序喂给 reorder 后，get_all_models() 必须一致"""
        from main import collect_model_rows

        t1 = self.db.add_model_type("分类一")
        t2 = self.db.add_model_type("分类二")
        self.db.add_model("无分类")
        self.db.add_model("甲")
        self.db.add_model("乙")
        self.db.add_model("丙")
        by_name = {m['name']: m for m in self.db.get_all_models_with_type()}
        self.db.update_model_type_id(by_name['甲']['id'], t1)
        self.db.update_model_type_id(by_name['乙']['id'], t2)
        self.db.update_model_type_id(by_name['丙']['id'], t1)

        models, _names = collect_model_rows(self.db)
        type_orders = {t['id']: t['sort_order'] for t in self.db.get_all_model_types()}
        ordered = build_model_type_sort_key(models, type_orders)
        self.db.reorder_models_by_type([model_id for model_id, _text in ordered])
        self.assertEqual(self.order(), [text.split(" · ")[0] for _id, text in ordered])
        # 分类一的两个模特挨在一起，未分类的最后
        self.assertEqual(self.order(), ["丙", "甲", "乙", "无分类"])

    def test_get_all_models_with_type_matches_plain_query(self):
        t1 = self.db.add_model_type("分类一")
        model_id = self.db.add_model("甲")
        self.db.update_model_type_id(model_id, t1)

        plain = self.db.get_all_models()
        with_type = self.db.get_all_models_with_type()
        self.assertEqual([m['id'] for m in plain], [m['id'] for m in with_type])
        self.assertEqual([m['name'] for m in plain], [m['name'] for m in with_type])
        self.assertEqual(with_type[0]['model_type_name'], "分类一")
        self.assertEqual(with_type[0]['file_count'], plain[0]['file_count'])


class SwapModelOrderTests(unittest.TestCase):
    """上移/下移真正改变顺序 —— 包括历史库里 sort_order 重复的情况

    sort_order 相同时，"交换"就是拿同一个值互相覆盖：SQL 成功、返回 True、顺序没变，
    界面上表现为"点了上移闪一下就回去了"。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        from backend.data.database import Database
        self.db = Database(
            db_path=os.path.join(self.temp_dir.name, "test_swap.db"),
            background_count_repair=False,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def order(self):
        return [m['name'] for m in self.db.get_all_models()]

    def orders(self):
        return [m['sort_order'] for m in self.db.get_all_models()]

    def make_duplicates(self):
        ids = [self.db.add_model(name) for name in ("A", "B", "C")]
        with self.db.transaction() as conn:
            conn.execute('UPDATE models SET sort_order = 1')
        self.assertEqual(self.orders(), [1, 1, 1])
        return ids

    def test_swap_works_when_sort_orders_are_equal(self):
        ids = self.make_duplicates()
        self.assertTrue(self.db.swap_model_order(ids[0], ids[1]))
        self.assertEqual(self.order(), ["B", "A", "C"])
        self.assertEqual(self.orders(), [1, 2, 3], "交换顺带把重复的 sort_order 归一化了")

    def test_second_swap_after_normalisation_still_works(self):
        ids = self.make_duplicates()
        self.db.swap_model_order(ids[0], ids[1])
        self.db.swap_model_order(ids[1], ids[2])
        self.assertEqual(self.order(), ["C", "A", "B"])

    def test_swap_unknown_id_returns_false_without_crashing(self):
        ids = self.make_duplicates()
        self.assertFalse(self.db.swap_model_order("没这个id", ids[0]))
        self.assertEqual(self.order(), ["A", "B", "C"])

    def test_normal_swap_keeps_unique_orders(self):
        ids = [self.db.add_model(name) for name in ("A", "B", "C")]
        self.db.swap_model_order(ids[0], ids[2])
        self.assertEqual(self.order(), ["C", "B", "A"])
        self.assertEqual(self.orders(), [1, 2, 3])

    def test_tag_swap_has_the_same_duplicate_guard(self):
        """标签管理里"上移/下移"走的是 swap_tag_order，同一个坑不能只修一半"""
        ids = [self.db.add_tag(name) for name in ("A", "B", "C")]
        with self.db.transaction() as conn:
            conn.execute('UPDATE tags SET sort_order = 1')

        def names():
            return [t['name'] for t in self.db.get_tags_with_category_name()]

        self.assertTrue(self.db.swap_tag_order(ids[0], ids[1]))
        self.assertEqual(names(), ["B", "A", "C"])
        self.assertFalse(self.db.swap_tag_order("没这个id", ids[0]))
        self.assertEqual(names(), ["B", "A", "C"])


class RefreshListboxRealTkTests(unittest.TestCase):
    """真实 Tk Listbox：see() 之后选中的那一行真的在可视区里（假替身证明不了这点）

    在子进程里跑真实 Tk（本机 Windows 有桌面会话），并顺带对照"旧写法"必然跳顶。
    """

    DRIVER = r'''
import json, sys
sys.path.insert(0, %(root)r)
import tkinter as tk
from main import refresh_listbox

items = [("id%%03d" %% i, "模特%%03d" %% i) for i in range(60)]
texts = [t for _i, t in items]
root = tk.Tk()
root.geometry("320x420")
box = tk.Listbox(root, height=20, exportselection=False)
box.pack(fill=tk.BOTH, expand=True)
root.update_idletasks()

def visible_texts(widget):
    first, last = widget.yview()
    total = max(1, widget.size())
    start = int(first * total)
    end = max(start + 1, int(last * total))
    return [widget.get(i) for i in range(start, min(end, total))]

def scenario(use_fix, select_index, moved_index, reorder=False):
    """select_index 处选中（视图已滚到该处）→ 模拟"上移一位" → 返回视图/选中/可视行。

    reorder=True 时把 moved_index 这一项与它上面一项换位，换位后它落在 moved_index-1。
    """
    assert moved_index >= 1
    moved_id = "id%%03d" %% moved_index
    box.delete(0, tk.END)
    for t in texts:
        box.insert(tk.END, t)
    box.selection_clear(0, tk.END)
    box.selection_set(select_index)
    box.see(select_index)
    root.update_idletasks()
    before = box.yview()
    if reorder:
        items[moved_index - 1], items[moved_index] = items[moved_index], items[moved_index - 1]
        texts[:] = [t for _i, t in items]
    if use_fix:
        refresh_listbox(box, items, selected_id=moved_id, follow=True)
    else:
        # 这是修复前的写法：刷新 + selection_set，没有 see()
        box.delete(0, tk.END)
        for t in texts:
            box.insert(tk.END, t)
        box.selection_set(moved_index - 1)
    root.update_idletasks()
    selection = box.curselection()
    return {
        "before": before,
        "after": box.yview(),
        "selected": texts[selection[0]] if selection else None,
        "visible": visible_texts(box),
    }

out = {
    "old": scenario(False, 30, 30, reorder=True),
    "new": scenario(True, 30, 30, reorder=True),
    "long": scenario(True, 55, 55, reorder=True),
    "near_top": scenario(True, 20, 5, reorder=True),
}
root.destroy()
print("RESULT " + json.dumps(out))
''' % {"root": PROJECT_ROOT}

    def _run_driver(self):
        cached = getattr(type(self), "_tk_result", None)
        if cached is None:
            proc = subprocess.run(
                [sys.executable, "-c", self.DRIVER],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=180,
            )
            if proc.returncode != 0:
                self.fail(f"真实 Tk 子进程失败:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            marker = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
            self.assertTrue(marker, f"没拿到结果:\n{proc.stdout}\n{proc.stderr}")
            cached = json.loads(marker[0][len("RESULT "):])
            type(self)._tk_result = cached
        return cached

    def test_moving_a_model_keeps_it_on_screen(self):
        result = self._run_driver()

        new = result["new"]
        self.assertEqual(new["selected"], "模特030")
        self.assertGreater(new["before"][0], 0.0, "前置条件：视图应已滚离最高点")
        self.assertIn("模特030", new["visible"], "上移后选中的模特必须还在画面里")
        self.assertGreater(new["after"][0], 0.0, "视图跳回最高点了")

        # 对照：修复前的写法（delete+insert+selection_set，不 see()）必然回到表头
        old = result["old"]
        self.assertEqual(old["after"][0], 0.0, "对照组应复现旧 BUG")
        self.assertNotIn("模特030", old["visible"])

    def test_deep_in_the_list_still_visible(self):
        result = self._run_driver()
        long_case = result["long"]
        self.assertEqual(long_case["selected"], "模特055")
        self.assertIn("模特055", long_case["visible"])

    def test_moving_an_item_far_up_keeps_scroll_context(self):
        """把列表中部的模特往上挪好几位（用户说的"调整顺序后跳到最高点"）"""
        case = self._run_driver()["near_top"]
        self.assertEqual(case["selected"], "模特005")
        self.assertIn("模特005", case["visible"])
        self.assertGreater(case["after"][0], 0.0, "长列表里上移后视图不该回到最高点")


if __name__ == "__main__":
    unittest.main()
