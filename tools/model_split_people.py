#!/usr/bin/env python3
"""一次性数据运维：把「神似」分类里与模特同名的人名标签转成模特。

规则（经用户确认）：
  对每个文件：模特 豆包即梦 -> 该人名模特（物理移动文件），标签「人名」-> 标签「AI」。
范围限制：
  1. 只处理 **只带 1 个人名标签** 的文件；带 2 个人名标签的 1,287 个**全部冻结**，不动。
  2. 只处理模特里含 豆包即梦 的文件；不在豆包即梦下的（88 个）不动。
可重入：每人开始前从库里重算"仍然符合条件的文件"，所以中断后重跑会自然跳过已完成的。

用法： .venv/Scripts/python.exe tools/model_split_people.py   或   python3 tools/model_split_people.py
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
DOU = 'cd2af5f5025b43e3bb5715dec8e35139'          # 模特 豆包即梦
AI_TAG = '810f95916bc845ba9856997c6b94e6eb'       # 标签 类型/AI
# 小 -> 大，先跑小的以便尽早发现问题
PEOPLE = ['李知恩', '瓶子', '张元英', '李芳芳', '杨雯静', '小和', '王春莹', '马秀玲', '徐倩倩']

os.makedirs(LOGDIR, exist_ok=True)
_cj = http.cookiejar.CookieJar()
_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_cj))


def log(*a):
    print(time.strftime('[%H:%M:%S]'), *a, flush=True)


def login():
    code = json.loads(_op.open(BASE + '/api/password/current', timeout=30).read())['code']
    _op.open(BASE + '/api/password/validate?code=' + urllib.parse.quote(code), timeout=30).read()
    log('登录成功')


def post(path, payload, tries=4):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                BASE + path, data=json.dumps(payload).encode(),
                headers={'Content-Type': 'application/json'}, method='POST')
            with _op.open(req, timeout=3600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 401:                     # 页面刷新会轮换密码，老的 cookie 就失效了
                log('  401 -> 重新登录')
                login()
                continue
            if e.code == 404:                     # 文件已不在磁盘/模特不存在等，交给后端报的 errors
                return {'ok': False, 'http': 404, 'detail': e.read()[:200].decode('utf-8', 'ignore')}
            log(f'  HTTP {e.code}，{3 - i} 次重试机会')
            time.sleep(5)
        except Exception as e:                    # 连接被拒/超时等
            last = e
            log(f'  {type(e).__name__}: {e}，{3 - i} 次重试机会')
            time.sleep(10)
    raise RuntimeError(f'请求失败 {path}: {last}')


def db_query(sql, args=()):
    c = sqlite3.connect(f'file:{DB}?mode=ro', uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def people_tags():
    cat = db_query("select id from tag_categories where name='神似'")[0]['id']
    rows = db_query('''select t.id tag_id, t.name name, m.id model_id
                       from tags t join models m on m.name=t.name where t.category_id=?''', (cat,))
    return {r['name']: (r['tag_id'], r['model_id']) for r in rows}


def clean_files(tag_id, tids):
    """仍然符合条件：模特含豆包即梦 + 直接带该人名标签 + 只有这 1 个人名标签。"""
    ph = ','.join('?' * len(tids))
    return db_query(f'''
        select f.id, f.file_path, f.thumbnail_path, f.media_kind
        from file_tags ft join files f on f.id = ft.file_id
        where ft.tag_id = ?
          and exists(select 1 from file_models fm where fm.file_id=f.id and fm.model_id=?)
          and (select count(*) from file_tags x where x.file_id=f.id and x.tag_id in ({ph})) = 1
    ''', [tag_id, DOU] + list(tids))


def counts(tag_id, model_id, name=''):
    q = lambda s, *a: db_query(s, a)[0][0]
    return {
        '豆包即梦': q('select count(*) from file_models where model_id=?', DOU),
        f'模特[{name}]': q('select count(*) from file_models where model_id=?', model_id),
        '本人名标签(直接)': q('select count(*) from file_tags where tag_id=?', tag_id),
        'AI标签(直接)': q('select count(*) from file_tags where tag_id=?', AI_TAG),
    }


def main():
    login()
    pt = people_tags()
    tids = [v[0] for v in pt.values()]
    total_done = 0
    t_all = time.time()
    for name in PEOPLE:
        if name not in pt:
            log(f'!! 跳过 {name}：库里找不到同名标签或模特')
            continue
        tag_id, model_id = pt[name]
        rows = clean_files(tag_id, tids)
        log(f'==== {name}: 待处理 {len(rows)} 个（mdl={model_id[:8]} tag={tag_id[:8]}）')
        if not rows:
            continue
        jl = open(os.path.join(LOGDIR, f'people_{name}.jsonl'), 'a', encoding='utf-8')
        done = 0
        for i in range(0, len(rows), CHUNK):
            chunk = rows[i:i + CHUNK]
            ids = [r['id'] for r in chunk]
            jl.write(json.dumps({'phase': 'plan', 'time': time.strftime('%F %T'), 'person': name,
                                 'files': [{'id': r['id'], 'old_path': r['file_path'],
                                            'old_thumb': r['thumbnail_path'],
                                            'media_kind': r['media_kind']} for r in chunk]},
                                ensure_ascii=False) + '\n')
            jl.flush()
            t0 = time.time()
            r1 = post('/api/files/bulk/change_model',
                      {'file_ids': ids, 'new_model_id': model_id, 'model_ids': [model_id],
                       'old_model_id': DOU, 'move_files': True})
            r2 = post('/api/files/bulk/remove_tags', {'file_ids': ids, 'tag_ids': [tag_id]})
            r3 = post('/api/files/bulk/add_tags', {'file_ids': ids, 'tag_ids': [AI_TAG]})
            done += len(ids)
            total_done += len(ids)
            jl.write(json.dumps({'phase': 'done', 'person': name, 'n': len(ids),
                                 'move': r1, 'untag': r2, 'aitag': r3}, ensure_ascii=False) + '\n')
            jl.flush()
            log(f'  {name}: {done}/{len(rows)}  move={r1.get("moved")}/err={r1.get("errors")} '
                f'untag={r2.get("updated")} ai={r3.get("updated")}  ({time.time()-t0:.0f}s, '
                f'总 {total_done} 个, 已用 {(time.time()-t_all)/60:.0f} 分)')
            if not r1.get('moved') and not r1.get('updated'):
                log(f'  !! {name} 本块没有任何变化，停止该人以免死循环')
                break
        jl.close()
        log(f'---- {name} 完成，计数: {counts(tag_id, model_id, name)}')
    log(f'全部完成，共处理 {total_done} 个，用时 {(time.time()-t_all)/60:.1f} 分钟')


if __name__ == '__main__':
    sys.exit(main())
