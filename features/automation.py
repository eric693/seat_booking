"""自動化：預約建立後處理（自動確認／待付款）、使用前一天提醒、逾時未付款自動取消。

排程由系統 cron 呼叫本機內部 API（需 X-Cron-Token），見 scripts/cron.sh。
"""
from datetime import timedelta

from flask import jsonify, request

import app as A
from .common import check_cron_token, setting, setting_on, site_url, tw_now

db = A.db


# ── 預約建立後 ─────────────────────────────────────────────
def after_booking_created(booking):
    """所有管道（網站、LINE）建立預約後呼叫。
    - 線上付款開啟：標記待付款、回傳付款連結（付款完成才發確認通知）
    - 否則若自動確認開啟：直接確認並發點數
    回傳 {'payment_url': str|None, 'payment_deadline': str|None}
    """
    from . import payments
    try:
        if payments.online_payment_enabled() and (booking.total_price or 0) > 0:
            return payments.start_payment(booking)
        if setting_on('auto_confirm') and booking.status == 'pending':
            booking.status = 'confirmed'
            db.session.commit()
            A._award_booking_points(booking)
    except Exception as e:
        db.session.rollback()
        print(f'[after_booking_created] {e}')
    return {'payment_url': None, 'payment_deadline': None}


def confirm_and_notify(booking, reason=''):
    """把預約設為已確認並通知客人與管理員（付款完成時使用）。"""
    if booking.status == 'pending':
        booking.status = 'confirmed'
        db.session.commit()
    A._award_booking_points(booking)
    try:
        if booking.line_user_id:
            A.push_line(booking.line_user_id, [A.flex_booking_confirm(booking)])
        for aid in A.admin_line_ids():
            A.push_line(aid, [A.flex_admin_notify(booking)])
        if booking.customer_email:
            room = booking.room.name if booking.room else '空間'
            A.send_email(booking.customer_email, f'【預約確認】{room} – {booking.date}', A._booking_email_html(booking))
        A.send_sms(booking.customer_phone, A._booking_sms_body(booking))
    except Exception as e:
        print(f'[confirm_and_notify] {e}')


# ── 使用前一天提醒 ─────────────────────────────────────────
def _reminder_text(b):
    room = b.room.name if b.room else '空間'
    tpl = setting('reminder_text',
                  '【預約提醒】您明天（{date}）有一筆預約：\n{room}｜{time}\n預約編號：{number}\n如需取消請提前告知，期待您的光臨！')
    return (tpl.replace('{date}', b.date).replace('{room}', room).replace('{time}', A._fmt_segments(b))
               .replace('{number}', b.booking_number or '').replace('{name}', b.customer_name or ''))


def send_due_reminders():
    """寄出「明天」的預約提醒（每筆只寄一次）。回傳寄出筆數。"""
    if not setting_on('reminder_enabled', '1'):
        return 0
    tomorrow = (tw_now() + timedelta(days=1)).strftime('%Y-%m-%d')
    rows = A.Booking.query.filter(A.Booking.date == tomorrow,
                                  A.Booking.status.in_(['pending', 'confirmed']),
                                  A.Booking.reminder_sent_at.is_(None)).all()
    sent = 0
    for b in rows:
        if getattr(b, 'payment_status', '') == 'unpaid':
            continue  # 尚未付款的不提醒（會自動取消）
        text = _reminder_text(b)
        ok = False
        try:
            if b.line_user_id:
                A.push_line(b.line_user_id, [{'type': 'text', 'text': text}])
                ok = True
            if b.customer_email:
                html = '<div style="font-family:sans-serif;font-size:15px;line-height:1.8;">' + \
                       text.replace('\n', '<br>') + f'<br><br><a href="{site_url()}">{site_url()}</a></div>'
                ok = A.send_email(b.customer_email, f'【預約提醒】明天 {b.date} 的預約', html) or ok
        except Exception as e:
            print(f'[reminder] {b.booking_number}: {e}')
        b.reminder_sent_at = tw_now()
        db.session.commit()
        sent += 1 if ok else 0
    return sent


# ── 逾時未付款自動取消 ─────────────────────────────────────
def expire_unpaid():
    from . import payments
    if not payments.online_payment_enabled():
        return 0
    limit = int(setting('payment_timeout_minutes', '30') or 30)
    cutoff = tw_now() - timedelta(minutes=limit)
    rows = A.Booking.query.filter(A.Booking.payment_status == 'unpaid', A.Booking.status == 'pending',
                                  A.Booking.created_at < cutoff).all()
    for b in rows:
        b.status = 'cancelled'
        b.payment_status = 'expired'
        try:
            A._restore_booking_benefits(b)   # 退回優惠券、扣回點數（與一般取消相同）
        except Exception as e:
            print(f'[expire_unpaid restore] {e}')
        db.session.commit()
        try:
            if b.line_user_id:
                A.push_line(b.line_user_id, [{'type': 'text', 'text': f'您的預約 {b.booking_number} 因未在 {limit} 分鐘內完成付款，已自動取消。如仍需使用請重新預約。'}])
        except Exception:
            pass
    return len(rows)


# ── 排程內部 API ───────────────────────────────────────────
@A.app.route('/internal/cron/<task>', methods=['POST'])
def internal_cron(task):
    if not check_cron_token(request):
        return jsonify({'error': 'forbidden'}), 403
    if task == 'reminders':
        return jsonify({'task': task, 'sent': send_due_reminders()})
    if task == 'expire-unpaid':
        return jsonify({'task': task, 'cancelled': expire_unpaid()})
    if task == 'member-daily':   # 每天一次：點數到期、會籍、生日禮、抽獎
        from . import benefits
        return jsonify({'task': task, **benefits.run_daily()})
    return jsonify({'error': 'unknown task'}), 404
