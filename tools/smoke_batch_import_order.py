"""真实端到端验证：批量导入的**入库顺序**必须等于自然序文件名顺序。

为什么需要真跑：`scan_media_paths` 的单测只证明"扫描列表是排好的"，
证明不了"入库顺序就是它"——中间还隔着 `_batch_import_worker` 的循环、
文件 ID 生成、以及序号子文件夹的分配。

做法：临时 CW_DATA_ROOT / CW_DB_PATH + 真 Tk + 真 Database，开真实的「批量导入」
对话框，填好源文件夹/模特后点「开始导入」，跑完再按 files.rowid 查回入库顺序
（rowid 是插入序，正是"进库顺序"）。

源文件夹用 1.jpg … 12.jpg：纯字符串序会得到 1,10,11,12,2,3…（旧的错误行为），
自然序是 1,2,3,…,12。所以这个用例能真正区分修复前后。
"""
import os
import sys
import tempfile
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

WORK = tempfile.mkdtemp(prefix="cw_import_smoke_")
DATA_ROOT = os.path.join(WORK, "data")
SRC = os.path.join(WORK, "src")
os.makedirs(DATA_ROOT, exist_ok=True)
os.makedirs(SRC, exist_ok=True)
os.environ["CW_DATA_ROOT"] = DATA_ROOT
os.environ["CW_DB_PATH"] = os.path.join(DATA_ROOT, "import_smoke.db")

import tkinter as tk  # noqa: E402
from PIL import Image  # noqa: E402

import main as main_module  # noqa: E402
from backend.data.database import Database  # noqa: E402
from main import ImageClassifierApp  # noqa: E402

COUNT = 12

# 导入完成后 worker 会弹 messagebox.showinfo，那是模态的：脚本没人点"确定"就会一直挂着。
# 这里换成记录型替身，同时把弹窗内容打印出来当断言素材。
DIALOGS = []


class _FakeMessagebox:
    def showinfo(self, title, message, **kw):
        DIALOGS.append(("info", title, message))
        return "ok"

    def showwarning(self, title, message, **kw):
        DIALOGS.append(("warn", title, message))
        return "ok"

    def showerror(self, title, message, **kw):
        DIALOGS.append(("error", title, message))
        return "ok"

    def askyesno(self, title, message, **kw):
        DIALOGS.append(("ask", title, message))
        return True


main_module.messagebox = _FakeMessagebox()


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def find(widget, cls, predicate=None):
    for w in walk(widget):
        try:
            if w.winfo_class() == cls and (predicate is None or predicate(w)):
                return w
        except Exception:
            continue
    return None


def find_dialog(root):
    """批量导入对话框没有被登记到 current_dialog，按控件特征在 Toplevel 里找它。"""
    for w in root.winfo_children():
        if w.winfo_class() != "Toplevel":
            continue
        if find(w, "TButton", lambda b: b.cget("text") == "开始导入") is not None:
            return w
    return None


def make_sources():
    for i in range(1, COUNT + 1):
        Image.new("RGB", (8, 8), (i * 10 % 256, 40, 90)).save(os.path.join(SRC, f"{i}.jpg"))


def main():
    make_sources()
    db = Database(background_count_repair=False)
    model_id = db.add_model("导入模特")

    root = tk.Tk()
    root.geometry("1400x900")
    app = ImageClassifierApp(root)
    root.update()

    app.open_batch_import_dialog()
    root.update()
    dialog = find_dialog(root)
    assert dialog is not None, "批量导入对话框没打开"
    dialog.grab_release()

    entry = find(dialog, "TEntry")
    assert entry is not None, "找不到源文件夹输入框"
    entry.delete(0, tk.END)
    entry.insert(0, SRC)

    combo = find(dialog, "TCombobox")
    assert combo is not None, "找不到模特下拉框"
    values = list(combo.cget("values"))
    assert "导入模特" in values, f"模特没出现在下拉框里: {values}"
    combo.current(values.index("导入模特"))

    start = find(dialog, "TButton", lambda w: w.cget("text") == "开始导入")
    assert start is not None, "找不到开始导入按钮"

    start.invoke()
    # 必须真的跑 mainloop：worker 线程用 root.after 回主线程，而 Tk 只允许在
    # "主循环正在运行"时注册 createcommand —— 用 root.update() 轮询会得到
    # RuntimeError: main thread is not in main loop。
    outcome = {"done": False, "timed_out": False}

    def watchdog():
        # worker 完成/取消后会把开始按钮放回可用状态
        if str(start.cget("state")) == "normal":
            outcome["done"] = True
            root.quit()
        else:
            root.after(100, watchdog)

    def on_timeout():
        outcome["timed_out"] = True
        root.quit()

    root.after(200, watchdog)
    root.after(120000, on_timeout)
    root.mainloop()
    root.update()

    if not outcome["done"]:
        print(f"超时：导入没结束（timed_out={outcome['timed_out']}）")
        return 1

    # 按 rowid（插入序）读回入库顺序
    rows = db._query(
        "SELECT original_file_name AS name FROM files ORDER BY rowid"
    )
    imported = [r["name"] for r in rows]
    expected = [f"{i}.jpg" for i in range(1, COUNT + 1)]
    plain = sorted(expected)   # 旧的纯字符串序，用于对照

    print(f"源文件夹文件数 : {COUNT}")
    print(f"入库文件数     : {len(imported)}")
    print(f"入库顺序       : {imported}")
    print(f"期望(自然序)   : {expected}")
    print(f"对照(纯字符串序): {plain}")

    failures = []
    if plain == expected:
        failures.append("用例无效：纯字符串序与自然序恰好相同，区分不出修复")
    if imported != expected:
        failures.append(f"入库顺序不是自然序：{imported}")

    # 序号子文件夹里的物理顺序也应与入库顺序一致
    subs = []
    for dirpath, _dirs, names in os.walk(os.path.join(DATA_ROOT, "good", model_id)):
        for n in names:
            subs.append((os.path.basename(dirpath), n))
    print(f"落盘文件数     : {len(subs)}")
    if len(subs) != COUNT:
        failures.append(f"落盘文件数与源不一致：{len(subs)} != {COUNT}")

    done = [d for d in DIALOGS if d[1] == "批量导入完成"]
    if not done:
        failures.append(f"没有收到完成提示，实际弹窗：{DIALOGS}")
    else:
        print("完成提示       :", done[0][2].replace("\n", " | "))
        if "失败 0 个" not in done[0][2]:
            failures.append(f"有导入失败的条目：{done[0][2]}")
    errors = [d for d in DIALOGS if d[0] in ("error", "warn")]
    if errors:
        failures.append(f"导入过程弹了错误/警告：{errors}")

    dialog.destroy()
    root.update()
    root.destroy()

    print("=" * 64)
    if failures:
        for item in failures:
            print("  ✗", item)
        return 1
    print("通过：批量导入按自然序文件名顺序入库（1,2,3,…,10,11,12）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
