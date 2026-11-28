"""後台操作紀錄：記錄每一次後台的新增／修改／刪除（誰、何時、做了什麼）。"""
import json
import re

from flask import g, jsonify, request, session

import app as A
from .common import tw_now

db = A.db


class AdminAuditLog(db.Model):
    __tablename__ = 'admin_audit_logs'
    id         = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=tw_now, index=True)
    username   = db.Column(db.String(50), default='')
    method     = db.Column(db.String(10), default='')
    path       = db.Column(db.String(200), default='')
    action     = db.Column(db.String(100), default='')
    detail     = db.Column(db.Text, default='')
    status     = db.Column(db.Integer, default=0)
    ip_address = db.Column(db.String(50), default='')

    def to_dict(self):
        return {'id': self.id, 'created_at': self.created_at.strftime('%Y-%m-%d %H:%M:%S') if self.created_at else '',
                'username': self.username, 'method': self.method, 'path': self.path, 'action': self.action,
                'detail': self.detail, 'status': self.status, 'ip_address': self.ip_address}


# 路徑 → 中文動作說明（由上而下比對第一個符合的）
_ACTIONS = [
    (r'^/admin/api/login$', None), (r'^/admin/api/logout$', None),          # 登入登出已有登入紀錄
    (r'^/admin/api/bookings/\d+/confirm$', '確認預約'), (r'^/admin/api/bookings/\d+/complete$', '完成預約'),
    (r'^/admin/api/bookings/\d+/cancel$', '取消預約'), (r'^/admin/api/bookings', '預約'),
    (r'^/admin/api/rooms/\d+/photos', '空間照片'), (r'^/admin/api/rooms', '空間'),
    (r'^/admin/api/site-logo', 'Logo'), (r'^/admin/api/upload-photo', '上傳圖片'),
    (r'^/admin/api/site-content', '網站設定'), (r'^/admin/api/tier-settings', '會員等級設定'),
    (r'^/admin/api/blocked-slots', '封鎖時段'), (r'^/admin/api/members/\d+/points', '調整點數'),
    (r'^/admin/api/members/\d+/(block|unblock)', '停用／解除會員'), (r'^/admin/api/members', '會員'),
    (r'^/admin/api/coupons/\d+/issue', '發放優惠券'), (r'^/admin/api/coupons', '優惠券'),
    (r'^/admin/api/redemption', '點數兌換'), (r'^/admin/api/points', '點數明細'),
    (r'^/admin/api/scan', '掃碼累點'), (r'^/admin/api/chat', '客服對話'),
    (r'^/admin/api/line-qa', 'Q&A'), (r'^/admin/api/line-broadcast', 'LINE 廣播'),
    (r'^/admin/api/line-users', 'LINE 用戶'), (r'^/admin/api/accounts', '員工帳號'),
    (r'^/admin/api/login-logs', '登入紀錄'), (r'^/admin/api/', '其他'),
]
_VERB = {'POST': '新增／執行', 'PUT': '修改', 'PATCH': '修改', 'DELETE': '刪除'}
_SECRET_KEYS = re.compile(r'pass|pwd|secret|token|key', re.I)


def _summarize(payload):
    """摘要請求內容（遮蔽密碼類欄位、截斷長文字）。"""
    if not isinstance(payload, dict):
        return ''
    out = {}
    for k, v in list(payload.items())[:20]:
        if _SECRET_KEYS.search(str(k)):
            out[k] = '***'
        else:
            s = v if isinstance(v, (int, float, bool)) or v is None else str(v)
            out[k] = (s[:80] + '…') if isinstance(s, str) and len(s) > 80 else s
    return json.dumps(out, ensure_ascii=False)[:1000]


@A.app.before_request
def _audit_capture():
    if request.method in _VERB and request.path.startswith('/admin/api/'):
        try:
            g._audit_payload = request.get_json(silent=True) if request.is_json else \
                {k: (v.filename if hasattr(v, 'filename') else v) for k, v in list(request.files.items()) + list(request.form.items())}
        except Exception:
            g._audit_payload = None


@A.app.after_request
def _audit_record(resp):
    try:
        if request.method not in _VERB or not request.path.startswith('/admin/api/'):
            return resp
        label = next((a for p, a in _ACTIONS if re.search(p, request.path)), '其他')
        if label is None or session.get('admin_user_id') is None:
            return resp
        u = A.get_current_admin()
        db.session.add(AdminAuditLog(
            username=(u.username if u else session.get('admin_username', '')) or 'admin',
            method=request.method, path=request.path[:200],
            action=f'{_VERB[request.method]}{label}', detail=_summarize(getattr(g, '_audit_payload', None)),
            status=resp.status_code, ip_address=A.get_client_ip() or ''))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f'[audit] {e}')
    return resp


@A.app.route('/admin/api/audit-logs', methods=['GET'])
def admin_audit_logs():
    err = A.check_admin()
    if err:
        return err
    q = AdminAuditLog.query
    if v := request.args.get('user'):
        q = q.filter(AdminAuditLog.username.ilike(f'%{v}%'))
    if v := request.args.get('q'):
        q = q.filter(AdminAuditLog.action.ilike(f'%{v}%') | AdminAuditLog.detail.ilike(f'%{v}%') | AdminAuditLog.path.ilike(f'%{v}%'))
    if v := request.args.get('method'):
        q = q.filter(AdminAuditLog.method == v)
    if v := request.args.get('from'):
        q = q.filter(AdminAuditLog.created_at >= v)
    if v := request.args.get('to'):
        q = q.filter(AdminAuditLog.created_at < v + ' 23:59:59')
    total = q.count()
    rows = q.order_by(AdminAuditLog.id.desc()).limit(min(int(request.args.get('limit', 300)), 1000)).all()
    return jsonify({'total': total, 'logs': [r.to_dict() for r in rows]})
