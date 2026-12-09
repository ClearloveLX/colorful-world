"""一次性验证：用真实 Tk + 真实数据库跑一遍「模特管理」窗口。

不依赖手工点击：创建真实窗口后遍历控件树拿到「上移 / 下移 / 按分类排序」按钮并 invoke()，
断言 (a) 选中项跟着模特走、(b) 视图没有跳回最高点、(c) 排序结果真的落库。
"""
import os
import sys
import tempfile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

DATA_ROOT = tempfile.mkdtemp(prefix="cw_gui_smoke_")
os.environ["CW_DATA_ROOT"] = DATA_ROOT
os.environ["CW_DB_PATH"] = os.path.join(DATA_ROOT, "gui_smoke.db")

import tkinter as tk  # noqa: E402

from backend.data.database import Database  # noqa: E402
from main import ImageClassifierApp, collect_model_rows, build_model_type_sort_key  # noqa: E402


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def find_button(root, text):
    for widget in walk(root):
        try:
            if widget.winfo_class() in ("TButton", "Button") and widget.cget("text") == text:
                return widget
        except Exception:
            continue
    return None


def find_listbox(root):
    for widget in walk(root):
        if widget.winfo_class() == "Listbox":
            return widget
    return None


def visible_texts(box):
    first, last = box.yview()
    total = max(1, box.size())
    start, end = int(first * total), max(int(first * total) + 1, int(last * total))
    return [box.get(i) for i in range(start, min(end, total))]


def main():
    # 1) 造数据：3 个分类 + 未分类，条数要够多才会出现滚动条（否则视图本来就在顶部）
    db = Database(background_count_repair=False)
    t_alpha = db.add_model_type("分类甲")
    t_beta = db.add_model_type("分类乙")
    ids = {}
    for i in range(1, 121):
        name = f"模特{i:03d}"
        model_id = db.add_model(name)
        ids[name] = model_id
        if i % 3 == 0:
            db.update_model_type_id(model_id, t_alpha)
        elif i % 3 == 1:
            db.update_model_type_id(model_id, t_beta)

    root = tk.Tk()
    root.geometry("1400x900")
    app = ImageClassifierApp(root)
    root.update()

    app.open_model_manager()
    root.update()
    dialog = app.current_dialog
    assert dialog is not None, "模特管理窗口没打开"
    dialog.grab_release()

    box = find_listbox(dialog)
    assert box is not None and box.size() >= 120, f"列表没建好: size={box.size() if box else None}"
    print("列表条数:", box.size())
    print("首行文本:", box.get(0))
    print("可视行数:", len(visible_texts(box)))
    assert len(visible_texts(box)) < box.size(), "列表没出现滚动条，测不出视图跳顶"

    failures = []

    # 2) 选中列表深处的一项（本身要滚动才能看到），把它上移一位：
    #    视图必须跟着它，不许回到最高点
    target_index = 88
    box.selection_clear(0, tk.END)
    box.selection_set(target_index)
    box.see(target_index)
    box.event_generate("<<ListboxSelect>>")
    root.update()
    before_y = box.yview()[0]
    before_text = box.get(target_index)
    print(f"\n[上移] 前: index={target_index} text={before_text} yview={before_y:.3f}")
    assert before_y > 0.05, f"前置条件：视图应已滚离最高点，实际 yview={before_y}"

    find_button(dialog, "上移").invoke()
    root.update()
    after_y = box.yview()[0]
    selected = box.curselection()
    sel_text = box.get(selected[0]) if selected else None
    print(f"[上移] 后: index={selected} text={sel_text} yview={after_y:.3f}")
    print("       可视行:", visible_texts(box)[:3], "...")
    if sel_text != before_text:
        failures.append(f"上移后选中的模特变了: {before_text} -> {sel_text}")
    if sel_text not in visible_texts(box):
        failures.append(f"上移后 {sel_text} 不在可视区")
    if after_y == 0.0:
        failures.append("上移后视图跳回了最高点（这就是要修的 BUG）")

    # 3) 下移两次（每次触发一次 <<ListboxSelect>> 刷新），视图同样要稳住
    for step in range(2):
        find_button(dialog, "下移").invoke()
        root.update()
        selected = box.curselection()
        sel_text = box.get(selected[0]) if selected else None
        y = box.yview()[0]
        print(f"[下移{step + 1}] text={sel_text} yview={y:.3f} 可视={visible_texts(box)[:2]}")
        if sel_text != before_text:
            failures.append(f"下移{step + 1} 后选中的模特变了: {before_text} -> {sel_text}")
        if sel_text not in visible_texts(box):
            failures.append(f"下移{step + 1} 后 {sel_text} 不在可视区")
        if y == 0.0:
            failures.append(f"下移{step + 1} 后视图跳回了最高点")

    # 4) 按分类排序：结果落库，且列表顺序与库一致、选中项保持可见
    before_order = [m["name"] for m in db.get_all_models()]
    find_button(dialog, "按分类排序").invoke()
    root.update()
    after_order = [m["name"] for m in db.get_all_models()]
    models, _names = collect_model_rows(db)
    type_orders = {t["id"]: t["sort_order"] for t in db.get_all_model_types()}
    expected = [m["name"] for m in sorted(models, key=lambda m: __import__("main").model_type_sort_key(m, type_orders))]
    listed = [box.get(i).split(" · ")[0].replace("（无效）", "") for i in range(box.size())]
    print("\n[按分类排序] 排序前:", before_order[:6], "...")
    print("[按分类排序] 排序后:", after_order[:6], "...")
    print("[按分类排序] 列表前几行:", [box.get(i) for i in range(3)])
    if after_order != expected:
        failures.append(f"落库顺序与分类排序不一致:\n  库={after_order}\n  期望={expected}")
    if listed != expected:
        failures.append(f"列表顺序与库不一致:\n  列表={listed[:8]}\n  库={expected[:8]}")
    selected = box.curselection()
    sel_text = box.get(selected[0]) if selected else None
    print("[按分类排序] 排序后选中:", sel_text, "可视=", visible_texts(box)[:2])
    if sel_text != before_text:
        failures.append(f"排序后选中的模特变了: {before_text} -> {sel_text}")
    # 排序会把列表整段重排，选中项可能从列表末尾挪到最前面 —— 关键是视图要跟过去
    if sel_text not in visible_texts(box):
        failures.append(f"按分类排序后选中的 {sel_text} 不在可视区")

    # 5) 标签管理走的是同一套刷新逻辑，同样验证一遍
    dialog.destroy()
    root.update()
    for i in range(1, 121):
        db.add_tag(f"标签{i:03d}")
    app.open_tag_manager()
    root.update()
    tag_dialog = app.current_dialog
    assert tag_dialog is not None, "标签管理窗口没打开"
    tag_dialog.grab_release()
    tag_box = find_listbox(tag_dialog)
    assert tag_box is not None and tag_box.size() >= 120, "标签列表没建好"
    tag_index = 88
    tag_box.selection_clear(0, tk.END)
    tag_box.selection_set(tag_index)
    tag_box.see(tag_index)
    tag_box.event_generate("<<ListboxSelect>>")
    root.update()
    tag_before_y = tag_box.yview()[0]
    tag_before_text = tag_box.get(tag_index)
    print(f"\n[标签上移] 前: index={tag_index} text={tag_before_text} yview={tag_before_y:.3f}")
    if tag_before_y <= 0.05:
        failures.append(f"标签列表没滚动起来: yview={tag_before_y}")
    find_button(tag_dialog, "上移").invoke()
    root.update()
    tag_sel = tag_box.curselection()
    tag_sel_text = tag_box.get(tag_sel[0]) if tag_sel else None
    tag_after_y = tag_box.yview()[0]
    print(f"[标签上移] 后: index={tag_sel} text={tag_sel_text} yview={tag_after_y:.3f}")
    if tag_sel_text != tag_before_text:
        failures.append(f"标签上移后选中项变了: {tag_before_text} -> {tag_sel_text}")
    if tag_sel_text not in visible_texts(tag_box):
        failures.append(f"标签上移后 {tag_sel_text} 不在可视区")
    if tag_after_y == 0.0:
        failures.append("标签上移后视图跳回了最高点")
    tag_dialog.destroy()
    root.update()

    # 6) 关窗不报错
    root.destroy()

    print("\n" + "=" * 60)
    if failures:
        print("发现问题:")
        for item in failures:
            print("  ✗", item)
        return 1
    print("全部通过：上移/下移/按分类排序都不再让画面跳到最高点")
    return 0


if __name__ == "__main__":
    sys.exit(main())
