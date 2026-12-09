"""预览图选择器的取数逻辑：从"本模特 / 本标签的已录入媒体"里凑一批候选。

`main.py` 的 `MediaPreviewPickerDialog` 是唯一调用者，但这里**不依赖 Tkinter / 数据库**：
数据来源通过 `fetch(media_kind, limit)` 注入，因此可以直接单测（见
`tests/test_preview_candidates.py`）。对话框只负责画网格和后台线程。

为什么分图片池 / 视频池两次取，而不是查一次再过滤：
`Database.query_files_with_filters(media_kind=...)` 只接受单个类型，若不加类型直接查，
池子里可能大半是音频（实测抽样 4000 行里 410 条音频），过滤完一屏根本凑不满 10 张。
分开取池能保证图片和视频都出现在候选里。
"""
from __future__ import annotations

import random

# 一次展示多少条候选
BATCH_SIZE = 10

# 每种类型各取多少条进池（池越大，"换一批"越不容易和上一批重复）
POOL_SIZE = 25

# 候选里只考虑这两类；音频没有可看的画面，未知类型无法保证能取到图
CANDIDATE_KINDS = ("image", "video")

# 图片/视频都凑不够一批时的兜底类型：老数据里 media_kind 可能没识别出来，
# 但它们仍然可能是能取到画面的图片（多花一次查询，换"选择器不会是空的"）
FALLBACK_KIND = "unknown"


def _row_id(row):
    return (row or {}).get("id")


def candidate_pool_size(batch_size=BATCH_SIZE, pool_size=POOL_SIZE):
    """两个类型池加起来的上限，用于日志/断言。"""
    return int(batch_size), int(pool_size) * len(CANDIDATE_KINDS)


class CandidatePool:
    """维护"已经给用户看过的候选"，保证「换一批」不会原地打转。

    fetch(media_kind, limit) -> list[dict]：由调用方注入（真实实现走
    `Database.query_files_with_filters`，测试传假函数）。

    每次 next_batch()：
      1. 图片池 + 视频池 → 合并 → 打乱；
      2. 丢掉本次会话已经展示过的（seen）；
      3. 取前 batch_size 条；不足时**重置 seen 再取一次**，避免换到后面全是重复。
    """

    def __init__(self, fetch, batch_size=BATCH_SIZE, pool_size=POOL_SIZE, rng=None):
        self._fetch = fetch
        self.batch_size = max(1, int(batch_size))
        self.pool_size = max(1, int(pool_size))
        self._rng = rng or random.Random()
        self._seen = set()
        self.last_pool_count = 0

    @property
    def seen_count(self):
        return len(self._seen)

    def reset(self):
        """清空"已展示过"的记录（换模特/换标签时必须调用）。"""
        self._seen = set()

    def _load_pool(self):
        rows = []
        for kind in CANDIDATE_KINDS:
            try:
                got = self._fetch(kind, self.pool_size) or []
            except Exception:
                got = []
            rows.extend(got)
        if len(rows) < self.batch_size:
            # 图片+视频都不够一屏，再捞一次"未识别类型"兜底（老数据常见）
            try:
                rows.extend(self._fetch(FALLBACK_KIND, self.pool_size) or [])
            except Exception:
                pass
        self.last_pool_count = len(rows)
        return rows

    def next_batch(self):
        """返回这一批候选（无重复、尽量凑满 batch_size）。"""
        rows = self._load_pool()
        deduped = []
        seen_ids = set()
        for row in rows:
            rid = _row_id(row)
            if not rid or rid in seen_ids:
                continue
            seen_ids.add(rid)
            deduped.append(row)
        self._rng.shuffle(deduped)

        fresh = [row for row in deduped if _row_id(row) not in self._seen]
        if len(fresh) < self.batch_size:
            # 池子被看完了：重置后再从全池取，保证「换一批」永远有反应
            self._seen = set()
            fresh = deduped
        batch = fresh[: self.batch_size]
        self._seen.update(_row_id(row) for row in batch)
        return batch
