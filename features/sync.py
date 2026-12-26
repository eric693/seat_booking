"""即時同步：回傳各類資料的「版本」（內容雜湊），前端每幾秒比對，有變才重新載入。

直接對資料表內容計算，所以不論資料從網站、LINE、排程或後台改動，都偵測得到。
只回傳加密後的短雜湊，不含任何資料內容。
"""
import hashlib
import hmac
import threading
import time

from flask import jsonify, session

import app as A

_TTL = 1.0            # 秒；同一瞬間大量查詢時共用結果
_cache, _lock = {}, threading.Lock()


def _digest(text):
    return hmac.new((A.app.secret_key or 'x').encode(), text.encode(), hashlib.sha256).hexdigest()[:16]


def _table_sig(table, where='', params=None):
    """整張表（或符合條件的列）的內容雜湊；table／where 只會是程式內的固定字串。"""
    if A.db.engine.dialect.name == 'postgresql':
        sql = f'SELECT count(*), coalesce(sum(hashtextextended(t::text, 0)::numeric), 0) FROM {table} t {where}'
        return str(tuple(A.db.session.execute(A.db.text(sql), params or {}).one()))
    rows = A.db.session.execute(A.db.text(f'SELECT * FROM {table} t {where}'), params or {}).all()
    return hashlib.sha256(repr(sorted(map(repr, rows))).encode()).hexdigest()


def sig(*tables):
    now, out = time.monotonic(), []
    for t in tables:
        hit = _cache.get(t)
        if not hit or now - hit[0] > _TTL:
            hit = (now, _table_sig(t))
            with _lock:
                _cache[t] = hit
        out.append(hit[1])
    return _digest('|'.join(out))


ADMIN_TOPICS = {
    'bookings': ('bookings',), 'rooms': ('rooms',), 'blocked': ('blocked_slots',), 'members': ('members',),
    'points': ('point_transactions',), 'coupons': ('coupons', 'member_coupons'), 'chat': ('chat_sessions', 'chat_messages'),
    'lineusers': ('line_users',), 'lineqa': ('line_qa',), 'redemption': ('redemption_items', 'redemption_records'),
    'accounts': ('admin_users',), 'logs': ('admin_login_logs', 'admin_audit_logs', 'email_logs'), 'settings': ('site_content',),
}


@A.app.route('/admin/api/sync')
def admin_sync():
    err = A.check_admin()
    if err:
        return err
    return jsonify({k: sig(*t) for k, t in ADMIN_TOPICS.items()})


@A.app.route('/api/sync')
def public_sync():
    out = {'slots': sig('bookings', 'blocked_slots', 'rooms', 'site_content'), 'rooms': sig('rooms'), 'settings': sig('site_content')}
    m = A.Member.query.get(session['member_id']) if session.get('member_id') else None
    if m:
        mine = [_table_sig('members', 'WHERE t.id = :id', {'id': m.id})]
        mine += [_table_sig(t, 'WHERE t.member_id = :id', {'id': m.id}) for t in ('member_coupons', 'point_transactions', 'redemption_records')]
        mine.append(_table_sig('bookings', 'WHERE t.customer_phone = :p OR t.customer_email = :e OR t.line_user_id = :l',
                               {'p': m.phone or '\x01', 'e': m.email or '\x01', 'l': m.line_user_id or '\x01'}))
        out['me'] = _digest('|'.join(mine))
    return jsonify(out)
