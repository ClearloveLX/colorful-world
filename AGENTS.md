# AGENTS.md

This file provides guidance to AI coding agents working in this repository.

## Commands

```bash
# One-click launch (Windows PowerShell) - auto-creates venv, installs deps, builds frontend, starts open helper + server on :4396
.\start.ps1

# Manual setup: install backend + frontend deps
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd frontend && npm ci && cd ..

# Manual: build frontend, then start backend (production mode, no hot reload)
cd frontend && npm run build && cd ..
.\.venv\Scripts\python.exe -m uvicorn backend.server:app --host 0.0.0.0 --port 4396

# Frontend dev server with hot reload (Vite on :4398, proxies /api → :4396)
cd frontend && npm run dev

# Launch Tkinter desktop GUI (image classification tool)
.\run.bat
# or directly:
.\.venv\Scripts\python.exe main.py

# Run all backend tests (unittest via pytest runner)
.\.venv\Scripts\python.exe -m pytest tests/ -v

# Run a single test file
.\.venv\Scripts\python.exe -m pytest tests/test_presets.py -v

# Run frontend unit tests (vitest)
cd frontend && npm test

# Audio duration backfill script
.\.venv\Scripts\python.exe -m backend.backfill_audio_duration [limit]

# Scripts: verify dependencies, initialize preset tables
.\.venv\Scripts\python.exe scripts/check_dependencies.py
.\.venv\Scripts\python.exe scripts/migrate_presets.py

# Windows: install startup shortcut or run as a service
.\install-startup-shortcut.ps1
.\install-winservice.ps1
.\uninstall-winservice.ps1

# Free the default app port (4396) if something is occupying it
.\tools\free_port_8000.ps1
```

## Architecture

This is a **local media gallery** for browsing, filtering, and managing images/videos/audio files. It has three run modes:

### Three Servers

| Server | Port | Technology | Purpose |
|--------|------|------------|---------|
| `backend/server.py` | 4396 | FastAPI + uvicorn | Primary: REST API + built frontend static files |
| `backend/simple_server.py` | 3000 | Python stdlib `http.server` | Lightweight read-only alternative (no FastAPI needed) |
| `backend/open_helper.py` | 4397 | Python stdlib `http.server` | Single endpoint `POST /open` — opens files in system default app |

**Why two separate HTTP servers?** `open_helper.py` is launched in the user's desktop session (via `run_open_helper.ps1`) because `ShellExecuteW`/`os.startfile` requires running in the user's session. The FastAPI server may run in a different context (e.g. Windows service) and cannot directly launch GUI apps.

**open_helper origin rule (don't regress):** `_is_local_origin()` rejects requests with NO Origin/Referer header (missing → rejected, not allowed); `server.py`'s internal call (`/api/open` fallback) explicitly sends `Origin: http://127.0.0.1:4397` to satisfy it. Any new internal caller must do the same.

`simple_server.py` is a minimal read-only alternative — no password, no presets, no true-random cache, no write operations, loads entire dataset into memory. Security constraints (don't regress): binds `127.0.0.1` only (it has no auth), refuses `.db`/`.sqlite`/`.bak` files via `_is_blacklisted()`, and `db` is lazily initialized via `_db()` so importing the module has no DB side effects. Import uses a try/except dual path (`data.database` vs `backend.data.database`).

### 1. Web App (primary)
- **Backend**: FastAPI (`backend/server.py`) on port 4396. Serves REST API + built frontend static files from `frontend/dist/`. A single process handles both.
- **Frontend**: React 18 + TypeScript + Vite (`frontend/`). Masonry-layout media grid with collapsible sidebar filters (models, tags with categories, heat range, duration range with 秒/分 unit, file-size range with KB/MB/GB unit, name search), lightbox viewer, bulk tag/heat operations in edit mode, password-gated access.
  - Entry point: `frontend/src/main.tsx` → `App.tsx`
  - Types: `frontend/src/types.ts` defines `Model`, `Tag`, `MediaItem`, `ID`
  - API layer: `frontend/src/api.ts` — `getRetry()` retries 3x with 400ms delay; `get()` uses 15s AbortController timeout; `fetchMedia()` has custom retry (not `getRetry`, uses its own 600ms delay retry in `MediaGrid`)

  - **Media type auto-detection** (`backend/services/media_detector.py`): content-signature-first (magic bytes) + extension fallback for image/video/audio. `main.py` save/import paths and `Database.add_file()` use it to record `media_kind`; the web grid can filter by this stored type.
- **Data root**: Controlled by `CW_DATA_ROOT` env var. Defaults to `L:\data` if that drive exists, otherwise `./data`. File paths served via base64-encoded query params (`/api/file?path=...`) to support files on any drive.
- **Vite dev config** (`frontend/vite.config.ts`): `strictPort: true` on 4398, proxies `/api` → `localhost:4396`.

### 2. Desktop GUI (`main.py`, ~5500 lines — includes image classification UI)
- Tkinter-based image classifier (`ImageClassifierApp`). Used for initial ingestion and tagging workflow. Shares the same `Database` and `FileManager` classes.
- `run.bat` auto-creates venv, installs `requirements.txt`, sets `CW_DATA_ROOT` (preferring `L:\data` if it exists), then launches `main.py`.
- The GUI has three main panels: **source folder browser** (scan directories for media), **classification workspace** (view one image at a time, assign models/tags, rate heat, copy/move to output or good folders), and **database browser** (query and edit existing records). Keyboard shortcuts drive the classification workflow for speed.
- **EXIF orientation (don't regress)**: PIL's `Image.open` ignores the EXIF `Orientation` tag, so phone/camera portrait photos (typically `Orientation=6`, needs 90° CW to display upright) appear rotated 90° left unless transposed. All main.py still-image display/load paths go through the module-level `_apply_exif_orientation()` (`ImageOps.exif_transpose`, returns a file-handle-independent image): `get_preview_image()` (canvas/preload/查看大图) and `load_image_from_base64()` (model previews). `Database.save_image_data()` records width/height from the transposed image. Video frames (cv2) and GIFs are excluded.
- **External file opening** (`open_file_externally`, module-level): fallback chain `ShellExecuteW` → `os.startfile` → `rundll32 url.dll,FileProtocolHandler` → `explorer`; always uses `subprocess.Popen` with argument lists (never `cmd /c start`) to avoid command injection. Used by the video preview panel's "系统播放器打开" button.
- **头像裁切 / "设置预览图"（models & tags）**: both 设置预览图 buttons (模特管理、标签管理) now ask for a file and then open `SquareCropDialog` (`main.py`, module-level) — a square crop box the user can move (drag inside), resize (8 handles / wheel / `+`- / arrows / Shift for 10px), 重置 / 最大, with a live preview; Enter confirms, Esc cancels. On confirm the box is mapped back to source pixels and `encode_square_base64()` writes a **512×512 base64 JPEG** into `models.preview_image_path` / `tags.preview_image_path` (the column stores base64 text, not a path; `Database.update_*_preview()` passes non-path strings through untouched, and `server._to_data_url()` prepends `data:image/jpeg;base64,`). Entry point is `ImageClassifierApp.pick_square_avatar(parent, path)`.
  - **All geometry lives in `backend/services/avatar_crop.py` (pure, Tkinter-free, unit-tested)**; the dialog only does canvas plumbing. Two coordinate systems: *display* (canvas px, what the user drags) and *source* (real image px, what gets cropped) — `box_to_source()` is the **only** converter, and both `scale` and box live in display space everywhere else.
  - The box is always square and always inside the image: `clamp_square()` caps the side to the short edge, `update_drag()` derives x/y from the **fixed anchor** of the dragged handle (so the opposite corner never moves) and takes the *larger* growing axis on corner drags; dragging backwards past the anchor shrinks to `MIN_SQUARE_SIZE` instead of flipping the box.
  - The output **must stay JPEG** — `_to_data_url()` hardcodes the `data:image/jpeg;base64,` prefix for raw base64, so PNG bytes would be served under the wrong MIME type. Transparent PNG/palette GIF frames are flattened onto white first (`flatten_to_rgb()`).
  - `load_image_for_avatar()` runs `Image.draft()` before decoding, which PIL **only honours in powers of two and only when *both* dimensions are ≥ 2× the request** — hence `AVATAR_LOAD_MAX_SIDE = 1500` (a 4000×3000 phone photo decodes to 2000×1500; asking for 2048 silently decodes at full size, which was measured). EXIF orientation still goes through `_apply_exif_orientation()`.
- **从已录入媒体里挑预览图（`MediaPreviewPickerDialog`）**: 点「设置预览图」不再直接弹文件框，而是先弹选择器 —— 一次随机 10 条**该模特 / 该标签自己的**图片+视频（5×2 网格，视频带 ▶ 时长角标），单击选中、双击直接用，「换一批」不会重复上一批，右上角仍保留「从本地选择图片…」。选中后走同一条裁切链路。统一入口 `ImageClassifierApp.pick_preview_avatar(parent, model_id=/tag_id=)`；数值逻辑在 `backend/services/preview_candidates.py`（`CandidatePool`，注入 `fetch`，纯函数可单测）。
  - **视频裁的是库里那张"系统封面"，不是首帧（don't regress —— 这是"格子里是这张、点进去变另一张"的修复）**：`load_media_preview_image()` 对视频**先取 `thumbnail_path`**（卡片/网格上显示的那张封面），只有没封面字段、封面文件被删、或读不出来才回退 `read_video_frame_image()`（取 10% 处一帧，避开片头黑场）。实测库里 16,678 个视频 **100% 都有封面**，所以这条分支是主路径而不是兜底。
  - **格子与裁切必须同源**：`load_media_thumbnail_image()` 就是 `load_media_preview_image()` 再缩到格子大小，不允许再各写一份取图逻辑 —— 两份实现正是"看到 A、裁出 B"的成因。
  - 封面通常只有 480~1280 长边，所以裁切面板在 `min(源图宽高) < 输出边长` 时会提示"⚠ 源图不足 512×512，头像会被放大"。
  - **取池分 image / video 两次查询再合并**：`query_files_with_filters(media_kind=...)` 只收单个类型，若不加类型直接查，音频会挤占配额导致一屏凑不满；图片+视频都不足一批时再补一次 `unknown` 兜底（老数据 media_kind 可能没识别）。
  - **seen 集合 + 用尽自动重置**：查询接口没有"排除指定 id"参数，所以每种类型多取 25 条、本地过滤掉本次会话已展示过的；池子看完就重置 seen，保证「换一批」永远有反应，不会变成死按钮。
  - **缩略图走后台线程**：解码在 worker 里做，批次用 token 作废，快速连点「换一批」不会串图，窗口关掉后线程靠 `_alive` 自行退出。
  - **查询出口给的是 `data/` 相对路径**（`_get_rows_by_ids` 不解析），所以 `resolve_media_row_path()` / `load_media_cover_image()` 自己调 `resolve_abs()` 后再碰文件系统。
- **模特管理 / 标签管理的列表框刷新（`refresh_listbox()`，don't regress —— 这是"调整顺序后画面跳到最高点"的修复）**：两个管理窗口的「上移 / 下移 / 编辑 / 刷新 / 按分类排序」全部改走模块级 `refresh_listbox(listbox, items, selected_id=, follow=)`，**不要再自己写 `delete(0, END)` + `insert` + `selection_set`**。实测（真实 Tk 8.6，见 `tools/smoke_model_manager_gui.py`）：`delete(0, END)` 会把 `yview` 归零回到表头，而 `selection_set()` **不滚动**，所以旧写法按一下「上移」，选中项确实换了位、视图却停在最高点 —— 长列表里看起来就像"什么都没发生，只是画面跳了"。
  - `items` 是 `[(id, 显示文本), ...]`；`selected_id` 决定选中谁，`follow=True` 表示"选中项就是刚移动的那一项，必须 `see()` 到可见"。刷新前的选中项按**文本**回查 id，所以列表顺序变了（分类排序、改名）时选中的还是同一个模特，而不是同一个下标。
  - `follow=False`（编辑 / 刷新按钮）只在选中项被滚出可视区时才 `see()`：普通刷新不该移动画面。没有任何可恢复的选中项时（搜索/筛选后很常见）保留原来的 `yview`，同样不许跳回顶部。
  - **刷新本身不算用户点击**：`refresh_listbox` 给控件打一次 `_skip_select_once`，`<<ListboxSelect>>` 回调看到就跳过重复的 `on_model_select()` / `on_tag_select()`。旧代码那个多余的 `selection_clear` 事件正是把视图带回表头的原因。
  - 选中被清掉时（`curselection()` 为空）必须同时清空 `saved_model_selection` / `saved_tag_selection` 缓存下标，否则 `get_selected_model_id()` 会拿着旧下标指到列表里的**另一个**模特。
- **标签界面的三条操作规则（`backend/services/tag_ui.py`，don't regress）**：标签管理窗口、更改文件标签对话框、批量导入的标签区共用同一个纯逻辑模块（**不 import tkinter**，可跨平台单测，见 `tests/test_tag_ui.py`）。三条都是"看起来能用、实际很费劲"的问题：
  - **列表一行 = `名字 · 分类  (数量)`**（`tag_row_label()`）。数量来自 `tags.file_count` 列（写路径增量维护），不现算 —— 实时聚合要扫 `file_tags ∪ model_tags×file_models`。数量用**两个空格**和名字隔开：标签名自己可能带括号（`花絮(2)`），紧贴着一串数字会读错。
  - **「使用最多 / 名称」排序时禁用「上移 / 下移」**（`can_reorder()`）：这两种排序下列表顺序与 `tags.sort_order` 无关，还允许上移等于拿两个不相邻的 `sort_order` 互换 —— 库变了、界面没变，用户只会觉得按钮坏了。名单排序用 `name_sort_key()`：Windows 上取 `Chinese_China.936` 的 `locale.strxfrm`（拼音序：阿 < 白纱 < 婚礼 < 街拍 < 夜景），拿不到就退回码点序，绝不抛错。
  - **成功反馈走底部状态条，不弹 messagebox**：整理一轮标签原来要点掉十几个「已更新/已保存」弹窗，还挡着列表。只有**不可逆**操作（删除标签/删除预览图）保留 `askyesno` 确认；错误也写状态条（红色），不再抢焦点。
  - **键盘**：标签管理 `F2`/回车 编辑、`Delete` 删除、双击编辑、`Ctrl+F` 搜索、`Esc` 先清搜索再关窗（`高级控件里的输入框里不劫持按键`：`_is_text_widget()` 判定）。更改标签对话框与批量导入的标签区都有搜索框：**只搜出一条时回车直接勾选**（`only_match()`），底部实时显示 `已选 N 项：…`（`selection_hint()`），回车保存 / `Esc` 取消。标签管理窗口的「关闭」按钮必须走 `on_close`（清 `self.current_dialog`），不要直接 `destroy()`。
- **「按分类排序」按钮（模特管理）**：顺序 = `build_model_type_sort_key()`（纯函数，`backend` 无关）—— 先按 `model_types.sort_order` 分类型、未分类统一垫底、同类内按名称（Windows 资源管理器的自然序 `_win_logical_cmp`，所以"模特2"在"模特10"前面）；落库由 `Database.reorder_models_by_type(ids)` 一次事务 `executemany` 完成，**返回的 id 顺序同时用来渲染列表**，两者不会各说各话。列表行显示成 `名字 · 分类`（`model_type_display()`），分类名来自 `get_all_models_with_type()`（不动 `get_all_models()`，因为 Web 端 `/api/models` 也走那条路径）。
- **`models.sort_order` / `tags.sort_order` 必须唯一（`swap_model_order` / `swap_tag_order` 的前置条件）**：两个模特 `sort_order` 相同时，"交换"就是拿同一个值互相覆盖 —— SQL 成功、返回 `True`、顺序一点没变，界面上表现为"点了上移闪一下就回去了"。两个 swap 函数因此都会先探测重复值并**归一化**（按 `sort_order, name` 重写成 1..N）再交换；未知 id 返回 `False` 而不是抛异常。新增任何"按顺序重写"的路径都必须保持唯一性。
- **Batch import** (工具栏"批量导入"按钮): 一次选好**模特(必选)**和标签后整文件夹一键入库——可递归子文件夹(默认关)；按 MD5 跳过已导入(`Database.get_file_by_md5`，默认关)，重复/失败的文件保留在源文件夹；默认**剪切**（与单文件保存一致，可改为复制）；目录规则与单文件保存完全一致：入库到 `data/good/<模特ID>/<001|002|…>/<文件ID><扩展名>`，图片每子文件夹 1000 个、视频/音频每子文件夹 500 个（`_resolve_good_subfolder`，满额自动滚动序号）；图片写尺寸、视频/音频写元数据、视频自动提取首帧缩略图；后台线程跑任务，进度经 `root.after` 回主线程刷新。
  - **入库顺序 = 普通处理列表的加载顺序（don't regress）**：扫描走 `main.scan_media_paths()` → `backend/services/file_order.py`，**不是** `os.listdir` + `sorted()`。纯字符串序把 `10.jpg` 排在 `2.jpg` 前面，于是文件 ID（逐个生成）、序号子文件夹、Web 端先后全都和用户在普通列表里看到的顺序对不上 —— 数据"进去就乱了"，而且 ID 已生成、文件已搬走，错了就永久错。递归时整个文件夹树一个序列（用户确认的方案）：按文件名自然序，同名才用目录名做第二键。
- **文件顺序只有一份实现（`backend/services/file_order.py`）**：原有三处写法不同的副本（`scan_folder`/视频预览列表用 `_win_logical_cmp`、批量导入用 `sorted()`、`FileManager.get_image_files()` 按扩展名逐个 glob，**返回顺序随机**，调用方必须自己再排），现在都走 `main._sorted_by_name()`。比较器**注入**平台实现（`natural_order_cmp(_win_logical_cmp)` = `StrCmpLogicalW`），`file_order.py` 纯函数、可跨平台单测；`fallback_natural_cmp` 与真实 API 逐对拍过（仅 Windows 跑）：数值段按值比、**前导零多的在前**（`001 < 01 < 1`，按数字段比而非整个文件名长度，否则 `1.jpg` vs `01.mp4` 判反）、数字段排在文本段前（`1a < a1`）。
- Video preview panel: Ctrl+S saves the selected video (ignores repeats while a save is running); closing the panel (`on_close2`) must set `gen_state["cancel"]=True` and cancel the `after_id` to stop the thumbnail worker thread. Auto-save: enabling it asks for confirmation (`askyesno`), `save_image()` has a `_saving` re-entry guard, and the loop auto-disables itself when the list is empty.
- **`FileManager`** (`backend/services/file_manager.py`) handles image/video file operations: scanning source directories for media files (by extension, including audio: `.mp3`, `.m4a`), copying files to output/good/recycle_bin folders, computing MD5 hashes, and generating thumbnails.
- **`LibraryLayout`** (`backend/services/library_layout.py`) is the **single implementation** of the `data/good/<模特ID>/<NNN>/` rule (images 1000/folder, video+audio 500/folder, auto-rollover, 3-digit padding). It was previously three copies that had already drifted — `main.py`'s batch import counted `VIDEO|AUDIO` toward the 500 limit while the copy inlined inside `open_video_processor` counted `VIDEO` only, so the same folder rolled over at different times depending on which entry point saved the file. All three sites (`main.py._resolve_good_subfolder`, the video-processor save path, `server._resolve_model_subfolder`) now call it. Covered by `tests/test_library_layout.py`.
  - The count that decides rollover includes **audio** for the video/audio limit and **video** for the image limit (`IMAGE|VIDEO`) — that second one is deliberate historical behaviour; changing it to pure `IMAGE_EXTENSIONS` would make existing folders look "not full" and change where files land.

### Database (SQLite — `data/image_classifier.db`)
Single `Database` class in `backend/data/database.py` (~2400 lines). Core tables:
- **files** — media records with path, dimensions, duration, thumbnail, MD5, heat_value, `media_kind` (image/video/audio/unknown, auto-detected)
- **models** — people/models with preview images, grouped by `model_types`
- **tags** — labels, grouped by `tag_categories`, with sort_order
- Join tables: `file_models` (N:N), `file_tags` (N:N), `model_tags` (N:N)
- **presets** — saved filter configs per media type (`image_presets`, `video_presets`) with soft delete
- **true_random_cache** — blacklist of previously-shown file IDs per filter key, so "true random" mode never repeats
- **app_settings** — key/value store (e.g., `true_random_cache_enabled`)
- **access_password** — rotating access code for the web frontend

IDs are UUIDs (hex, no dashes). The database auto-migrates on every startup (`init_database()` called in `__init__`): checks for INTEGER→UUID migration, runs column-level `ALTER TABLE` additions, and historical table rebuilds (removing retired `image_data`, `recommend_value` columns).

- **Schema versioning + migration safety (don't regress — this code can destroy the 453MB / 202k-row library)**:
  - `Database.SCHEMA_VERSION` + `PRAGMA user_version` gate the whole thing. A stamped DB (`user_version >= SCHEMA_VERSION`) skips the legacy shape-sniffing; bump `SCHEMA_VERSION` whenever you change the schema so old DBs still migrate once. (A stamped DB also skips the pre-migration backup, so the 453MB `.bak` is written once, not every boot.)
  - **`_init_schema` runs inside an explicit `BEGIN IMMEDIATE`, and `init_database` rolls back + re-raises on failure.** Reason: SQLite DDL is only rollback-able inside a transaction. With no transaction open, `DROP TABLE` auto-commits and `rollback()` is a **no-op** — so a migration that died between `DROP TABLE files` and `ALTER TABLE files_new RENAME TO files` left no `files` table, and the next boot's `CREATE TABLE IF NOT EXISTS` silently created an **empty** one while the trigger condition (the old column) was already gone. The old code made it worse: `except Exception: pass` swallowed the failure and execution continued to `conn.commit()`, **committing the half-migrated state**.
  - Never wrap a destructive rebuild (`_perform_migration`, `_migrate_remove_image_data`, `_migrate_remove_recommend_value`) in `except Exception: pass` again. Only *detection* errors ("table doesn't exist") may be swallowed.
  - `PRAGMA foreign_keys = OFF` must be issued **before** `BEGIN` — inside a transaction the pragma is a silent no-op, and the DROP+RENAME rebuild is SQLite's documented "turn FKs off first" procedure.
  - `_backup_db_file()` runs **before** `BEGIN` (a copy taken inside the transaction has no `-wal` and is not a consistent snapshot), and a failed backup now **aborts** the migration instead of `print`+continue. It writes `<db>.bak`; both servers deny `.bak` under `/api/static`.
  - `_verify_schema()` checks `_REQUIRED_TABLES` before stamping the version, so a half-built DB fails loudly at startup instead of serving traffic.
  - Regression tests: `tests/test_migration_safety.py` (version stamping, fast path, legacy INTEGER→UUID migration, and the two rollback cases). It builds legacy-shape DBs by hand and asserts a failed rebuild leaves `files` intact, `files_new` rolled back, and `user_version` unadvanced.
- **`tests/conftest.py` redirects `CW_DB_PATH` to a temp file — required, do not delete.** `backend/server.py:105` does `db = Database()` at **import** time, and `Database()` defaults to the real `data/image_classifier.db`. Five test modules `import backend.server` before monkeypatching `server.db`, so without conftest a plain `pytest` run used to run the full migration check (and, once, a real migration + 453MB backup) against the live library.
- Runs in **WAL mode** (set once in `_init_schema`; journal_mode is persisted on the file). `init_database()` delegates to `_init_schema(conn)` / `_init_access_password(conn)`, both try/finally-closed.
- **Filename search semantics (don't regress)**: `_build_file_filter_clauses(name=...)` matches **only the filename**, via `LOWER(COALESCE(NULLIF(original_file_name,''), file_name)) LIKE '%q%'`. Never add `file_path` back: it contains `data/good/<modelId>/001/...` segments, and searching "001" matched **19,543** unrelated files purely from the directory name. Never add plain `file_name` back either: it is the UUID hash generated at import (all 201,304 rows measured), so it can never match what the user sees. `original_file_name` is what the card title and lightbox title display (`title` in `/api/media`), so search and display stay consistent. The **same effective name** is what the full-text index stores (`search_name` generated column), so index and search semantics cannot drift apart.
  - **⚠️ The same rule is duplicated in `backend/simple_server.py` (`filter_media_items`) — it had already regressed there** (kept matching `file_path`), with no test covering it. Both sites are now covered: `tests/test_filename_search.py` and `tests/test_simple_server.py`.
- **Duration range semantics (`min_duration_ms` / `max_duration_ms`, don't regress)**: the filter compares the raw `f.duration_ms` column and adds `f.duration_ms IS NOT NULL` whenever either bound is present. Do **not** "simplify" it to `COALESCE(f.duration_ms, 0) <= ?`: images and files whose duration was never probed are NULL, so a **max-only** filter would admit every one of them (0 ≤ bound) and 「时长 ≤ 30 秒」would return a wall of photos. Frontend side stores the raw input text plus a 秒/分 unit (`frontend/src/utils/durationFilter.ts`), converts to (rounded) milliseconds before sending, and converts the inputs when the unit is switched so the effective range does not silently change (`60 秒 → 1 分`; `1.5 分` is allowed because the input is a text field — a controlled `type=number` would eat the decimal point). Wiring lives in `_build_file_filter_clauses` / `query_files_with_filters` / `get_file_rank`, the `simple_server` mirror, and — load-bearing — **two guards that ignore filters by design**: the `_RANDOM_PAGE1_CACHE` condition in `server.get_media` and `per_model_limit` in `query_files_with_filters` (that branch runs a bare `LEFT JOIN` with no WHERE). Miss either and a duration-filtered random request returns unfiltered rows. Covered by `tests/test_duration_filter.py`.
- **File-size range semantics (`min_size_bytes` / `max_size_bytes`, don't regress — it is the duration filter's twin)**: compares the raw `f.file_size` column and adds `f.file_size IS NOT NULL` whenever either bound is present, for exactly the duration reason: rows whose size was never recorded (source file already gone at import, `stat` failed) are NULL, and a **max-only** filter would otherwise admit all of them. Frontend stores the raw input text plus a KB/MB/GB unit (`frontend/src/utils/sizeFilter.ts`, `SIZE_UNIT_BYTES` is **1024-based** so it matches `formatFileSize()` on the cards — a mismatch shows "0.95M" under a 「最小 1 MB」filter), converts to bytes before sending, and converts the inputs when the unit is switched. **Unit switching must never round a non-zero bound to 0**: 1024× steps mean `toFixed(2)` turns 500 KB into `0` GB, and `0` is a real condition (max 0 = empty files only), so `convertSizeValue` raises the decimal count until the value is representable instead of collapsing — and it must never emit `9.5e-7`, which the input regex rejects (that would silently drop the bound). Wiring is identical to duration (`_build_file_filter_clauses` / `query_files_with_filters` / `get_file_rank` + the `simple_server` mirror + both ignore-filters guards, `_RANDOM_PAGE1_CACHE` and `per_model_limit`); `tests/test_size_filter.py` pins the NULL rule, inclusive bounds, both guards, the true-random cache key, and the position endpoint. Measured on the live 235k DB (all rows have `file_size`, no NULLs in practice; plan = `SCAN f USING INDEX idx_files_created_at_id`, page 1): `≤1MB` 47,572 matches / 354ms, `≥100MB` 2,551 / 14ms, `100MB–1GB` 1,991 / 15ms, `≤5MB` 206,386 / 0.2ms, `≥1GB` 560 / 372ms — the worst case is the most selective bound, which walks the index until it finds 60 matches. No index on `file_size` was added on purpose: it would not beat the `ORDER BY created_at DESC` index walk without paying a full sort of the match set.
- **Filename search is served by FTS5 + trigram when the query is long enough (don't regress the gate)**: `Database._ensure_search_index` creates `files_fts` — an FTS5 **external-content** table over a `search_name` **VIRTUAL generated column** (`= COALESCE(NULLIF(original_file_name,''), file_name)`), tokenized with `trigram`, kept in sync by three triggers (`files_fts_ai/ad/au`).
  - Measured on a copy of the live 202k DB (tmpfs CPU floor): queries ≥3 chars went **0.079s → 0.0007s (~100×)** with identical result sets.
  - **`FTS_MIN_QUERY_CHARS = 3` is load-bearing.** The trigram tokenizer slices by 3 characters, so a 1–2 character query cannot use the index and degrades to scanning the whole FTS table — measured *slower than the old LIKE* (2-char CJK: `自拍` 0.059s FTS vs 0.018s LIKE, `婚纱` 0.053s vs 0.020s). Short queries must stay on LIKE; don't "simplify" this to always-FTS.
  - **Triggers, not Python call sites, do the maintenance.** `main.py` writes `files` with raw SQL in places and any future writer is covered automatically. Don't move this into `add_file`/`update_file`/`delete_file` — that is exactly the drift-prone design this avoids (`tests/test_fts_search.py::test_index_follows_raw_sql_writers`).
  - **Two traps, both hit during development**: (a) `PRAGMA table_info` does **not** list generated columns — detecting `search_name` needs `table_xinfo`, otherwise every boot re-runs the ALTER and dies with `duplicate column name`; (b) for an external-content FTS5 table `SELECT COUNT(*) FROM files_fts` counts the **content table**, so it looks "in sync" even when the index is empty and every search returns nothing. The rebuild decision is therefore "did `files_fts` exist before this run", never a count comparison. `rebuild_search_index()` is the explicit deep-repair entry point.
  - If `sqlite3` lacks FTS5 or the trigram tokenizer, `_ensure_search_index` returns False, nothing is created, and search keeps working via LIKE.
- **Tag filtering picks its shape from a measured threshold (don't regress the hybrid)**: `TAG_DRIVE_FROM_TAG_MAX_FILES = 50_000` in `backend/data/database.py`. `_tag_match_upper_bound()` estimates the match count from `tags.file_count` (direct ∪ inherited, maintained on the write paths); at or below the threshold the predicate becomes `f.id IN (SELECT file_id FROM (direct UNION inherited) ...)`, which the planner executes as `SEARCH f USING COVERING INDEX ... (id=?)` — it only touches matching files instead of running a correlated `EXISTS` for all 202k rows. Above it, the old per-row shape is cheaper and is kept.
  - Measured on the live copy: 1 tag with 1,988 files **0.156s → 0.005s**, 188 files **0.155s → 0.0009s**, 20 files **0.160s → 0.0004s**; the 80k-file tag is left on the old shape (~0.13s, no regression); a 152k-file tag is genuinely faster on the old shape (0.165s vs 0.377s), which is why there is a threshold at all rather than unconditionally driving from tags.
  - The estimate is an **upper bound** (strict → `min`, loose → `sum`) and only selects a query shape: over-estimating falls back to the slower shape and can never change results. `tests/test_tag_filter_shape.py` asserts both shapes return identical ids across strict/loose × single/multi tag × model filter × excluded tag, **and** that the switch actually happens (an equivalence-only test would pass while silently always using the old path).
- **Seed-shuffled ordering is SQL-side, not Python (don't regress)**: `query_files_with_filters` orders random/heat results with `SEEDED_SHUFFLE_KEY_SQL` (`backend/data/database.py`). It used to pull every matching id into Python, MD5 each one, and sort the lot — and because `server._RANDOM_PAGE1_CACHE` only caches the **unfiltered page 1**, every filtered request and every infinite-scroll page re-sorted the whole match set (measured 0.28s unfiltered, 0.39s for a 152k-file model; now 0.017s / 0.18s). Three properties the expression must keep, each with a test in `tests/test_seeded_random_pagination.py`:
  - **The multiplier must be odd.** Multiplication by an odd number is invertible mod 2^n, so `rowid → key` is a bijection and no two rows collide. Collisions would make a row appear twice or never while paginating. `_seed_to_multiplier()` forces `| 1`.
  - **The seed must enter as a *multiplier*, never as an offset.** Sorting by `x + c` is the same order as sorting by `x` — adding the seed would silently disable 换一批 entirely (this exact bug was written and caught by `test_different_seeds_give_different_orders`).
  - **The `?` for the key must stay in `ORDER BY`, not `SELECT`.** A `SELECT`-clause placeholder binds *before* the WHERE params, shifting every filter parameter by one — filtered queries then silently return nothing (`test_seed_still_respects_filters`).
  - Keep the two-step shape (order/fetch **ids only**, then `_get_rows_by_ids`): putting `f.*` through the sorter makes SQLite carry wide rows and was measured *slower* than the Python version it replaced on an 80k-match tag filter.
- **Measuring on WSL is a trap (read before "optimising" anything)**: `/mnt/d` is a drvfs/9p mount, and it inflates random-access queries roughly **95×** — the *same* tag-filter query took **10.7s via `/mnt/d` vs 0.113s in `/tmp` (tmpfs)**, same file, same data. Sequential/CPU-bound work is unaffected (a LIKE scan: 2.81s vs 0.085s — still I/O over the whole table). So an agent measuring from WSL will "discover" performance problems that do not exist on the user's Windows/NTFS machine. **Copy the DB to `/tmp` and measure there to get the CPU floor, and only trust a difference that survives both.** A `file_effective_tags` materialised table was designed off the bogus 70s number and rightly abandoned once re-measured.
- Module-level `compute_md5()` (chunked 4096B, no try/except — caller decides). `add_file()` / `save_image_data()` accept an optional `md5_value` to skip re-reading large files; `main.py` computes it once on first save and passes it to both.

### Tests
- `tests/test_presets.py` — CRUD + sort_order + soft-delete tests for presets (unittest, isolated temp DB)
- `tests/test_security.py` — /api/static whitelist, auth, Range streaming, password endpoints, open_helper origin checks
- `tests/test_true_random_cache.py` — cache blacklisting behavior via FastAPI `TestClient` with temp DB injection (`server.db = self.db`)
- `tests/test_tag_file_counts.py` — incremental tag/model file-count maintenance + recalc semantics
- `tests/test_md5_reuse.py` — `compute_md5()` chunked hashing + precomputed-MD5 fast paths in `add_file`/`save_image_data`
- `tests/test_media_detector.py` — magic-byte/extension media detection and `media_kind` DB storage/filter
- `tests/test_open_video_external.py` — `open_file_externally()` fallback chain (ShellExecuteW → startfile → rundll32 → explorer)
- `tests/test_video_preview_helpers.py` — Tkinter GUI video preview helpers (LRU cache, image resize)
- `tests/test_exif_orientation.py` — EXIF `Orientation` transposition (`_apply_exif_orientation`): orientation 6/8 upright display, no-tag images unchanged, result independent of closed source
- `tests/test_video_toolbar_layout.py` — Tkinter toolbar row placement
- `tests/test_filename_search.py` — `name` filter must match the **filename only** (original_file_name, falling back to file_name), case-insensitive, Unicode, and must NOT match UUID hash names or directory segments
- `tests/test_simple_server.py` — `_is_blacklisted()` suffixes **plus** `filter_media_items()`: the simple server's own copy of the filename-search rule (which had regressed to matching `file_path`) and its heat/model/tag/duration/**size** filters
- `tests/test_library_layout.py` — the shared `data/good/<模特ID>/<NNN>/` rule: 1000/500 limits, rollover + 3-digit padding, and specifically that **audio counts toward the video/audio limit** (the drift that existed between save paths)
- `tests/test_seeded_random_pagination.py` — seeded shuffle correctness: same seed reproducible, adjacent pages never overlap, a full traversal covers every row exactly once (the bijection property), different seeds differ, non-numeric seeds work, heat+seed still sorts by heat first, and the shuffle multiplier is always odd
- `tests/test_duration_filter.py` — 时长范围筛选: min-only/max-only/both-bounds (inclusive), **无时长的媒体在只填上限时也不得混进来**（图片会因 NULL→0 被放行，这是最易回归的点）, 0 下限、与 media_kind 组合、keyset 游标翻页、`get_file_rank` 的排位/404, 以及 API 层（`/api/media` 与 `/api/media/{id}/position`）与 `_RANDOM_PAGE1_CACHE` 不能被时长筛选绕过
- `tests/test_size_filter.py` — 文件大小范围筛选（与时长同源的另一半）: min-only/max-only/both-bounds（闭区间）、**file_size 为 NULL 的记录在只填上限时不得混进来**、0 下限只排除 NULL 不排除 0 字节、GB 量级、与 media_kind / 热度组合、`order='random'` 的「每模特 2 张」捷径与 seed 洗牌路径都不能绕过它、keyset 游标翻页、`get_file_rank` 排位、`_RANDOM_PAGE1_CACHE` 守卫、真随机缓存 key 必须随大小筛选变化、`/api/media/{id}/position` 认这两个参数
- `tests/test_migration_safety.py` — schema version stamping, fast-path reopen (no re-backup), legacy INTEGER→UUID migration preserving rows/relations, backup-failure aborts migration, and the rollback pair (failed rebuild leaves `files` + `files_new` state correct and `user_version` unadvanced; the DB is still migratable afterwards)
- `tests/test_fts_search.py` — filename full-text search: FTS vs LIKE equivalence over ASCII/CJK/case/substring patterns, the `FTS_MIN_QUERY_CHARS` gate (1–2 char queries must stay on LIKE), index maintenance via triggers for insert/rename/delete **including raw-SQL writers**, self-heal after the index table is dropped, explicit `rebuild_search_index()`, the `table_xinfo` reopen-idempotence trap, and the no-FTS5 fallback
- `tests/test_tag_filter_shape.py` — the tag-filter hybrid: both shapes return identical ids across strict/loose × single/multi tag × model filter × excluded tag (direct and model-inherited), plus proof the switch actually happens (`f.id IN` appears only for small estimates), the min/sum/None estimate semantics, and that exclude-only filters stay on the old shape
- `tests/test_avatar_crop.py` — the pure geometry/encoding behind 头像裁切: default centred box, clamping (square + inside + min size on tiny images), all 8 handle drags keep the opposite anchor fixed and never flip past it, zoom keeps the centre, display→source mapping, and end-to-end that the encoded base64 JPEG is **the region the user framed** (two-tone image: left box → red avatar, right box → blue)
- `tests/test_preview_candidates.py` — 预览图选择器的取数池：一批凑满 10 条且不重复、图片和视频都出现、池子看完自动重置（「换一批」不会变死按钮）、空池/取数异常/缺 id 行/跨类型重复 id、`unknown` 兜底只在池子不足时才查
- `tests/test_square_crop_dialog.py` — `SquareCropDialog` + `MediaPreviewPickerDialog` 的交互冒烟测试。它把**真实的对话框代码**放在**子进程**里跑，并注入极简的假 `tkinter`/`cv2`（本机没有 tkinter，替身不能污染 pytest 进程的 `sys.modules`），驱动 按下→拖动→缩放→确认 与 换一批→选中→确定，断言框的几何、防抖预览、遮罩重绘数量、关闭后不留定时器、`Image.draft()` 降采样、失败格子显示"读取失败"，以及 `pick_square_avatar()` 的错误处理。最后一段用**真 Database + 真文件**跑 `_preview_source_fetch`，验证"只取该模特/该标签的媒体"这条 SQL 与相对路径解析确实成立
- `tests/test_server_tag_preview.py` — 标签预览接口：`/api/tags` 返回端点 URL（无预览为 null）、响应体不被 base64 撑大、换图后 `?v=` 变化、`/api/tags/{id}/preview` 的字节/MIME(JPEG/PNG)/immutable 缓存/404(无预览、未知标签、垃圾值)/折行 base64/历史文件路径/鉴权
- `tests/test_batch_import_order.py` — 批量导入的扫描顺序：非递归=文件夹自然序（与普通列表逐项对拍）、递归=整个树一个序列、同名不同目录顺序确定、扩展名大小写不敏感、目录不算文件、缺目录不抛异常；兜底比较器自身的规则（数值按值、前导零多的在前、数字段在文本段前、只差大小写也确定）；**Windows 上逐对拍真实 `StrCmpLogicalW`**
- `tests/test_model_category_sort.py` — 模特「按分类排序」+ 列表刷新不跳顶（BUG 回归）。分类顺序规则（类型按 `model_types.sort_order`、未分类垫底、同类内自然序、名称缺失不炸）、`Database.reorder_models_by_type()` 真的落库且幂等/空输入不动库、`get_all_models_with_type()` 与 `get_all_models()` 行序一致只多一列；`refresh_listbox()` 用带"可视行数"概念的假 Listbox 验证选中项跟随、无选中项时保留滚动位置、空列表/找不到 id 不炸、刷新打静音标志；**末尾用子进程跑真实 Tk Listbox**，断言 `see()` 之后选中的那一行真的在可视区里，并对照"旧写法（delete+insert+selection_set）必然 yview=0"；`SwapModelOrderTests` 钉住 `sort_order` 重复时上移/下移不再变成空操作（含 `swap_tag_order`）
- `frontend/src/utils/*.test.ts` — vitest unit tests (cardWidth, toggleGroupOpen, scrollToTop, searchDebounce, durationFilter/sizeFilter: 单位↔基准值换算保持"有效范围"不变、绝不把非零值舍入成 0、不写回科学计数法, interactiveTarget: interactive-control detection for card clicks / box-select, motion: clamp/lerp/scrollProgress/tiltFromPointer/coverPhase/coverCache/previewWorthStarting/cardGeometrySignature)
- `tests/conftest.py` exists **only** to redirect `CW_DB_PATH` away from the live DB (see above) — it defines no fixtures. Otherwise there are no pytest fixtures; each test builds its own temp DB in `setUp`.

### Frontend State Management
- **No router, no context, no Redux.** All state is lifted to `App.tsx` via `useState`/`useRef`, passed down as props.
- "Routing" is done via a single `?mode=edit` URL search parameter + `popstate` events.
- `Filters` and `MediaGrid` receive filter state + callbacks as props; `MediaGrid` passes down to `MediaCard`, `Lightbox`, `BulkBar`, `TagPicker`.
- Key refs: `idleTimerRef`, `abortControllerRef`, `IntersectionObserver`, `ResizeObserver`, `filterKeyRef` (to discard stale responses).
- **Card width slider**: `frontend/src/utils/cardWidth.ts` persists a sanitized 180–360px width to `localStorage` (`cw_card_width`); the slider saves only on pointerup/keyup (not on every change event). It lives **only** in the floating `CommandBar`.
- **CommandBar** (`components/CommandBar.tsx`): sticky glass bar at the top of the main column and the **single home for every view + quick-filter control** — media-kind segmented, sort segmented, 换一批, 强关联 toggle, 热度 min/max, 时长 min/max（秒/分）, 大小 min/max（KB/MB/GB）, name search, loaded count, density slider, reset. It is stateless; `App.tsx` passes the lifted state. `MediaGrid` reports `{loaded, hasMore, loading}` up via `onStatsChange`. The sidebar (`Filters`) deliberately carries **no** view/filter controls — only content selection: 已选 chips, 模特 picker, 标签 picker, 系统设置 (edit mode). Don't re-add 强关联/热度/时长/大小/类型/排序/搜索/宽度 to the sidebar; it was intentionally deduplicated.
- **CommandBar layout gotchas**: the bar is one flex row that wraps instead of hiding controls. Active segments use a brand-blue pill (same accent as the 强关联 toggle). `.cmdbar-search` is `flex: 1 1 auto; max-width: 560px` and its `<input>` needs an explicit `flex-basis` (`flex: 1 1 110px`) — an input's default `size=20` intrinsic width (~180px) otherwise pushes the whole row into a second line at 1600px. A `ResizeObserver` writes the measured height to `--cmdbar-h`, which `.bulk-bar` / `.toast` use for their sticky offsets (don't hard-code those offsets again).
- **区间筛选一盒一项（don't regress —— 这是「想填时长却填进了热度」的修复）**：热度 / 时长 / 大小 各自是一个 `.cmdbar-range` 盒子，标签 `.cmdbar-range-name` + 一对输入框 `.cmdbar-range-body` + 单位分段 + 单项清空 `.cmdbar-range-clear` **全在盒内**，三个盒子挂在同一个 `.cmdbar-group.cmdbar-ranges` 下。四条要点：(a) **标签必须和它自己的输入框待在同一个盒子里** —— 旧写法是"裸标签 + 裸输入框"，换行时标签留在这行、输入框被甩到下一行，六个长得一模一样的格子就只能靠数位置区分；(b) 每盒一个色标 `--range-hue`（左端竖条 + 标签颜色，热度=好感度青绿 / 时长=品牌蓝 / 大小=冷紫），`:focus-within` 时整盒描边 + 底色 + 标签变色，光标一落下就知道在改哪一项；(c) 盒内输入框去掉自己的描边与光晕（`.cmdbar-range .cmdbar-num`），聚焦反馈交给整盒；(d) 只有真的填了值才加 `.is-set` 并渲染单项清空按钮 —— 填错框时一键清掉这一项，不必用「重置 N」清全表。`frontend/src/utils/commandBarRanges.test.js`（11 条）钉住这些，含**真实 SSR 渲染**与变异验证（抽掉 `is-set`、或把标签移出盒子，都会失败并指名）。盒内标签复用 `.cmdbar-label` —— 影院层那条"类名必须真实存在于组件"的契约会检查它，别把最后一处用法删掉。
- **Scroll progress**: `App.tsx` writes `strokeDashoffset` on the back-to-top ring directly (no React state) inside an rAF-throttled scroll handler; only the `showTop`/`scrolled` booleans are stateful.
- **Edit-mode exit sync**: MediaGrid's "exit select mode" deletes the `?mode=edit` URL param via `history.replaceState` AND manually dispatches a `PopStateEvent` — `replaceState` alone doesn't fire `popstate`, which would leave `App.tsx`'s `editMode` stale (settings panel + 15s polling keep running).

### CSS Architecture
- Single file: `frontend/src/styles.css` (~3000 lines). No CSS modules, no Tailwind, no CSS-in-JS.
- Dark theme, brand blue accent (`#6799fe`) + white-glass surfaces. Design tokens in `:root`: surfaces (4 levels), borders (3), text (3), accent colors, semantic colors, shadows (6), radii (7), motion easings.
- Naming: semantic kebab-case (`.lock-overlay`, `.card-cover`, `.bulk-bar`). New effect layer is appended under the `酷炫增强层` banner; keep new rules there (before the `prefers-reduced-motion` block) so the global reduced-motion override stays last.
- Responsive: 1200px (sidebar narrows), 920px (sidebar collapses to top), 640px (tight), `prefers-reduced-motion`.
- **Legacy accent warning**: the old warm-gold `#b89a67` palette is gone — do not reintroduce it; use `--accent` / white-glass tokens.
- **好感度配色（don't regress）**: the card's `.heat-pill` edge/count is pale teal-green→blue (`rgba(122,226,197,…)` border + green→blue gradient fill, count `#a9e8d8`) — the pill deliberately avoids red (red reads as a warning), while the 💗 glyph itself stays original red (`fill="#ef4444"` in `MediaCard.tsx`; only its glow is tinted). The bulk buttons are colour-coded by direction: `.heat-chip.heat-up` = pale green (success family), `.heat-chip.heat-down` = red (`--danger` family) — 降低 is intentionally red by user request, so don't "unify" the two buttons.

### 影院呈现层（`/* Cinema presentation`，don't regress）
设计定稿见 `docs/superpowers/specs/2026-10-12-cinema-frontend-design.md`，实测截图见 `docs/cinema-verify/`。它**只改表面、光与动效**：结构、操作入口顺序、props 数据流、业务回调一律不动。
- 位置：`styles.css` 末尾、`html[data-effects="off"] *` 与 `prefers-reduced-motion` 兜底**之前**。令牌：`--cinema-stage #080a0d` / `--cinema-panel #10141b` / `--cinema-edge` / `--cinema-ease`。
- 入场 `cinemaCardEnter` 只动 `opacity` + 独立属性 `translate`（16px）——**绝不能用 `transform`**：`.card-tilt` 的 `transform` 属于指针倾斜，占用它等于把 3D 跟随踩掉。错峰沿用 `--col-index/--row-index`（已封顶）。定位高亮同样用 `cinemaCardEnter`（旧写法复用 30px + `rotateX(-7deg)` 的 `cardEnter`）。
- 切图：`utils/motion.ts` 的 `animateMediaChange()` 在既有 `.lightbox-media` 包裹层上播一次 260ms 淡入，**不 remount 媒体、不等退场**。旧 `flip-in`/`flip-out` 状态机已删，别加回来。
- **关特效 / 框选时卡片必须完全静止**：`.card:hover .card-glare`(0,3,0) 比 `html[data-effects="off"] .card-glare`(0,2,1) 更具体 —— 光斑规则必须写成 `html[data-effects="off"] .card .card-glare`(0,3,1) 并给框选态补 `:hover`，否则 hover 时照旧亮光斑（倾斜规则一直是这么写的，所以只有光斑漏了）。
- **窄屏（≤920px）折叠侧栏必须限高**（`max-height: 68vh`）：不限高时 103 个模特会把命令栏与瀑布流顶出首屏，实测 920/390 首屏里一个媒体都看不到。限高不隐藏侧栏、不动分组顺序、不缩点击区。
- **灯箱高度预算只有一个来源（`--lb-video-max`，don't regress）**：`.lightbox-media` 定义它（74vh，≤920px 收成 55vh），包裹层用它做 `max-height`，`MediaGrid` 再把它作为 `style.maxHeight` 交给 `VideoPlayer` —— 组件会从这个值里减去控件高度（`controlsReservedPx = 104`）。曾经两叉：CSS 压 74vh、组件默认按 90vh 算，于是竖屏视频比包裹层高出 `16vh - 104px`，两行播放控件（播放/全屏/进度/静音/倍速）落到胶片条底下，实测 900px 视口下完全点不到。**新增 `<VideoPlayer>` 用法必须传这个变量**（契约测试会拦）。
- 契约测试 `frontend/src/utils/cinemaStyles.test.js`（12 条）：令牌、命中区域与父级 perspective、入场属性白名单、命令栏换行、层次位置、定位高亮入场、光斑权重、**影院层类名必须真实存在于组件**（变异验证过：拼错类名会失败并指名）、折叠侧栏限高，以及灯箱高度预算的三条。改这一层前先跑它。

### Frontend Performance Patterns
- **IntersectionObserver** for infinite scroll (sentinel div) and lazy image loading (`rootMargin: 80px`)
- **ResizeObserver** for masonry column recalculation
- **requestAnimationFrame** for heat animation, drag selection rect, scroll auto-scroll, card tilt, ambient cursor, zoom panning
- **Stale request discarding**: `filterKeyRef` checks before applying results to prevent race conditions
- **Optimistic updates** for like/dislike
- **Per-model limit** in random mode (max 2 items per model per page)
- **Video prefetching**: adjacent video files pre-fetched (first 64KB via Range request) when lightbox is open
- **Video hover preview**: `MediaCard` mounts a muted `<video>` after 420ms of pointer dwell (module-level `activePreview` keeps it to one at a time), starts at ~18% of duration, auto-stops after 12s or on error (`previewBrokenRef` prevents retry loops). Only for `pointerType === 'mouse'`. The dwell is **cancelled if the pointer travelled >34px** since entering the cover (`previewWorthStarting()`): sweeping the cursor across a row must not kick off a burst of video decodes/`/api/file` Range requests — that burst is what made "moving the mouse between card" feel laggy.
- **Cover reveal (don't regress — this is the "loads with a flash" fix)**:
  - States come from the pure `coverPhase()` in `utils/motion.ts`: `pending` (not in view yet → load nothing, not even the blurred bg) → `waiting` (decode in flight, blurred placeholder underneath) → `landed` (show at final opacity) / `failed`.
  - **The blur layer must stay mounted through its own fade-out.** It was previously unmounted the moment `imgLoaded` flipped, which cut the transition: for one frame the blur was gone and the `<img>` was still at `opacity: 0`, exposing the dark cover base — the visible "闪一下". It is now latched by `landedOnce` + `showPlaceholder`, and removed on the placeholder's `transitionend` (`placeholderDone`, 700ms fallback).
  - **`utils/motion.ts` keeps a session-level `coverCache` (url → ok|fail).** A card that remounts (pagination, `cardWidthTarget` change, sort switch — the masonry `useMemo` remounts whole columns) renders `img-shown` with **no** `img-fade`, because the browser already has the bytes and replaying the fade is a second flash source. Only genuinely-first reveals animate.
  - `.card-cover img` animates `opacity` + `filter: blur()` only; the hover zoom owns `transform` exclusively (`imgFade` never overrides it).
  - `.card-cover` fades a single `opacity` on the wrapper (compositor-friendly); the 24px blur lives on `.img-placeholder::before` so it is rastered once instead of every frame.
- **Hover cost (why the card no longer stutters)**:
  - `.card-glare` is **no longer `mix-blend-mode: screen`** — 60 always-on blend layers forced a full-screen re-composite on every hover change. It is a plain two-stop radial `background-image` now.
  - `--glare-x` / `--glare-y` are registered with `@property` (`<percentage>`) so pointer-driven updates interpolate instead of re-resolving the gradient every frame.
  - `.card-cover` uses explicit `transition` properties, **never `transition: all`** (that swept every child change into recompilation).
  - The heat counter used to `setState` at ~60fps for 280ms per like (≈17 full card re-renders). It now interpolates into a **ref and writes `textContent` directly**; `.heat-count.bump` is a class toggle on a stable element (no `key` remount).
  - `getCoverZone()` caches on `scrollY` **and** a geometry signature built from `offsetWidth/offsetHeight` — pure reads. It must not call `getBoundingClientRect()` per pointermove while `--tilt-*` writes invalidate style in the same frame (that was a forced synchronous layout on every move).
  - `.card-tilt` talks CSS variables `--tilt-scale` / `--tilt-lift`; the press state (`.card:active`, `--tilt-scale: 0.986`) is overridden to `transition-duration: 0s` while `.tilting` so pressing never un-sticks the 1:1 pointer tracking.
- **Card 3D tilt (don't regress — read this before touching card CSS)**:
  - The outer `.card` must NEVER carry a `transform`; it is the stable hit area. All visuals/animation live on the inner `.card-tilt`.
  - **`perspective: 720px` must stay on `.card` (the parent), NOT inside `.card-tilt`'s `transform`.** With `perspective()` in the animated element's own transform, Chrome's hit testing diverges from what it paints (measured ~15px on the like button) — visible buttons become unclickable and dead zones appear. Parent perspective keeps `getBoundingClientRect` / `elementFromPoint` / painted pixels aligned within ~1px.
  - Tilt math uses a cached **cover zone** built from `cover.offsetLeft/offsetTop/offsetWidth/offsetHeight` + the untransformed outer rect (never `getBoundingClientRect()` of a transformed element) → no "pointer → tilt → rect change → tilt" feedback loop, no jitter.
  - Tilt/glare track the pointer only over the cover (±10px, +28px below). Moving into the info area **freezes** the current angle instead of resetting (`tiltWrite.cancel()` and return): the 3D look persists while you click, and the geometry never changes under the cursor → buttons don't drift. Leaving the card resets with the spring transition.
  - Entering a card directly over the info area applies a one-shot gentle tilt (max 5°) after a **180ms delay**, so an immediate click can never land mid-transform.
  - The hover lift/scale (`--tilt-lift: -7px`, `--tilt-scale: 1.014`) is constant for the whole hover (`.card:hover .card-tilt`), so crossing cover→info never shifts geometry.
  - Tilt is disabled in edit/select mode (`selectable`) and when the effects switch is off (`useEffectsEnabled()`).
- **Effects switch (`utils/effects.ts`, don't bypass it)**: all pointer effects (3D tilt, glare, ambient cursor, magnetic buttons, video hover preview) gate on `useEffectsEnabled()` / `getEffectsEnabled()` — **never on `prefersReducedMotion()` directly**. The switch defaults to ON and persists in `localStorage.cw_effects`; it writes `<html data-effects="on|off">`. Reason: Windows "best performance" mode, RDP and some power settings report `prefers-reduced-motion: reduce`, which used to silently kill every effect and look like a regression. `main.tsx` calls `initEffects()` before render. CSS keeps the reduced-motion override scoped to `html:not([data-effects="on"])` so an explicit opt-in wins.
- **Card controls vs. cover click / box-select (don't regress — this was "点定位却误选中多选")**: the 定位 button is only ~64×26 inside `.card-cover`, so when the pointer drifts off it during the press, the browser dispatches `click` to the **nearest common ancestor** — `.card-cover` — and the button's own handler never runs. In select mode that retargeted click toggled the selection, and in normal mode it opened the lightbox; at the same time the masonry's box-select started from a button press, so a few pixels of jitter swept up a whole row of cards and swallowed the click. Rules: (1) `utils/interactiveTarget.ts` (`isInteractiveTarget` / `closestInteractiveTarget`) is the single definition of "this gesture belongs to a control" — `onMasonryMouseDown` bails out on it, so box-select never starts on a button/link/input/label/`[role="button"]`/`[data-no-drag-select]`; (2) `MediaCard`'s card-level `onPointerDownCapture` (`onCardPointerDownCapture`) records the press origin in `pressFromControlRef` and `.card-cover`'s `onClick` drops retargeted clicks — a gesture that started on a control is treated as cancelled; (3) the same handler calls `setPointerCapture` on the pressed control, so mouseup/click are delivered back to it no matter where the pointer drifts; (4) the 定位 action fires on `pointerdown` (keyboard keeps the `click` path via `e.detail === 0`), so drifting off the button can no longer lose the action.
- **点赞/倒赞 heat buttons (don't regress — this was "点了没效果")**: three independent, all-measured causes; keep every fix. (a) **The `:active` card shrink was the big one**: `.card:active .card-tilt { --tilt-scale: 0.986 }` moves the whole card, and a button near the bottom of an 874px card travels **13.4px** — more than the button's half-height (13.5px of 27px) — so on any press longer than ~100ms the release lands on `.card-content`, the `click` is retargeted to an ancestor with **no handler**, and not a single request is sent. `MediaCard.onCardPointerDownCapture` now tags the card with `control-press` when the press starts on a control and the CSS rule is `:not(.control-press)`-guarded (button-level press feedback stays, via `.pill.clickable:active`). (b) **Pointer drift** off a small button is handled by `setPointerCapture` (above), so the click follows the button instead of being retargeted. (c) **Rapid clicks were silently dropped** by the old `busy` (request in flight) + 420ms throttle: measured, 2 clicks 120ms apart issued **1** request, 3 clicks issued 1. Now `heatQueueRef` enqueues every click (+1/−1) and `submitHeatQueue` submits them **serially** (response order = click order, so the last response is the server's truth); the buttons are no longer `disabled`, and `flyKey`/`flyDownKey` use an incrementing counter (not `Date.now()`) so two clicks in the same millisecond still replay the burst. Verified against the DB, not the DOM: slow click +1, 3 rapid clicks +3, like-dislike-like nets +1, no idle drift.
- **Search debounce (don't regress)**: the debounce lives in `App.tsx` via `useDebouncedSearch()` (`utils/searchDebounce.ts`, `SEARCH_DEBOUNCE_MS = 650`); `MediaGrid` now takes an already-debounced `searchTerm` prop and must NOT re-introduce local debounce state. Original rationale (still the reason the code exists): one filename LIKE over ~200k rows was a full scan, so per-keystroke requests both burned a CPU core and got discarded on return. **After the FTS index landed, ≥3-character searches cost ~1ms, but 1–2 character queries still fall back to the LIKE scan** (`FTS_MIN_QUERY_CHARS`, see above) — so the debounce still earns its keep for the first two keystrokes. Clearing the box commits immediately (`debounceDelayFor('') === 0`) because "back to the full list" is an unambiguous action. `searchPending` is passed to `CommandBar`, which shows a pulsing dot + "输入中…" so a slow search never looks like a dead one. Verified: typing "azami" over 759ms issues **1** request, not 6.
- **Lightbox hint bar**: `pokeHints` is throttled to 400ms and only re-renders on hidden→visible transitions (the backdrop receives a mousemove for every frame).
- **Blur-up placeholders**: the blurred layer reuses the cover URL as its background (same cache entry, no extra request) — see **Cover reveal** above for the rules that keep the crossfade flash-free.
- **Masonry layout**: custom shortest-column algorithm via `useMemo`, no CSS Grid masonry, no third-party library
- **Skeleton loading**: 24 placeholder cards before first page loads
- No `React.lazy` / `Suspense` — entire app is one bundle

### Frontend Component Tree
```
App
├── AmbientCursor (pointer-following aurora glow — fixed layer, rAF-lerped, mouse only)
├── CommandBar (sticky glass bar: kind/sort segmented, 换一批, 强关联, 热度, 时长, 大小, search, count, density, effects switch, reset — the only home for view/filter controls)
├── Filters (sidebar: selected chips, model/tag pickers, system settings — no view controls)
└── MediaGrid (masonry layout, infinite scroll, bulk select mode)
    ├── MediaCard (thumbnail, models, tags, heat/like/dislike, 3D tilt + glare, video hover preview, audio EQ)
    ├── Lightbox (full-size viewer with prev/next, image-derived blurred ambient, position counter, keyboard hints — uses createPortal)
    │   ├── ZoomableImage (wheel zoom anchored at pointer, drag pan, double-click, +/-/0 keys)
    │   ├── AudioPlayer (album art + EQ + seek/volume; used for media_kind=audio)
    │   └── LightboxFilmstrip (windowed thumbnail strip, active tile auto-scrolled into view)
    ├── VideoPlayer (custom video element wrapper — speed menu via createPortal)
    ├── TagPicker (modal for bulk tag add/remove — uses createPortal)
    └── BulkBar (selection toolbar: add/remove tags, adjust heat, select all/clear)
```

Media kind in the lightbox is decided by `mediaKindOf()` (not `isVideoFile()`, which also returns true for audio): `video` → VideoPlayer, `audio` → AudioPlayer, otherwise → ZoomableImage.

**`isVideoFile()` means "has a player", not "is a video" — never use it to pick an icon or a badge.** It returns `true` for `media_kind === 'audio'` (`utils/format.ts:19`), which is exactly how `LightboxFilmstrip` ended up rendering a ▶ badge on audio items. Use `mediaKindOf()` and treat `image`/`unknown` as "no badge". `frontend/src/utils/format.test.ts` pins both the trap and the correct accessor.

### Backend Data Flow (typical `/api/media` request)
1. Parse query params via FastAPI `Query()`
2. Build `cache_key` (MD5 of filter params) if true_random mode
3. `db.query_files_with_filters(...)` → page of file rows
4. Batch-fetch models (`db.get_files_models_batch()`), tags (`db.get_files_tags_batch()`), model-level tags (`db.get_models_tags_batch()`)
5. Merge file-tags + model-inherited tags, sort by category `sort_order`
6. Optionally cache shown file IDs via `db.cache_true_random_results()`
7. Convert internal paths to API URLs via `_to_static_url()`

The server uses a **module-level singleton** `db = Database()` — no FastAPI `Depends()` or `APIRouter`. Tests monkey-patch `server.db = self.db`.

### Lock Screen (`frontend/src/components/LockScreen.tsx`)
The password page is the app's showcase: particle whale + digitile whale (Three.js) + glass card. Layering inside `.lock-overlay` (all `pointer-events: none` except the card): `.lock-whale` (z0) → `.lock-digitile` (z1) → `.lock-scrim` (z2) → `.lock-aurora` (z2, `mix-blend-mode: screen`) → `.lock-card` (z3) → `.lock-ripples` (z4, rings sweep over the card).

Interactions (all gated on `useEffectsEnabled()` — never bypass the switch):
- **Aurora + parallax**: pointer-following glow (rAF lerp, stops when settled) and `--lock-bgx/--lock-bgy` background drift, now driven from overlay-level `pointermove` (not just while over the card). `parallaxOffset()` clamps travel to the viewport so the scaled whale layers never expose an edge.
- **Keystroke feedback**: caret ripple (`.lock-input-pulse`) + particle shockwave (`cw:burst`) + the energy node row (`.lock-energy-dot`, `energyDots()`), which fills with typed length and turns red on error.
- **Backdrop click**: spawns two expanding rings (`.lock-ripple`, self-removed on `animationend`) and focuses the input. **`onOverlayPointerDown` must call `e.preventDefault()`** — otherwise the browser's default mousedown blurs the just-focused input and typing does nothing.
- **Peek**: hold the eye button (`.lock-peek`) to reveal the password; keyboard Enter toggles it. Pressing Enter/Space while a button has focus must not be stolen by the global type-to-focus handler (it skips when `document.activeElement` is a `HTMLButtonElement`).
- **Idle breath**: 5.2s without pointer/keyboard → `.lock-card.is-idle` (`lockBreath`); activity clears it immediately.
- **Error**: shake + red ring/ripples + `lockTitleGlitch` RGB split (driven by the same `is-shaking-*` class, no extra state).
- **Success**: `ACCESS GRANTED` scramble decode (`scrambleText()`, written straight to `textContent` via a ref — the eyebrow div deliberately has **no JSX children**, so don't add any), three staggered shockwaves, card lift-off.
- **Easter egg**: clicking the whale mark fires escalating bursts; ≥3 rapid clicks → `.is-hyper` glow for 1.6s.
- **Enter button (`.lock-btn`) — keep it legible, not abstract**: the magnetic pull is deliberately tiny (`useMagnetic(0.06, 60)`, measured peak ~3px; it was 21px and the whole 348px button chased the cursor). Hover = 1px lift + brand-blue rim glow + a pointer-following specular pool (`::before`, `z-index:-1` so it never washes out the label) + one-shot `lockBtnSheen` via `animation` (a `transition` made the light sweep *backwards* on mouse-out). Press = `scale(.985)` + inset shadow. **The `:active` rule must carry the `html[data-effects="on"]` prefix too** — that prefix gives the hover rule higher specificity, and without it pressing never compresses the button.

Pure math lives in `frontend/src/utils/lockMotion.ts` (`caretRatio`, `lockEnergy`, `energyDots`, `parallaxOffset`, `scrambleText`) with unit tests — put new numeric logic there, not in the component.

### Authentication Flow (Frontend)
1. On first load, `locked = true` → lock screen shown
2. Password form submits → `GET /api/password/validate?code=...` → on success the server sets an httpOnly cookie `cw_access_code` (24h) and `locked = false`
3. Lock screen pre-fetches the current code from `/api/password/current` into `localStorage.cw_access_code` for the user to consult, then types it **manually — the input is never auto-filled**. This localStorage write is a **user-mandated feature — do not remove** (it was once deleted as a security issue and the user required it back); `/api/password/current` must therefore stay exempt in `_AUTH_EXEMPT_PATHS`
4. **Password rotation happens only on `GET /` page load** (`serve_root`, disable with `CW_PASSWORD_ROTATE=0`). Idle lockout is an SPA-internal `setLocked(true)` and does NOT rotate the password — a locked screen keeps the same valid code
5. **10-minute idle lockout**: listens to mouse/keyboard/scroll/touch events; after 600s of inactivity → re-locks (input cleared, password unchanged)
6. No JWT, no token management on the frontend — the httpOnly cookie is the session

### Key API Endpoints (all under `/api/`)

**Media query:**
- `GET /api/media` — filtered, paginated media with model_ids, tag_ids, exclude_tag_ids, strict/loose matching, heat range, duration range (`min_duration_ms`/`max_duration_ms`), file-size range (`min_size_bytes`/`max_size_bytes`, bytes), `media_kind` (image/video/audio), sort order (random/duration/recent/heat), seed-based random, name search, true_random cache blacklisting
- `GET /api/media/{file_id}/position` — find a file's page/rank in current filter context
- `POST /api/media/:id/like`, `/dislike` — increment/decrement heat

**File serving:**
- `GET /api/file?path=<b64>` — serve local file by base64-encoded path (supports Range requests for video seeking)
- `HEAD /api/file?path=<b64>` — file metadata (Content-Length, Accept-Ranges) for video progressive download
- `GET /api/thumb?path=<b64>&v=<mtime>` — 480px JPEG 缩略图，按需生成并落盘 `DATA_ROOT/.thumbs`（图片 resize / 视频首帧），`immutable` 长缓存一年
- `POST /api/open?path=<b64>` — open file in system app via ShellExecuteW → os.startfile → cmd → powershell → explorer
- `GET /api/static/{path}` — static file serving from project root

**缩略图缓存（don't regress —— 每条都对应一个真实缺陷，详见 `tests/test_thumb_cache.py`）**：
- **只有网格卡片封面与灯箱胶片条用缩略图**（`coverUrl()`）；灯箱主画面、双击「用系统工具打开」读的都是 `/api/file` 原文件。瓶颈不是带宽而是**浏览器解码内存**：3040×5404 解码后约 63MB，60 张卡片 3.8GB；480px 缩略图约 0.5MB。
- **失效靠两半，缺一不可**：服务端 `_thumb_needs_rebuild()` 比对源文件与缩略图的 mtime 并重建；浏览器端靠 URL 上的 `?v=`（`/api/media` 的 `cover_version` = 源文件 mtime）换 URL —— 少了后一半，服务端重建了浏览器也因 `immutable` 不来取。`cover_version` **必须现算**，不能走 `_get_cached_file_stat` 的 30s TTL 缓存（否则"覆盖文件后刷新"在过期前仍拿旧版本号）；有库内封面的视频不算这个值。
- **`draft()` 请求边长就写目标边长 480，不要写 2 倍**：draft 只挑「解出来两维都 ≥ 请求值」的档位，后续 `thumbnail()` 永远只缩不放。实测 7952×5492 JPEG：(480,480) 0.171s/51.4dB，(960,960) 0.192s/54.4dB，(1440,1440) 0.226s —— 都远超 40dB 无感线，取快的。**draft 只对 JPEG 生效**，而本库 PNG 占 78%（170,104 张/685GB）。
- **别为 PNG 换 `cv2.IMREAD_REDUCED_*`**：快 1.37x 但有三个坑 —— 小图被缩到 480 以下（864×1536→108×192，且不会放大回来）、REDUCED_8 只有 33dB、`cv2.imread` 遇非 ASCII 路径返回 None。收益配不上风险。
- **无 Orientation 时跳过 `exif_transpose`**：它会先 `load()` 整张再 `copy()` 一份（无标签时返回的也是拷贝），3040×5404 PNG 的峰值就此从 63MB 翻到 126MB。用 `_needs_exif_transpose()` 先判断。**重建失败但旧图还在时必须继续用旧图**，不能 404。
- **`tools/clean_thumbs.py`**（默认 dry-run，`--apply` 才删）清理孤儿缩略图：文件搬家后旧 key 再也不会被请求但 jpg 还躺着，实测 61,241 张里 **30,028 张是孤儿（0.70GB，49%）**。`thumb_key()` 必须与 `server.get_thumb` 逐字节一致（分叉会静默删掉**有效**缩略图），并有"孤儿 >90% 时拒绝执行"的闸门防止 `CW_DATA_ROOT` 配错时清空缓存。



**Bulk operations:**
- `POST /api/files/bulk/add_tags`, `/remove_tags` — bulk add/remove tags; returns `{updated, skipped, errors}` (not transactional)
- `POST /api/files/bulk/heat` — bulk heat adjustment
- `POST /api/files/bulk/media-kind` — batch set `media_kind` to image/video/audio/other, for manually correcting unrecognized files

**Metadata:**
- `GET /api/models`, `GET /api/tags`, `GET /api/model_types` — metadata with file counts
- `GET /api/tags/{tag_id}/preview` — tag preview image bytes (404 when the tag has none). `/api/tags` returns `preview_image_path` as **this URL + `?v=<updated_at hash>`**, never as base64: 114 tags × ~60KB would add megabytes to every first paint (the models endpoint already ships 2.5MB of data URLs). The response is `Cache-Control: public, max-age=31536000, immutable`, which is safe because replacing a preview changes `updated_at` and therefore the URL. The stored value may be base64 (current) or a legacy file path — `_decode_preview_payload()` handles both, tolerates wrapped base64, and sniffs the MIME from the bytes. Frontend renders it as a 16px rounded square (`.tag-avatar`) in the sidebar tag list, the selected/excluded chips, and the TagPicker modal — **not** on media cards (they stay text-only on purpose).

**Auth & settings:**
- `GET /api/password/validate`, `/current` — password validation and retrieval
- `GET/PUT /api/settings/true-random-cache` — toggle cache behavior
- `POST /api/true-random-cache/clear` — clear cache

**Presets:**
- `GET/POST /api/presets/{media_type}` — list/create (image or video)
- `GET/PUT/DELETE /api/presets/{media_type}/{id}` — single preset CRUD

**SPA:**
- `GET /` — serves `index.html`, with password rotation unless `CW_PASSWORD_ROTATE=0`
- `GET /{path}` — SPA fallback to `index.html` (only when `frontend/dist/` exists)
- **Both index.html responses must carry `Cache-Control: no-cache, no-store, must-revalidate`** (`_serve_index()` + `_NO_CACHE_HEADERS` in server.py, covered by `SpaCacheHeaderTestCase`). Without it browsers heuristically cache the SPA entry and keep loading the previous asset hashes after a rebuild — the page looks unchanged and "fixes don't arrive".

### Startup Flow (`start.ps1`)
1. Ensures Python venv exists, installs backend deps (fastapi, uvicorn, etc.)
2. Builds frontend (`npm ci`/`npm install` → `npm run build`)
3. Launches `run_open_helper.ps1` to start `open_helper.py` on port 4397 in user session
4. Starts FastAPI server on port 4396 (serves both API and built frontend static files)

### Environment Variables
- `CW_DATA_ROOT` — media files directory (default: `L:\data` if exists, else `./data`)
- `CW_DB_PATH` — override SQLite database path
- `CW_PASSWORD_STATIC` — fixed access password (bypasses rotation)
- `CW_PASSWORD_ROTATE` — set to `0` to disable password rotation on page load

### Dependencies
- **Backend** (`requirements.txt`): opencv-python>=4.8.0, Pillow>=10.0.0, numpy>=1.24.0, fastapi>=0.115.0, uvicorn[standard]>=0.32.0, mutagen>=1.47.0
  - `mutagen` for mp3/m4a audio duration extraction
- **Frontend** (`package.json`): React 18, TypeScript 5, Vite 5 — no UI framework, no state management library, no CSS framework. Dev deps: `@types/react`, `@types/react-dom`, `@vitejs/plugin-react`, `typescript`, `vite`, `vitest`

### Scripts & Tools
- **`start.ps1`** — one-click launcher (see Commands). Also references `run_open_helper.ps1` and `run_server.ps1`.
- **`start.cmd`** — thin CMD wrapper around `start.ps1`.
- **`run_server.ps1`** — parametric uvicorn launcher with configurable port, bind, workers, optional frontend build.
- **`run_open_helper.ps1`** — launches `open_helper.py` as a subprocess in user session.
- **`install-startup-shortcut.ps1`** — creates a Windows startup shortcut so the server auto-launches on login.
- **`install-winservice.ps1` / `uninstall-winservice.ps1`** — install/uninstall as a Windows service via NSSM (`tools/nssm/nssm.exe`).
- **`安装依赖.bat`** — Chinese-language helper to install Python + npm dependencies.
- **`tools/cleanup_service.ps1`** — remove stale Windows service registrations.
- **`tools/free_port_8000.ps1`** — kill any process occupying the default app port (4396).
- **`tools/smoke_model_manager_gui.py`** — 真窗口冒烟脚本（不是 pytest）：用临时 `CW_DB_PATH`/`CW_DATA_ROOT` 造 120 个模特 + 3 个分类，真开一个 Tk 窗口跑 `ImageClassifierApp.open_model_manager()` / `open_tag_manager()`，遍历控件树 `invoke()` 真实的「上移 / 下移 / 按分类排序」按钮，断言选中项跟着模特走、`yview` 不回到 0、排序结果真的落库且列表与库一致。改这两个管理窗口的列表逻辑后跑它（`.\.venv\Scripts\python.exe tools\smoke_model_manager_gui.py`），单测里的假 Listbox 证明不了"Tk 真的滚对了"。
- **`docs/presets-api.md`** — presets API reference.
- **`docs/presets-test-report.md`** — presets test coverage report.
