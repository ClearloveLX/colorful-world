"""`backend/services/preview_candidates.py` 的取数逻辑测试。

重点：一屏必须尽量凑满、图片和视频都要出现、「换一批」不会原地打转、
池子被看完后能自动重置（否则"换一批"会变成死按钮）。
"""
import unittest

from backend.services.preview_candidates import BATCH_SIZE, POOL_SIZE, CandidatePool


def make_rows(prefix, count, kind):
    return [{"id": f"{prefix}{i}", "media_kind": kind, "file_path": f"/x/{prefix}{i}.jpg"} for i in range(count)]


class FakeDb:
    """假数据库：按类型返回固定池子，并记录被问过什么。"""

    def __init__(self, images=40, videos=40):
        self.images = make_rows("img", images, "image")
        self.videos = make_rows("vid", videos, "video")
        self.unknown = []
        self.calls = []

    def fetch(self, media_kind, limit):
        self.calls.append((media_kind, limit))
        source = {"image": self.images, "video": self.videos}.get(media_kind, self.unknown)
        return list(source[:limit])


class CandidatePoolTestCase(unittest.TestCase):
    def setUp(self):
        self.db = FakeDb()
        self.pool = CandidatePool(self.db.fetch, batch_size=10, pool_size=25)

    def test_first_batch_is_full_and_unique(self):
        batch = self.pool.next_batch()
        self.assertEqual(len(batch), BATCH_SIZE)
        self.assertEqual(len({r["id"] for r in batch}), BATCH_SIZE)

    def test_queries_both_kinds(self):
        self.pool.next_batch()
        kinds = [call[0] for call in self.db.calls]
        self.assertEqual(sorted(kinds), ["image", "video"])
        self.assertTrue(all(limit == POOL_SIZE for _kind, limit in self.db.calls))

    def test_batch_can_contain_both_images_and_videos(self):
        # 池子里图片视频各 25，抽 10 条；跑多次总该同时出现过两类
        saw_image = saw_video = False
        for _ in range(5):
            self.pool.reset()
            for row in self.pool.next_batch():
                saw_image = saw_image or row["media_kind"] == "image"
                saw_video = saw_video or row["media_kind"] == "video"
        self.assertTrue(saw_image and saw_video)

    def test_batches_do_not_repeat_until_pool_is_exhausted(self):
        seen = set()
        for _ in range(4):  # 池子共 50 条，4 批 40 条不该重复
            batch = self.pool.next_batch()
            ids = {r["id"] for r in batch}
            self.assertEqual(set(), ids & seen, "换一批不该重复出现同一张")
            seen |= ids
        self.assertEqual(40, len(seen))

    def test_pool_is_reused_after_exhaustion(self):
        for _ in range(5):
            batch = self.pool.next_batch()
            self.assertEqual(BATCH_SIZE, len(batch), "池子看完后必须重置，不能返回空批次")

    def test_reset_clears_seen(self):
        self.pool.next_batch()
        self.assertGreater(self.pool.seen_count, 0)
        self.pool.reset()
        self.assertEqual(0, self.pool.seen_count)

    def test_empty_source_returns_empty_batch(self):
        pool = CandidatePool(lambda kind, limit: [], batch_size=10, pool_size=25)
        self.assertEqual([], pool.next_batch())

    def test_source_errors_are_swallowed(self):
        def boom(kind, limit):
            raise RuntimeError("db down")

        pool = CandidatePool(boom, batch_size=10, pool_size=25)
        self.assertEqual([], pool.next_batch())

    def test_small_pool_returns_what_exists(self):
        db = FakeDb(images=3, videos=2)
        pool = CandidatePool(db.fetch, batch_size=10, pool_size=25)
        batch = pool.next_batch()
        self.assertEqual(5, len(batch))
        # 再换一批时池子已经看完了，重置后仍然给这 5 条，而不是空
        self.assertEqual(5, len(pool.next_batch()))

    def test_unknown_kind_is_used_as_fallback_when_pool_is_short(self):
        db = FakeDb(images=2, videos=0)
        db.unknown = make_rows("unk", 20, "unknown")
        pool = CandidatePool(db.fetch, batch_size=10, pool_size=25)
        batch = pool.next_batch()
        self.assertEqual(10, len(batch))
        self.assertIn("unknown", [call[0] for call in db.calls])

    def test_fallback_is_not_queried_when_pool_is_full(self):
        self.pool.next_batch()
        self.assertNotIn("unknown", [call[0] for call in self.db.calls])

    def test_rows_without_id_are_dropped(self):
        db = FakeDb(images=0, videos=0)
        db.images = [{"media_kind": "image"}, {"id": "ok", "media_kind": "image"}]
        pool = CandidatePool(db.fetch, batch_size=10, pool_size=25)
        self.assertEqual(["ok"], [r["id"] for r in pool.next_batch()])

    def test_duplicate_ids_across_kinds_are_deduped(self):
        db = FakeDb(images=0, videos=0)
        db.images = [{"id": "same", "media_kind": "image"}]
        db.videos = [{"id": "same", "media_kind": "video"}]
        pool = CandidatePool(db.fetch, batch_size=10, pool_size=25)
        self.assertEqual(1, len(pool.next_batch()))

    def test_deterministic_with_seeded_rng(self):
        import random

        a = CandidatePool(FakeDb().fetch, rng=random.Random(7)).next_batch()
        b = CandidatePool(FakeDb().fetch, rng=random.Random(7)).next_batch()
        self.assertEqual([r["id"] for r in a], [r["id"] for r in b])


if __name__ == "__main__":
    unittest.main()
