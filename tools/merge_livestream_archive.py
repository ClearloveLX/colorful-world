# -*- coding: utf-8 -*-
"""直播归档批量合成：把分片目录按「主播名 + 连续场次」合成 mp4。

规则（按需求定死）：
  * **按主播名分开**：同一天不同主播各成一条，不混。
  * **空档 > 30 分钟断开**：上一段录完到下一段开始之间静默超过 30 分钟，就算两场。
  * **按子文件夹处理**：一个子文件夹处理完再下一个，中断后重跑会自动跳过已完成的。
  * 每个子文件夹独立成组（睡衣特辑的日期和其他文件夹交错，必须独立）。

输出：`<out>/<子文件夹>/<主播名>_<起始日期>_<起始HHMM>_<N>段.mp4`
      —— 镜像源目录结构，避免不同子文件夹的同名日期互相覆盖。

**只读源文件**：只读不写、不移动、不删除任何源分片。
写入用 `.part.mp4` 临时名，成功后才改名 —— 所以「文件存在」== 「已经拼完」。

用法：
    # 先看计划（不写任何东西）
    python tools/merge_livestream_archive.py --root "H:\\精选版\\素\\直播\\壹丝幻享" --out "L:\\壹丝幻享"

    # 真的开始（可以随时 Ctrl+C，重跑会续上）
    python tools/merge_livestream_archive.py --root "..." --out "..." --apply

    # 只处理某一个子文件夹 / 只试跑前 3 组
    python tools/merge_livestream_archive.py ... --apply --only 202411-2
    python tools/merge_livestream_archive.py ... --apply --limit 3
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collection_probe import (  # noqa: E402
    parse_name_time, normalize_prefix, derive_durations_from_names,
    probe_streams, probe_duration_ms, signature, merge_collection,
    which_ffmpeg, Record, VIDEO_EXTS,
)

DEFAULT_GAP_MINUTES = 30.0
STATE_NAME = '_merge_state.json'

# 本脚本自己产出的文件名长这样：<主播>_<YYYYMMDD>_<HHMM>_<N>段.mp4
# 必须排除，否则「把产物放到源目录旁边」再跑一次就会把产物当成分片再拼一遍
# （实测踩过：9 段合集被识别成「1 段」，主播名变成「壹丝幻享官方旗舰店 9段」）。
OWN_OUTPUT_RE = re.compile(r'_\d{8}_\d{4}_\d+段$')


def is_own_output(name: str) -> bool:
    stem = os.path.splitext(name)[0]
    return bool(OWN_OUTPUT_RE.search(stem))



# ── 工具 ─────────────────────────────────────────────────────────────────────

def fmt_dur(s):
    s = int(s or 0)
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    return f'{h}:{m:02d}:{sec:02d}' if h else f'{m}:{sec:02d}'


def fmt_size(n):
    for u in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or u == 'TB':
            return f'{n:.2f}{u}'
        n /= 1024


def natural_key(name: str):
    """自然序：202411-2 < 202411-3 < 202501-1；纯文字目录（睡衣特辑）排在最后。"""
    m = re.match(r'^(\d{4})(\d{2})(?:-(\d+))?$', name)
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), name)
    return (1, 0, 0, 0, name)


def safe_name(s: str, limit: int = 80) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', s or '').strip(' .')
    return (s[:limit] or 'unnamed')


# ── 计划 ─────────────────────────────────────────────────────────────────────

def collect_folder(folder: str, exts: set[str] | None = None) -> list[Record]:
    out = []
    for dirpath, _dirs, files in os.walk(folder):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if exts is not None:
                if ext not in exts:
                    continue
            elif ext not in VIDEO_EXTS:
                continue
            if is_own_output(fn):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out.append(Record(path=full, name=fn, size=st.st_size,
                              duration_ms=None, mtime=st.st_mtime))
    return out


def plan_folder(folder: str, gap_seconds: float, ffprobe: str | None,
                exts: set[str] | None = None):
    """把一个子文件夹切成若干「合成单元」。

    返回 (groups, skipped)：
      groups  = [{'prefix','segments','start','total','size'}, ...]
      skipped = [(文件名, 原因), ...]
    """
    recs = collect_folder(folder, exts)
    if not recs:
        return [], []

    skipped = []
    timed = []
    for r in recs:
        t = parse_name_time(r.name)
        if not t:
            skipped.append((r.name, '文件名解析不出时间'))
            continue
        timed.append(r)

    if not timed:
        return [], skipped

    # 时长：先由文件名推算（快），推算不出来的再 ffprobe
    derive_durations_from_names(timed, ffprobe)
    for r in timed:
        if not r.duration_ms and ffprobe:
            r.duration_ms = probe_duration_ms(r.path, ffprobe)
    for r in list(timed):
        if not r.duration_ms:
            skipped.append((r.name, '拿不到时长'))
            timed.remove(r)

    # ① 按主播名分桶
    by_prefix = collections.defaultdict(list)
    for r in timed:
        by_prefix[normalize_prefix(r.name)].append(r)

    groups = []
    for prefix, items in by_prefix.items():
        items.sort(key=lambda r: (parse_name_time(r.name), r.name))
        # ② 空档 > gap_seconds 断开
        cur = [items[0]]
        for prev, nxt in zip(items, items[1:]):
            prev_end = parse_name_time(prev.name) + dt.timedelta(seconds=prev.duration_ms / 1000)
            gap = (parse_name_time(nxt.name) - prev_end).total_seconds()
            if gap > gap_seconds:
                groups.append((prefix, cur))
                cur = [nxt]
            else:
                cur.append(nxt)
        groups.append((prefix, cur))

    out = []
    for prefix, segs in groups:
        start = parse_name_time(segs[0].name)
        total = sum(s.duration_ms for s in segs) / 1000.0
        out.append({
            'prefix': prefix,
            'segments': segs,
            'start': start,
            'total': total,
            'size': sum(s.size for s in segs),
            'gap_internal': any(
                (parse_name_time(b.name) -
                 (parse_name_time(a.name) + dt.timedelta(seconds=a.duration_ms / 1000))
                 ).total_seconds() > 60
                for a, b in zip(segs, segs[1:])
            ),
        })
    out.sort(key=lambda g: g['start'])
    return out, skipped


def output_path(out_root: str, subfolder: str, group) -> str:
    start = group['start']
    name = (f"{safe_name(group['prefix'] or 'unknown')}_"
            f"{start:%Y%m%d}_{start:%H%M}_{len(group['segments'])}段.mp4")
    return os.path.join(out_root, subfolder, name)


# ── 执行 ─────────────────────────────────────────────────────────────────────

def load_state(path):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        data = {}
    data.setdefault('done', {})
    data.setdefault('failed', {})
    # collect_multiday_reviews.py 把「一天多条」的结果移到了 _一天多场\，
    # 这里要认识它们，否则重跑会在原地重新生成一份。
    data.setdefault('relocated', {})
    return data


def save_state(path, state):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description='直播归档批量合成（只读源文件）')
    ap.add_argument('--root', required=True, help='源目录（含子文件夹）')
    ap.add_argument('--out', required=True, help='输出根目录')
    ap.add_argument('--apply', action='store_true', help='真的执行（默认只出计划）')
    ap.add_argument('--gap-minutes', type=float, default=DEFAULT_GAP_MINUTES,
                    help=f'空档超过多少分钟就断开，默认 {DEFAULT_GAP_MINUTES}')
    ap.add_argument('--only', default=None, help='只处理指定子文件夹')
    ap.add_argument('--start-from', default=None, help='从某个子文件夹开始（按自然序）')
    ap.add_argument('--limit', type=int, default=None, help='最多处理多少组（试跑用）')
    ap.add_argument('--jobs', type=int, default=1,
                    help='并发数（源和目标都是 USB 外置盘时，2~4 往往能把吞吐拉满），默认 1')
    ap.add_argument('--no-check-codec', action='store_true',
                    help='跳过编码一致性预检（默认会检，不一致就跳过该组）')
    ap.add_argument('--ffmpeg', default=None)
    ap.add_argument('--ext', default=None,
                    help='只处理这些扩展名（逗号分隔，如 ".ts"）。默认处理所有视频格式')
    args = ap.parse_args()
    exts = None
    if args.ext:
        exts = {e.strip().lower() if e.strip().startswith('.') else '.' + e.strip().lower()
                for e in args.ext.split(',') if e.strip()}

    root = os.path.abspath(args.root)
    out_root = os.path.abspath(args.out)
    if not os.path.isdir(root):
        raise SystemExit(f'源目录不存在：{root}')
    ffmpeg, ffprobe = which_ffmpeg(args.ffmpeg)
    gap_seconds = args.gap_minutes * 60

    subfolders = sorted(
        [d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))],
        key=natural_key)
    if args.only:
        subfolders = [d for d in subfolders if d == args.only]
        if not subfolders:
            raise SystemExit(f'找不到子文件夹：{args.only}')
    if args.start_from:
        keys = [natural_key(d) for d in subfolders]
        want = natural_key(args.start_from)
        subfolders = [d for d, k in zip(subfolders, keys) if k >= want]
        if not subfolders:
            raise SystemExit(f'--start-from {args.start_from} 之后没有子文件夹了')

    print(f'源目录 : {root}')
    print(f'输出到 : {out_root}')
    print(f'断开阈值: 空档 > {args.gap_minutes:g} 分钟')
    print(f'子文件夹: {len(subfolders)} 个 → {", ".join(subfolders)}')
    print()

    os.makedirs(out_root, exist_ok=True)
    state_path = os.path.join(out_root, STATE_NAME)
    state = load_state(state_path)
    state_lock = threading.Lock()

    # ── 先把所有文件夹的计划算出来（很快，不需要 ffprobe 全量）────────────
    tasks = []          # [(sub, group, outp, key)]
    all_skipped = []
    per_folder = {}
    for sub in subfolders:
        folder = os.path.join(root, sub)
        groups, skipped = plan_folder(folder, gap_seconds, ffprobe, exts)
        all_skipped.extend((sub, n, why) for n, why in skipped)
        per_folder[sub] = groups
        for g in groups:
            outp = output_path(out_root, sub, g)
            tasks.append((sub, g, outp, os.path.relpath(outp, out_root)))

    grand_groups = len(tasks)
    print(f'计划: {grand_groups} 组合成单元 / '
          f'{sum(g["size"] for _s, g, _o, _k in tasks)/2**30:.2f} GiB')
    print()

    if not args.apply:
        for sub in subfolders:
            groups = per_folder[sub]
            if not groups:
                continue
            print(f'[{sub}] {len(groups)} 组 / {sum(g["size"] for g in groups)/2**30:.2f} GiB')
            for gi, g in enumerate(groups, 1):
                outp = output_path(out_root, sub, g)
                tag = '  ⚠ 内部有空档' if g['gap_internal'] else ''
                print(f'  {gi:3}/{len(groups)}  {g["start"]:%Y-%m-%d %H:%M}  '
                      f'{len(g["segments"]):3} 段  {fmt_dur(g["total"]):>8}  '
                      f'{fmt_size(g["size"]):>9}  {g["prefix"][:18]}  '
                      f'→ {os.path.basename(outp)}{tag}')
            print()
        print('（这是计划，没有写任何文件。加 --apply 执行）')
        return

    # ── 执行 ────────────────────────────────────────────────────────────
    todo = []
    grand_skip = 0
    for sub, g, outp, key in tasks:
        if os.path.isfile(outp) and os.path.getsize(outp) > 0:
            grand_skip += 1
            continue
        # 被挑到人工确认目录的：原位置没有文件，但 relocated 里记着新位置
        reloc = state['relocated'].get(key)
        if reloc:
            alt = os.path.join(out_root, reloc)
            if os.path.isfile(alt) and os.path.getsize(alt) > 0:
                grand_skip += 1
                continue
        todo.append((sub, g, outp, key))

    if args.limit is not None:
        todo = todo[:args.limit]

    print(f'待处理 {len(todo)} 组（已完成跳过 {grand_skip} 组），并发 {args.jobs}')
    print()
    if not todo:
        print('全部已完成，无需处理。')
        return

    counters = {'done': 0, 'fail': 0, 'bytes': 0}
    t_start = time.time()
    out_lock = threading.Lock()

    def run_one(item):
        sub, g, outp, key = item
        head = (f'[{sub}] {g["start"]:%Y-%m-%d %H:%M}  {len(g["segments"]):3} 段  '
                f'{fmt_dur(g["total"]):>8}  {fmt_size(g["size"]):>9}  {g["prefix"][:16]}')

        # 编码一致性：不一致**不再跳过** —— merge_collection 的降级阶梯会自动
        # 走到「视频复制 + 音频重编」甚至「全重编」，比直接放弃好。
        sig_note = ''
        if not args.no_check_codec:
            sigs = collections.Counter()
            for r in g['segments']:
                sigs[signature(probe_streams(r.path, ffprobe))] += 1
            if len(sigs) > 1:
                sig_note = f'（编码参数 {len(sigs)} 种，将降级处理）'

        os.makedirs(os.path.dirname(outp), exist_ok=True)
        part = outp + '.part.mp4'
        t1 = time.time()
        res = merge_collection(
            [{'path': r.path, 'duration': r.duration_ms / 1000} for r in g['segments']],
            part, ffmpeg, ffprobe, apply=True)
        el = time.time() - t1
        if res['ok']:
            os.replace(part, outp)
            size = os.path.getsize(outp)
            with state_lock:
                state['done'][key] = {
                    'size': size, 'duration': res['out_duration'],
                    'segments': len(g['segments']),
                    'finished_at': dt.datetime.now().isoformat(timespec='seconds'),
                }
                state['failed'].pop(key, None)
                save_state(state_path, state)
            with out_lock:
                counters['done'] += 1
                counters['bytes'] += size
                speed = g['size'] / 2**20 / max(el, 0.01)
                strat = '' if res.get('strategy') in (None, 'copy+moov') else f" [{res['strategy']}]"
                print(head + f'  ✅ {el:6.1f}s ({speed:4.0f} MiB/s){strat}  '
                             f'{os.path.basename(outp)}{sig_note}')
        else:
            try:
                os.remove(part)
            except OSError:
                pass
            with state_lock:
                state['failed'][key] = res.get('note') or '未知错误'
                save_state(state_path, state)
            with out_lock:
                counters['fail'] += 1
                print(head + f'  ❌ {res.get("note")}')

    try:
        if args.jobs <= 1:
            for item in todo:
                run_one(item)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
                list(pool.map(run_one, todo))
    except KeyboardInterrupt:
        print()
        print('⚠ 收到中断，正在收尾（已完成的都已落盘，重跑会自动续上）…')

    save_state(state_path, state)
    el = time.time() - t_start
    print()
    print('=' * 72)
    print(f'合计: {grand_groups} 组 | 新合成 {counters["done"]} | 已完成跳过 {grand_skip}'
          f' | 失败 {counters["fail"]}')
    if counters['done']:
        print(f'     新写出 {fmt_size(counters["bytes"])}，用时 {fmt_dur(el)}'
              f'，平均 {counters["bytes"]/2**20/max(el,1):.0f} MiB/s')
    if state['failed']:
        print(f'失败的组 {len(state["failed"])} 个（记录在 {STATE_NAME}）：')
        for k, why in list(state['failed'].items())[:10]:
            print(f'    {k} —— {why}')
    if all_skipped:
        print(f'跳过的文件 {len(all_skipped)} 个:')
        for sub, n, why in all_skipped[:15]:
            print(f'    [{sub}] {n}  —— {why}')
        if len(all_skipped) > 15:
            print(f'    … 其余 {len(all_skipped)-15} 个')


if __name__ == '__main__':
    main()
