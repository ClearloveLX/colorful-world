#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""合集视频探测 / 合并 PoC（不改库、不改代码，纯离线分析）。

背景：直播录播工具通常按固定时长切段（常见 600s），一场 3 小时的直播会落成
18 个文件。这些分片进库后就是 18 张互不相干的卡片 —— 本工具负责回答两件事：

  1. scan  —— 库里/磁盘上哪些视频其实是「同一条直播的连续分片」？
               给出分组、置信度、依据（文件名时间戳 / mtime / 序号）。
  2. merge —— 把某一组合并无损拼成一个 mp4（ffmpeg concat + -c copy，不重编码）。

用法：
    # 扫库（默认读项目 data/image_classifier.db），只报告不动任何东西
    python tools/collection_probe.py scan
    python tools/collection_probe.py scan --out output/collections.json
    python tools/collection_probe.py scan --root "L:\\data\\good\\<模特ID>"

    # 合并第 0 组（默认 dry-run，只打印命令）
    python tools/collection_probe.py merge --report output/collections.json --index 0
    python tools/collection_probe.py merge --report output/collections.json --index 0 --apply

只依赖标准库；merge 需要 PATH 里有 ffmpeg/ffprobe（或 --ffmpeg 指定）。
"""

from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, asdict

# ── 常量 ──────────────────────────────────────────────────────────────────────

DEFAULT_DB = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'data', 'image_classifier.db')
)

VIDEO_EXTS = {
    '.mp4', '.mkv', '.mov', '.avi', '.wmv', '.flv', '.ts', '.m2ts', '.mts',
    '.webm', '.m4v', '.mpg', '.mpeg', '.rmvb', '.3gp', '.f4v', '.vob',
}

# 分段录制器写进文件名的时间戳形态：
#   连写式   前缀202411100827.ts        → YYYYMMDDHHMM（**没有秒**，12 位）
#   连写带秒 前缀20241110082735.ts      → YYYYMMDDHHMMSS（14 位）
#   分隔式   前缀_2026-09-26_21-30-00   /  前缀_20261005_134854
# 连写式必须**先**试：12/14 位连续数字里，`(?<!\d)…(?!\d)` 保证整段数字必须完整匹配，
# 所以 19 位的雪花 ID（1_5104909978116817679）不会误命中。
_COMPACT_RE = re.compile(r'(?<!\d)(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?(?!\d)')
_DATE_RE = re.compile(r'(?<!\d)(\d{4})[-._]?(\d{2})[-._]?(\d{2})(?!\d)')
_TIME_RE = re.compile(r'(?<!\d)(\d{2})[-._:]?(\d{2})[-._:]?(\d{2})(?!\d)')

# 下载器/复制留下的去重后缀：xxx (12).mp4 / xxx[3].ts / xxx_2.mp4
_NOISE_SUFFIX_RE = re.compile(r'\s*(?:[\(\[（【]\s*\d+\s*[\)\]）】]|_\d{1,4})\s*$')

# 已入库文件路径形如 data\good\<模特ID>\001\<uuid>.mp4，DATA_ROOT 默认 L:\data
_ENV_DATA_ROOT = os.environ.get('CW_DATA_ROOT')


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class Record:
    path: str                     # 绝对路径
    name: str                     # 显示名（original_file_name）
    size: int
    duration_ms: int | None
    mtime: float | None
    file_id: str | None = None
    created_at: str | None = None

    @property
    def duration(self) -> float:
        return (self.duration_ms or 0) / 1000.0


@dataclass
class Segment:
    index: int
    path: str
    name: str
    size: int
    duration: float
    time_key: str | None           # ISO 时间，用于排序/展示
    time_source: str               # filename | mtime | created_at | sequence | name
    file_id: str | None = None


@dataclass
class Collection:
    key: str
    directory: str
    prefix: str
    segments: list = field(default_factory=list)
    confidence: str = 'low'        # high | medium | low
    reasons: list = field(default_factory=list)

    @property
    def total_duration(self) -> float:
        return sum(s.duration for s in self.segments)

    @property
    def total_size(self) -> int:
        return sum(s.size for s in self.segments)

    def to_dict(self) -> dict:
        return {
            'key': self.key,
            'directory': self.directory,
            'prefix': self.prefix,
            'confidence': self.confidence,
            'reasons': self.reasons,
            'segment_count': len(self.segments),
            'total_duration_s': round(self.total_duration, 2),
            'total_size': self.total_size,
            'segments': [asdict(s) for s in self.segments],
        }


# ── 文件名解析 ────────────────────────────────────────────────────────────────

def _timestamp_span(stem: str) -> tuple[int, int] | None:
    """定位文件名里时间戳所占的字符区间；认不出返回 None。

    `parse_name_time`（取值）和 `normalize_prefix`（抹掉）共用这一份判定，
    两处各写一遍正是"解析得出、前缀抹不掉"这类漂移的来源。
    """
    cm = _COMPACT_RE.search(stem)
    if cm:
        y, mo, d, hh, mi = (int(g) for g in cm.groups()[:5])
        ss = int(cm.group(6)) if cm.group(6) else 0
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31 and hh <= 23 and mi <= 59 and ss <= 59:
            return cm.span()
    dm = _DATE_RE.search(stem)
    if not dm:
        return None
    try:
        year, month, day = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
        if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
            return None
    except ValueError:
        return None
    tm = _TIME_RE.search(stem, dm.end())
    if not tm:
        return dm.span()          # 只有日期：精度低，但仍可用来排序
    try:
        hh, mm, ss = int(tm.group(1)), int(tm.group(2)), int(tm.group(3))
        if hh > 23 or mm > 59 or ss > 59:
            return dm.span()
    except ValueError:
        return dm.span()
    return (dm.start(), tm.end())


def parse_name_time(name: str) -> _dt.datetime | None:
    """从文件名里抠出录制时间；抠不到返回 None。"""
    stem = os.path.splitext(os.path.basename(name))[0]

    cm = _COMPACT_RE.search(stem)
    if cm:
        y, mo, d, hh, mi = (int(g) for g in cm.groups()[:5])
        ss = int(cm.group(6)) if cm.group(6) else 0
        try:
            if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31 and hh <= 23 and mi <= 59 and ss <= 59:
                return _dt.datetime(y, mo, d, hh, mi, ss)
        except ValueError:
            pass

    dm = _DATE_RE.search(stem)
    if not dm:
        return None
    try:
        year, month, day = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
        if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
            return None
        base = _dt.datetime(year, month, day)
    except ValueError:
        return None
    tm = _TIME_RE.search(stem, dm.end())
    if not tm:
        # 只有日期没有时刻：退回当天 00:00，标记为低精度（排序仍可用）
        return base
    try:
        hh, mm, ss = int(tm.group(1)), int(tm.group(2)), int(tm.group(3))
        if hh > 23 or mm > 59 or ss > 59:
            return base
        return base.replace(hour=hh, minute=mm, second=ss)
    except ValueError:
        return base


def normalize_prefix(name: str) -> str:
    """把文件名归一成「同一场直播的前缀」：去掉扩展名、时间戳、去重后缀。"""
    stem = os.path.splitext(os.path.basename(name))[0]
    span = _timestamp_span(stem)
    if span:
        stem = (stem[:span[0]] + ' ' + stem[span[1]:]).strip(' -_.[]()')
    prev = None
    while prev != stem:
        prev = stem
        stem = _NOISE_SUFFIX_RE.sub('', stem).strip()
    return re.sub(r'[\s\-_.]+', ' ', stem).strip().lower()


def trailing_sequence(name: str) -> int | None:
    """取文件名尾部的序号（xxx_003.ts / xxx (3).mp4 → 3）。"""
    stem = os.path.splitext(os.path.basename(name))[0]
    m = re.search(r'(\d{1,5})\s*[\)\]）】]?\s*$', stem)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


# ── 分组 ──────────────────────────────────────────────────────────────────────

def _time_key(rec: Record) -> tuple[_dt.datetime | None, str]:
    """排序键：(时间, 兜底字符串)。时间优先级 文件名 > mtime > created_at。"""
    t = parse_name_time(rec.name)
    if t:
        return t, 'filename'
    if rec.mtime:
        return _dt.datetime.fromtimestamp(rec.mtime), 'mtime'
    if rec.created_at:
        try:
            return _dt.datetime.fromisoformat(rec.created_at.replace('Z', '')), 'created_at'
        except ValueError:
            pass
    return None, 'name'


def _model_key(path: str) -> str:
    """取 `data/good/<模特ID>/...` 里的模特ID。

    认不出 `good/` 段（比如扫的是还没入库的录制目录）就返回空串 ——
    此时「跨模特」无从谈起，不能把"跨目录"误判成"跨模特"。
    """
    parts = os.path.normpath(path).split(os.sep)
    low = [p.lower() for p in parts]
    if 'good' in low:
        i = low.index('good')
        if i + 1 < len(parts):
            return parts[i + 1].lower()
    return ''


def group_records(
    records: list[Record],
    segment_seconds: float = 600.0,
    tolerance_s: float = 180.0,
    min_segments: int = 2,
    min_duration_s: float = 30.0,
) -> list[Collection]:
    """把候选视频切成「同一条直播的连续分片」组。

    判定链（逐条都要过，任一断开就切组）：
      1. 同前缀（时间戳/序号/去重后缀都已被抹掉）
      2. 相邻两段时间上连续：next.t - (prev.t + prev.duration) ∈ [-10s, tolerance]  ← 主判据
      3. 组内「像分片」的段占比 ≥ 60%（段长落在基准段长 ±50% 内）

    ⚠️ 「同目录」**不是**必要条件：`LibraryLayout` 让视频每 500 个就滚一个新序号
    文件夹（001 → 002），同一场直播的分片完全可能跨目录。目录只在报告里标出来
    （`cross_directory`），供人工判断，不参与切组。
    重复文件也不会被误并：两份同名同长的文件时间相同，gap = -duration，过不了第 2 条。
    """
    buckets: dict[str, list[Record]] = collections.defaultdict(list)
    for rec in records:
        # v2：只按前缀分桶，不按目录 —— 同一场直播的分片可能因序号滚动跨目录
        buckets[normalize_prefix(rec.name)].append(rec)

    out: list[Collection] = []
    for prefix, items in buckets.items():
        if len(items) < min_segments:
            continue
        items.sort(key=lambda r: (_time_key(r)[0] or _dt.datetime.min, r.name))
        directory = os.path.dirname(items[0].path).lower()

        # 桶内基准段长：只取「成规模的段」的众数区间，避免被 10 秒的碎片带偏
        durs = [r.duration for r in items if r.duration >= min_duration_s]
        if not durs:
            continue
        base = statistics.median(durs)
        if base <= 0:
            continue
        lo, hi = base * 0.5, base * 1.5

        current: list[Record] = [items[0]]
        sources: list[str] = [_time_key(items[0])[1]]

        def flush(group: list[Record], srcs: list[str]) -> None:
            if len(group) < min_segments:
                return
            near = sum(1 for r in group if lo <= r.duration <= hi)
            if near / len(group) < 0.6:
                return
            src_set = set(srcs)
            dirs = {os.path.dirname(r.path).lower() for r in group}
            models = {m for m in (_model_key(r.path) for r in group) if m}
            reasons = [f'同前缀({prefix[:40] or "无前缀"})',
                       f'基准段长 {base:.0f}s，{near}/{len(group)} 段落在 ±50% 内']
            if len(dirs) > 1:
                reasons.append(f'跨 {len(dirs)} 个目录（序号滚动，正常）')
            if len(models) > 1:
                # 分片跨了不同的模特目录 —— 可能是同一个人被录成了两个模特，也可能是误并
                reasons.append(f'⚠ 跨 {len(models)} 个模特目录，需人工确认')
            if 'filename' in src_set:
                confidence = 'high'
                reasons.append('时间戳来自文件名')
            elif 'mtime' in src_set:
                confidence = 'medium'
                reasons.append('时间来自文件 mtime')
            else:
                confidence = 'low'
                reasons.append('时间来自入库时间/名称序，需人工确认')
            if len(models) > 1:
                confidence = {'high': 'medium', 'medium': 'low'}.get(confidence, 'low')
            segs = []
            for i, r in enumerate(group):
                t, src = _time_key(r)
                segs.append(Segment(
                    index=i, path=r.path, name=r.name, size=r.size,
                    duration=round(r.duration, 3),
                    time_key=t.isoformat(sep=' ') if t else None,
                    time_source=src, file_id=r.file_id,
                ))
            key = f'{prefix[:40]}|{segs[0].name[:40]}'
            out.append(Collection(key=key, directory=os.path.dirname(group[0].path).lower(),
                                  prefix=prefix, segments=segs,
                                  confidence=confidence, reasons=reasons))

        for prev, cur in zip(items, items[1:]):
            tp, sp = _time_key(prev)
            tc, sc = _time_key(cur)
            gap = None
            if tp and tc:
                gap = (tc - (tp + _dt.timedelta(seconds=prev.duration))).total_seconds()
            if gap is not None and -10.0 <= gap <= tolerance_s:
                current.append(cur)
                sources.append(sc)
            else:
                flush(current, sources)
                current, sources = [cur], [sc]
        flush(current, sources)

    out.sort(key=lambda c: (-c.total_duration, c.directory))
    return out


# ── 数据源 ────────────────────────────────────────────────────────────────────

def _resolve_data_root(db_path: str) -> str:
    if _ENV_DATA_ROOT:
        return _ENV_DATA_ROOT
    drive_root = os.path.abspath(os.path.join(os.path.dirname(db_path), '..'))
    for cand in (r'L:\data', os.path.join(drive_root, 'data')):
        if os.path.isdir(cand):
            return cand
    return os.path.join(drive_root, 'data')


def _resolve_abs(p: str, data_root: str) -> str:
    if not p:
        return p
    p = p.replace('/', os.sep)
    if os.path.isabs(p):
        return p
    rel = p
    if rel.lower().startswith('data' + os.sep):
        rel = rel[len('data' + os.sep):]
    return os.path.join(data_root, rel)


def records_from_db(db_path: str) -> list[Record]:
    import sqlite3
    if not os.path.isfile(db_path):
        raise SystemExit(f'找不到数据库：{db_path}')
    data_root = _resolve_data_root(db_path)
    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, file_path, file_name, original_file_name, file_size, "
            "duration_ms, created_at FROM files "
            "WHERE media_kind = 'video' AND COALESCE(duration_ms, 0) >= 30000"
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        abs_p = _resolve_abs(r['file_path'], data_root)
        mtime = None
        try:
            mtime = os.path.getmtime(abs_p)
        except OSError:
            mtime = None
        out.append(Record(
            path=abs_p,
            name=r['original_file_name'] or r['file_name'] or r['id'],
            size=r['file_size'] or 0,
            duration_ms=r['duration_ms'],
            mtime=mtime,
            file_id=r['id'],
            created_at=r['created_at'],
        ))
    return out


def derive_durations_from_names(records: list[Record], ffprobe: str | None = None,
                                max_gap_s: float = 7200.0,
                                tolerance: float = 0.25) -> tuple[int, int, int]:
    """分段录制器的时长真值：**下一段的开始时间 − 本段的开始时间**。

    为什么值得这么做：4992 个 350MB 的 .ts 逐个 ffprobe 要十几分钟，而文件名里的
    时间戳本来就是录制器写的分段起点，相邻两段之差就是本段时长 —— 实测误差 ≤ 0.2 秒
    （10 分钟的分段上，那是 0.03%）。

    ⚠️ **但不是任何间隔都能当段长**。直播断流时录制器会重开一个文件，于是出现
    「上一段开始 + 60 秒 = 下一段开始」，而上一个文件里其实只录了 3 秒
    （实测踩到：推算 60.0s / 真实 3.23s，差 56.77s）。所以：

      * 先求该前缀下所有相邻间隔的**众数**（分段录制器的设定值，本例是 600s）；
      * 只有间隔落在众数 ±tolerance 内才用来推算时长；
      * 偏离的（断流重启）和每场最后一段，一律留给 ffprobe 实测。

    返回 (推算成功数, ffprobe 兜底数, 推算不可信数)。
    """
    buckets: dict[str, list[Record]] = collections.defaultdict(list)
    for r in records:
        buckets[normalize_prefix(r.name)].append(r)

    derived = probed = rejected = 0
    for items in buckets.values():
        timed = [r for r in items if parse_name_time(r.name)]
        timed.sort(key=lambda r: (parse_name_time(r.name), r.name))
        if not timed:
            continue

        deltas = []
        for prev, cur in zip(timed, timed[1:]):
            d = (parse_name_time(cur.name) - parse_name_time(prev.name)).total_seconds()
            if 0 < d <= max_gap_s:
                deltas.append(d)
        if not deltas:
            continue
        modal = collections.Counter(int(round(d)) for d in deltas).most_common(1)[0][0]
        lo, hi = modal * (1 - tolerance), modal * (1 + tolerance)

        need_probe = []
        for prev, cur in zip(timed, timed[1:]):
            d = (parse_name_time(cur.name) - parse_name_time(prev.name)).total_seconds()
            if lo <= d <= hi:
                prev.duration_ms = int(d * 1000)
                derived += 1
            else:
                need_probe.append(prev)          # 断流重启，推算不可信
        need_probe.append(timed[-1])             # 每场最后一段没有下一段可比

        for r in need_probe:
            if r.duration_ms is not None:
                continue
            rejected += 1
            if ffprobe:
                got = probe_duration_ms(r.path, ffprobe)
                if got:
                    r.duration_ms = got
                    probed += 1
    return derived, probed, rejected


def records_from_dir(root: str, ffprobe: str | None = None,
                     derive_durations: bool = False) -> list[Record]:
    out: list[Record] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() not in VIDEO_EXTS:
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            dur_ms = None
            if ffprobe and not derive_durations:
                dur_ms = probe_duration_ms(full, ffprobe)
            out.append(Record(path=full, name=fn, size=st.st_size,
                              duration_ms=dur_ms, mtime=st.st_mtime))
    if derive_durations:
        derive_durations_from_names(out, ffprobe)
    return out


# ── ffprobe / ffmpeg ─────────────────────────────────────────────────────────

def which_ffmpeg(explicit: str | None = None) -> tuple[str, str]:
    if explicit:
        ff = explicit
        fp = os.path.join(os.path.dirname(explicit), 'ffprobe' + ('.exe' if os.name == 'nt' else ''))
        return ff, (fp if os.path.isfile(fp) else shutil.which('ffprobe') or 'ffprobe')
    ff = shutil.which('ffmpeg')
    fp = shutil.which('ffprobe')
    if not ff:
        for cand in (r'D:\Program Files\ffmpeg\bin\ffmpeg.exe', '/usr/bin/ffmpeg', '/usr/local/bin/ffmpeg'):
            if os.path.isfile(cand):
                ff = cand
                fp = fp or os.path.join(os.path.dirname(cand), 'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
                break
    if not ff:
        raise SystemExit('PATH 里没有 ffmpeg，请用 --ffmpeg 指定完整路径')
    return ff, (fp or 'ffprobe')


def probe_streams(path: str, ffprobe: str) -> dict:
    """取编码参数；合并前用它判断能不能 -c copy。"""
    cmd = [ffprobe, '-v', 'error', '-print_format', 'json',
           '-show_entries', 'stream=index,codec_type,codec_name,width,height,pix_fmt,sample_rate,channels,time_base',
           '-show_entries', 'format=format_name,duration', path]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if res.returncode != 0:
        return {}
    try:
        return json.loads(res.stdout or '{}')
    except json.JSONDecodeError:
        return {}


def probe_duration_ms(path: str, ffprobe: str) -> int | None:
    data = probe_streams(path, ffprobe)
    try:
        return int(float(data['format']['duration']) * 1000)
    except (KeyError, TypeError, ValueError):
        return None


def signature(data: dict) -> tuple:
    """用于 -c copy 可行性判断的编码指纹。

    **必须排序**：同一个编码的参数，在 TS 里音频流可能排在视频流前面，
    在 mp4 里又反过来。不排序就会把"流顺序不同"误判成"编码参数不一致"，
    于是明明能无损拼接的场次被判成"需要重编码"（实测踩过：5 个样本报 2 种指纹，
    逐字段看完全一样，只有顺序不同）。
    """
    sig = []
    for s in data.get('streams', []):
        if s.get('codec_type') in ('video', 'audio'):
            sig.append((
                s.get('codec_type'), s.get('codec_name'), s.get('width'), s.get('height'),
                s.get('pix_fmt'), s.get('sample_rate'), s.get('channels'),
            ))
    return tuple(sorted(sig, key=lambda x: (x[0] or '', x[1] or '')))


# ── 合并 ──────────────────────────────────────────────────────────────────────

def build_concat_list(paths: list[str], out_txt: str) -> str:
    """写 ffmpeg concat 清单。

    两个必须做对的地方：
      * **UTF-8 无 BOM**：路径里有中文时，ANSI/带 BOM 都会让 ffmpeg 报
        "Impossible to open"（实测踩过）；
      * 路径统一成正斜杠并把单引号转义，Windows 反斜杠在清单里会被当转义符。
    """
    lines = []
    for p in paths:
        p = os.path.abspath(p).replace('\\', '/').replace("'", "'\\''")
        lines.append(f"file '{p}'")
    with open(out_txt, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('\n'.join(lines) + '\n')
    return out_txt


# `-movflags +faststart` 会把整个文件二次重写一遍（把 moov 挪到开头）——
# 实测 2 GB 的场次：带 faststart 67 MiB/s，不带 150 MiB/s，**慢 2.2 倍**。
# `-moov_size N` 改成在文件头预留 N 字节，单趟写入就能把 moov 放在最前：
# 实测 141 MiB/s（和不预留基本一样），moov 偏移 36 —— 速度与可秒开兼得。
# 预留量按总时长估：实测 3000 秒的场次需要约 3.07 MB（≈1024 B/s），这里给 2 倍余量 + 4MB 底。
MOOV_BYTES_PER_SECOND = 2048
MOOV_BASE_BYTES = 4 * 1024 * 1024


def estimate_moov_size(total_seconds: float) -> int:
    return MOOV_BASE_BYTES + int(max(0.0, total_seconds) * MOOV_BYTES_PER_SECOND)


def merge_collection(
    segments: list[dict],
    out_path: str,
    ffmpeg: str,
    ffprobe: str,
    apply: bool = False,
    on_progress=None,
    moov_size: int | None = None,
    verify_real: bool = True,
) -> dict:
    """无损拼接。返回 {ok, command, out_duration, expected, note, ...}。

    校验用的是**实测合计**而不是文件名推算的合计：
    文件名推算（下一段开始 − 本段开始）在录制器卡顿时会高估段长 —— 实测有一组
    推算 540s 实际只有 47.1s，整组推算比实测多 895s，于是明明拼得好好的产物
    被"时长偏差超 1%"判成失败（12 个失败里有 10 个是这么来的）。
    所以：先按推算值快速判一次，**判不过就用 ffprobe 把每段实测一遍再判**。

    失败时按阶梯降级重试，尽可能保住无损：
      1. `-c copy` + `-moov_size`（无损，默认）
      2. `-c copy` + `+faststart`（moov 预留不够时）
      3. `-c:v copy -c:a aac`（视频仍无损，只重编音频）—— 治 ADTS 帧损坏、音轨缺失
      4. `-c:v libx264 -crf 18 -c:a aac`（全重编，最后手段，慢且有损）
    """
    paths = [s['path'] for s in segments]
    for p in paths:
        if not os.path.isfile(p):
            return {'ok': False, 'note': f'分片不存在：{p}'}

    sigs = [signature(probe_streams(p, ffprobe)) for p in paths]
    uniq = {s for s in sigs}
    copy_ok = len(uniq) == 1 and all(s for s in uniq)

    derived_total = round(sum(s['duration'] for s in segments), 3)
    if moov_size is None:
        moov_size = estimate_moov_size(derived_total)

    tmpdir = tempfile.mkdtemp(prefix='cw_concat_')
    list_txt = build_concat_list(paths, os.path.join(tmpdir, 'list.txt'))

    head = [ffmpeg, '-hide_banner', '-loglevel', 'warning',
            '-f', 'concat', '-safe', '0', '-i', list_txt,
            '-map', '0:v:0', '-map', '0:a:0?']
    ladder = [
        ('copy+moov', ['-c', 'copy', '-moov_size', str(int(moov_size))]),
        ('copy+faststart', ['-c', 'copy', '-movflags', '+faststart']),
        ('audio-reencode', ['-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k',
                            '-movflags', '+faststart']),
        ('full-reencode', ['-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
                           '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart']),
    ]

    def cmd_of(opts):
        return head + opts + ['-y', out_path]

    result = {'ok': False, 'copy_ok': copy_ok,
              'expected_duration': derived_total, 'out_duration': None,
              'note': '' if copy_ok else '各分片编码参数不一致', 'moov_size': int(moov_size)}
    if not apply:
        result['command'] = ' '.join(cmd_of(ladder[0][1]))
        result['note'] = (result['note'] + ' ').strip() + ' [dry-run，加 --apply 才会真的执行]'
        return result

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tolerance = max(2.0, derived_total * 0.01)
    tried = []
    best = None

    def probe_all():
        vals = [probe_duration_ms(p, ffprobe) for p in paths]
        return (sum(vals) / 1000.0) if all(vals) else None

    for name, opts in ladder:
        cmd = cmd_of(opts)
        result['command'] = ' '.join(f'"{c}"' if ' ' in c else c for c in cmd)
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace')
        if proc.returncode != 0:
            err = (proc.stderr or '')[-400:]
            tried.append(f'{name}: 退出码 {proc.returncode}')
            # moov 预留不够 → 下一档正好是 faststart；其它错误也继续降级
            if on_progress:
                on_progress(f'{name} 失败，降级重试…')
            result['note'] = f'{name} 失败: {err}'
            continue

        got = probe_duration_ms(out_path, ffprobe)
        if not got:
            tried.append(f'{name}: 产物无法解析')
            continue
        got_s = round(got / 1000.0, 3)

        # 判一次：先用推算合计，判不过再用实测合计
        drift = abs(got_s - derived_total)
        if drift <= tolerance:
            result.update(ok=True, out_duration=got_s, out_size=os.path.getsize(out_path),
                          strategy=name,
                          note=f'时长偏差 {drift:.2f}s，无损拼接成功'
                               + ('' if name == 'copy+moov' else f'（{name}）'))
            try:
                shutil.rmtree(tmpdir, ignore_errors=True)
            except OSError:
                pass
            return result

        real_total = probe_all() if verify_real else None
        if real_total:
            drift_real = abs(got_s - real_total)
            if drift_real <= max(2.0, real_total * 0.01):
                result.update(ok=True, out_duration=got_s, out_size=os.path.getsize(out_path),
                              strategy=name, real_total=round(real_total, 3),
                              note=f'与实测合计一致（偏差 {drift_real:.2f}s）；'
                                   f'文件名推算的 {derived_total:.1f}s 高估了 {drift:.1f}s'
                                   + ('' if name == 'copy+moov' else f'（{name}）'))
                try:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                except OSError:
                    pass
                return result
            tried.append(f'{name}: 时长偏差 {drift_real:.1f}s（对实测）')
            result['note'] = (f'时长偏差 {drift_real:.1f}s（对实测 {real_total:.1f}s），'
                              f'分片时间戳可能不连续')
        else:
            tried.append(f'{name}: 时长偏差 {drift:.1f}s（推算合计）')
            result['note'] = f'时长偏差 {drift:.1f}s，且无法实测重算'

        best = (name, got_s)
        if on_progress:
            on_progress(f'{name} 时长校验没过，降级重试…')

    result['tried'] = tried
    if best:
        result['out_duration'] = best[1]
    try:
        if os.path.isfile(out_path):
            os.remove(out_path)
    except OSError:
        pass
    try:
        shutil.rmtree(tmpdir, ignore_errors=True)
    except OSError:
        pass
    return result


# ── CLI ───────────────────────────────────────────────────────────────────────

def _fmt_dur(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def _fmt_size(n: float) -> str:
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.1f}{unit}' if unit != 'B' else f'{int(n)}B'
        n /= 1024
    return f'{n:.1f}TB'


def cmd_scan(args) -> int:
    if args.root:
        ff, fp = which_ffmpeg(args.ffmpeg)
        if args.derive_durations:
            print(f'扫描目录（时长由文件名时间戳推算，只有每场末段用 ffprobe）：{args.root}')
        else:
            print(f'扫描目录（ffprobe 逐个探时长，较慢）：{args.root}')
        records = records_from_dir(args.root, fp, derive_durations=args.derive_durations)
        missing = sum(1 for r in records if not r.duration_ms)
        if missing:
            print(f'  ⚠ {missing} 个文件拿不到时长（文件名无时间戳且未 ffprobe），不参与分组')
    else:
        print(f'扫描数据库：{args.db}')
        records = records_from_db(args.db)

    print(f'候选视频 {len(records)} 个（时长 ≥ {args.min_duration:g}s）')
    groups = group_records(records, args.segment_seconds, args.tolerance,
                           args.min_segments, args.min_duration)
    multi = [g for g in groups if len(g.segments) >= args.min_segments]
    files_in = sum(len(g.segments) for g in multi)
    total = sum(g.total_duration for g in multi)

    print()
    print(f'发现 {len(multi)} 组合集，覆盖 {files_in} 个分片，合计 {_fmt_dur(total)}')
    print('（如果折叠成一张卡，网格里会少掉 %d 张卡片）' % max(0, files_in - len(multi)))
    print()

    for i, g in enumerate(multi[: args.show]):
        flag = {'high': '★', 'medium': '☆', 'low': '?'}[g.confidence]
        print(f'[{i}] {flag} {len(g.segments)} 段 · {_fmt_dur(g.total_duration)} · '
              f'{_fmt_size(g.total_size)} · {g.confidence}')
        print(f'    目录 {g.directory}')
        print(f'    前缀 {g.prefix[:70] or "(空)"}')
        for s in g.segments[:6]:
            print(f'      #{s.index:<3} {_fmt_dur(s.duration):>8}  {s.time_key or "-":<19} '
                  f'[{s.time_source}] {s.name[:58]}')
        if len(g.segments) > 6:
            print(f'      … 其余 {len(g.segments) - 6} 段')
        print()

    if args.out:
        payload = {
            'generated_at': _dt.datetime.now().isoformat(timespec='seconds'),
            'source': args.root or args.db,
            'segment_seconds': args.segment_seconds,
            'collections': [g.to_dict() for g in multi],
        }
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print(f'已写出 {args.out}（{len(multi)} 组）')
    return 0


def cmd_merge(args) -> int:
    with open(args.report, 'r', encoding='utf-8') as fh:
        payload = json.load(fh)
    groups = payload.get('collections') or []
    if not groups:
        print('报告里没有合集')
        return 1
    if not (0 <= args.index < len(groups)):
        print(f'--index 越界：报告里有 {len(groups)} 组')
        return 1
    group = groups[args.index]
    segs = group['segments']
    print(f"合集 [{args.index}] {len(segs)} 段 · {_fmt_dur(group['total_duration_s'])} · "
          f"{_fmt_size(group['total_size'])} · 置信度 {group['confidence']}")
    for s in segs:
        print(f"   #{s['index']:<3} {_fmt_dur(s['duration']):>8}  {os.path.basename(s['path'])}")

    ff, fp = which_ffmpeg(args.ffmpeg)
    out_path = args.out or os.path.join(
        os.path.dirname(os.path.dirname(segs[0]['path'])),
        '_collections',
        re.sub(r'[\\/:*?"<>|]', '_', (group['prefix'] or 'collection'))[:60] + '.mp4',
    )
    print(f'\n输出 → {out_path}')
    res = merge_collection(segs, out_path, ff, fp, apply=args.apply,
                           on_progress=lambda m: print('  ' + m))
    print(f"命令：{res['command']}")
    if res.get('copy_ok') is False:
        print('⚠ ' + (res.get('note') or '编码参数不一致'))
    if args.apply:
        print('结果：' + ('✅ ' if res['ok'] else '❌ ') + str(res.get('note')))
        if res.get('out_duration'):
            print(f"  产物时长 {_fmt_dur(res['out_duration'])} / 期望 {_fmt_dur(res['expected_duration'])}"
                  + (f" · {_fmt_size(res['out_size'])}" if res.get('out_size') else ''))
        if res['ok'] and args.delete_parts:
            for s in segs:
                try:
                    os.remove(s['path'])
                    print(f"  已删除分片 {os.path.basename(s['path'])}")
                except OSError as exc:
                    print(f"  删除失败 {os.path.basename(s['path'])}: {exc}")
    else:
        print('（dry-run，加 --apply 执行）')
    return 0 if (res['ok'] or not args.apply) else 2


def collect_by_date(root: str, date: str, ffprobe: str | None = None) -> list[Record]:
    """取某个日期（YYYYMMDD）下所有分片，按录制时间排好序，并补齐时长。

    用于「先把某一天拼起来看看」这种场景：不依赖分组结果，直接按日期圈定，
    所以**跨空档也会拼进去**（那正是要看的东西）。时长先由文件名推算，
    推算不出来的（断流点、每场末段）再 ffprobe 实测。
    """
    want = str(date).replace('-', '').replace('/', '')
    if len(want) != 8 or not want.isdigit():
        raise SystemExit(f'--date 需要 YYYYMMDD，收到 {date!r}')
    recs = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if os.path.splitext(fn)[1].lower() not in VIDEO_EXTS:
                continue
            t = parse_name_time(fn)
            if not t or t.strftime('%Y%m%d') != want:
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            recs.append(Record(path=full, name=fn, size=st.st_size,
                               duration_ms=None, mtime=st.st_mtime))
    if not recs:
        raise SystemExit(f'{root} 下找不到 {want} 的任何视频')
    recs.sort(key=lambda r: (parse_name_time(r.name), r.name))
    derive_durations_from_names(recs, ffprobe)
    for r in recs:
        if not r.duration_ms and ffprobe:
            r.duration_ms = probe_duration_ms(r.path, ffprobe)
    return recs


def cmd_merge_date(args) -> int:
    """按日期合并（不依赖分组），用于「先把某一天拼起来看看」。"""
    ff, fp = which_ffmpeg(args.ffmpeg)
    recs = collect_by_date(args.root, args.date, fp)
    print(f'{args.date} 共 {len(recs)} 个分片 / {sum(r.size for r in recs)/2**30:.2f} GiB')
    missing = [r for r in recs if not r.duration_ms]
    if missing:
        print(f'  ⚠ {len(missing)} 个拿不到时长，无法合并')
        return 1

    # 把空档标出来：这正是"拼起来对不对"的关键
    print()
    prev_end = None
    total = 0.0
    for r in recs:
        t = parse_name_time(r.name)
        gap = (t - prev_end).total_seconds() if prev_end else 0
        flag = '  ← ⚠ 空档' if gap > 60 else ''
        print(f'  {t:%H:%M:%S}  {r.duration_ms/1000:7.1f}s  {r.size/2**20:7.1f} MiB'
              f'  {r.name}{flag}')
        prev_end = t + _dt.timedelta(seconds=r.duration_ms / 1000)
        total += r.duration_ms / 1000
    print(f'  ── 合计 {_fmt_dur(total)}（{total:.1f} 秒）')
    print()

    # 编码一致性预检
    sigs = collections.Counter()
    for r in recs:
        sigs[signature(probe_streams(r.path, fp))] += 1
    if len(sigs) > 1:
        print(f'  ⚠ 检测到 {len(sigs)} 种编码参数：')
        for s, n in sigs.most_common():
            print(f'      ×{n}  {s}')
        print('  -c copy 会失败或产出坏文件，需要先统一转码。已中止。')
        return 1
    print('  编码参数：全部一致 ✅ 可以 -c copy 无损拼接')
    print()

    out_path = args.out
    if not out_path:
        d = os.path.dirname(recs[0].path)
        base = normalize_prefix(recs[0].name) or 'collection'
        out_path = os.path.join(d, f'{base}_{args.date}_{len(recs)}段.mp4')
    print(f'  输出 → {out_path}')
    res = merge_collection(
        [{'path': r.path, 'duration': r.duration_ms / 1000} for r in recs],
        out_path, ff, fp, apply=args.apply)
    print(f'  命令：{res["command"]}')
    if not args.apply:
        print('  （dry-run，加 --apply 执行）')
        return 0
    print(f'  结果：{"✅ 成功" if res["ok"] else "❌ 失败"} — {res.get("note")}')
    if res.get('out_duration'):
        print(f'  产物时长 {_fmt_dur(res["out_duration"])} / 期望 {_fmt_dur(res["expected_duration"])}')
        print(f'  产物大小 {_fmt_size(res["out_size"])} / 源合计 {_fmt_size(sum(r.size for r in recs))}')
    return 0 if res['ok'] else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='合集视频探测 / 无损合并 PoC')
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add_common(p):
        p.add_argument('--db', default=DEFAULT_DB, help='SQLite 库路径')
        p.add_argument('--ffmpeg', default=None, help='ffmpeg 完整路径')

    p_scan = sub.add_parser('scan', help='探测「同一条直播的连续分片」')
    add_common(p_scan)
    p_scan.add_argument('--root', default=None, help='改为扫描一个目录（会用 ffprobe 探时长）')
    p_scan.add_argument('--out', default=None, help='把结果写成 JSON')
    p_scan.add_argument('--segment-seconds', type=float, default=600.0, help='预期分段长度（秒），默认 600')
    p_scan.add_argument('--tolerance', type=float, default=180.0, help='相邻段允许的最大空档（秒），默认 180')
    p_scan.add_argument('--min-segments', type=int, default=2, help='成组所需最少段数，默认 2')
    p_scan.add_argument('--min-duration', type=float, default=30.0,
                        help='低于这个秒数的文件不参与分组（避免把碎片当分片），默认 30')
    p_scan.add_argument('--derive-durations', action='store_true',
                        help='时长由「下一段开始时间 − 本段开始时间」推算（分段录制器场景，'
                             '几千个 .ts 时快几个数量级）')
    p_scan.add_argument('--show', type=int, default=25, help='控制台最多打印几组')
    p_scan.set_defaults(func=cmd_scan)

    p_merge = sub.add_parser('merge', help='把某一组合并无损拼成一个文件')
    add_common(p_merge)
    src = p_merge.add_mutually_exclusive_group(required=True)
    src.add_argument('--report', help='scan --out 产出的 JSON')
    src.add_argument('--date', help='按日期合并（YYYYMMDD），需配合 --root')
    p_merge.add_argument('--root', default=None, help='--date 模式下要扫描的目录')
    p_merge.add_argument('--index', type=int, default=0, help='--report 模式下合并第几组')
    p_merge.add_argument('--out', default=None, help='输出文件路径')
    p_merge.add_argument('--apply', action='store_true', help='真的执行（默认只打印命令）')
    p_merge.add_argument('--delete-parts', action='store_true', help='成功后删除分片（危险）')
    p_merge.set_defaults(func=None)

    args = ap.parse_args(argv)
    if args.cmd == 'merge':
        if args.date:
            if not args.root:
                ap.error('--date 需要同时给 --root')
            return cmd_merge_date(args)
        return cmd_merge(args)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
