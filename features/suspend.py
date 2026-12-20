"""會員停用期限：後台「會員管理 → 停用」可填停用天數，到期自動恢復（0＝永久，需手動解除）。

members.block_until：停用到哪一天（含當天，YYYY-MM-DD）；空白＝永久停用。
每隔幾分鐘在請求前檢查一次，把已過期的停用自動解除，因此其他地方只要看 is_blocked 即可。
"""
import time
from datetime import timedelta

import app as A
from .common import tw_now

_last_sweep = [0.0]


def until_date(days):
    """停用 N 天（含今天）的最後一天；N<=0 回傳空字串（永久）。"""
    try:
        days = int(days or 0)
    except (TypeError, ValueError):
        days = 0
    if days <= 0:
        return ''
    return (tw_now().date() + timedelta(days=days - 1)).strftime('%Y-%m-%d')


def block_msg(m, prefix='此帳號已被停用'):
    msg = prefix
    if getattr(m, 'block_until', ''):
        msg += f'（至 {m.block_until} 止）'
    if m.block_reason:
        msg += f'。原因：{m.block_reason}'
    return msg


def lift_expired():
    today = tw_now().strftime('%Y-%m-%d')
    q = A.Member.query.filter(A.Member.is_blocked == True, A.Member.block_until != '',  # noqa: E712
                              A.Member.block_until.isnot(None), A.Member.block_until < today)
    n = 0
    for m in q.all():
        m.is_blocked, m.block_reason, m.block_until = False, '', ''
        n += 1
    if n:
        A.db.session.commit()
    return n


@A.app.before_request
def _auto_lift_suspensions():
    now = time.time()
    if now - _last_sweep[0] < 300:
        return
    _last_sweep[0] = now
    try:
        lift_expired()
    except Exception as e:
        A.db.session.rollback()
        print(f'[suspend] 自動解除停用失敗：{e}')
