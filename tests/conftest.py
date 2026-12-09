"""pytest 全局配置：把测试期间的默认数据库重定向到临时目录。

背景（这是一个真实的坑，别删）：
`backend/server.py` 在 import 时就执行 `db = Database()`，而 `Database()` 默认路径是
项目里的 `data/image_classifier.db` —— 也就是线上那个 20 万行、453MB 的库。
于是"跑一次 pytest"这个动作会：
  - 在真实库上执行完整的建表 + 迁移检查（user_version 落后时是真的执行迁移，
    破坏性重建路径会 DROP/RENAME 真表）；
  - 触发迁移前备份，凭空写出一个 453MB 的 .bak。

5 个测试模块在 monkeypatch `server.db` 之前就 `import backend.server`，
所以仅仅"把 server.db 换成临时库"是拦不住的 —— 必须让 import 那一刻拿到的就是临时库。
conftest.py 会在任何测试模块被导入之前加载，因此这里是唯一可靠的拦截点。
"""
import os
import tempfile

_TEMP_DB_DIR = tempfile.mkdtemp(prefix='cw_test_db_')
# 用 setdefault：开发者显式设置的 CW_DB_PATH 优先
os.environ.setdefault('CW_DB_PATH', os.path.join(_TEMP_DB_DIR, 'test_server.db'))
