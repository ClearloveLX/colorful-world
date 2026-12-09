# -*- coding: utf-8 -*-
"""标签操作的纯逻辑：列表文案、排序、搜索、已选摘要。

为什么单独一个模块：这几天要改的两处标签界面（桌面端「标签管理」窗口、
「更改文件标签」对话框）里，真正值钱的规则都不是 Tk 代码 ——
"列表一行该显示什么"、"按使用量排序时还能不能上移"、"搜索只剩一条时回车应不应该直选"，
全都是纯函数。放进这里就能被 pytest 逐条钉住；`main.py` 只负责把控件接到这些函数上。

约束：本模块**不 import tkinter**（本机也没有 tkinter），可以跨平台单测。
"""
from __future__ import annotations

import locale
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

UNCATEGORIZED_LABEL = "未分类"

#: 列表排序方式 → 中文标签（下拉框直接用它，顺序即 UI 顺序）
SORT_LABELS: Dict[str, str] = {
    "default": "分类顺序",
    "count": "使用最多",
    "name": "名称",
}

#: 只有「分类顺序」与落库的 tags.sort_order 一致，其余排序都不能上移/下移
ORDER_BY_FIELD = "default"


_COLLATION: Optional[str] = None
_COLLATION_TRIED = False


def pinyin_collation_available() -> bool:
    """按中文习惯（拼音）排序是否可用。

    Windows 的 `Chinese_China.936` 排序规则会把「阿、白纱、测试、婚礼、街拍、夜景」
    排成 a / bai / ce / hun / jie / ye —— 也就是用户心里那个顺序；
    而 Unicode 码点序给的是「夜景、婚礼、测试、白纱、街拍、阿」，读起来完全随机。
    非 Windows 或缺少该 locale 时退回码点序，行为确定、不报错。
    """
    global _COLLATION, _COLLATION_TRIED
    if _COLLATION_TRIED:
        return _COLLATION is not None
    _COLLATION_TRIED = True
    try:
        current = locale.setlocale(locale.LC_COLLATE)
    except locale.Error:
        current = None
    for candidate in ("Chinese_China.936", "zh_CN.GBK", "zh_CN.UTF-8"):
        try:
            locale.setlocale(locale.LC_COLLATE, candidate)
            _COLLATION = candidate
            break
        except locale.Error:
            continue
    if _COLLATION is None and current:
        # 保持原状：探测失败不能把进程的排序规则改坏
        try:
            locale.setlocale(locale.LC_COLLATE, current)
        except locale.Error:
            pass
    return _COLLATION is not None


def name_sort_key(name: str) -> str:
    """名称排序键：有中文排序规则时用拼音，否则用码点（确定、可复现）。"""
    text = str(name or "")
    if pinyin_collation_available():
        try:
            return locale.strxfrm(text)
        except locale.Error:
            return text
    return text


def tag_row_label(tag: Dict[str, Any], show_count: bool = True) -> str:
    """标签列表的一行：`名字 · 分类  (123)`。

    数量放在最后、用括号包住：标签名本身可能带括号（比如「花絮(2)」），
    把数量用两个空格隔开、独立成段，扫视时才不会被名字里的数字带偏。
    """
    name = str(tag.get("name") or "").strip()
    parts = [name]
    category = (tag.get("category_name") or "").strip()
    if category:
        parts.append(category)
    label = " · ".join(p for p in parts if p)
    if show_count:
        count = tag.get("file_count")
        if count is not None:
            label = f"{label}  ({int(count)})"
    return label


def sort_tags(tags: Sequence[Dict[str, Any]], order: str = "default") -> List[Dict[str, Any]]:
    """排序：默认保持数据库的（分类 sort_order → 标签 sort_order）顺序。

    `count` 只用 tags.file_count（写路径增量维护的列），不在这里现算 ——
    实时聚合要扫 file_tags ∪ model_tags×file_models，几十万行，每敲一次键都算不起。
    """
    rows = list(tags)
    if order == "count":
        return sorted(rows, key=lambda t: (-int(t.get("file_count") or 0), str(t.get("name") or "")))
    if order == "name":
        return sorted(rows, key=lambda t: name_sort_key(str(t.get("name") or "")))
    return rows


def matches_tag_query(tag: Dict[str, Any], query: str) -> bool:
    """搜索：标签名 / 分类名 / 简介 任一命中即可，大小写不敏感。"""
    q = (query or "").strip().casefold()
    if not q:
        return True
    haystack = " ".join(
        str(tag.get(key) or "") for key in ("name", "category_name", "description")
    ).casefold()
    return q in haystack


def filter_tags(tags: Iterable[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
    return [t for t in tags if matches_tag_query(t, query)]


def group_tags(tags: Sequence[Dict[str, Any]]) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """按分类分组，分组顺序 = 首次出现顺序（后端已按分类 sort_order 排好），未分类垫底。

    未分类垫底而不是按出现位置排：分类是用户自己排过的，未分类是"还没归类"，
    排在最后才符合扫视顺序（它从来不是用户想先找的那一组）。
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for tag in tags:
        label = (tag.get("category_name") or "").strip() or UNCATEGORIZED_LABEL
        groups.setdefault(label, []).append(tag)
    ordered = [(label, rows) for label, rows in groups.items() if label != UNCATEGORIZED_LABEL]
    if UNCATEGORIZED_LABEL in groups:
        ordered.append((UNCATEGORIZED_LABEL, groups[UNCATEGORIZED_LABEL]))
    return ordered


def only_match(tags: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """搜索只剩一条时返回它（回车直选）；0 条或多于 1 条返回 None。"""
    return tags[0] if len(tags) == 1 else None


def toggle_selection(selected_ids: Iterable[str], tag_id: str) -> List[str]:
    """勾选 / 取消勾选。返回**有序**列表（按勾选先后），保存时顺序稳定、可复现。"""
    current = list(dict.fromkeys(selected_ids))
    if tag_id in current:
        current.remove(tag_id)
    else:
        current.append(tag_id)
    return current


def summarize_selection(names: Sequence[str], limit: int = 3) -> str:
    """已选摘要：`婚礼、白纱、街拍 +2`；空选择返回空串。"""
    rows = [n for n in names if n]
    if not rows:
        return ""
    head = rows[: max(1, limit)]
    rest = len(rows) - len(head)
    return "、".join(head) + (f" +{rest}" if rest > 0 else "")


def selection_hint(selected_names: Sequence[str]) -> str:
    """对话框底部的一行状态：`已选 2 项：婚礼、白纱`。"""
    rows = [n for n in selected_names if n]
    if not rows:
        return "未选标签"
    return f"已选 {len(rows)} 项：{summarize_selection(rows)}"


def can_reorder(order: str) -> bool:
    """只有按「分类顺序」显示时，上移/下移才有意义。

    按使用量/名称排序时列表顺序与 tags.sort_order 无关，这时候"上移"会拿两个
    不相邻的 sort_order 互换个值 —— 界面没有变化（列表仍按数量排），用户以为是坏的。
    直接把按钮禁用，比让它做无意义的事更好。
    """
    return order == ORDER_BY_FIELD
