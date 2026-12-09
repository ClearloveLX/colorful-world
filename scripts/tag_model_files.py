#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""给某个模特名下的**所有作品**批量打上指定标签（写 file_tags + 维护 tags.file_count）。

为什么单独写脚本而不用 Web/GUI：批量标签入口只接受"当前勾选的若干条"，
而这里要处理的是整个模特（数千条），走 UI 需要反复翻页勾选。

用法：
    python scripts/tag_model_files.py --model "ComfyUI自制" --tag ComfyUI            # 执行
    python scripts/tag_model_files.py --model "ComfyUI自制" --tag ComfyUI --dry-run  # 只统计不写库
    python scripts/tag_model_files.py --model X --tag Y --create-tag                 # 标签不存在时创建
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
import uuid
from datetime import datetime

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def resolve_db_path(explicit: str | None) -> str:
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


def find_one(conn: sqlite3.Connection, table: str, name: str) -> sqlite3.Row | None:
    rows = conn.execute(f"SELECT * FROM {table} WHERE name = ?", (name,)).fetchall()
    if len(rows) > 1:
        raise SystemExit(f"[错误] {table} 里有 {len(rows)} 个同名记录 '{name}'，请改用模糊匹配手工确认")
    return rows[0] if rows else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="模特名（精确匹配）")
    ap.add_argument("--tag", required=True, help="标签名（精确匹配）")
    ap.add_argument("--db", default=None, help="数据库路径，默认 CW_DB_PATH 或 项目 data/image_classifier.db")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库不备份")
    ap.add_argument("--no-backup", action="store_true", help="跳过备份（不建议）")
    ap.add_argument("--create-tag", action="store_true", help="标签不存在时创建")
    args = ap.parse_args()

    db_path = resolve_db_path(args.db)
    if not os.path.isfile(db_path):
        raise SystemExit(f"[错误] 数据库不存在: {db_path}")

    busy_ms = 60000
    conn = sqlite3.connect(db_path, timeout=busy_ms / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {busy_ms}")

        model = find_one(conn, "models", args.model)
        if model is None:
            raise SystemExit(f"[错误] 找不到模特 '{args.model}'")
        model_id = model["id"]

        tag = find_one(conn, "tags", args.tag)
        if tag is None:
            if not args.create_tag:
                raise SystemExit(f"[错误] 找不到标签 '{args.tag}'（加 --create-tag 可创建）")
            if args.dry_run:
                print(f"[dry-run] 标签 '{args.tag}' 不存在，正式执行时会创建")
                tag_id = "<(待创建)>"
            else:
                now = datetime.now().isoformat()
                next_order = (conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM tags").fetchone()[0] or 1)
                tag_id = uuid.uuid4().hex
                with_conn = sqlite3.connect(db_path, timeout=busy_ms / 1000)
                with_conn.execute(
                    "INSERT INTO tags (id, name, created_at, updated_at, sort_order, is_active, file_count)"
                    " VALUES (?,?,?,?,?,1,0)",
                    (tag_id, args.tag, now, now, next_order),
                )
                with_conn.commit()
                with_conn.close()
                print(f"[创建标签] {args.tag} id={tag_id} sort_order={next_order}")
        else:
            tag_id = tag["id"]

        total = conn.execute("SELECT COUNT(*) FROM file_models WHERE model_id = ?", (model_id,)).fetchone()[0]
        distinct_files = conn.execute(
            "SELECT COUNT(DISTINCT file_id) FROM file_models WHERE model_id = ?", (model_id,)
        ).fetchone()[0]
        print(f"模特: {args.model}  id={model_id}  归属记录={total}  去重作品={distinct_files}")

        if args.dry_run:
            print(f"[dry-run] 标签: {args.tag} id={tag_id}")
            print("[dry-run] 未写库、未备份")
            return 0

        pending_ids = [
            r[0]
            for r in conn.execute(
                """SELECT DISTINCT fm.file_id FROM file_models fm
                   WHERE fm.model_id = ?
                     AND NOT EXISTS (SELECT 1 FROM file_tags ft
                                     WHERE ft.file_id = fm.file_id AND ft.tag_id = ?)""",
                (model_id, tag_id),
            )
        ]
        print(f"待新增关联: {len(pending_ids)} 条（已有直接标签的不重复插入）")

        backup_path = None
        if not args.no_backup:
            backup_path = backup_snapshot(db_path, busy_ms)
            size_mb = os.path.getsize(backup_path) / (1024 * 1024)
            print(f"已备份: {backup_path} ({size_mb:.1f} MB)")

        now = datetime.now().isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "INSERT OR IGNORE INTO file_tags (id, file_id, tag_id, created_at) VALUES (?,?,?,?)",
                [(uuid.uuid4().hex, fid, tag_id, now) for fid in pending_ids],
            )
            # 口径与 Database.recalc_tag_file_counts() 完全一致：直接关联 ∪ 模特继承
            new_count = conn.execute(
                """SELECT COUNT(DISTINCT file_id) FROM (
                       SELECT file_id FROM file_tags WHERE tag_id = ?
                       UNION
                       SELECT fm.file_id FROM model_tags mt
                       JOIN file_models fm ON fm.model_id = mt.model_id
                       WHERE mt.tag_id = ?
                   )""",
                (tag_id, tag_id),
            ).fetchone()[0]
            conn.execute(
                "UPDATE tags SET file_count = ?, updated_at = ? WHERE id = ?",
                (int(new_count or 0), now, tag_id),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

        # 复核（事务外再读一次，确认落库）
        verify = conn.execute("SELECT COUNT(*) FROM file_tags WHERE tag_id = ?", (tag_id,)).fetchone()[0]
        verified_model = conn.execute(
            """SELECT COUNT(DISTINCT ft.file_id) FROM file_tags ft
               JOIN file_models fm ON fm.file_id = ft.file_id
               WHERE fm.model_id = ? AND ft.tag_id = ?""",
            (model_id, tag_id),
        ).fetchone()[0]
        stored_count = conn.execute("SELECT file_count FROM tags WHERE id = ?", (tag_id,)).fetchone()[0]
        print(f"标签 '{args.tag}' 直接关联总数: {verify}")
        print(f"该模特下已带此标签的作品: {verified_model} / {distinct_files}")
        print(f"tags.file_count 落库值: {stored_count}")

        sample = conn.execute(
            """SELECT f.original_file_name, f.file_path FROM files f
               JOIN file_tags ft ON ft.file_id = f.id
               JOIN file_models fm ON fm.file_id = f.id
               WHERE fm.model_id = ? AND ft.tag_id = ? LIMIT 5""",
            (model_id, tag_id),
        ).fetchall()
        for r in sample:
            print("  样例:", r["original_file_name"] or r["file_path"])
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
