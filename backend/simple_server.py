import json
import os
import sys
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, HTTPServer

# 作为 backend/ 下脚本直接运行时用 data.database；作为包被导入时（测试等）用 backend.data.database
try:
    from data.database import Database  # type: ignore
except ModuleNotFoundError:
    from backend.data.database import Database

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
_db_instance = None

def _db():
    """延迟初始化：import 模块不应产生数据库副作用（测试导入即触发建库）"""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database()
    return _db_instance

# 数据库/备份文件（含明文访问码与全部元数据）一律拒绝下发
_BLACKLISTED_SUFFIXES = ('.db', '.sqlite', '.sqlite3', '.db-wal', '.db-shm', '.bak')

def _is_blacklisted(path: str) -> bool:
    return path.lower().endswith(_BLACKLISTED_SUFFIXES)

def to_url(p: str) -> str:
    p = p.replace('\\', '/') 
    if p.startswith('/'):
        p = p[1:]
    return '/api/static/' + p


def filter_media_items(all_items, name_q='', min_heat=None, max_heat=None, min_duration_ms=None, max_duration_ms=None, min_size_bytes=None, max_size_bytes=None, model_ids=None, tag_ids=None):
    """按筛选条件过滤 `get_all_files_with_relations()` 的结果（纯函数，便于单测）。

    ⚠ name_q 只匹配**文件名**，绝不能加回 file_path：
    file_path 形如 `data/good/<模特ID>/001/<UUID>.jpg`，含目录段，
    搜 "001" 会把整个子目录的文件全捞出来（AGENTS.md 记录过：一次误命中 19543 个文件）。
    file_name 是入库时生成的 UUID 哈希名，正常也匹配不到，仅在 original_file_name
    缺失时作为回退 —— 与 backend/data/database.py 的 _build_file_filter_clauses 保持一致。

    ⚠ 时长筛选同样只命中「确实探测到时长的媒体」：否则只填上限时，
    图片/未探测到时长(None)会被 `None <= max` 放行混进来。

    ⚠ 文件大小筛选同理：file_size 为 None（入库时源文件已不在、stat 失败）的媒体
    不参与大小筛选，否则只填上限时会被放行，与主服务的 SQL 结果不一致。
    """
    name_q = (name_q or '').strip().lower()
    mset = set(model_ids or [])
    tset = set(tag_ids or [])
    duration_filter_active = min_duration_ms is not None or max_duration_ms is not None
    size_filter_active = min_size_bytes is not None or max_size_bytes is not None
    filtered = []
    for info in all_items:
        f_info = info.get('file', {})
        heat_val = f_info.get('heat_value') or 0
        if min_heat is not None and heat_val < min_heat:
            continue
        if max_heat is not None and heat_val > max_heat:
            continue
        if duration_filter_active:
            duration_val = f_info.get('duration_ms')
            if duration_val is None:
                continue
            if min_duration_ms is not None and duration_val < min_duration_ms:
                continue
            if max_duration_ms is not None and duration_val > max_duration_ms:
                continue
        if size_filter_active:
            size_val = f_info.get('file_size')
            if size_val is None:
                continue
            if min_size_bytes is not None and size_val < min_size_bytes:
                continue
            if max_size_bytes is not None and size_val > max_size_bytes:
                continue
        if name_q:
            title = (f_info.get('original_file_name') or f_info.get('file_name') or '').lower()
            if name_q not in title:
                continue
        if mset and not any(m['id'] in mset for m in info.get('models', [])):
            continue
        if tset and not any(t['id'] in tset for t in info.get('tags', [])):
            continue
        filtered.append(info)
    return filtered

class Handler(BaseHTTPRequestHandler):
    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET,OPTIONS')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET,OPTIONS')
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == '/api/models':
                models = _db().get_active_models()
                res = [{"id": m["id"], "name": m["name"], "preview_image_path": m.get("preview_image_path") or None} for m in models]
                return self._send_json(res)
            if path == '/api/tags':
                tags = _db().get_tags_with_category_name(only_active=True)
                res = [{"id": t["id"], "name": t["name"], "category_name": t.get("category_name") or None} for t in tags]
                return self._send_json(res)
            if path == '/api/media':
                mset = set((qs.get('model_ids', [''])[0]).split(',')) - {''}
                tset = set((qs.get('tag_ids', [''])[0]).split(',')) - {''}
                page = int(qs.get('page', ['1'])[0])
                page_size = int(qs.get('page_size', ['30'])[0])
                name_q = (qs.get('name', [''])[0]).strip().lower()
                min_heat_str = qs.get('min_heat', [''])[0]
                max_heat_str = qs.get('max_heat', [''])[0]
                min_heat = int(min_heat_str) if min_heat_str else None
                max_heat = int(max_heat_str) if max_heat_str else None
                min_duration_str = qs.get('min_duration_ms', [''])[0]
                max_duration_str = qs.get('max_duration_ms', [''])[0]
                min_duration_ms = int(min_duration_str) if min_duration_str else None
                max_duration_ms = int(max_duration_str) if max_duration_str else None
                min_size_str = qs.get('min_size_bytes', [''])[0]
                max_size_str = qs.get('max_size_bytes', [''])[0]
                min_size_bytes = int(min_size_str) if min_size_str else None
                max_size_bytes = int(max_size_str) if max_size_str else None
                all_items = _db().get_all_files_with_relations()
                filtered = filter_media_items(
                    all_items,
                    name_q=name_q,
                    min_heat=min_heat,
                    max_heat=max_heat,
                    min_duration_ms=min_duration_ms,
                    max_duration_ms=max_duration_ms,
                    min_size_bytes=min_size_bytes,
                    max_size_bytes=max_size_bytes,
                    model_ids=mset,
                    tag_ids=tset,
                )
                start = max((page - 1) * page_size, 0)
                end = start + page_size
                slice_items = filtered[start:end]
                result = []
                for info in slice_items:
                    f = info['file']
                    result.append({
                        'id': f['id'],
                        'title': f.get('original_file_name') or f.get('file_name') or f.get('id'),
                        'file_path': to_url(f.get('file_path', '')),
                        'file_type': f.get('file_type') or 'unknown',
                        'file_size': f.get('file_size'),
                        'thumbnail_path': to_url(f.get('thumbnail_path', '')) if f.get('thumbnail_path') else None,
                        'image_width': f.get('image_width'),
                        'image_height': f.get('image_height'),
                        'video_width': f.get('video_width'),
                        'video_height': f.get('video_height'),
                        'duration_ms': f.get('duration_ms'),
                        'models': [{'id': m['id'], 'name': m['name'], 'preview_image_path': m.get('preview_image_path') or None} for m in info.get('models', [])],
                        'tags': [{'id': t['id'], 'name': t['name']} for t in info.get('tags', [])],
                        'created_at': f.get('created_at'),
                    })
                has_more = end < len(filtered)
                return self._send_json({'items': result, 'hasMore': has_more})
            if path.startswith('/api/static/'):
                rel = path[len('/api/static/'):]
                fs_path = os.path.normpath(os.path.abspath(os.path.join(ROOT, rel)))
                # 路径遍历防护：解析后的路径必须仍在 ROOT 内
                try:
                    if os.path.commonpath([ROOT, fs_path]) != ROOT:
                        self.send_error(403)
                        return
                except ValueError:
                    self.send_error(403)
                    return
                if not os.path.exists(fs_path) or not os.path.isfile(fs_path):
                    self.send_error(404)
                    return
                # 黑名单：数据库/备份文件（含明文访问码与全部元数据）一律拒绝下发
                if _is_blacklisted(fs_path):
                    self.send_error(403)
                    return
                # 简单文件传输
                ctype = 'application/octet-stream'
                if fs_path.lower().endswith(('.jpg','.jpeg')):
                    ctype = 'image/jpeg'
                elif fs_path.lower().endswith('.png'):
                    ctype = 'image/png'
                elif fs_path.lower().endswith('.gif'):
                    ctype = 'image/gif'
                elif fs_path.lower().endswith(('.mp4','.webm','.mkv','.mov','.avi','.mpeg','.mpg','.m4v')):
                    ctype = 'video/mp4'
                with open(fs_path, 'rb') as f:
                    data = f.read()
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(404)
        except Exception as e:
            self._send_json({'error': str(e)}, code=500)

def main():
    port = 3000
    # 仅绑定本机回环：该服务器无鉴权（无访问码），绑定 0.0.0.0 会暴露给局域网
    server = HTTPServer(('127.0.0.1', port), Handler)
    print(f"Simple API server listening on http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()

if __name__ == '__main__':
    main()
