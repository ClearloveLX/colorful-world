"""文件展示/导入顺序的**唯一实现**：资源管理器式的"自然序"（2.jpg 排在 10.jpg 前面）。

为什么需要它：这份顺序原本有三处副本，写法还不一样——
  - `main.py:scan_folder`（普通处理的图片列表）与视频预览列表：`_win_logical_cmp` 自然序；
  - `main.py:_batch_import_worker`（批量导入）：`sorted(names)` 纯字符串序，
    于是 `10.jpg` 排在 `2.jpg` 前面 —— 入库顺序和用户在普通列表里看到的顺序对不上，
    导进去的数据"乱乱的"（文件 ID 是逐个生成的，顺序错了就永久错了）。
  - `FileManager.get_image_files()` 用「按扩展名逐个 glob」收集，扩展名集合本身无序，
    返回顺序是随机的 —— 所以**任何**调用方都必须自己再排一次，不能直接用它的顺序。

调用方注入平台比较器（Windows 上 main.py 传 `Shlwapi.StrCmpLogicalW`），
所以本模块是纯函数、可在任意平台单测；`fallback_natural_cmp` 保证非 Windows 也有自然序。
"""
import functools
import os


def _char_type(ch):
    """字符分类：0=数字段 1=其它。数字段按数值比较，其它按大小写不敏感文本比较。"""
    return 0 if ch.isdigit() else 1


def _split_chunks(text):
    """把字符串切成 [(类型, 片段), ...]，数字与非数字交替，供"数字按值比较"使用。"""
    chunks = []
    for ch in text:
        kind = _char_type(ch)
        if chunks and chunks[-1][0] == kind:
            chunks[-1][1] += ch
        else:
            chunks.append([kind, ch])
    return chunks


def fallback_natural_cmp(a, b):
    """不依赖系统的自然序比较：数字段按数值，前导零多的排前面，文本段大小写不敏感。

    与 Windows 的 `StrCmpLogicalW` 逐对拍过（见 tests/test_batch_import_order.py）：
    `2.jpg < 10.jpg`、`IMG_2 < img_10`、`001.jpg < 01.jpg < 1.jpg`。
    只用于没有 Windows API 的场合（非 Windows 平台 / 注入的比较器抛异常）。
    """
    a_text, b_text = str(a), str(b)
    a_chunks, b_chunks = _split_chunks(a_text), _split_chunks(b_text)
    for (a_kind, a_part), (b_kind, b_part) in zip(a_chunks, b_chunks):
        if a_kind != b_kind:
            # 数字段排在文本段前面（"1a" < "a1"），与资源管理器一致
            return -1 if a_kind == 0 else 1
        if a_kind == 0:
            a_num, b_num = int(a_part), int(b_part)
            if a_num != b_num:
                return -1 if a_num < b_num else 1
            if a_part != b_part:
                # 数值相同、前导零不同：零多的排前面（"001" < "01" < "1"）。
                # 这里按"段"比而不是按整个文件名比长度 —— 后者会把
                # 1.jpg vs 01.mp4 判反（实测 StrCmpLogicalW 认为 1.jpg 更大）。
                return -1 if len(a_part) > len(b_part) else 1
        else:
            a_low, b_low = a_part.lower(), b_part.lower()
            if a_low != b_low:
                return -1 if a_low < b_low else 1
    # 各段"数值/忽略大小写"后都相等 —— 只剩下前导零与大小写的差别。
    # 收尾统一按原样字符串比较（与 StrCmpLogicalW 实测一致：小写在前，img_2 < IMG_10），
    # 这样大小写相同的文件名之间绝不会被判成不等，顺序也与输入顺序无关。
    if a_text != b_text:
        return -1 if a_text < b_text else 1
    return 0


def natural_order_cmp(injected=None):
    """返回一个 (a, b) -> int 的比较器：优先用注入的平台实现，不可用时退回本模块实现。

    `injected` 由调用方传入（main.py 传 `_win_logical_cmp`），这样本模块不必依赖
    ctypes / Windows，也能被注入假实现做测试。
    """
    if injected is not None:
        def compare(a, b):
            try:
                return injected(a, b)
            except Exception:
                return fallback_natural_cmp(a, b)
        return compare
    return fallback_natural_cmp


def path_basename(path):
    """取文件名；Windows 上同时容忍 `/` 与 `\\` 两种分隔符。"""
    return os.path.basename(str(path).replace('\\', '/'))


def sorted_paths_by_name(paths, compare=None):
    """按**文件名自然序**排序路径列表（整个文件夹树一个序列，不按子目录分组）。

    顺序规则（与普通处理的列表加载顺序一致）：
      1. 文件名自然序（`2.jpg` 在 `10.jpg` 前面）；
      2. 同名不同目录时用所在目录名做第二排序键 —— 只影响并列项，不会把子目录打散，
         因为经过第 1 条后同目录的文件本来就挨在一起。

    `compare` 传 `natural_order_cmp(...)` 的结果；不传则用本模块的兜底实现。
    """
    if not paths:
        return []
    try:
        compare = compare or fallback_natural_cmp
        def key(path):
            return functools.cmp_to_key(compare)(path_basename(path))
        # 两级排序：文件名在前、目录在后，避免同名的子目录项顺序随机
        return sorted(sorted(paths, key=lambda p: str(p)), key=key)
    except Exception:
        # 任何排序异常都不能让导入/扫描中断：退回大小写不敏感的字符串序
        return sorted(paths, key=lambda p: path_basename(p).lower())
