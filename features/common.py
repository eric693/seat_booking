"""features 共用工具。

app.py 在建立資料表前 `import features`；此時 app 模組已定義好 app／db／models，
各功能模組以 `import app as A` 取得（屬性在呼叫時才讀取，避免循環匯入問題）。
"""
import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

import app as A


def tw_now():
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=8)


def setting(key, default=''):
    try:
        v = A.SiteContent.get(key)
    except Exception:
        v = None
    return default if v in (None, '') else v


def setting_on(key, default='0'):
    return str(setting(key, default)) == '1'


def site_url():
    """對外網址（信件／LINE／付款回傳用）。"""
    return (os.environ.get('SITE_URL') or A.SITE_URL or '').rstrip('/')


def ensure_columns(table, cols):
    """補上舊資料庫缺少的欄位。cols = {欄位: 'SQL 型別與預設'}。回傳這次新增的欄位。"""
    from sqlalchemy import inspect as _sa_inspect
    added = []
    try:
        existing = {c['name'] for c in _sa_inspect(A.db.engine).get_columns(table)}
        with A.db.engine.connect() as conn:
            for col, ddl in cols.items():
                if col not in existing:
                    try:
                        conn.execute(A.db.text(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}'))
                        conn.commit()
                        added.append(col)
                        print(f'[features] 新增 {table}.{col}')
                    except Exception as e:  # 多個程序同時啟動時可能已被加上
                        conn.rollback()
                        print(f'[features] {table}.{col} 略過：{e}')
    except Exception as e:
        print(f'[features] 檢查 {table} 欄位失敗：{e}')
    return added


def cron_token():
    """排程呼叫內部 API 用的 token（由 SECRET_KEY 衍生）。"""
    key = (A.app.secret_key or 'x').encode()
    return hmac.new(key, b'menyuyu-cron', hashlib.sha256).hexdigest()


def write_cron_token_file():
    """把 token 寫到 instance/.cron_token（權限 600），給 cron 腳本讀取。"""
    try:
        p = os.environ.get('CRON_TOKEN_FILE') or os.path.join(os.path.dirname(os.path.abspath(A.__file__)), 'instance', '.cron_token')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tok = cron_token()
        if not os.path.exists(p) or open(p).read().strip() != tok:
            old = os.umask(0o077)
            try:
                with open(p, 'w') as f:
                    f.write(tok + '\n')
            finally:
                os.umask(old)
    except Exception as e:
        print(f'[features] 寫入 cron token 失敗：{e}')


def check_cron_token(req):
    tok = req.headers.get('X-Cron-Token', '')
    return bool(tok) and hmac.compare_digest(tok, cron_token())
