#!/usr/bin/env python3
"""把「带某个标签、且在某个来源模特下」的文件改挂到目标模特（物理搬文件，标签一律不动）。

用法:
    python3 tools/move_tag_files_to_model.py <标签名> <目标模特名> [--from 来源模特名]

默认来源模特 = 豆包即梦。可重入：每轮从库里重算"仍符合条件的文件"，中断后重跑自动跳过已完成。
"""
import argparse
import http.cookiejar
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DB = 'data/image_classifier.db'
BASE = 'http://127.0.0.1:4396'
LOGDIR = 'output/model_split_logs'
CHUNK = 1000
DEFAULT_FROM = '豆包即梦'

os.makedirs(LOGDIR, exist_ok=True)
_cj = http.cookiejar.CookieJar()
_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_cj))


def log(*a):
    print(time.strftime('[%H:%M:%S]'), *a, flush=True)


def login():
    code = json.loads(_op.open(BASE + '/api/password/current', timeout=30).read())['code']
    _op.open(BASE + '/api/password/validate?code=' + urllib.parse.quote(code), timeout=30).read()


def post(path, payload, tries=4):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(),
                                         headers={'Content-Type': 'application/json'}, method='POST')
            with _op.open(req, timeout=3600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 401:
                log('  401 -> 重新登录'); login(); continue
            log(f'  HTTP {e.code}，重试'); time.sleep(5)
        except Exception as e:
            last = e
            log(f'  {type(e).__name__}: {e}，重试'); time.sleep(10)
    raise RuntimeError(f'请求失败 {path}: {last}')


def db(sql, args=()):
    c = sqlite3.connect(f'file:{DB}?mode=ro', uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('tag'); ap.add_argument('model')
    ap.add_argument('--from', dest='src', default=DEFAULT_FROM)
    a = ap.parse_args()
    t = db('select id from tags where name=?', (a.tag,))
    src = db('select id from models where name=?', (a.src,))
    dst = db('select id from models where name=?', (a.model,))
    if not t: sys.exit(f'找不到标签: {a.tag}')
    if not src: sys.exit(f'找不到来源模特: {a.src}')
    if not dst: sys.exit(f'找不到目标模特: {a.model}')
    tag_id, src_id, dst_id = t[0]['id'], src[0]['id'], dst[0]['id']
    cnt = lambda s, *x: db(s, x)[0][0]
    log(f'标签「{a.tag}」-> 模特「{a.model}」（来源 {a.src}）')
    log('BEFORE  来源=%d  目标=%d  标签直接关联=%d' % (
        cnt('select count(*) from file_models where model_id=?', src_id),
        cnt('select count(*) from file_models where model_id=?', dst_id),
        cnt('select count(*) from file_tags where tag_id=?', tag_id)))
    q = '''select f.id, f.file_path, f.thumbnail_path, f.media_kind
           from file_tags ft join files f on f.id=ft.file_id
           where ft.tag_id=? and exists(select 1 from file_models fm where fm.file_id=f.id and fm.model_id=?)'''
    jl = open(os.path.join(LOGDIR, f'move_{a.tag}_to_{a.model}.jsonl'), 'a', encoding='utf-8')
    login()
    total = 0
    t0 = time.time()
    while True:
        rows = db(q, (tag_id, src_id))
        if not rows:
            break
        log(f'剩余 {len(rows)}')
        chunk = rows[:CHUNK]
        ids = [r['id'] for r in chunk]
        jl.write(json.dumps({'phase': 'plan', 'at': time.strftime('%F %T'),
                             'files': [{'id': r['id'], 'old_path': r['file_path'],
                                        'old_thumb': r['thumbnail_path'],
                                        'media_kind': r['media_kind']} for r in chunk]},
                            ensure_ascii=False) + '\n')
        jl.flush()
        ts = time.time()
        r = post('/api/files/bulk/change_model', {'file_ids': ids, 'new_model_id': dst_id,
                                                  'model_ids': [dst_id], 'old_model_id': src_id,
                                                  'move_files': True})
        jl.write(json.dumps({'phase': 'done', 'n': len(ids), 'move': r}, ensure_ascii=False) + '\n')
        jl.flush()
        total += len(ids)
        log(f'  {total}  move={r.get("moved")}/err={r.get("errors")} ({time.time()-ts:.0f}s, '
            f'已用 {(time.time()-t0)/60:.0f} 分)')
        if not r.get('moved') and not r.get('updated'):
            log('  !! 本块无变化，停止以免死循环'); break
    jl.close()
    log(f'完成，共 {total} 个，用时 {(time.time()-t0)/60:.1f} 分钟')
    log('AFTER   来源=%d  目标=%d  标签直接关联=%d（应不变）' % (
        cnt('select count(*) from file_models where model_id=?', src_id),
        cnt('select count(*) from file_models where model_id=?', dst_id),
        cnt('select count(*) from file_tags where tag_id=?', tag_id)))


if __name__ == '__main__':
    sys.exit(main())
