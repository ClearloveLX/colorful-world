# -*- coding: utf-8 -*-
"""直播分片目录验证器：判断一个录制目录能不能被识别、分组、无损拼接。

**全程只读源文件**；`--merge-test` 会把产物写到系统临时目录，验完立即删除。
不会修改、移动、重命名任何源文件。

用法：
    python tools/verify_livestream_folder.py "H:\\精选版\\素\\直播\\壹丝幻享"
    python tools/verify_livestream_folder.py "<目录>" --probe 12 --merge-test
    python tools/verify_livestream_folder.py "<目录>" --gap-tolerance 300
"""
from __future__ import annotations

import argparse
import collections
import os
import random
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collection_probe import (  # noqa: E402
    parse_name_time, normalize_prefix, derive_durations_from_names,
    merge_collection, probe_streams, signature, which_ffmpeg, Record,
)

FRAGMENT_MS = 30_000        # 短于这个算"录制器碎片"
SHORT_MS = 120_000
NORMAL_SEG_MS = 300_000     # 长于这个算"正常分片"


def fmt_dur(s):
    s = int(s or 0)
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    return f'{h}:{m:02d}:{sec:02d}' if h else f'{m}:{sec:02d}'


def collect(root):
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.lower().endswith('.ts'):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out.append(Record(path=full, name=fn, size=st.st_size,
                              duration_ms=None, mtime=st.st_mtime))
    return out


def split_sessions(records, gap_tolerance=180.0, segment_seconds=600.0):
    """同前缀 + 时间连续 → 一场直播。空档超过 segment_seconds + gap_tolerance 即断开。"""
    by_prefix = collections.defaultdict(list)
    for r in records:
        by_prefix[normalize_prefix(r.name)].append(r)
    sessions = []
    for p, items in by_prefix.items():
        items.sort(key=lambda r: (parse_name_time(r.name), r.name))
        cur = [items[0]]
        for a, b in zip(items, items[1:]):
            d = (parse_name_time(b.name) - parse_name_time(a.name)).total_seconds()
            if 0 < d <= segment_seconds + gap_tolerance:
                cur.append(b)
            else:
                sessions.append((p, cur))
                cur = [b]
        sessions.append((p, cur))
    return sessions


def span_of(segs):
    return (parse_name_time(segs[-1].name) - parse_name_time(segs[0].name)).total_seconds()


def main():
    ap = argparse.ArgumentParser(description='直播分片目录验证器（只读）')
    ap.add_argument('root', help='录制目录')
    ap.add_argument('--probe', type=int, default=8, help='抽样 ffprobe 的个数')
    ap.add_argument('--merge-test', action='store_true', help='真的拼一场（产物写临时目录，验完删）')
    ap.add_argument('--merge-index', type=int, default=None, help='指定拼第几场（默认随机挑中等场次）')
    ap.add_argument('--gap-tolerance', type=float, default=180.0, help='空档超过多少秒算断开')
    ap.add_argument('--segment-seconds', type=float, default=600.0, help='预期分段长度')
    ap.add_argument('--ffmpeg', default=None)
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        raise SystemExit(f'目录不存在：{args.root}')
    ffmpeg, ffprobe = which_ffmpeg(args.ffmpeg)

    files = collect(args.root)
    if not files:
        raise SystemExit('目录里没有 .ts 文件')
    print(f'目录 : {args.root}')
    print(f'扫描 : {len(files)} 个 .ts，合计 {sum(f.size for f in files)/2**30:.2f} GiB')
    print()

    # ── 1. 命名解析 ────────────────────────────────────────────────────
    parsed = [r for r in files if parse_name_time(r.name)]
    print('=== 1. 命名解析 ===')
    print(f'  能解析出录制时间 : {len(parsed)} / {len(files)} ({len(parsed)/max(1,len(files))*100:.1f}%)')
    for r in [x for x in files if not parse_name_time(x.name)][:5]:
        print(f'      ✗ {r.name}')
    prefixes = collections.Counter(normalize_prefix(r.name) for r in files)
    print(f'  归一化后 {len(prefixes)} 个前缀（= 主播/店铺）:')
    for p, n in prefixes.most_common(10):
        print(f'      {n:5} 个  {p!r}')
    print()

    # ── 2. 时长 ────────────────────────────────────────────────────────
    print('=== 2. 时长：文件名推算 vs ffprobe 实测 ===')
    derived, probed, rejected = derive_durations_from_names(parsed, ffprobe)
    print(f'  文件名推算成功       : {derived}')
    print(f'  推算不可信 → ffprobe : {probed} / {rejected}  （断流重启点 + 每场末段）')
    unknown = [r for r in parsed if not r.duration_ms]
    print(f'  仍拿不到时长         : {len(unknown)}')

    timed = [r for r in parsed if r.duration_ms]
    worst = 0.0
    for r in random.sample(timed, min(args.probe, len(timed))):
        data = probe_streams(r.path, ffprobe)
        try:
            real = float(data['format']['duration'])
        except (KeyError, TypeError, ValueError):
            real = None
        guess = r.duration_ms / 1000
        diff = (guess - real) if real else None
        if diff is not None:
            worst = max(worst, abs(diff))
        print(f'  {r.name[:42]:44} 推算 {guess:7.1f}s / 实测 '
              f'{real if real else 0:7.2f}s / 差 {diff if diff is not None else 0:+6.2f}s')
    print(f'  → 抽样最大偏差 {worst:.2f}s')
    print()

    # ── 3. 碎片 ────────────────────────────────────────────────────────
    print('=== 3. 录制器碎片 ===')
    frag = [r for r in timed if r.duration_ms < FRAGMENT_MS]
    short = [r for r in timed if FRAGMENT_MS <= r.duration_ms < SHORT_MS]
    print(f'  < 30 秒      : {len(frag)} 个 / {sum(r.size for r in frag)/2**30:.2f} GiB'
          f'  ({len(frag)/max(1,len(timed))*100:.1f}%)')
    print(f'  30 秒 ~ 2 分 : {len(short)} 个')
    bymon = collections.Counter(parse_name_time(r.name).strftime('%Y-%m') for r in frag)
    if bymon:
        print('  按月份: ' + ', '.join(f'{m}:{n}' for m, n in sorted(bymon.items(), key=lambda kv: -kv[1])[:8]))
    print()

    # ── 4. 场次 ────────────────────────────────────────────────────────
    sessions = split_sessions(timed, args.gap_tolerance, args.segment_seconds)
    multi = [s for s in sessions if len(s[1]) >= 2]
    solo = [s for s in sessions if len(s[1]) < 2]
    print('=== 4. 场次切分 ===')
    print(f'  场次总数   : {len(sessions)}')
    print(f'    含 ≥2 段 : {len(multi)}')
    print(f'    孤立单段 : {len(solo)}  ← 断流残段，需人工看')
    frag_sessions = [s for s in sessions
                     if sum(1 for r in s[1] if r.duration_ms < FRAGMENT_MS) > len(s[1]) / 2]
    print(f'    以碎片为主 : {len(frag_sessions)}  ← 建议直接排除，不成集')
    spans = sorted(span_of(s[1]) for s in multi)
    if spans:
        print(f'  场次跨度   : 最短 {fmt_dur(spans[0])} / 中位 {fmt_dur(spans[len(spans)//2])}'
              f' / 最长 {fmt_dur(spans[-1])}')
        print(f'    ≥1 小时  : {sum(1 for s in spans if s >= 3600)}')
        print(f'    ≥3 小时  : {sum(1 for s in spans if s >= 10800)}')
    deltas = collections.Counter()
    for _p, segs in sessions:
        for a, b in zip(segs, segs[1:]):
            deltas[int((parse_name_time(b.name) - parse_name_time(a.name)).total_seconds())] += 1
    print('  相邻段开始时间差 Top 6:')
    for d, n in deltas.most_common(6):
        print(f'    {d:5d}s ({d/60:5.2f} 分) ×{n}')

    normal = [s for s in multi
              if len(s[1]) >= 3
              and sum(1 for r in s[1] if r.duration_ms >= NORMAL_SEG_MS) >= len(s[1]) * 0.8]
    print(f'  「正常」场次（≥3 段且 ≥80% 段长 ≥5 分钟）: {len(normal)}')
    sizes = sorted(sum(r.size for r in s[1]) / 2**30 for s in normal)
    if sizes:
        print(f'    单场体积: 最小 {sizes[0]:.2f} / 中位 {sizes[len(sizes)//2]:.2f}'
              f' / 最大 {sizes[-1]:.2f} GiB')
    print()

    # ── 5. 编码一致性 ──────────────────────────────────────────────────
    print(f'=== 5. 编码参数抽样 {args.probe*3} 个（决定能否 -c copy）===')
    sigs = collections.Counter()
    for r in random.sample(timed, min(args.probe * 3, len(timed))):
        sigs[signature(probe_streams(r.path, ffprobe))] += 1
    for sig, n in sigs.most_common():
        print(f'  ×{n:3}  {sig}')
    print('  → ' + ('✅ 全部一致，可以 -c copy 无损拼接（不重编码、不掉画质）'
                    if len(sigs) == 1 else f'⚠ {len(sigs)} 种参数，需按场次分别判断'))
    print()

    # ── 6. 实拼 ────────────────────────────────────────────────────────
    if not args.merge_test:
        print('（加 --merge-test 可真的拼一场验证，产物写临时目录、验完即删）')
        return
    pool = normal or multi
    if args.merge_index is not None:
        p, segs = pool[args.merge_index]
    else:
        mids = [s for s in pool if 3 <= len(s[1]) <= 5] or pool
        random.seed(20261013)
        p, segs = random.choice(mids)
    segs = [r for r in segs if r.duration_ms]
    print('=== 6. 端到端实拼 ===')
    print(f'  场次: {p} / {len(segs)} 段 / {sum(r.size for r in segs)/2**30:.2f} GiB'
          f' / 起 {parse_name_time(segs[0].name):%Y-%m-%d %H:%M:%S}')
    for r in segs:
        print(f'    {r.name}  {r.duration_ms/1000:7.1f}s  {r.size/2**20:8.1f} MiB')

    tmp = tempfile.mkdtemp(prefix='cw_verify_')
    try:
        t0 = time.time()
        res = merge_collection([{'path': r.path, 'duration': r.duration_ms / 1000} for r in segs],
                               os.path.join(tmp, 'merged.mp4'), ffmpeg, ffprobe, apply=True)
        el = time.time() - t0
        src_mib = sum(r.size for r in segs) / 2**20
        print(f'  耗时        : {el:.2f}s  ({src_mib/el:.0f} MiB/s)')
        print(f'  -c copy 可行: {res.get("copy_ok")}')
        print(f'  结果        : {"✅ 成功" if res["ok"] else "❌ 失败"} — {res.get("note")}')
        if res.get('out_duration'):
            out_mib = res.get('out_size', 0) / 2**20
            print(f'  产物时长    : {res["out_duration"]:.2f}s / 期望 {res["expected_duration"]:.2f}s'
                  f'  (偏差 {abs(res["out_duration"]-res["expected_duration"]):.2f}s)')
            print(f'  产物大小    : {out_mib:.1f} MiB / 源合计 {src_mib:.1f} MiB'
                  f'  ({(out_mib/src_mib-1)*100:+.2f}%)')
            st = probe_streams(os.path.join(tmp, 'merged.mp4'), ffprobe)
            print('  产物编码    : ' + str([(s.get('codec_type'), s.get('codec_name'),
                                              s.get('width'), s.get('height'))
                                             for s in st.get('streams', [])]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        print('  临时产物已删除；源文件未做任何改动')


if __name__ == '__main__':
    main()
