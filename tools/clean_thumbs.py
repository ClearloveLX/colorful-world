"""清理 DATA_ROOT/.thumbs 里的孤儿缩略图。

缩略图缓存的 key 是「源文件绝对路径」的 sha1（见 backend/server.py 的 get_thumb）。
文件一旦改名 / 移动（批量更换模特会把文件搬到新模特目录、原文件名保留），
旧 key 就再也不会被请求到，但那张 jpg 还躺在 .thumbs 里 —— 只增不减。
本脚本按数据库里当前的文件路径重算 key，把对不上的删掉。

默认**只统计不删除**；确认数字合理后加 --apply 才真正执行。

    .\\.venv\\Scripts\\python.exe tools\\clean_thumbs.py             # 先看看
    .\\.venv\\Scripts\\python.exe tools\\clean_thumbs.py --apply     # 真删

数据库只以只读方式打开（`mode=ro`），不会触发迁移、不会写任何东西。
"""

import argparse
import hashlib
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.data.database import get_data_root  # noqa: E402


def default_db_path() -> str:
    """与 Database.__init__ 的解析保持一致：CW_DB_PATH → 项目 data/image_classifier.db。"""
    env_db = os.environ.get("CW_DB_PATH")
    if env_db:
        return os.path.abspath(env_db)
    return os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "image_classifier.db")
    )


def thumb_key(file_path: str, data_root: str) -> str:
    """源文件路径 → 缩略图缓存文件名（不含扩展名）。

    必须与 server.get_thumb 里的算法逐字节一致，否则会把有效缩略图误判成孤儿。
    tests/test_thumb_cleanup.py 用真实 server 代码逐对拍过这个等价性。
    """
    s = str(file_path).replace("\\", "/")
    if s.lower().startswith("data/"):
        joined = os.path.normpath(os.path.join(data_root, s[5:]))
    else:
        joined = os.path.abspath(str(file_path))
    return hashlib.sha1(os.path.normcase(os.path.abspath(joined)).encode("utf-8")).hexdigest()


def collect_valid_keys(db_path: str, data_root: str, verbose: bool = True):
    """库里所有文件的缩略图 key 集合。"""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT file_path FROM files WHERE file_path IS NOT NULL AND file_path <> ''")
        keys = set()
        n = 0
        t0 = time.time()
        for (fp,) in rows:
            keys.add(thumb_key(fp, data_root))
            n += 1
            if verbose and n % 50000 == 0:
                print(f"    已读取 {n} 行…", flush=True)
        if verbose:
            print(f"    数据库 {n} 行，耗时 {time.time() - t0:.1f}s")
        return keys
    finally:
        con.close()


def scan_thumbs(thumb_dir: str):
    """返回 [(文件名, 完整路径, 字节数), ...]。"""
    out = []
    with os.scandir(thumb_dir) as it:
        for entry in it:
            try:
                if entry.is_file(follow_symlinks=False):
                    out.append((entry.name, entry.path, entry.stat(follow_symlinks=False).st_size))
            except OSError:
                continue
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="清理 .thumbs 里的孤儿缩略图（默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="真正删除；不加则只统计")
    ap.add_argument("--force", action="store_true", help="孤儿比例异常高时仍然执行（确认数据根/库没配错再用）")
    ap.add_argument("--data-root", default=None, help="媒体根目录（默认按 CW_DATA_ROOT 解析）")
    ap.add_argument("--db", default=None, help="SQLite 路径（默认按 CW_DB_PATH 解析）")
    ap.add_argument("--quiet", action="store_true", help="不打印进度")
    args = ap.parse_args(argv)

    data_root = os.path.abspath(args.data_root) if args.data_root else get_data_root()
    db_path = os.path.abspath(args.db) if args.db else default_db_path()
    thumb_dir = os.path.join(data_root, ".thumbs")
    verbose = not args.quiet

    print(f"媒体根 : {data_root}")
    print(f"数据库 : {db_path}")
    print(f"缩略图 : {thumb_dir}")
    print()

    if not os.path.isdir(thumb_dir):
        print("没有 .thumbs 目录，无需清理。")
        return 0
    if not os.path.isfile(db_path):
        print(f"找不到数据库 {db_path}", file=sys.stderr)
        return 1

    print("读取数据库路径…")
    valid = collect_valid_keys(db_path, data_root, verbose=verbose)
    print(f"    有效 key {len(valid)} 个")

    print("扫描 .thumbs…")
    files = scan_thumbs(thumb_dir)
    print(f"    共 {len(files)} 个文件")

    orphans = []
    total_bytes = 0
    orphan_bytes = 0
    for name, path, size in files:
        total_bytes += size
        stem = os.path.splitext(name)[0]
        if stem not in valid:
            orphans.append((path, size))
            orphan_bytes += size

    print()
    print("=" * 56)
    print(f"缩略图总数   : {len(files):>8}   合计 {total_bytes / 1024**3:.2f} GB")
    print(f"有效         : {len(files) - len(orphans):>8}   合计 {(total_bytes - orphan_bytes) / 1024**3:.2f} GB")
    print(f"孤儿         : {len(orphans):>8}   合计 {orphan_bytes / 1024**3:.2f} GB")
    print("=" * 56)

    if not orphans:
        print("没有孤儿，无需清理。")
        return 0

    if not args.apply:
        print()
        print("这是 dry-run，什么都没删。确认上面数字合理后加 --apply 执行。")
        return 0

    # 防误删闸门：数据根配错（CW_DATA_ROOT 指向别处）时，库里所有路径解析出来的 key
    # 都对不上，孤儿比例会接近 100% —— 那时删下去等于清空整个缩略图缓存。
    # 正常情况孤儿是"搬过家/删过档"的残留，比例不会这么极端。
    ratio = len(orphans) / len(files) if files else 0.0
    if ratio > 0.9 and not args.force:
        print()
        print(f"拒绝执行：孤儿占比 {ratio * 100:.1f}%（>90%），这通常意味着数据根或数据库配错了。")
        print(f"  当前媒体根 : {data_root}")
        print(f"  当前数据库 : {db_path}")
        print("确认两者确实匹配、只是历史残留特别多时，加 --force 重跑。")
        return 1

    print()
    print(f"正在删除 {len(orphans)} 个孤儿缩略图…")
    removed = 0
    failed = 0
    for path, _size in orphans:
        try:
            os.remove(path)
            removed += 1
        except OSError:
            failed += 1
        if verbose and removed % 20000 == 0 and removed:
            print(f"    已删除 {removed}…", flush=True)
    print(f"完成：删除 {removed} 个，失败 {failed} 个，释放约 {orphan_bytes / 1024**3:.2f} GB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
