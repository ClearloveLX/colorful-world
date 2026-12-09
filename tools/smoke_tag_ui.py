# -*- coding: utf-8 -*-
"""一次性验证：用真实 Tk + 真实数据库跑一遍「标签管理」与「更改文件标签」。

验证的是这一轮改动的**操作**，不是外观：

1. 标签列表每一行现在是 `名字 · 分类  (数量)` —— 数量必须真的出现在行里；
2. 排序下拉：「使用最多」真的按数量从多到少，且上移/下移被禁用
   （按数量排序时还允许上移，等于拿两个不相邻的 sort_order 互换，界面不会有任何变化）；
3. 添加标签后底部状态条给反馈，**不弹模态框** —— 若有弹窗，本脚本会卡在 invoke() 上；
4. 对话框里的搜索：只搜出一条时回车直接勾上，底部提示 `已选 N 项`；
5. 对话框里回车保存、Esc 取消，落库结果正确；保存后不再弹「标签已更新」。

用法：.venv\\Scripts\\python.exe tools/smoke_tag_ui.py
"""
import os
import sqlite3
import sys
import tempfile
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

DATA_ROOT = tempfile.mkdtemp(prefix="cw_tag_smoke_")
os.environ["CW_DATA_ROOT"] = DATA_ROOT
DB_PATH = os.path.join(DATA_ROOT, "tag_smoke.db")
os.environ["CW_DB_PATH"] = DB_PATH

import tkinter as tk  # noqa: E402

from backend.data.database import Database  # noqa: E402
from main import ImageClassifierApp  # noqa: E402

failures = []


def check(condition, message):
    if not condition:
        failures.append(message)
        print("  ✗", message)
    else:
        print("  ✓", message)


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


def entries_of(root):
    out = []
    for widget in walk(root):
        try:
            if widget.winfo_class() == "TEntry":
                out.append(widget)
        except Exception:
            continue
    return out


def combobox_with_values(root, expected):
    for widget in walk(root):
        try:
            if widget.winfo_class() == "TCombobox" and list(widget.cget("values")) == expected:
                return widget
        except Exception:
            continue
    return None


def labels_text(root):
    texts = []
    for widget in walk(root):
        try:
            if widget.winfo_class() in ("TLabel", "Label"):
                texts.append(str(widget.cget("text")))
        except Exception:
            continue
    return texts


def pump(root, seconds=0.35):
    end = time.time() + seconds
    while time.time() < end:
        root.update()
        time.sleep(0.02)


def toplevels(root):
    return [w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]


def row_count(text):
    tail = text.rsplit("(", 1)
    if len(tail) != 2:
        return None
    try:
        return int(tail[1].rstrip(")"))
    except ValueError:
        return None


def main():
    db = Database(background_count_repair=False)
    cat_scene = db.add_tag_category("场景")
    cat_dress = db.add_tag_category("服装")
    tags = {
        "婚礼": (cat_scene, 40),
        "白纱": (cat_dress, 5),
        "街拍": (cat_scene, 0),
        "夜景": (None, 7),
    }
    ids = {}
    for name, (cid, _count) in tags.items():
        ids[name] = db.add_tag(name, category_id=cid)

    root = tk.Tk()
    root.geometry("1400x900")
    app = ImageClassifierApp(root)
    root.update()

    # file_count 由写路径增量维护，这里直接改列，模拟"这个标签用过多少次"。
    # 必须放在 App 建好之后：App 自己的 Database 会在初始化时校正计数，先写会被覆盖回 0。
    conn = sqlite3.connect(DB_PATH)
    for name, (_cid, count) in tags.items():
        conn.execute("UPDATE tags SET file_count = ? WHERE id = ?", (count, ids[name]))
    conn.commit()
    conn.close()

    # ── 1. 标签管理：行文案 ──────────────────────────────────────
    print("\n[标签管理] 打开窗口")
    app.open_tag_manager()
    root.update()
    manager = app.current_dialog
    assert manager is not None, "标签管理窗口没打开"
    manager.grab_release()
    box = find_listbox(manager)
    assert box is not None, "标签列表没建好"
    rows = [box.get(i) for i in range(box.size())]
    print("  列表:", rows)

    wedding = next((r for r in rows if r.startswith("婚礼")), None)
    night = next((r for r in rows if r.startswith("夜景")), None)
    check(wedding is not None and "· 场景" in wedding, "分类标签行带上分类名")
    check(wedding is not None and row_count(wedding) == 40, "行尾显示使用数量 (40)")
    check(night is not None and "· " not in night, "未分类标签不出现悬空分隔符")
    check(night is not None and row_count(night) == 7, "未分类标签同样显示数量")

    # ── 2. 排序下拉：使用最多 ────────────────────────────────────
    print("\n[标签管理] 切换排序为「使用最多」")
    combo = combobox_with_values(manager, ["分类顺序", "使用最多", "名称"])
    assert combo is not None, "找不到排序下拉框"
    move_up = find_button(manager, "上移")
    move_down = find_button(manager, "下移")
    check(move_up is not None and "disabled" not in move_up.state(), "分类顺序下上移可用")

    combo.set("使用最多")
    combo.event_generate("<<ComboboxSelected>>")
    root.update()
    rows = [box.get(i) for i in range(box.size())]
    counts = [row_count(r) for r in rows]
    print("  排序后:", [(r.split("  (")[0], c) for r, c in zip(rows, counts)])
    check(counts == sorted(counts, reverse=True), "按数量从多到少排序")
    check(move_up is not None and "disabled" in move_up.state(), "按数量排序时上移被禁用")
    check(move_down is not None and "disabled" in move_down.state(), "按数量排序时下移被禁用")

    combo.set("分类顺序")
    combo.event_generate("<<ComboboxSelected>>")
    root.update()
    check("disabled" not in move_up.state(), "切回分类顺序后上移恢复可用")

    # ── 3. 添加标签：状态条反馈、不弹窗 ──────────────────────────
    print("\n[标签管理] 新增标签（不应阻塞在弹窗上）")
    entries = entries_of(manager)
    add_entry = entries[0]
    add_entry.delete(0, tk.END)
    add_entry.insert(0, "新标签X")
    find_button(manager, "添加").invoke()
    root.update()
    status_texts = labels_text(manager)
    check(any("已添加标签：新标签X" in t for t in status_texts), "底部状态条给出「已添加标签」")
    new_rows = [box.get(i) for i in range(box.size())]
    check(any(r.startswith("新标签X") for r in new_rows), "新标签出现在列表里")

    # ── 4. 关闭标签管理（Esc） ───────────────────────────────────
    # 键盘事件必须发给"有焦点的那个窗口"，直接发给 Toplevel 在无焦点的脚本环境里会被丢掉
    manager.focus_force()
    root.update()
    (manager.focus_get() or manager).event_generate("<Escape>")
    pump(root, 0.3)
    check(app.current_dialog is None, "Esc 关闭标签管理窗口并清空 current_dialog")

    # ── 5. 更改文件标签对话框 ────────────────────────────────────
    print("\n[更改标签] 打开对话框")
    sample = os.path.join(DATA_ROOT, "sample.jpg")
    with open(sample, "wb") as fh:
        fh.write(b"\xff\xd8\xff\xe0" + b"0" * 64)
    file_id = db.add_file(sample, "sample.jpg", file_size=os.path.getsize(sample))
    app.open_tag_edit_dialog(file_id, root)
    pump(root, 0.3)
    dialogs = [w for w in toplevels(root) if "更改文件标签" in w.title()]
    assert dialogs, "更改标签对话框没打开"
    dialog = dialogs[0]
    dialog.grab_release()
    dialog.focus_force()
    dialog.update()

    search = entries_of(dialog)[0]
    search.delete(0, tk.END)
    search.insert(0, "白纱")
    pump(root, 0.4)  # 等 140ms 防抖渲染
    check(any("已选 0 项" in t or "未选标签" in t for t in labels_text(dialog)), "初始提示为未选标签")

    # 键盘事件要发给真正有焦点的那个控件，否则 Windows 下会被转到焦点窗口
    search.focus_set()
    root.update()
    search.event_generate("<Return>")
    pump(root, 0.25)
    hints = [t for t in labels_text(dialog) if t.startswith("已选")]
    print("  提示:", hints)
    check(any("已选 1 项：白纱" in t for t in hints), "搜索唯一结果回车即勾选，提示实时更新")

    # 回车保存：焦点不在搜索框（绑定在对话框上的 KeyPress）
    checkbuttons = [w for w in walk(dialog) if w.winfo_class() == "TCheckbutton"]
    assert checkbuttons, "对话框里没有复选框"
    checkbuttons[0].focus_set()
    root.update()
    checkbuttons[0].event_generate("<Return>")
    pump(root, 0.3)
    saved = [t["name"] for t in db.get_file_tags(file_id)]
    print("  落库标签:", saved)
    check(saved == ["白纱"], "回车保存后数据库里只有一个标签")
    check(not [w for w in toplevels(root) if "更改文件标签" in w.title()], "保存后对话框关闭")

    # ── 6. Esc 取消不落库 ───────────────────────────────────────
    print("\n[更改标签] Esc 取消")
    app.open_tag_edit_dialog(file_id, root)
    pump(root, 0.3)
    dialogs = [w for w in toplevels(root) if "更改文件标签" in w.title()]
    assert dialogs, "第二次打开失败"
    dialog = dialogs[0]
    dialog.grab_release()
    dialog.focus_force()
    search = entries_of(dialog)[0]
    search.delete(0, tk.END)
    search.insert(0, "婚礼")
    pump(root, 0.4)
    search.focus_set()
    root.update()
    search.event_generate("<Return>")
    pump(root, 0.25)
    (dialog.focus_get() or dialog).event_generate("<Escape>")
    pump(root, 0.3)
    saved = [t["name"] for t in db.get_file_tags(file_id)]
    print("  落库标签:", saved)
    check(saved == ["白纱"], "Esc 取消不写入数据库")
    check(not [w for w in toplevels(root) if "更改文件标签" in w.title()], "Esc 关闭对话框")

    # ── 7. 批量导入：标签搜索 + 回车勾选 ────────────────────────
    print("\n[批量导入] 标签搜索")
    app.open_batch_import_dialog()
    pump(root, 0.3)
    dialogs = [w for w in toplevels(root) if "批量导入" in w.title()]
    assert dialogs, "批量导入窗口没打开"
    batch = dialogs[0]
    batch.grab_release()
    batch.focus_force()
    root.update()
    before_checks = [w for w in walk(batch) if w.winfo_class() == "TCheckbutton"]
    search = [w for w in entries_of(batch) if str(w.cget("width")) == "18"]
    assert search, "批量导入窗口里没有标签搜索框"
    search = search[0]
    search.delete(0, tk.END)
    search.insert(0, "白纱")
    pump(root, 0.4)
    after_checks = [w for w in walk(batch) if w.winfo_class() == "TCheckbutton"]
    # 过滤后只剩「白纱」一个复选框（其余选项是递归/跳过MD5/剪切，属于"不再有标签项"的部分）
    tag_checks = [w for w in after_checks if "白纱" in str(w.cget("text"))]
    check(len(tag_checks) == 1, "搜索后只剩匹配的标签")
    check(len(after_checks) < len(before_checks), "搜索确实把别的标签滤掉了")
    search.focus_set()
    root.update()
    search.event_generate("<Return>")
    pump(root, 0.3)
    hints = labels_text(batch)
    check(any("已选 1 项：白纱" in t for t in hints), "回车勾选后底部显示已选 1 项")
    batch.destroy()
    pump(root, 0.2)

    root.destroy()

    print("\n" + "=" * 60)
    if failures:
        print("发现问题:")
        for item in failures:
            print("  ✗", item)
        return 1
    print("全部通过：标签行文案 / 数量排序 / 非阻塞反馈 / 搜索直选 / 回车保存 / Esc 取消")
    return 0


if __name__ == "__main__":
    sys.exit(main())




