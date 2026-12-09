"""迁移安全回归测试。

覆盖三件事（都是线上 20 万行库真实依赖的行为）：
1. 新库会被打上 PRAGMA user_version，重开时走快路径、不再重复嗅探/备份；
2. 老结构库（INTEGER 主键 / 带 image_data 列）能被迁移并打版本号，数据不丢；
3. 迁移中途失败时必须整体回滚并把异常抛出去 —— 这是历史 bug：
   旧实现 `except Exception: pass` 吞掉异常后继续执行到 conn.commit()，
   而 SQLite 的 DDL 在没有显式事务时会自动提交，于是"表已删、新表没换名"的半成品结构
   被固化进库，且触发条件（老列）已消失，下次启动会静默建出一张空表。
"""
import os
import sqlite3
import tempfile
import unittest

from backend.data.database import Database


def _table_names(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _user_version(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute('PRAGMA user_version').fetchone()[0]
    finally:
        conn.close()


def _build_legacy_db(db_path, with_image_data=True):
    """手工构造一个"上古结构"的库：INTEGER 主键 + files.image_data 列。"""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript('''
            CREATE TABLE models (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE tags (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE files (
                id INTEGER PRIMARY KEY,
                file_path TEXT NOT NULL UNIQUE,
                file_name TEXT NOT NULL,
                file_size INTEGER,
                image_data BLOB,
                heat_value INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE file_models (
                id INTEGER PRIMARY KEY,
                file_id INTEGER NOT NULL,
                model_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(file_id, model_id)
            );
            CREATE TABLE file_tags (
                id INTEGER PRIMARY KEY,
                file_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(file_id, tag_id)
            );
            CREATE TABLE model_tags (
                id INTEGER PRIMARY KEY,
                model_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(model_id, tag_id)
            );
        ''')
        conn.execute("INSERT INTO models (id, name, created_at, updated_at) VALUES (1, '模特甲', '2024-01-01', '2024-01-01')")
        conn.execute("INSERT INTO tags (id, name, created_at, updated_at) VALUES (1, '标签甲', '2024-01-01', '2024-01-01')")
        conn.execute(
            "INSERT INTO files (id, file_path, file_name, file_size, image_data, heat_value, created_at, updated_at) "
            "VALUES (1, 'data/good/1/001/a.jpg', 'a.jpg', 123, X'00', 7, '2024-01-01', '2024-01-01')"
        )
        conn.execute("INSERT INTO file_models (id, file_id, model_id, created_at) VALUES (1, 1, 1, '2024-01-01')")
        conn.execute("INSERT INTO file_tags (id, file_id, tag_id, created_at) VALUES (1, 1, 1, '2024-01-01')")
        conn.execute("INSERT INTO model_tags (id, model_id, tag_id, created_at) VALUES (1, 1, 1, '2024-01-01')")
        if not with_image_data:
            conn.execute('ALTER TABLE files DROP COLUMN image_data')
        conn.commit()
    finally:
        conn.close()
    return db_path


class SchemaVersionTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, 'test_version.db')

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_fresh_db_is_stamped_with_schema_version(self):
        Database(db_path=self.db_path, background_count_repair=False)

        self.assertEqual(_user_version(self.db_path), Database.SCHEMA_VERSION)
        names = _table_names(self.db_path)
        for table in Database._REQUIRED_TABLES:
            self.assertIn(table, names, f'缺少必需表 {table}')

    def test_reopen_uses_fast_path_and_does_not_backup(self):
        Database(db_path=self.db_path, background_count_repair=False)
        backup_path = self.db_path + '.bak'
        if os.path.exists(backup_path):
            os.remove(backup_path)

        # 已经打过版本号：不应再备份、不应再跑迁移
        Database(db_path=self.db_path, background_count_repair=False)

        self.assertFalse(os.path.exists(backup_path), '已打版本号的库重开时不应再做迁移前备份')
        self.assertEqual(_user_version(self.db_path), Database.SCHEMA_VERSION)

    def test_backup_failure_aborts_migration(self):
        """备份失败必须中止迁移：没有回退副本就不做破坏性重建。"""
        _build_legacy_db(self.db_path)
        original = Database._backup_db_file

        def _boom(self):
            raise OSError('磁盘满了')

        Database._backup_db_file = _boom
        try:
            with self.assertRaises(OSError):
                Database(db_path=self.db_path, background_count_repair=False)
        finally:
            Database._backup_db_file = original

        # 库里原样未动，且没有前进版本号
        self.assertEqual(_user_version(self.db_path), 0)
        self.assertIn('files', _table_names(self.db_path))

    def test_migrated_db_keeps_data_and_is_stamped(self):
        _build_legacy_db(self.db_path)

        db = Database(db_path=self.db_path, background_count_repair=False)

        self.assertEqual(_user_version(self.db_path), Database.SCHEMA_VERSION)
        rows = db.get_all_files()
        self.assertEqual(len(rows), 1)
        # INTEGER -> GUID：主键已换成不带横杠的 UUID
        self.assertEqual(len(rows[0]['id']), 32)
        self.assertEqual(rows[0]['heat_value'], 7)
        # image_data 列应已移除
        conn = sqlite3.connect(self.db_path)
        try:
            cols = [r[1] for r in conn.execute('PRAGMA table_info(files)')]
        finally:
            conn.close()
        self.assertNotIn('image_data', cols)
        # 关联关系跟着新 GUID 一起迁移
        self.assertEqual([m['id'] for m in db.get_file_models(rows[0]['id'])], [db.get_all_models()[0]['id']])


class FailedMigrationRollbackTestCase(unittest.TestCase):
    """历史 bug 的回归测试：失败迁移不得留下、也不得提交半成品结构。"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, 'test_rollback.db')

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_failed_rebuild_rolls_back_and_raises(self):
        _build_legacy_db(self.db_path)  # 带 image_data 列 -> 会触发重建路径
        original = Database._migrate_remove_image_data

        def _explode(self, cursor):
            # 模拟"旧表已删、新表还没换名"的中途失败
            cursor.execute('DROP TABLE files')
            raise RuntimeError('模拟迁移中断')

        Database._migrate_remove_image_data = _explode
        try:
            with self.assertRaises(Exception):
                Database(db_path=self.db_path, background_count_repair=False)
        finally:
            Database._migrate_remove_image_data = original

        # 关键断言：files 表还在、数据还在、版本号没有前进
        names = _table_names(self.db_path)
        self.assertIn('files', names, '迁移失败后 files 表必须被回滚回来')
        self.assertNotIn('files_new', names, '半成品中间表必须被回滚掉')
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM files').fetchone()[0], 1)
            cols = [r[1] for r in conn.execute('PRAGMA table_info(files)')]
        finally:
            conn.close()
        self.assertIn('image_data', cols, '回滚后应仍是迁移前的结构')
        self.assertEqual(_user_version(self.db_path), 0)

    def test_rollback_leaves_db_reusable(self):
        """失败一次之后，把故障排除掉，同一个库应该还能正常迁移（不留锁/不留脏状态）。"""
        _build_legacy_db(self.db_path)
        original = Database._migrate_remove_image_data
        state = {'fail': True}

        def _maybe_explode(self, cursor):
            if state['fail']:
                cursor.execute('DROP TABLE files')
                raise RuntimeError('模拟迁移中断')
            return original(self, cursor)

        Database._migrate_remove_image_data = _maybe_explode
        try:
            with self.assertRaises(Exception):
                Database(db_path=self.db_path, background_count_repair=False)
            state['fail'] = False
            db = Database(db_path=self.db_path, background_count_repair=False)
        finally:
            Database._migrate_remove_image_data = original

        self.assertEqual(_user_version(self.db_path), Database.SCHEMA_VERSION)
        self.assertEqual(len(db.get_all_files()), 1)


if __name__ == '__main__':
    unittest.main()
