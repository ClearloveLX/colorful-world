#!/usr/bin/env python3
"""一次性数据运维：把「模特=豆包即梦 且带标签 提前枪」的文件改挂到模特 提前枪-AI。

与人物那批的区别（用户明确要求）：
  **只换模特并搬文件，完全不改任何标签**。
  「AI」标记靠模特 提前枪-AI 上挂的标签继承提供（已写入 model_tags），文件自身的 file_tags 一行都不动。
可重入：每轮从库里重算"仍然符合条件的文件"，中断后重跑自动跳过已完成。
"""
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
DOU = 'cd2af5f5025b43e3bb5715dec8e35139'            # 模特 豆包即梦
TARGET = '9a1a623aab5c40e89614af8bee89e838'        # 模特 提前枪-AI
TQ_TAG = '5ee9445bccda4a85b875427731fda133'        # 标签 风格/提前枪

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


def remaining():
    return db('''select f.id, f.file_path, f.thumbnail_path, f.media_kind
                 from file_tags ft join files f on f.id=ft.file_id
                 where ft.tag_id=?
                   and exists(select 1 from file_models fm where fm.file_id=f.id and fm.model_id=?)''',
              (TQ_TAG, DOU))


def counts():
    q = lambda s, *a: db(s, a)[0][0]
    return {'豆包即梦': q('select count(*) from file_models where model_id=?', DOU),
            '提前枪-AI': q('select count(*) from file_models where model_id=?', TARGET),
            '标签提前枪(直接)': q('select count(*) from file_tags where tag_id=?', TQ_TAG),
            'AI标签file_count': q('select file_count from tags where id=?', '810f95916bc845ba9856997c6b94e6eb')}


def main():
    login()
    log('BEFORE', counts())
    rows = remaining()
    log(f'待处理 {len(rows)} 个')
    jl = open(os.path.join(LOGDIR, 'tiqianqiang_ai.jsonl'), 'a', encoding='utf-8')
    done = 0
    t_all = time.time()
    for i in range(0, len(rows), CHUNK):
        chunk = rows[i:i + CHUNK]
        ids = [r['id'] for r in chunk]
        jl.write(json.dumps({'phase': 'plan', 'time': time.strftime('%F %T'),
                             'files': [{'id': r['id'], 'old_path': r['file_path'],
                                        'old_thumb': r['thumbnail_path'],
                                        'media_kind': r['media_kind']} for r in chunk]},
                            ensure_ascii=False) + '\n')
        jl.flush()
        t0 = time.time()
        r = post('/api/files/bulk/change_model',
                 {'file_ids': ids, 'new_model_id': TARGET, 'model_ids': [TARGET],
                  'old_model_id': DOU, 'move_files': True})
        done += len(ids)
        jl.write(json.dumps({'phase': 'done', 'n': len(ids), 'move': r}, ensure_ascii=False) + '\n')
        jl.flush()
        log(f'  {done}/{len(rows)}  move={r.get("moved")}/err={r.get("errors")} '
            f'({time.time()-t0:.0f}s, 已用 {(time.time()-t_all)/60:.0f} 分)')
        if not r.get('moved') and not r.get('updated'):
            log('  !! 本块无变化，停止以免死循环'); break
    jl.close()
    log(f'完成，共 {done} 个，用时 {(time.time()-t_all)/60:.1f} 分钟')
    log('AFTER', counts())


if __name__ == '__main__':
    sys.exit(main())
