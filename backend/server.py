from fastapi import FastAPI, Query, Request, Response, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from typing import Optional
import logging
import os
import base64
import hashlib
import json
from fastapi import HTTPException
import sys
import subprocess
import urllib.request
import urllib.parse
import ctypes
import shutil
import threading
import time
from collections import OrderedDict
from datetime import datetime

logger = logging.getLogger("colorfulworld")
from typing import List
from pydantic import BaseModel

from backend.data.database import Database, resolve_abs, to_rel
from backend.services.media_detector import (
    MEDIA_KIND_AUDIO,
    MEDIA_KIND_IMAGE,
    MEDIA_KIND_UNKNOWN,
    MEDIA_KIND_VIDEO,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    AUDIO_EXTENSIONS,
)
from backend.services.library_layout import resolve_good_subfolder

# CORS 白名单：生产同源访问不经过 CORS；仅 Vite dev (4398→4396) 与同源端口需要放行
_ALLOWED_ORIGINS = [
    "http://localhost:4396",
    "http://127.0.0.1:4396",
    "http://localhost:4398",
    "http://127.0.0.1:4398",
]

# 登录流程自身所需的端点豁免鉴权；其余全部 /api/* 必须携带有效访问码。
# /api/password/current 必须豁免：锁屏页需预取访问码写入 localStorage 以便自动填入。
_AUTH_EXEMPT_PATHS = {"/api/password/validate", "/api/password/current"}

def require_access(request: Request) -> None:
    """全局 API 鉴权：优先 cookie（登录后浏览器自动携带），兼容 header / query 通道。"""
    path = request.url.path
    if not path.startswith("/api/"):
        return  # SPA 页面与前端静态资源
    if path in _AUTH_EXEMPT_PATHS:
        return
    code = (
        request.cookies.get("cw_access_code")
        or request.headers.get("X-Access-Code")
        or request.query_params.get("code", "")
    )
    if not code or not db.validate_access_password(code):
        raise HTTPException(status_code=401, detail="invalid access code")

app = FastAPI(title="Media Gallery API", dependencies=[Depends(require_access)])

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Length", "Content-Range"],
)

# /api/static 只允许公开子目录，避免项目根（源码/数据库/.git）被下载
_STATIC_ALLOWED_PREFIXES = ("data", "output", "frontend/dist", "frontend/public")
# 白名单内仍禁止下载数据库文件（默认库位于项目 data/ 下）
_STATIC_DENY_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db.bak", ".sqlite", ".sqlite3", ".bak")

@app.middleware("http")
async def static_path_guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/static/"):
        rel = path[len("/api/static/"):].lstrip("/")
        rel_norm = os.path.normpath(rel).replace("\\", "/")
        allowed = any(rel_norm == p or rel_norm.startswith(p + "/") for p in _STATIC_ALLOWED_PREFIXES)
        if not allowed:
            # middleware 中不能 raise HTTPException（不会被异常处理器捕获），直接返回响应
            return Response(status_code=403, content=b'{"detail":"access denied"}', media_type="application/json")
        if rel_norm.lower().endswith(_STATIC_DENY_SUFFIXES):
            return Response(status_code=403, content=b'{"detail":"access denied"}', media_type="application/json")
    return await call_next(request)

# 以项目根目录作为静态基准，便于通过 /api/static/data/... 访问文件
STATIC_BASE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_ENV_ROOT = os.environ.get('CW_DATA_ROOT')
if _ENV_ROOT and _ENV_ROOT.strip():
    DATA_ROOT = os.path.abspath(_ENV_ROOT)
else:
    # 优先使用 L:\data（若存在），否则退回项目内 data
    candidate = r"L:\data"
    DATA_ROOT = os.path.abspath(candidate) if os.path.isdir(candidate) else os.path.abspath(os.path.join(STATIC_BASE, 'data'))
app.mount("/api/static", StaticFiles(directory=STATIC_BASE), name="static")

db = Database()

# 缺失 file_size 的记录在旧数据中偶尔存在。按路径缓存 stat 结果,
# 避免每次翻页都去媒体盘做 isfile/getsize 两次元数据读取(减少盘片寻道与磨损)。
_file_stat_lock = threading.Lock()
_file_stat_cache = OrderedDict()  # path -> (size, mtime, expire_monotonic)
_FILE_STAT_CACHE_MAX = 8192
_FILE_STAT_CACHE_TTL = 30.0


def _get_cached_file_stat(p):
    """一次 stat 同时取回 (size, mtime)，带 TTL 缓存；取不到时返回 (None, None)。

    mtime 是缩略图缓存失效的版本号来源：源文件被原地覆盖后 mtime 变化，
    前端 URL 上的 ?v= 随之变化，浏览器才会重新取图（见 cover_version）。
    合并成一个 stat 而不是各查一次，避免 /api/media 每行多付一次系统调用。
    """
    if not p:
        return (None, None)
    try:
        abs_p = os.path.abspath(str(p))
    except Exception:
        return (None, None)
    now = time.monotonic()
    with _file_stat_lock:
        hit = _file_stat_cache.get(abs_p)
        if hit is not None and hit[2] > now:
            return (hit[0], hit[1])
        if hit is not None:
            _file_stat_cache.pop(abs_p, None)
    try:
        st = os.stat(abs_p)
    except OSError:
        return (None, None)
    size = int(st.st_size) if st.st_size else None
    mtime = int(st.st_mtime)
    with _file_stat_lock:
        _file_stat_cache[abs_p] = (size, mtime, now + _FILE_STAT_CACHE_TTL)
        _file_stat_cache.move_to_end(abs_p)
        while len(_file_stat_cache) > _FILE_STAT_CACHE_MAX:
            _file_stat_cache.popitem(last=False)
    return (size, mtime)


def _get_cached_file_size(p):
    return _get_cached_file_stat(p)[0]


def _thumb_version(p):
    """源文件 mtime（秒），作为 /api/thumb URL 的版本号。

    刻意**不**走 _get_cached_file_stat 的 TTL 缓存：缓存会让"覆盖文件后刷新页面"
    在过期前拿到旧版本号，浏览器于是继续用旧缩略图 —— 而这正是版本号要解决的问题。
    热缓存下一次 os.stat 约 10µs，每页 60 行合计不到 1ms。
    """
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return None


def _normalize_media_type(media_type: str) -> str:
    value = (media_type or '').strip().lower()
    if value not in {'image', 'video'}:
        raise HTTPException(status_code=400, detail='media_type 仅支持 image 或 video')
    return value


def _normalize_media_kind(media_kind: Optional[str]) -> Optional[str]:
    value = (media_kind or '').strip().lower()
    if not value or value == 'all':
        return None
    if value in {MEDIA_KIND_IMAGE, MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO, MEDIA_KIND_UNKNOWN}:
        return value
    raise HTTPException(status_code=400, detail='media_kind 仅支持 image / video / audio / other / all')


def _normalize_assignable_media_kind(media_kind: str) -> str:
    value = (media_kind or '').strip().lower()
    if value in {MEDIA_KIND_IMAGE, MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO}:
        return value
    if value in {'other', 'unknown', ''}:
        return MEDIA_KIND_UNKNOWN
    raise HTTPException(status_code=400, detail='可手动设置的 media_kind 仅支持 image / video / audio / other')


def _handle_preset_error(exc: Exception):
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc).strip("'"))
    raise HTTPException(status_code=400, detail=str(exc))

def _build_true_random_cache_key(model_ids, tag_ids, exclude_tag_ids, strict, min_heat, max_heat, min_duration_ms, max_duration_ms, min_size_bytes, max_size_bytes, name, media_kind):
    payload = {
        "model_ids": sorted([str(v) for v in (model_ids or []) if str(v).strip()]),
        "tag_ids": sorted([str(v) for v in (tag_ids or []) if str(v).strip()]),
        "exclude_tag_ids": sorted([str(v) for v in (exclude_tag_ids or []) if str(v).strip()]),
        "strict": bool(strict),
        "min_heat": min_heat,
        "max_heat": max_heat,
        "min_duration_ms": min_duration_ms,
        "max_duration_ms": max_duration_ms,
        "min_size_bytes": min_size_bytes,
        "max_size_bytes": max_size_bytes,
        "name": (name or '').strip().lower(),
        "media_kind": media_kind or None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.md5(raw.encode('utf-8')).hexdigest()

def _to_static_url(p: Optional[str]) -> Optional[str]:
    if not p:
        return None
    s = str(p)
    if s.startswith("http://") or s.startswith("https://") or s.startswith("/api/static/") or s.startswith("data:"):
        return s
    s_slash = s.replace("\\", "/")
    proj_data_abs = os.path.abspath(os.path.join(STATIC_BASE, 'data'))
    p_norm = os.path.normcase(os.path.normpath(s))
    prefix_norm = os.path.normcase(os.path.normpath(proj_data_abs))
    if p_norm.startswith(prefix_norm + os.sep) or p_norm == prefix_norm:
        try:
            rel_in_data = os.path.relpath(p_norm, prefix_norm).replace("\\", "/")
            fs_path = os.path.join(DATA_ROOT, rel_in_data)
            b64 = base64.urlsafe_b64encode(fs_path.encode('utf-8')).decode('ascii').rstrip('=')
            return f"/api/file?path={b64}"
        except Exception:
            pass
    if s_slash.lower().startswith("data/"):
        try:
            rel_in_data = s_slash[5:]
            fs_path = os.path.join(DATA_ROOT, rel_in_data)
            b64 = base64.urlsafe_b64encode(fs_path.encode('utf-8')).decode('ascii').rstrip('=')
            return f"/api/file?path={b64}"
        except Exception:
            pass
    try:
        rel = os.path.relpath(s_slash, STATIC_BASE).replace("\\", "/")
    except Exception:
        rel = s_slash
    if os.path.isabs(s):
        try:
            s_norm = os.path.normcase(os.path.normpath(s))
            marker = os.sep + "data" + os.sep
            if marker in s_norm:
                idx = s_norm.index(marker)
                rel_in_data = s_norm[idx + len(marker):].replace("\\", "/")
                fs_path = os.path.join(DATA_ROOT, rel_in_data)
                b64 = base64.urlsafe_b64encode(fs_path.encode('utf-8')).decode('ascii').rstrip('=')
                return f"/api/file?path={b64}"
        except Exception:
            pass
    if os.path.isabs(s):
        try:
            b64 = base64.urlsafe_b64encode(s.encode('utf-8')).decode('ascii').rstrip('=')
            return f"/api/file?path={b64}"
        except Exception:
            return None
    if rel.startswith("/"):
        rel = rel[1:]
    return "/api/static/" + rel

def _to_data_url(b64: Optional[str]) -> Optional[str]:
    if not b64:
        return None
    s = str(b64)
    if s.startswith("data:"):
        return s
    if s.startswith("http://") or s.startswith("https://") or s.startswith("/api/static/"):
        return s
    try:
        base64.b64decode(s, validate=True)
        return "data:image/jpeg;base64," + s
    except Exception:
        return _to_static_url(s)

@app.get("/api/models")
def get_models():
    models = db.get_all_models()
    types = {t['id']: t['name'] for t in db.get_all_model_types()}
    return [{"id": m["id"], "name": m["name"], "type": (types.get(m.get("model_type_id")) or m.get("model_type") or None), "preview_image_path": _to_data_url(m.get("preview_image_path")), "file_count": m.get("file_count", 0)} for m in models]

@app.get("/api/tags")
def get_tags():
    tags = db.get_tags_with_category_name(only_active=False)
    return [{"id": t["id"], "name": t["name"], "category_name": t.get("category_name") or None, "file_count": t.get("file_count", 0), "preview_image_path": _tag_preview_url(t)} for t in tags]


# 预览图二进制签名 → MIME。库里存的是 main.py 裁好的 JPEG，但历史数据可能是 PNG/GIF，
# 甚至是很久以前存的"文件路径"，所以按内容判类型，不写死 image/jpeg。
_PREVIEW_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),
)


def _decode_preview_payload(raw):
    """把 preview_image_path 的两种历史形态（base64 文本 / 文件路径）解成 (bytes, mime)。"""
    text = str(raw or "").strip()
    if not text:
        return None, None
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    # 去掉换行/空格：有些历史数据是 encodebytes 那种折行 base64，validate=True 会直接判非法
    text = "".join(text.split())
    data = None
    candidate = _resolve_db_file_path(text)
    if candidate and os.path.isfile(candidate):
        try:
            with open(candidate, "rb") as handle:
                data = handle.read()
        except Exception:
            data = None
    if data is None:
        try:
            data = base64.b64decode(text, validate=True)
        except Exception:
            return None, None
    if not data:
        return None, None
    mime = "image/jpeg"
    for signature, kind in _PREVIEW_SIGNATURES:
        if data.startswith(signature):
            mime = kind
            break
    return data, mime


def _tag_preview_url(tag):
    """标签预览图地址（没有预览图返回 None）。

    **不把 base64 塞进 /api/tags**：标签数量会继续长，每个预览图几十 KB，塞进列表接口
    等于每次首屏多下载几 MB（模特接口现在就是 data URL，14 个模特已经 2.5MB）。
    这里返回独立端点地址，浏览器按标签各自缓存；`?v=` 取 updated_at 摘要，换过图 URL 就变。
    """
    tag_id = (tag or {}).get("id")
    if not tag_id or not (tag or {}).get("preview_image_path"):
        return None
    version = str((tag or {}).get("updated_at") or "")
    version = hashlib.md5(version.encode("utf-8")).hexdigest()[:10] if version else "0"
    return f"/api/tags/{tag_id}/preview?v={version}"


@app.get("/api/tags/{tag_id}/preview")
def get_tag_preview(tag_id: str):
    """标签预览图原图字节；没有预览图返回 404（前端 <img> 有 onError 兜底）。"""
    tag = db.get_tag(tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="tag not found")
    data, mime = _decode_preview_payload(tag.get("preview_image_path"))
    if not data:
        raise HTTPException(status_code=404, detail="no preview")
    return Response(
        content=data,
        media_type=mime,
        # 地址里带 ?v=updated_at 摘要，所以可以放心长缓存；换图会换 URL
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )

@app.post("/api/tags/recalc")
def recalc_tag_counts():
    """全量重算 tags.file_count（直接关联 ∪ 模特继承去重），纠正增量维护漂移"""
    db.recalc_tag_file_counts()
    return {"ok": True}


class PresetPayload(BaseModel):
    name: str
    sort_order: int
    tags: List[str]

class PresetUpdatePayload(BaseModel):
    name: Optional[str] = None
    sort_order: Optional[int] = None
    tags: Optional[List[str]] = None

class TrueRandomCacheSettingsPayload(BaseModel):
    enabled: bool

def _true_random_cache_settings_response():
    return {
        "enabled": db.get_true_random_cache_enabled(),
        "cached_count": db.count_true_random_cache(),
        "source": "database",
    }

@app.post("/api/presets/{media_type}")
def create_preset(media_type: str, payload: PresetPayload):
    media_type = _normalize_media_type(media_type)
    try:
        preset_id = db.create_preset(
            media_type=media_type,
            name=payload.name,
            sort_order=payload.sort_order,
            tags=payload.tags,
        )
        return {"preset_id": preset_id}
    except Exception as exc:
        _handle_preset_error(exc)

@app.put("/api/presets/{media_type}/{preset_id}")
def update_preset(media_type: str, preset_id: str, payload: PresetUpdatePayload):
    media_type = _normalize_media_type(media_type)
    try:
        return db.update_preset(
            media_type=media_type,
            preset_id=preset_id,
            name=payload.name,
            sort_order=payload.sort_order,
            tags=payload.tags,
        )
    except Exception as exc:
        _handle_preset_error(exc)

@app.delete("/api/presets/{media_type}/{preset_id}")
def delete_preset(media_type: str, preset_id: str):
    media_type = _normalize_media_type(media_type)
    try:
        db.delete_preset(media_type=media_type, preset_id=preset_id)
        return {"ok": True}
    except Exception as exc:
        _handle_preset_error(exc)

@app.get("/api/presets/{media_type}")
def list_presets(media_type: str):
    media_type = _normalize_media_type(media_type)
    try:
        return db.list_presets(media_type)
    except Exception as exc:
        _handle_preset_error(exc)

@app.get("/api/presets/{media_type}/{preset_id}")
def get_preset(media_type: str, preset_id: str):
    media_type = _normalize_media_type(media_type)
    try:
        preset = db.get_preset(media_type=media_type, preset_id=preset_id)
        if not preset:
            raise KeyError('预制不存在')
        return preset
    except Exception as exc:
        _handle_preset_error(exc)

@app.get("/api/model_types")
def get_model_types():
    rows = db.get_all_model_types()
    return [{"id": r["id"], "name": r["name"], "is_active": r.get("is_active", 1), "description": r.get("description") or None} for r in rows]

@app.get("/api/settings/true-random-cache")
def get_true_random_cache_settings():
    return _true_random_cache_settings_response()

@app.put("/api/settings/true-random-cache")
def update_true_random_cache_settings(payload: TrueRandomCacheSettingsPayload):
    enabled = db.set_true_random_cache_enabled(payload.enabled)
    return {
        "ok": True,
        "enabled": enabled,
        "cached_count": db.count_true_random_cache(),
        "source": "database",
    }

@app.post("/api/true-random-cache/clear")
def clear_true_random_cache():
    deleted = db.clear_true_random_cache()
    return {"ok": True, "deleted": deleted, "cached_count": 0}

@app.get("/api/media")
def get_media(
    model_ids: Optional[str] = Query(default=None),
    tag_ids: Optional[str] = Query(default=None),
    exclude_tag_ids: Optional[str] = Query(default=None),
    page: int = 1,
    page_size: int = 30,
    strict: bool = True,
    min_heat: Optional[int] = Query(default=None),
    max_heat: Optional[int] = Query(default=None),
    min_duration_ms: Optional[int] = Query(default=None),
    max_duration_ms: Optional[int] = Query(default=None),
    min_size_bytes: Optional[int] = Query(default=None),
    max_size_bytes: Optional[int] = Query(default=None),
    order: Optional[str] = Query(default=None),
    seed: Optional[int] = Query(default=None),
    name: Optional[str] = Query(default=None),
    edit_mode: bool = False,
    true_random: bool = False,
    cursor: Optional[str] = Query(default=None),
    media_kind: Optional[str] = Query(default=None),
):
    try:
        mset = [s for s in (model_ids or '').split(',') if s]
        tset = [s for s in (tag_ids or '').split(',') if s]
        exset = [s for s in (exclude_tag_ids or '').split(',') if s]
        kind = _normalize_media_kind(media_kind)
        effective_order = order or 'recent'
        cache_enabled = db.get_true_random_cache_enabled()
        use_true_random_cache = bool(edit_mode and true_random and effective_order == 'random' and cache_enabled)
        # 随机模式首屏（无任何筛选、非编辑模式）进程内缓存：刷新页面直接命中
        random_page1_seed = None
        if (effective_order == 'random' and page == 1 and not edit_mode
                and not use_true_random_cache and seed
                and not mset and not tset and not exset
                and not name and min_heat is None and max_heat is None
                and min_duration_ms is None and max_duration_ms is None
                and min_size_bytes is None and max_size_bytes is None
                and kind is None):
            cached_payload = _RANDOM_PAGE1_CACHE.get(seed)
            if cached_payload is not None:
                _RANDOM_PAGE1_CACHE.move_to_end(seed)
                return cached_payload
            random_page1_seed = seed
        blacklist_cache_key = None
        if use_true_random_cache:
            blacklist_cache_key = _build_true_random_cache_key(
                model_ids=mset,
                tag_ids=tset,
                exclude_tag_ids=exset,
                strict=strict,
                min_heat=min_heat,
                max_heat=max_heat,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
                min_size_bytes=min_size_bytes,
                max_size_bytes=max_size_bytes,
                name=name,
                media_kind=kind,
            )
        offset = 0 if use_true_random_cache else max((page - 1) * page_size, 0)
        rows = db.query_files_with_filters(
            model_ids=mset or None,
            tag_ids=tset or None,
            exclude_tag_ids=exset or None,
            strict=strict,
            min_heat=min_heat,
            max_heat=max_heat,
            min_duration_ms=min_duration_ms,
            max_duration_ms=max_duration_ms,
            min_size_bytes=min_size_bytes,
            max_size_bytes=max_size_bytes,
            offset=offset,
            limit=page_size,
            order=effective_order,
            seed=seed,
            name=name,
            blacklist_cache_key=blacklist_cache_key,
            cursor=(cursor or None) if effective_order in ('recent', 'recent_asc', 'duration', 'duration_asc', 'heat', 'heat_asc') else None,
            media_kind=kind,
        )
        if use_true_random_cache and rows:
            db.cache_true_random_results(blacklist_cache_key, [row.get('id') for row in rows if row.get('id')])
        file_ids = [f['id'] for f in rows]
        # 卡片/灯箱只需要 id/name/type 等元数据;不读 base64 预览大字段,
        # 既加快查询也避免把 1MB+ 的预览塞进每页 /api/media 响应。
        file_models_map = db.get_files_models_batch(file_ids, include_preview=False)
        file_tags_map = db.get_files_tags_batch(file_ids, include_preview=False)
        all_model_ids = set()
        for models in file_models_map.values():
            for m in models:
                all_model_ids.add(m['id'])
        model_tags_map = db.get_models_tags_batch(list(all_model_ids), include_preview=False)
        tag_rows = db.get_tags_with_category_name(only_active=False, with_file_count=False, include_preview=False)
        tag_meta = { r['id']: {
            'name': r['name'],
            'category_id': r.get('category_id'),
            'category_name': r.get('category_name') or None,
            'tag_order': r.get('sort_order') or 0,
        } for r in tag_rows }
        categories = db.get_all_tag_categories()
        cat_order = { c['id']: c.get('sort_order') or 0 for c in categories }
        types = { t['id']: t['name'] for t in db.get_all_model_types() }
        def sort_key(tid: str):
            info = tag_meta.get(tid)
            if not info:
                return (0, '', 0, '')
            return (cat_order.get(info['category_id']) or 0, info['category_name'] or '', info['tag_order'] or 0, info['name'] or '')
        slice_items = []
        for f in rows:
            file_id = f['id']
            models = file_models_map.get(file_id, [])
            file_tags = file_tags_map.get(file_id, [])
            model_tags = []
            for m in models:
                model_tags.extend(model_tags_map.get(m['id'], []))
            seen: set[str] = set()
            merged_ids = []
            for t in (file_tags + model_tags):
                tid = t.get('id')
                if not tid or tid in seen:
                    continue
                seen.add(tid)
                merged_ids.append(tid)
            merged_ids.sort(key=sort_key)
            merged_tags = [{ 'id': tid, 'name': (tag_meta.get(tid) or {}).get('name') or '', 'category_name': (tag_meta.get(tid) or {}).get('category_name') or None } for tid in merged_ids]
            slice_items.append({ 'file': f, 'models': models, 'tags': merged_tags })
        def to_url(p: Optional[str]) -> Optional[str]:
            return _to_static_url(p)
        result = []
        for info in slice_items:
            f = info["file"]
            sz = f.get("file_size")
            if not sz:
                try:
                    p = f.get("file_path")
                    if p:
                        # DB 里的相对路径统一按 DATA_ROOT 解析,绝对路径原样使用
                        p = resolve_abs(p, data_root=DATA_ROOT)
                        sz = _get_cached_file_size(p)
                except Exception:
                    sz = None
            ft = (f.get("file_type") or "").lower()
            fk = (f.get("media_kind") or "").lower()
            thumb = f.get("thumbnail_path")
            if (fk == MEDIA_KIND_AUDIO or ft in ("mp3", "m4a")) and not thumb:
                svg = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="100%" height="100%" fill="#eef6ff"/><text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="#2563eb" font-size="72">♫</text></svg>'
                try:
                    thumb = "data:image/svg+xml," + urllib.parse.quote(svg)
                except Exception:
                    thumb = None
            elif fk == MEDIA_KIND_VIDEO and not thumb:
                svg = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="100%" height="100%" fill="#101014"/><polygon points="250,135 400,180 250,225" fill="#b89a67"/></svg>'
                try:
                    thumb = "data:image/svg+xml," + urllib.parse.quote(svg)
                except Exception:
                    thumb = None
            # 库内没有封面时前端会改用 /api/thumb 现生成，那条 URL 是 immutable 长缓存，
            # 必须带上源文件 mtime 当版本号，否则覆盖同名文件后浏览器永远拿旧图。
            # 只在真的会走 /api/thumb 时才算，避免给有封面的视频白付一次 stat。
            cover_version = None
            if not thumb:
                try:
                    sp = f.get("file_path")
                    if sp:
                        abs_sp = resolve_abs(sp, data_root=DATA_ROOT)
                        if not sz:
                            sz = _get_cached_file_size(abs_sp)
                        cover_version = _thumb_version(abs_sp)
                except Exception:
                    cover_version = None
            result.append({
                "id": f["id"],
                "title": f.get("original_file_name") or f.get("file_name") or f.get("id"),
                "file_path": to_url(f.get("file_path")),
                "file_type": f.get("file_type") or "unknown",
                "media_kind": f.get("media_kind") or MEDIA_KIND_UNKNOWN,
                "thumbnail_path": to_url(thumb if thumb else f.get("thumbnail_path")),
                "cover_version": cover_version,
                "file_size": sz,
                "image_width": f.get("image_width"),
                "image_height": f.get("image_height"),
                "video_width": f.get("video_width"),
                "video_height": f.get("video_height"),
                "duration_ms": f.get("duration_ms"),
                "heat_value": f.get("heat_value"),
                "models": [{"id": m["id"], "name": m["name"], "type": (types.get(m.get("model_type_id")) or m.get("model_type") or None), "preview_image_path": m.get("preview_image_path") or None} for m in info.get("models", [])],
                "tags": [{"id": t.get("id"), "name": t.get("name"), "category_name": t.get("category_name")} for t in info.get("tags", [])],
                "created_at": f.get("created_at"),
            })
        has_more = len(rows) == page_size
        payload = {
            "items": result,
            "hasMore": has_more,
            "true_random_cache": {
                "enabled": cache_enabled,
                "active": use_true_random_cache,
                "cached_count": db.count_true_random_cache(),
            },
        }
        if random_page1_seed is not None:
            _RANDOM_PAGE1_CACHE[random_page1_seed] = payload
            _RANDOM_PAGE1_CACHE.move_to_end(random_page1_seed)
            while len(_RANDOM_PAGE1_CACHE) > _RANDOM_PAGE1_CACHE_MAX:
                _RANDOM_PAGE1_CACHE.popitem(last=False)
        return payload
    except Exception as e:
        logger.exception("get_media error")
        raise HTTPException(status_code=500, detail="internal error")

# 直接按绝对路径返回本地文件（用于 DATA_ROOT 在其他盘符时）
def _guess_content_type(p: str) -> str:
    ext = os.path.splitext(p)[1].lower()
    if ext == ".mp4": return "video/mp4"
    if ext == ".webm": return "video/webm"
    if ext == ".mkv": return "video/x-matroska"
    if ext == ".avi": return "video/x-msvideo"
    if ext == ".mov": return "video/quicktime"
    if ext == ".m4v": return "video/x-m4v"
    if ext in (".ts", ".m2ts"): return "video/mp2t"
    if ext == ".wmv": return "video/x-ms-wmv"
    if ext in (".mpeg", ".mpg"): return "video/mpeg"
    if ext == ".3gp": return "video/3gpp"
    if ext == ".mp3": return "audio/mpeg"
    if ext == ".m4a": return "audio/mp4"
    if ext in (".jpg", ".jpeg"): return "image/jpeg"
    if ext == ".png": return "image/png"
    if ext == ".gif": return "image/gif"
    if ext == ".webp": return "image/webp"
    return "application/octet-stream"

def _decode_b64_path(path: str) -> str:
    try:
        pad = (4 - (len(path) % 4)) % 4
        padded = path + ("=" * pad)
        return base64.urlsafe_b64decode(padded).decode('utf-8')
    except Exception:
        raise HTTPException(status_code=400, detail="invalid path")

def _validate_file_path(p: str) -> str:
    p = os.path.normpath(os.path.abspath(p))
    if not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="file not found")
    data_root_norm = os.path.normpath(os.path.abspath(DATA_ROOT))
    if not p.startswith(data_root_norm + os.sep) and p != data_root_norm:
        raise HTTPException(status_code=403, detail="access denied")
    return p

def _open_in_system(p: str, raw_path: str) -> bool:
    if os.name == "nt":
        try:
            r = ctypes.windll.shell32.ShellExecuteW(None, "open", p, None, os.path.dirname(p), 1)
            if r and r > 32:
                return True
        except Exception:
            pass
        try:
            u = "http://127.0.0.1:4397/open?path=" + urllib.parse.quote(raw_path)
            # open_helper 要求 Origin 存在且为本机来源（缺失时拒绝），内部调用需显式携带
            req = urllib.request.Request(u, method="POST", headers={"Origin": "http://127.0.0.1:4397"})
            urllib.request.urlopen(req, timeout=1)
            return True
        except Exception:
            pass
        try:
            os.startfile(p)  # type: ignore
            return True
        except Exception:
            pass
        # 注意：不要用 cmd /c start 或 powershell -Command —— 文件名含 & 或 " 时可注入命令
        try:
            subprocess.Popen(["rundll32.exe", "url.dll,FileProtocolHandler", p])
            return True
        except Exception:
            pass
        try:
            subprocess.Popen(["explorer.exe", p])
            return True
        except Exception:
            return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", p])
        return True
    subprocess.Popen(["xdg-open", p])
    return True

def _bulk_apply_tags(file_ids: List[str], tag_ids: List[str], op):
    updated = 0
    skipped = 0
    errors = 0
    for fid in (file_ids or []):
        for tid in (tag_ids or []):
            try:
                ok = op(fid, tid)
                if ok:
                    updated += 1
                else:
                    skipped += 1
            except Exception:
                errors += 1
    return {"ok": True, "updated": updated, "skipped": skipped, "errors": errors}

def _bulk_update_heat(file_ids: List[str], delta: int):
    updated = 0
    skipped = 0
    errors = 0
    seen_file_ids = list(dict.fromkeys([str(fid) for fid in (file_ids or []) if str(fid).strip()]))
    for fid in seen_file_ids:
        try:
            row = db.get_file_by_id(fid)
            if not row:
                skipped += 1
                continue
            db.increment_file_heat(fid, delta=delta)
            updated += 1
        except Exception:
            errors += 1
    return {"ok": True, "updated": updated, "skipped": skipped, "errors": errors}

def _resolve_db_file_path(file_path):
    """DB 相对路径解析（data/ 前缀 → DATA_ROOT 绝对，含逃逸检查），对齐公共实现。"""
    return resolve_abs(file_path, DATA_ROOT)


def _bulk_blacklist(file_ids: List[str]):
    """批量加入黑名单：移动到 DATA_ROOT/bad + 删除数据库记录。

    文件缺失时仍删记录（记录已无意义）；move 失败时不删记录。
    路径不做 DATA_ROOT 限制：库内文件分布多盘（与客户端 add_to_blacklist 行为一致），
    相对路径（data/good/...）按 DATA_ROOT 解析。
    """
    updated = 0
    skipped = 0
    errors = 0
    root = os.path.abspath(DATA_ROOT)
    seen_file_ids = list(dict.fromkeys([str(fid) for fid in (file_ids or []) if str(fid).strip()]))
    for fid in seen_file_ids:
        try:
            row = db.get_file_by_id(fid)
            if not row:
                skipped += 1
                continue
            file_path = row.get('file_path') or ''
            if not file_path:
                skipped += 1
                continue
            ap = _resolve_db_file_path(file_path)
            if ap is None:
                errors += 1
                continue
            ap = os.path.abspath(ap)
            if os.path.isfile(ap):
                bad_folder = os.path.join(root, "bad")
                # 已在黑名单文件夹时跳过移动（与客户端 add_to_blacklist 一致）
                if os.path.dirname(ap) != bad_folder:
                    os.makedirs(bad_folder, exist_ok=True)
                    # 优先用原始文件名（便于辨认），缺失时回退当前文件名
                    orig = (row.get('original_file_name') or '').strip()
                    target_name = os.path.basename(orig) if orig else os.path.basename(ap)
                    target = os.path.join(bad_folder, target_name)
                    if os.path.exists(target):
                        name, ext = os.path.splitext(target_name)
                        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                        target = os.path.join(bad_folder, f"{name}_{timestamp}{ext}")
                    shutil.move(ap, target)
            db.delete_file(fid)
            updated += 1
        except Exception:
            errors += 1
    return {"ok": True, "updated": updated, "skipped": skipped, "errors": errors}


def _resolve_model_subfolder(model_id, media_kind=None, ext_l=''):
    """与桌面端保存一致的目录规则：data/good/<模特ID>/<3位序号>/。

    实现在 backend/services/library_layout.py —— 与 main.py 的
    _resolve_good_subfolder 共用同一份，别再在这里内联一份。
    """
    return resolve_good_subfolder(
        DATA_ROOT, model_id, media_kind=media_kind, ext_l=ext_l,
        image_extensions=IMAGE_EXTENSIONS,
        video_extensions=VIDEO_EXTENSIONS,
        audio_extensions=AUDIO_EXTENSIONS,
    )


def _unique_destination(folder, filename, timestamp=None):
    """目标同名时追加时间戳，避免覆盖已有文件。"""
    target = os.path.join(folder, filename)
    if not os.path.exists(target):
        return target
    name, ext = os.path.splitext(filename)
    ts = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = os.path.join(folder, f"{name}_{ts}{ext}")
    n = 1
    while os.path.exists(candidate):
        n += 1
        candidate = os.path.join(folder, f"{name}_{ts}_{n}{ext}")
    return candidate


def _move_file_to_model_folder(row, new_model_id):
    """把单个文件移动到新模特文件夹，返回 (新绝对路径, 是否移动, 新缩略图绝对路径或None, 错误信息)。"""
    src = _resolve_db_file_path(row.get('file_path') or '')
    if not src:
        return None, False, None, 'invalid'
    src = os.path.abspath(src)
    if not os.path.isfile(src):
        return None, False, None, 'missing'

    media_kind = row.get('media_kind') or None
    ext_l = os.path.splitext(src)[1].lower()
    target_folder = _resolve_model_subfolder(new_model_id, media_kind=media_kind, ext_l=ext_l)
    filename = os.path.basename(src) or (row.get('file_name') or '')
    if not filename:
        return None, False, None, 'invalid'
    dest = os.path.join(target_folder, filename)
    if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dest)):
        # 已经在目标模特文件夹中，只需更新关联
        return dest, False, None, None
    if os.path.exists(dest):
        dest = _unique_destination(target_folder, filename)

    shutil.move(src, dest)

    # 同步移动同目录下的缩略图（视频首帧等），保持新路径可访问
    new_thumb = None
    thumb_src = row.get('thumbnail_path')
    if thumb_src:
        thumb_abs = _resolve_db_file_path(thumb_src)
        if thumb_abs and os.path.isfile(thumb_abs):
            thumb_abs = os.path.abspath(thumb_abs)
            thumb_name = os.path.basename(thumb_abs)
            thumb_dest = os.path.join(target_folder, thumb_name)
            if os.path.normcase(thumb_abs) != os.path.normcase(thumb_dest):
                if os.path.exists(thumb_dest):
                    thumb_dest = _unique_destination(target_folder, thumb_name)
                shutil.move(thumb_abs, thumb_dest)
                new_thumb = thumb_dest
            else:
                new_thumb = thumb_dest
    return dest, True, new_thumb, None


def _bulk_change_model(file_ids, new_model_id, old_model_id=None, move_files=True):
    """批量更换文件模特：更新 file_models，并把文件移动到新模特文件夹。

    new_model_ids 支持单个 id 或 id 列表；物理文件统一移动到第一个新模特文件夹。
    """
    if isinstance(new_model_id, str):
        new_model_ids = [new_model_id]
    elif isinstance(new_model_id, (list, tuple)):
        new_model_ids = list(new_model_id)
    else:
        new_model_ids = [new_model_id] if new_model_id else []
    new_model_ids = list(dict.fromkeys([str(m) for m in (new_model_ids or []) if str(m).strip()]))
    if not new_model_ids:
        raise HTTPException(status_code=400, detail="new model id required")
    for mid in new_model_ids:
        if not db.get_model(mid):
            raise HTTPException(status_code=404, detail="new model not found")
    if old_model_id and not db.get_model(old_model_id):
        raise HTTPException(status_code=404, detail="old model not found")
    new_model_id = new_model_ids[0]

    updated = 0
    skipped = 0
    errors = 0
    moved = 0

    seen_file_ids = list(dict.fromkeys([str(fid) for fid in (file_ids or []) if str(fid).strip()]))
    for fid in seen_file_ids:
        try:
            row = db.get_file_by_id(fid)
            if not row:
                skipped += 1
                continue
            current_models = []
            if old_model_id:
                current_models = db.get_file_models(fid)
                if not any(m['id'] == old_model_id for m in current_models):
                    skipped += 1
                    continue

            new_path = None
            new_thumb = None
            moved_this = False
            if move_files:
                new_path, moved_this, new_thumb, err = _move_file_to_model_folder(row, new_model_id)
                if err:
                    if err != 'missing':
                        # 路径异常/非法时保留原记录，避免数据库与磁盘不一致
                        errors += 1
                        continue
                    # 文件不存在时仍更新模特信息；只是无法完成物理移动
                else:
                    db.update_file(fid, file_path=to_rel(new_path, DATA_ROOT), file_name=os.path.basename(new_path))
                    if new_thumb:
                        db.update_file_thumbnail(fid, to_rel(new_thumb, DATA_ROOT))
            elif row.get('file_path'):
                new_path = row['file_path']

            if old_model_id:
                # 只把指定旧模特换成新模特，保留文件的其他模特关联
                final_model_ids = [m['id'] for m in current_models if m['id'] != old_model_id]
                for mid in new_model_ids:
                    if mid not in final_model_ids:
                        final_model_ids.append(mid)
            else:
                final_model_ids = list(new_model_ids)
            db.set_file_models(fid, final_model_ids)
            updated += 1
            if moved_this:
                moved += 1
        except Exception:
            errors += 1

    return {"ok": True, "updated": updated, "skipped": skipped, "errors": errors, "moved": moved, "moved_files": moved}

_RANGE_CHUNK_SIZE = 1024 * 1024  # 1MB 分块流式，避免大文件整读进内存

_THUMB_MAX_PIXELS = 480  # 缩略图长边（px），卡片显示足够，原图加载的瓶颈即在于此
_THUMB_QUALITY = 80

# 默认「随机」首屏缓存：seed 按天变化（App 端 seed=YYYYMMDD），无筛选时首页结果一天内稳定。
# RANDOM() 全表排序约 0.6s，是每次刷新"鱼骨等待"的主要来源；进程内缓存命中后 ≈0.1s。
_RANDOM_PAGE1_CACHE: "OrderedDict[int, dict]" = OrderedDict()
_RANDOM_PAGE1_CACHE_MAX = 3  # 只保留最近 3 个 seed（3 天）

def _needs_exif_transpose(src) -> bool:
    """只读 EXIF 判断是否真的需要转置。

    ImageOps.exif_transpose() 会先 load() 整张全尺寸图、再 copy() 一份，即使
    Orientation 缺失（返回的是拷贝，不是原对象）。一张 3040x5404 的 PNG 解码后
    约 63MB，这一复制就翻成 126MB 峰值。库里绝大多数图没有 Orientation 标签，
    所以先问一句再决定要不要付这个代价。
    """
    try:
        return src.getexif().get(0x0112, 1) not in (None, 1)
    except Exception:
        # 读不到 EXIF 的格式（或损坏的 EXIF）当作"不需要转置"，
        # 与 exif_transpose 自身"无标签即原样返回"的行为一致，且不会因此抛错。
        return False


def _thumb_needs_rebuild(src_path: str, out_path: str) -> bool:
    """缩略图比源文件旧（或缺失）→ 需要重新生成。

    缓存 key 只是路径的 sha1，不含 mtime，所以源文件被原地覆盖时旧图会永远留下。
    这里不比 key 而比时间戳：缩略图总是读完源文件之后才写的，所以生成时刻
    thumb_mtime > src_mtime 恒成立；一旦源文件变新，就说明它被替换过。
    """
    try:
        return os.path.getmtime(src_path) > os.path.getmtime(out_path)
    except OSError:
        return True


def _ensure_thumbnail(p: str, out_path: str) -> None:
    """为媒体文件生成缩略图（图片 resize / 视频首帧），临时文件 + 原子替换写入。"""
    ext = os.path.splitext(p)[1].lower()
    tmp_path = out_path + ".tmp"
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff"):
        from PIL import Image, ImageOps
        with Image.open(p) as src:
            # draft 只对 JPEG 生效（走 libjpeg 的 DCT 缩放），PNG/GIF/WebP 是 no-op。
            # 请求边长就写目标边长：draft 只会挑「解出来两个维度都 ≥ 请求值」的档位，
            # 所以后面的 thumbnail() 永远是缩小、不会把图放大。
            # 别改成 2 倍（如 960）——那会强制少降一档，反而更慢：
            # 实测 7952x5492 的 JPEG，(480,480) 0.171s / PSNR 51.4dB，
            # (960,960) 0.192s / PSNR 54.4dB，(1440,1440) 0.226s。两者都远超
            # "无可感知差异"的 40dB，所以取更快的那个。
            src.draft("RGB", (_THUMB_MAX_PIXELS, _THUMB_MAX_PIXELS))
            if _needs_exif_transpose(src):
                img = ImageOps.exif_transpose(src)
                if img is src:
                    img = src.copy()
            else:
                # 直接在 src 上 thumbnail（原地缩放），省掉整张全尺寸拷贝
                img = src
            img.thumbnail((_THUMB_MAX_PIXELS, _THUMB_MAX_PIXELS), Image.Resampling.LANCZOS)
            # 透明图合成到深色底，避免 convert("RGB") 后 alpha 变黑
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
                bg.alpha_composite(img)
                img = bg
            img.convert("RGB").save(tmp_path, "JPEG", quality=_THUMB_QUALITY)
    elif ext in (".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".wmv", ".mpeg", ".mpg", ".3gp"):
        import cv2
        cap = cv2.VideoCapture(p)
        try:
            ok, frame = cap.read()
        finally:
            cap.release()
        if not ok or frame is None:
            raise ValueError("video has no readable frame")
        h, w = frame.shape[:2]
        if max(w, h) > _THUMB_MAX_PIXELS:
            scale = _THUMB_MAX_PIXELS / max(w, h)
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        cv2.imwrite(tmp_path, frame, [cv2.IMWRITE_JPEG_QUALITY, _THUMB_QUALITY])
    else:
        raise ValueError("unsupported media type for thumbnail")
    os.replace(tmp_path, out_path)
    # 把缩略图的 mtime 钉到不低于源文件：源文件时间戳在未来时（相机时钟错、
    # 备份还原、带时间戳的压缩包）_thumb_needs_rebuild 会永远为真，退化成每次
    # 请求都重建一次。正常文件不受影响 —— 刚写完的 out_path 本来就比源文件新。
    try:
        src_mtime = os.path.getmtime(p)
        if os.path.getmtime(out_path) < src_mtime:
            os.utime(out_path, (src_mtime, src_mtime))
    except OSError:
        pass

@app.get("/api/thumb")
def get_thumb(path: str, request: Request):
    """按需生成并缓存缩略图（图片 resize / 视频首帧）。

    图片卡片此前直接加载几 MB 的原图，且 19 万+ 文件几乎都没有缩略图，
    首屏 60 张并发拉原图导致加载慢。此端点按路径哈希生成 480px 缩略图并
    落盘（DATA_ROOT/.thumbs），浏览器端 immutable 长缓存：生成一次，之后秒开。
    生成失败（音频 / 损坏文件）返回 404，前端自动回退原图。

    "immutable 一年"之所以安全，靠的是前端 URL 上带 cover_version（源文件 mtime）：
    源文件被原地覆盖 → mtime 变 → URL 变 → 浏览器重新取图 → 这里发现缩略图比源文件旧
    并重建。少了任何一半，覆盖同名文件后都会一直看到旧图。
    """
    p = _validate_file_path(_decode_b64_path(path))
    key = hashlib.sha1(os.path.normcase(os.path.abspath(p)).encode("utf-8")).hexdigest()
    thumb_dir = os.path.join(DATA_ROOT, ".thumbs")
    os.makedirs(thumb_dir, exist_ok=True)
    out_path = os.path.join(thumb_dir, key + ".jpg")
    if _thumb_needs_rebuild(p, out_path):
        try:
            _ensure_thumbnail(p, out_path)
        except Exception:
            # 重建失败但旧图还在时继续用它——源文件临时读不了不该让卡片变空白
            if not os.path.isfile(out_path):
                raise HTTPException(status_code=404, detail="thumbnail not available")
    return FileResponse(
        out_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )

def _file_range_iter(f, start, end, chunk=_RANGE_CHUNK_SIZE):
    try:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            data = f.read(min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data
    finally:
        f.close()

@app.get("/api/file")
def get_file(path: str, request: Request):
    p = _validate_file_path(_decode_b64_path(path))
    ct = _guess_content_type(p)
    rng = request.headers.get("range") or request.headers.get("Range")
    if rng:
        try:
            unit, _, rng_spec = rng.partition("=")
            if unit.strip().lower() != "bytes":
                raise ValueError("unsupported range unit")
            start_s, _, end_s = rng_spec.partition("-")
            file_size = os.path.getsize(p)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else (file_size - 1)
            start = max(0, start)
            end = min(file_size - 1, end)
            if start > end:
                start, end = 0, file_size - 1
            length = end - start + 1
            headers = {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Type": ct,
                "Cache-Control": "public, max-age=3600",
            }
            f = open(p, "rb")
            return StreamingResponse(
                _file_range_iter(f, start, end),
                status_code=206,
                headers=headers,
                media_type=ct,
            )
        except Exception:
            return FileResponse(p, media_type=ct, headers={"Cache-Control": "public, max-age=3600"})
    return FileResponse(p, media_type=ct, headers={"Cache-Control": "public, max-age=3600"})

@app.head("/api/file")
def head_file(path: str):
    p = _validate_file_path(_decode_b64_path(path))
    ct = _guess_content_type(p)
    file_size = os.path.getsize(p)
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(file_size),
        "Content-Type": ct,
        "Cache-Control": "public, max-age=3600",
    }
    return Response(status_code=200, headers=headers, media_type=ct)

@app.get("/api/media/{file_id}/position")
def get_file_position(
    file_id: str,
    model_ids: Optional[str] = Query(default=None),
    tag_ids: Optional[str] = Query(default=None),
    exclude_tag_ids: Optional[str] = Query(default=None),
    strict: bool = True,
    min_heat: Optional[int] = Query(default=None),
    max_heat: Optional[int] = Query(default=None),
    min_duration_ms: Optional[int] = Query(default=None),
    max_duration_ms: Optional[int] = Query(default=None),
    min_size_bytes: Optional[int] = Query(default=None),
    max_size_bytes: Optional[int] = Query(default=None),
    order: Optional[str] = Query(default=None),
    name: Optional[str] = Query(default=None),
    page_size: int = 30,
    media_kind: Optional[str] = Query(default=None),
):
    """返回文件在给定筛选+排序下的页码和排位"""
    try:
        effective_order = order or 'recent'
        kind = _normalize_media_kind(media_kind)
        if page_size < 1:
            raise HTTPException(status_code=400, detail="page_size 必须 >= 1")
        mset = [s for s in (model_ids or '').split(',') if s]
        tset = [s for s in (tag_ids or '').split(',') if s]
        exset = [s for s in (exclude_tag_ids or '').split(',') if s]
        rank = db.get_file_rank(
            file_id=file_id,
            model_ids=mset or None,
            tag_ids=tset or None,
            exclude_tag_ids=exset or None,
            strict=strict,
            min_heat=min_heat,
            max_heat=max_heat,
            min_duration_ms=min_duration_ms,
            max_duration_ms=max_duration_ms,
            min_size_bytes=min_size_bytes,
            max_size_bytes=max_size_bytes,
            name=name,
            order=effective_order,
            media_kind=kind,
        )
        if rank is None:
            raise HTTPException(status_code=404, detail="文件不在当前筛选结果中")
        page = rank // page_size + 1
        return {"rank": rank, "page": page, "page_size": page_size}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/media/{file_id}/like")
def like_media(file_id: str):
    row = db.get_file_by_id(file_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    try:
        new_heat = db.increment_file_heat(file_id, delta=1)
        return {"ok": True, "heat_value": new_heat}
    except Exception:
        raise HTTPException(status_code=500, detail="like failed")

@app.post("/api/media/{file_id}/dislike")
def dislike_media(file_id: str):
    row = db.get_file_by_id(file_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    try:
        new_heat = db.increment_file_heat(file_id, delta=-1)
        return {"ok": True, "heat_value": new_heat}
    except Exception:
        raise HTTPException(status_code=500, detail="dislike failed")

@app.post("/api/open")
def open_file(path: str):
    p = _validate_file_path(_decode_b64_path(path))
    try:
        if not _open_in_system(p, path):
            raise Exception("open failed")
    except Exception:
        raise HTTPException(status_code=500, detail="open failed")
    return {"ok": True}



# SPA 入口 HTML 禁止强缓存：否则重建后浏览器可能继续引用旧的 assets 哈希，
# 表现为「改了代码但页面没变化」（浏览器启发式缓存不会主动回源）。
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _serve_index(index_path: str) -> FileResponse:
    return FileResponse(index_path, headers=_NO_CACHE_HEADERS)


# 前端构建产物托管（简化部署：一个进程同时服务前端与后端）
FRONTEND_DIST = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend", "dist"))
if os.path.isdir(FRONTEND_DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(FRONTEND_DIST, "assets"), html=False), name="assets")

    def _resolve_frontend_dist_file(rel_path: str) -> Optional[str]:
        normalized = (rel_path or "").strip("/\\")
        if not normalized:
            return None
        candidate = os.path.abspath(os.path.join(FRONTEND_DIST, normalized))
        try:
            common = os.path.commonpath([FRONTEND_DIST, candidate])
        except ValueError:
            return None
        if common != FRONTEND_DIST:
            return None
        if os.path.isfile(candidate):
            return candidate
        return None

    @app.get("/")
    def serve_root():
        try:
            rotate = (os.environ.get('CW_PASSWORD_ROTATE', '1').strip() != '0')
            static_code = os.environ.get('CW_PASSWORD_STATIC')
            if rotate and not (static_code and static_code.strip()):
                db.rotate_access_password()
        except Exception:
            pass
        index_path = os.path.join(FRONTEND_DIST, "index.html")
        return _serve_index(index_path)

    # SPA 路由回退定义放在 /api 路由之后，避免截获 /api/* 请求
    
@app.get("/api/password/validate")
def password_validate(code: str, response: Response):
    try:
        ok = db.validate_access_password(code)
        if ok:
            # 登录成功后下发 cookie，浏览器对同源 /api 请求（含 <img>/<video>）自动携带
            response.set_cookie(
                "cw_access_code", code,
                httponly=True, samesite="lax", path="/", max_age=86400,
            )
        return {"ok": bool(ok)}
    except Exception:
        return {"ok": False}
    
@app.get("/api/password/current")
def password_current():
    try:
        code = db.get_current_access_password()
        return {"code": code or ""}
    except Exception:
        return {"code": ""}

class BulkTagOp(BaseModel):
    file_ids: List[str]
    tag_ids: List[str]

class BulkHeatOp(BaseModel):
    file_ids: List[str]
    delta: int


class BulkMediaKindOp(BaseModel):
    file_ids: List[str]
    media_kind: str

@app.post("/api/files/bulk/add_tags")
def bulk_add_tags(payload: BulkTagOp):
    return _bulk_apply_tags(payload.file_ids, payload.tag_ids, db.add_file_tag)

@app.post("/api/files/bulk/remove_tags")
def bulk_remove_tags(payload: BulkTagOp):
    return _bulk_apply_tags(payload.file_ids, payload.tag_ids, db.remove_file_tag)

@app.post("/api/files/bulk/heat")
def bulk_update_heat(payload: BulkHeatOp):
    delta = 1 if payload.delta >= 0 else -1
    return _bulk_update_heat(payload.file_ids, delta)


@app.post("/api/files/bulk/media-kind")
def bulk_set_media_kind(payload: BulkMediaKindOp):
    media_kind = _normalize_assignable_media_kind(payload.media_kind)
    updated = db.update_files_media_kind(payload.file_ids, media_kind)
    return {"ok": True, "updated": updated, "media_kind": media_kind}

class BulkBlacklistOp(BaseModel):
    file_ids: List[str]

@app.post("/api/files/bulk/blacklist")
def bulk_blacklist(payload: BulkBlacklistOp):
    return _bulk_blacklist(payload.file_ids)


class BulkChangeModelOp(BaseModel):
    file_ids: List[str]
    new_model_id: Optional[str] = None
    model_id: Optional[str] = None
    model_ids: Optional[List[str]] = None
    old_model_id: Optional[str] = None
    move_files: bool = True


@app.post("/api/files/bulk/models")
@app.post("/api/files/bulk/model")
@app.post("/api/files/bulk/change_model")
@app.post("/api/files/bulk/set_models")
@app.post("/api/files/bulk/assign_models")
def bulk_change_model(payload: BulkChangeModelOp):
    # 兼容多种调用写法：new_model_id / model_id / model_ids[0]，前端默认传 new_model_id
    new_model_id = payload.new_model_id or payload.model_id
    if not new_model_id and payload.model_ids:
        new_model_id = payload.model_ids[0]
    if not new_model_id:
        raise HTTPException(status_code=400, detail="new model id required")
    new_model_ids = payload.model_ids or ([new_model_id] if new_model_id else [])
    return _bulk_change_model(
        payload.file_ids,
        new_model_ids,
        old_model_id=payload.old_model_id,
        move_files=payload.move_files,
    )
if os.path.isdir(FRONTEND_DIST):
    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            from fastapi import HTTPException
            raise HTTPException(status_code=404)
        file_path = _resolve_frontend_dist_file(full_path)
        if file_path:
            return FileResponse(file_path)
        index_path = os.path.join(FRONTEND_DIST, "index.html")
        return _serve_index(index_path)
