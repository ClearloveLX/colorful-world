# -*- coding: utf-8 -*-
"""把「同一天被拆成多条」的合成结果挑出来，集中到一个文件夹供人工确认。

判定：按 `<主播名>_<YYYYMMDD>_<HHMM>_<N>段.mp4` 里的 **主播名 + 日期** 分组，
同组 ≥2 个文件就整体移到 `<out>/_一天多场/`，并生成 `_清单.md` 说明每一组：

  * 各条的开始时间 / 段数 / 时长
  * 相邻两条之间的**真实空档**（下一场开始 − 上一场结束）
  * 自动分类：**主段+短尾**（短的加起来不到最长那条的一半，大概率该合并）
              还是 **多场次**（几条体量相当，多半是上午场/下午场，该保留）

只移动自己产出的 mp4，**不碰任何源 .ts**。移动后会把新位置写进
`_merge_state.json` 的 `relocated`，所以重跑合并脚本不会在原地重新生成一份。

用法：
    python tools/collect_multiday_reviews.py --out "L:\\壹丝幻享"            # 预览
    python tools/collect_multiday_reviews.py --out "L:\\壹丝幻享" --apply    # 真的移动
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

STATE_NAME = '_merge_state.json'
REVIEW_DIR = '_一天多场'
NAME_RE = re.compile(r'^(?P<prefix>.+?)_(?P<date>\d{8})_(?P<time>\d{4})_(?P<segs>\d+)段$')

TAIL_RATIO = 0.5      # 短尾合计 < 最长条的 50% → 判为「主段+短尾」
COMPARABLE = 0.5      # 两条时长比 ≥ 50% → 判为「体量相当」


def fmt_dur(s):
    s = int(s or 0)
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    return f'{h}:{m:02d}:{sec:02d}' if h else f'{m}:{sec:02d}'


def fmt_gap(s):
    s = int(s or 0)
    if s < 60:
        return f'{s} 秒'
    if s < 3600:
        return f'{s/60:.0f} 分钟'
    return f'{s/3600:.1f} 小时'


def load_state(path):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {'done': {}, 'failed': {}, 'relocated': {}}


def save_state(path, state):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description='把一天多条的结果挑出来供人工确认')
    ap.add_argument('--out', required=True, help='合并输出根目录')
    ap.add_argument('--apply', action='store_true', help='真的移动（默认只预览）')
    ap.add_argument('--review-dir', default=REVIEW_DIR, help=f'集中目录名，默认 {REVIEW_DIR}')
    args = ap.parse_args()

    out_root = os.path.abspath(args.out)
    state_path = os.path.join(out_root, STATE_NAME)
    state = load_state(state_path)
    state.setdefault('relocated', {})

    # ── 收集：只认自己产出的 mp4，跳过集中目录本身 ──────────────────────
    review_root = os.path.join(out_root, args.review_dir)
    files = []
    for dirpath, dirnames, filenames in os.walk(out_root):
        if os.path.abspath(dirpath).startswith(review_root):
            continue
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) != review_root]
        for fn in filenames:
            if not fn.lower().endswith('.mp4') or fn.endswith('.part.mp4'):
                continue
            m = NAME_RE.match(os.path.splitext(fn)[0])
            if not m:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, out_root)
            dur = (state.get('done', {}).get(rel) or {}).get('duration')
            files.append({
                'path': full, 'rel': rel, 'name': fn,
                'prefix': m.group('prefix'), 'date': m.group('date'),
                'time': m.group('time'), 'segs': int(m.group('segs')),
                'duration': float(dur) if dur else None,
                'sub': os.path.relpath(dirpath, out_root),
            })

    groups = collections.defaultdict(list)
    for f in files:
        groups[(f['prefix'], f['date'])].append(f)

    multi = {k: sorted(v, key=lambda x: x['time']) for k, v in groups.items() if len(v) >= 2}
    total_files = sum(len(v) for v in multi.values())
    print(f'输出目录 : {out_root}')
    print(f'产出文件 : {len(files)} 个，覆盖 {len(groups)} 个「主播+日期」')
    print(f'一天多条 : {len(multi)} 天 / {total_files} 个文件  → 集中到 {args.review_dir}\\')
    print()

    # ── 分类 + 清单 ────────────────────────────────────────────────────
    rows = []
    for (prefix, date), items in sorted(multi.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        durs = [i['duration'] or 0 for i in items]
        longest = max(durs)
        rest = sum(durs) - longest
        kind = '主段+短尾' if (longest and rest < longest * TAIL_RATIO) else '多场次'

        gaps = []
        for a, b in zip(items, items[1:]):
            if a['duration'] is None:
                gaps.append(None)
                continue
            t0 = dt.datetime.strptime(a['date'] + a['time'], '%Y%m%d%H%M')
            t1 = dt.datetime.strptime(b['date'] + b['time'], '%Y%m%d%H%M')
            gaps.append((t1 - (t0 + dt.timedelta(seconds=a['duration']))).total_seconds())

        rows.append({'prefix': prefix, 'date': date, 'items': items,
                     'durs': durs, 'kind': kind, 'gaps': gaps,
                     'total': sum(durs), 'sub': items[0]['sub']})

    n_tail = sum(1 for r in rows if r['kind'] == '主段+短尾')
    print(f'  主段+短尾 : {n_tail} 天   ← 大概率该合并')
    print(f'  多场次    : {len(rows)-n_tail} 天   ← 多半是上午/下午两场，该保留')
    print()

    for r in rows[:15]:
        mark = '🔗' if r['kind'] == '主段+短尾' else '⏸'
        print(f"  {mark} {r['date']} {r['prefix'][:14]:16} {len(r['items'])} 条  "
              f"合计 {fmt_dur(r['total']):>8}  [{r['kind']}]")
        for i, it in enumerate(r['items']):
            gap = r['gaps'][i - 1] if i else None
            g = f'   ← 空档 {fmt_gap(gap)}' if gap is not None else ''
            print(f"        {it['time'][:2]}:{it['time'][2:]}  {it['segs']:3} 段  "
                  f"{fmt_dur(it['duration'] or 0):>8}  {it['name']}{g}")
    if len(rows) > 15:
        print(f'  … 其余 {len(rows)-15} 天见清单文件')

    if not args.apply:
        print()
        print('（这是预览，没有移动任何文件。加 --apply 执行）')
        return

    # ── 移动 ───────────────────────────────────────────────────────────
    os.makedirs(review_root, exist_ok=True)
    moved = skipped = 0
    for r in rows:
        for it in r['items']:
            dst = os.path.join(review_root, it['name'])
            if os.path.exists(dst):
                skipped += 1
                continue
            shutil.move(it['path'], dst)
            state['relocated'][it['rel']] = os.path.relpath(dst, out_root)
            moved += 1
    save_state(state_path, state)

    # ── 清单 ───────────────────────────────────────────────────────────
    lines = [
        '# 一天多场 · 待人工确认',
        '',
        f'来源：`{out_root}`，共 **{len(rows)} 天 / {total_files} 个文件**。',
        '合并规则是「同主播 + 空档 > 30 分钟就断开」，所以下面这些日子被拆成了多条。',
        '',
        '**怎么判断：**',
        '',
        '- 🔗 **主段+短尾** —— 短的那几条加起来不到最长那条的一半。多半是直播中途断了一次，',
        '  后面又续了一小段。**想连起来看就合并**：把这几条的源 `.ts` 一起拼一次即可。',
        '- ⏸ **多场次** —— 几条体量相当（比如上午一场、下午一场）。**通常应该保留**，',
        '  它们是两次独立的直播。',
        '',
        '空档 = 下一场开始 − 上一场结束（用源分片文件名里的录制时间算的）。',
        '',
        f'清单生成时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S}',
        '',
        '---',
        '',
    ]
    cur_date = None
    for r in rows:
        if r['date'] != cur_date:
            cur_date = r['date']
        mark = '🔗 主段+短尾' if r['kind'] == '主段+短尾' else '⏸ 多场次'
        lines.append(f"## {r['date'][:4]}-{r['date'][4:6]}-{r['date'][6:]}  ·  {r['prefix']}  ·  {mark}")
        lines.append('')
        lines.append(f"合计 {fmt_dur(r['total'])}　原目录 `{r['sub']}`")
        lines.append('')
        lines.append('| 开始 | 段数 | 时长 | 与上一场的空档 | 文件 |')
        lines.append('|---|---|---|---|---|')
        for i, it in enumerate(r['items']):
            gap = r['gaps'][i - 1] if i else None
            lines.append(f"| {it['time'][:2]}:{it['time'][2:]} | {it['segs']} | "
                         f"{fmt_dur(it['duration'] or 0)} | "
                         f"{fmt_gap(gap) if gap is not None else '—'} | `{it['name']}` |")
        lines.append('')

    manifest = os.path.join(review_root, '_清单.md')
    with open(manifest, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')

    print()
    print('=' * 68)
    print(f'已移动 {moved} 个文件到 {review_root}'
          + (f'（{skipped} 个已存在，跳过）' if skipped else ''))
    print(f'清单：{manifest}')
    print('源 .ts 文件未做任何改动。')


if __name__ == '__main__':
    main()
