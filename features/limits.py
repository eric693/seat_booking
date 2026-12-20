"""預約限制（防止單一會員亂訂、把整個月訂完）。後台「文字內容編輯 → 預約限制」設定，0＝不限。

  booking_min_days_ahead   最早可預約：今天起第 N 天（0＝今天可訂；1＝最早隔天）
  booking_max_days_ahead   最晚可預約：今天起 N 天內（0＝不限；1＋最早 1＝只能訂隔天）
  booking_limit_per_month  每位會員每月最多預約幾次（依預約日期所在月份）
  booking_limit_per_day    每位會員同一天最多預約幾次
  booking_limit_active     每位會員同時最多持有幾筆尚未使用的預約

只限制客人自己預約（網站、LINE）；後台代客建立的預約不受限制。
"""
from datetime import datetime, timedelta

from sqlalchemy import or_

import app as A
from .common import setting, tw_now

ACTIVE = ('pending', 'confirmed', 'completed', 'no_show')   # 未到也算預約次數


def _int(key):
    try:
        return max(0, int(float(setting(key, '0') or 0)))
    except (TypeError, ValueError):
        return 0


def limits():
    return {k: _int(k) for k in ('booking_min_days_ahead', 'booking_max_days_ahead', 'booking_limit_per_month',
                                 'booking_limit_per_day', 'booking_limit_active')}


def _identity_filter(member=None, phone='', email='', line_uid=''):
    conds = []
    for col, val in ((A.Booking.customer_phone, phone or (member.phone if member else '')),
                     (A.Booking.customer_email, (email or (member.email if member else '') or '').lower()),
                     (A.Booking.line_user_id, line_uid or (member.line_user_id if member else ''))):
        if val:
            conds.append(col == val)
    if member is not None:
        if member.phone and member.phone != phone:
            conds.append(A.Booking.customer_phone == member.phone)
        if member.email and member.email.lower() != (email or '').lower():
            conds.append(A.Booking.customer_email == member.email)
    return or_(*conds) if conds else None


def check(date_str, member=None, phone='', email='', line_uid=''):
    """回傳錯誤訊息（不可預約）或 None。"""
    L = limits()
    try:
        d = datetime.strptime(date_str, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None
    today = tw_now().date()
    ahead = (d - today).days
    if L['booking_min_days_ahead'] and ahead < L['booking_min_days_ahead']:
        first = today + timedelta(days=L['booking_min_days_ahead'])
        return f'最早只能預約 {first.month}/{first.day} 以後的日期'
    if L['booking_max_days_ahead'] and ahead > L['booking_max_days_ahead']:
        last = today + timedelta(days=L['booking_max_days_ahead'])
        return f'目前只開放預約到 {last.month}/{last.day}'
    if not any(L[k] for k in ('booking_limit_per_month', 'booking_limit_per_day', 'booking_limit_active')):
        return None
    who = _identity_filter(member, phone, email, line_uid)
    if who is None:
        return None
    base = A.Booking.query.filter(who, A.Booking.status.in_(ACTIVE))
    if L['booking_limit_active']:
        n = base.filter(A.Booking.date >= today.strftime('%Y-%m-%d'), A.Booking.status.in_(('pending', 'confirmed'))).count()
        if n >= L['booking_limit_active']:
            return f'每位會員同時最多保留 {L["booking_limit_active"]} 筆尚未使用的預約，您目前已有 {n} 筆，請使用或取消後再預約'
    if L['booking_limit_per_day']:
        n = base.filter(A.Booking.date == date_str).count()
        if n >= L['booking_limit_per_day']:
            return f'每位會員同一天最多預約 {L["booking_limit_per_day"]} 次，{d.month}/{d.day} 已達上限'
    if L['booking_limit_per_month']:
        n = base.filter(A.Booking.date.like(date_str[:7] + '-%')).count()
        if n >= L['booking_limit_per_month']:
            return f'每位會員每月最多預約 {L["booking_limit_per_month"]} 次，{d.month} 月已達上限'
    return None
