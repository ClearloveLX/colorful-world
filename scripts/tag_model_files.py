#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""给某个模特名下的**所有作品**批量打上指定标签（写 file_tags + 维护 tags.file_count）。

为什么单独写脚本而不用 Web/GUI：批量标签入口只接受"当前勾选的若干条"，
而这里要处理的是整个模特（数千条），走 UI 需要反复翻页勾选。

用法：
    python scripts/tag_model_files.py --model "ComfyUI自制" --tag ComfyUI            # 执行
    python scripts/tag_model_files.py --model "ComfyUI自制" --tag ComfyUI --dry-run  # 只统计不写库
    python scripts/tag_model_files.py --model X --tag A --tag B                      # 一次打多个标签
    python scripts/tag_model_files.py --model X --tag "A,B"                          # 逗号分隔等价写法
    python scripts/tag_model_files.py --model X --tag Y --create-tag                 # 标签不存在时创建
    python scripts/tag_model_files.py --models 2>/dev/null                           # 见下
    python scripts/tag_model_files.py --list-tags                                    # 先看有哪些标签（带使用量）
    python scripts/tag_model_files.py --list-models                                  # 先看有哪些模特
    python scripts/tag_model_files.py --model X --tag Y --db D:\\path\\image_classifier.db

安全约束（与 backend/data/database.py 的写路径一致）：
  * 写库前用 sqlite3 在线备份 API 生成一致性快照（直接 copy2 会因为 WAL 丢掉最近提交）。
  * 整个写入是一个 BEGIN IMMEDIATE 事务；任何异常 rollback，半个状态不落库。
  * `INSERT OR IGNORE` 保证重复执行幂等（file_tags 有 (file_id, tag_id) 唯一约束）。
  * tags.file_count 按"直接关联 ∪ 通过模特继承"重算，不是简单 +N —— 与
    Database.recalc_tag_file_counts() 的口径完全一致，重复执行不会累加。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
import uuid
from datetime import datetime
from difflib import get_close_matches
from typing import Iterable, List, Optional, Sequence

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

#: 写库时每批大概多少条（只为进度可见；事务仍然是整批一个）
BATCH_SIZE = 2000


# ── 纯函数（可单测，不碰数据库） ─────────────────────────────────


def split_tag_args(values: Optional[Sequence[str]]) -> List[str]:
    """把 --tag 的多次出现与逗号写法合并、去重、保序。"""
    names: List[str] = []
    for raw in values or []:
        if raw is None:
            continue
        for part in str(raw).replace("，", ",").split(","):
            name = part.strip()
            if name and name not in names:
                names.append(name)
    return names


def chunks(items: Sequence, size: int = BATCH_SIZE) -> Iterable[Sequence]:
    """按批切分；size <= 0 时整批返回（便于测试与异常输入）。"""
    if size <= 0:
        yield items
        return
    for start in range(0, len(items), size):
        yield items[start:start + size]


def suggest_names(missing: str, candidates: Iterable[str], limit: int = 3) -> List[str]:
    """名字打错时给出近似项（difflib，纯字符串，不猜语义）。"""
    pool = [c for c in candidates if c]
    return get_close_matches(missing, pool, n=limit, cutoff=0.5)


def format_count_rows(rows: Sequence[dict], limit: int = 20) -> List[str]:
    """`标签名 · 分类  (123)` 的表格行：按使用量倒序，最多 limit 行。"""
    ordered = sorted(rows, key=lambda r: (-int(r.get("count") or 0), str(r.get("name") or "")))
    lines = []
    for row in ordered[:limit]:
        category = row.get("category") or "未分类"
        lines.append(f"  {row.get('name', '')}  ·  {category}  ({int(row.get('count') or 0)})")
    if len(ordered) > limit:
        lines.append(f"  … 还有 {len(ordered) - limit} 项（--limit 调整）")
    return lines


def progress_line(done: int, total: int) -> str:
    """一行进度：`写入 2000/5321 (37%)`。没有终端进度条依赖，日志里也读得懂。"""
    total = max(int(total), 1)
    pct = min(100, int(round(done * 100 / total)))
    return f"写入 {done}/{total} ({pct}%)"


# ── 数据库 ───────────────────────────────────────────────────────


def resolve_db_path(explicit: Optional[str]) -> str:
    if explicit:
        return os.path.abspath(explicit)
    env_db = os.environ.get("CW_DB_PATH")
    if env_db and env_db.strip():
        return os.path.abspath(env_db.strip())
    return os.path.join(REPO_ROOT, "data", "image_classifier.db")


def backup_snapshot(src: str, busy_timeout_ms: int) -> str:
    """用在线备份 API 生成一致性快照（WAL 下 copy2 可能丢掉最近的提交）。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = f"{src}.bak-tag-{stamp}"
    srcconn = sqlite3.connect(src, timeout=busy_timeout_ms / 1000)
    try:
        dstconn = sqlite3.connect(dst)
        try:
            srcconn.backup(dstconn)
        finally:
            dstconn.close()
    finally:
        srcconn.close()
    return dst


def find_one(conn: sqlite3.Connection, table: str, name: str) -> Optional[sqlite3.Row]:
    rows = conn.execute(f"SELECT * FROM {table} WHERE name = ?", (name,)).fetchall()
    if len(rows) > 1:
        raise SystemExit(f"[错误] {table} 里有 {len(rows)} 个同名记录 '{name}'，请改用模糊匹配手工确认")
    return rows[0] if rows else None


def list_names(conn: sqlite3.Connection, table: str) -> List[str]:
    return [row[0] for row in conn.execute(f"SELECT name FROM {table} ORDER BY name")]


def tag_rows_with_counts(conn: sqlite3.Connection) -> List[dict]:
    rows = conn.execute(
        """SELECT t.name AS name, COALESCE(c.name, '') AS category, COALESCE(t.file_count, 0) AS count
           FROM tags t LEFT JOIN tag_categories c ON c.id = t.category_id"""
    ).fetchall()
    return [dict(r) for r in rows]


def model_rows_with_counts(conn: sqlite3.Connection) -> List[dict]:
    rows = conn.execute(
        """SELECT m.name AS name, COUNT(DISTINCT fm.file_id) AS count
           FROM models m LEFT JOIN file_models fm ON fm.model_id = m.id
           GROUP BY m.id"""
    ).fetchall()
    return [dict(r) for r in rows]


def recalc_tag_file_count(conn: sqlite3.Connection, tag_id: str) -> int:
    """口径与 Database.recalc_tag_file_counts() 完全一致：直接关联 ∪ 模特继承。"""
    value = conn.execute(
        """SELECT COUNT(DISTINCT file_id) FROM (
               SELECT file_id FROM file_tags WHERE tag_id = ?
               UNION
               SELECT fm.file_id FROM model_tags mt
               JOIN file_models fm ON fm.model_id = mt.model_id
               WHERE mt.tag_id = ?
           )""",
        (tag_id, tag_id),
    ).fetchone()[0]
    return int(value or 0)


# ── 主流程 ───────────────────────────────────────────────────────


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="给某个模特名下的所有作品批量打标签（幂等、事务安全、写前自动备份）",
        epilog="例：python scripts/tag_model_files.py --model \"ComfyUI自制\" --tag ComfyUI --dry-run",
    )
    ap.add_argument("--model", action="append", default=[], help="模特名（精确匹配，可重复 / 逗号分隔）")
    ap.add_argument("--tag", action="append", default=[], help="标签名（精确匹配，可重复 / 逗号分隔）")
    ap.add_argument("--db", default=None, help="数据库路径，默认 CW_DB_PATH 或 项目 data/image_classifier.db")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库不备份")
    ap.add_argument("--no-backup", action="store_true", help="跳过备份（不建议）")
    ap.add_argument("--create-tag", action="store_true", help="标签不存在时创建")
    ap.add_argument("--list-tags", action="store_true", help="列出全部标签及使用量后退出")
    ap.add_argument("--list-models", action="store_true", help="列出全部模特及作品数后退出")
    ap.add_argument("--limit", type=int, default=40, help="--list-* 输出条数上限（默认 40）")
    ap.add_argument("--quiet", action="store_true", help="只打印最终结果")
    args = ap.parse_args(argv)

    model_names = split_tag_args(args.model)
    tag_names = split_tag_args(args.tag)
    db_path = resolve_db_path(args.db)
    if not os.path.isfile(db_path):
        raise SystemExit(f"[错误] 数据库不存在: {db_path}")

    busy_ms = 60000
    conn = sqlite3.connect(db_path, timeout=busy_ms / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    started = time.time()
    try:
        conn.execute(f"PRAGMA busy_timeout = {busy_ms}")

        # 只列清单时：不需要 --model / --tag，也不写库
        if args.list_tags or args.list_models:
            if args.list_models:
                print(f"模特（共 {len(model_rows_with_counts(conn))} 个）：")
                for line in format_count_rows(model_rows_with_counts(conn), args.limit):
                    print(line)
            if args.list_tags:
                rows = tag_rows_with_counts(conn)
                print(f"标签（共 {len(rows)} 个）：")
                for line in format_count_rows(rows, args.limit):
                    print(line)
            return 0

        if not model_names or not tag_names:
            raise SystemExit(
                "[错误] 需要 --model 与 --tag；先跑 --list-models / --list-tags 确认名字"
            )

        # ── 解析模特 ────────────────────────────────────────────
        model_ids = []
        known_models = list_names(conn, "models")
        for name in model_names:
            row = find_one(conn, "models", name)
            if row is None:
                hint = suggest_names(name, known_models)
                tip = f"；相近的有：{'、'.join(hint)}" if hint else ""
                raise SystemExit(f"[错误] 找不到模特 '{name}'{tip}")
            model_ids.append((name, row["id"]))

        # ── 解析标签（不存在时可创建） ───────────────────────────
        known_tags = list_names(conn, "tags")
        tag_ids = []
        for name in tag_names:
            row = find_one(conn, "tags", name)
            if row is None:
                if not args.create_tag:
                    hint = suggest_names(name, known_tags)
                    tip = f"；相近的有：{'、'.join(hint)}" if hint else ""
                    raise SystemExit(f"[错误] 找不到标签 '{name}'{tip}（加 --create-tag 可创建）")
                if args.dry_run:
                    print(f"[dry-run] 标签 '{name}' 不存在，正式执行时会创建")
                    tag_ids.append((name, None))
                    continue
                now = datetime.now().isoformat()
                next_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM tags").fetchone()[0] or 1
                tag_id = uuid.uuid4().hex
                with_conn = sqlite3.connect(db_path, timeout=busy_ms / 1000)
                with_conn.execute(
                    "INSERT INTO tags (id, name, created_at, updated_at, sort_order, is_active, file_count)"
                    " VALUES (?,?,?,?,?,1,0)",
                    (tag_id, name, now, now, next_order),
                )
                with_conn.commit()
                with_conn.close()
                print(f"[创建标签] {name} id={tag_id} sort_order={next_order}")
                tag_ids.append((name, tag_id))
            else:
                tag_ids.append((name, row["id"]))

        # ── 统计 ────────────────────────────────────────────────
        plan = []
        for model_name, model_id in model_ids:
            total = conn.execute("SELECT COUNT(*) FROM file_models WHERE model_id = ?", (model_id,)).fetchone()[0]
            distinct = conn.execute(
                "SELECT COUNT(DISTINCT file_id) FROM file_models WHERE model_id = ?", (model_id,)
            ).fetchone()[0]
            print(f"模特: {model_name}  id={model_id}  归属记录={total}  去重作品={distinct}")
            for tag_name, tag_id in tag_ids:
                pending = [] if tag_id is None else [
                    r[0]
                    for r in conn.execute(
                        """SELECT DISTINCT fm.file_id FROM file_models fm
                           WHERE fm.model_id = ?
                             AND NOT EXISTS (SELECT 1 FROM file_tags ft
                                             WHERE ft.file_id = fm.file_id AND ft.tag_id = ?)""",
                        (model_id, tag_id),
                    )
                ]
                plan.append({
                    "model_name": model_name,
                    "model_id": model_id,
                    "tag_name": tag_name,
                    "tag_id": tag_id,
                    "total": distinct,
                    "pending": pending,
                })
                if tag_id is not None:
                    print(f"  标签 '{tag_name}': 待新增 {len(pending)} 条 / 已有标签的不重复插入")

        if args.dry_run:
            print("\n[dry-run] 未写库、未备份。以上为正式执行时会发生的改动。")
            return 0

        pending_total = sum(len(item["pending"]) for item in plan)
        if pending_total == 0:
            print("\n没有需要新增的关联（这些作品已经全部带有目标标签）")
            return 0

        # ── 备份 ────────────────────────────────────────────────
        if not args.no_backup:
            backup_path = backup_snapshot(db_path, busy_ms)
            size_mb = os.path.getsize(backup_path) / (1024 * 1024)
            print(f"已备份: {backup_path} ({size_mb:.1f} MB)")

        # ── 写入（一个事务） ────────────────────────────────────
        now = datetime.now().isoformat()
        written = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            for item in plan:
                if not item["pending"] or item["tag_id"] is None:
                    continue
                for batch in chunks(item["pending"]):
                    conn.executemany(
                        "INSERT OR IGNORE INTO file_tags (id, file_id, tag_id, created_at) VALUES (?,?,?,?)",
                        [(uuid.uuid4().hex, fid, item["tag_id"], now) for fid in batch],
                    )
                    written += len(batch)
                    if not args.quiet:
                        print("  " + progress_line(written, pending_total), flush=True)
                conn.execute(
                    "UPDATE tags SET file_count = ?, updated_at = ? WHERE id = ?",
                    (recalc_tag_file_count(conn, item["tag_id"]), now, item["tag_id"]),
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

        # ── 复核（事务外再读一次，确认落库） ────────────────────
        print("\n复核：")
        for item in plan:
            if item["tag_id"] is None:
                continue
            stored = conn.execute("SELECT file_count FROM tags WHERE id = ?", (item["tag_id"],)).fetchone()[0]
            hit = conn.execute(
                """SELECT COUNT(DISTINCT ft.file_id) FROM file_tags ft
                   JOIN file_models fm ON fm.file_id = ft.file_id
                   WHERE fm.model_id = ? AND ft.tag_id = ?""",
                (item["model_id"], item["tag_id"]),
            ).fetchone()[0]
            print(f"  标签 '{item['tag_name']}': tags.file_count={stored}，"
                  f"该模特下已带此标签 {hit}/{item['total']}")

        elapsed = time.time() - started
        print(f"\n完成：新增关联 {written} 条，用时 {elapsed:.1f}s")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
