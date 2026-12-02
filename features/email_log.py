"""寄信紀錄：系統寄出的每一封信（收件人、主旨、時間、方式、成功與否）都存進資料庫，後台可查詢。"""
import re
import traceback

from flask import has_request_context, jsonify, request

import app as A
from .common import tw_now

db = A.db


class EmailLog(db.Model):
    __tablename__ = 'email_logs'
    id         = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=tw_now, index=True)
    to_addr    = db.Column(db.String(200), default='', index=True)
    subject    = db.Column(db.String(300), default='')
    category   = db.Column(db.String(40), default='')   # 註冊驗證／預約確認／提醒…
    success    = db.Column(db.Boolean, default=False)
    error      = db.Column(db.String(300), default='')
    source     = db.Column(db.String(200), default='')  # 觸發的網址（例：/api/book）
    ip_address = db.Column(db.String(50), default='')

    def to_dict(self):
        return {'id': self.id, 'created_at': self.created_at.strftime('%Y-%m-%d %H:%M:%S') if self.created_at else '',
                'to_addr': self.to_addr, 'subject': self.subject, 'category': self.category, 'success': self.success,
                'error': self.error, 'source': self.source, 'ip_address': self.ip_address}


_CATS = [('驗證', '帳號驗證'), ('重設', '重設密碼'), ('密碼', '重設密碼'), ('提醒', '預約提醒'), ('取消', '預約取消'),
         ('待審核', '預約通知'), ('確認', '預約確認'), ('預約', '預約通知'), ('停用', '帳號停用'), ('優惠', '優惠券')]


def _category(subject):
    return next((c for k, c in _CATS if k in (subject or '')), '其他')


def _wrap(orig):
    def send_email_logged(to_addr, subject, body_html):
        ok, err = False, ''
        try:
            ok = bool(orig(to_addr, subject, body_html))
            if not ok:
                err = '寄送失敗（未設定寄信服務或對方拒收）'
        except Exception as e:
            err = f'{type(e).__name__}: {e}'[:300]
            print(f'[email] {err}', flush=True)
        try:
            src = request.path[:200] if has_request_context() else '系統排程'
            ip = (A.get_client_ip() or '') if has_request_context() else ''
            db.session.add(EmailLog(to_addr=(to_addr or '')[:200], subject=(subject or '')[:300], category=_category(subject),
                                    success=ok, error=err, source=src, ip_address=ip))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f'[email_log] 紀錄失敗：{e}', flush=True)
        print(f'[email] {"寄出" if ok else "失敗"} → {to_addr}｜{subject}', flush=True)
        return ok
    send_email_logged.__wrapped__ = orig
    return send_email_logged


# app.py 內所有 send_email(...) 都以全域名稱呼叫，替換後即全部記錄
if not getattr(A.send_email, '__wrapped__', None):
    A.send_email = _wrap(A.send_email)


@A.app.route('/admin/api/email-logs', methods=['GET'])
def admin_email_logs():
    err = A.check_admin()
    if err:
        return err
    q = EmailLog.query
    if v := request.args.get('q'):
        q = q.filter(EmailLog.to_addr.ilike(f'%{v}%') | EmailLog.subject.ilike(f'%{v}%'))
    if v := request.args.get('result'):
        q = q.filter(EmailLog.success.is_(v == '1'))
    if v := request.args.get('category'):
        q = q.filter(EmailLog.category == v)
    if v := request.args.get('from'):
        q = q.filter(EmailLog.created_at >= v)
    if v := request.args.get('to'):
        q = q.filter(EmailLog.created_at < v + ' 23:59:59')
    total = q.count()
    rows = q.order_by(EmailLog.id.desc()).limit(min(int(request.args.get('limit', 300)), 1000)).all()
    return jsonify({'total': total, 'logs': [r.to_dict() for r in rows]})
