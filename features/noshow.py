"""預約未到（No-show）：後台標記未到，當月累計達設定次數自動停用會員。

後台「文字內容編輯 → 預約未到自動停用」設定：
  noshow_auto_suspend      1＝開啟自動停用（預設開啟）
  noshow_limit_per_month   當月第幾次未到就停用（預設 2，依預約日期所在月份計算）
  noshow_suspend_days      停用天數（預設 60；0＝永久，需手動解除）

標記未到：預約狀態改為 no_show、扣回這筆預約發放的點數（優惠券不退還）、釋出時段。
取消未到標記：狀態改回「已確認」並補回點數；自動停用不會自動解除，需在會員管理手動解除。
"""
import app as A
from .common import setting, setting_on
from .limits import _identity_filter
from .suspend import until_date


def _int(key, default):
    try:
        return max(0, int(float(setting(key, str(default)))))
    except (TypeError, ValueError):
        return default


def find_member(b):
    M = A.Member
    for col, val in ((M.phone, b.customer_phone), (M.email, b.customer_email), (M.line_user_id, b.line_user_id)):
        if val:
            m = M.query.filter(col == val).first()
            if m:
                return m
    return None


def _points_adjust(b, sign, desc):
    """sign=-1 扣回該筆預約發放的點數；sign=+1 補回（取消未到標記）。"""
    PT = A.PointTransaction
    earned = PT.query.filter_by(booking_id=b.id, type='earn').all()
    total = sum(t.points or 0 for t in earned)
    if total <= 0:
        return
    adjusted = sum(t.points or 0 for t in PT.query.filter_by(booking_id=b.id, type='adjust').all())
    # 已扣回過（例如先前取消）就不重複扣；補回時只補到扣掉的部分
    if sign < 0 and adjusted <= -total:
        return
    if sign > 0 and adjusted >= 0:
        return
    m = A.Member.query.get(earned[0].member_id)
    if not m:
        return
    pts = total * sign
    m.points = max(0, (m.points or 0) + pts)
    A.db.session.add(PT(member_id=m.id, type='adjust', points=pts, amount=b.total_price or 0,
                        description=f'{desc} #{b.booking_number}', booking_id=b.id))


def month_count(b, member):
    who = _identity_filter(member, b.customer_phone or '', b.customer_email or '', b.line_user_id or '')
    if who is None:
        return 0
    return A.Booking.query.filter(who, A.Booking.status == 'no_show',
                                  A.Booking.date.like((b.date or '')[:7] + '-%')).count()


def _auto_suspend(b, member, n):
    limit = _int('noshow_limit_per_month', 2)
    if not setting_on('noshow_auto_suspend', '1') or not limit or n < limit or not member:
        return None
    if member.is_blocked and not member.block_until:   # 已永久停用
        return None
    days = _int('noshow_suspend_days', 60)
    new_until = until_date(days)
    if member.is_blocked and member.block_until and new_until and member.block_until >= new_until:
        return None   # 已停用更久，不縮短
    mon = int(b.date[5:7])
    member.is_blocked = True
    member.block_until = new_until
    member.block_reason = (f'{mon} 月第 {n} 次預約未到（{b.date} {b.booking_number or ""}）')[:200]
    A.db.session.commit()
    span = f'至 {new_until} 止' if new_until else '直到客服解除'
    try:
        if member.email:
            A.send_email(member.email, '【會員通知】預約權限暫停',
                         f'<p>您好 {member.name}，</p><p>您於 {mon} 月已有 {n} 次預約未到，'
                         f'依預約規定暫停預約權限，{span}。</p><p>如有疑問請聯繫客服。</p>')
        if member.line_user_id:
            A.push_line(member.line_user_id, [{'type': 'text', 'text':
                        f'您於 {mon} 月已有 {n} 次預約未到，依預約規定暫停預約權限，{span}。如有疑問請聯繫客服。'}])
    except Exception as e:
        print(f'[noshow] 通知失敗：{e}')
    return {'until': new_until, 'reason': member.block_reason}


@A.app.route('/admin/api/bookings/<int:bid>/no_show', methods=['POST'])
def admin_mark_no_show(bid):
    err = A.check_admin()
    if err:
        return err
    b = A.Booking.query.get_or_404(bid)
    if b.status not in ('pending', 'confirmed'):
        return A.jsonify({'error': '只有待審核或已確認的預約可以標記未到'}), 400
    b.status = 'no_show'
    _points_adjust(b, -1, '預約未到扣回')
    A.db.session.commit()
    member = find_member(b)
    n = month_count(b, member)
    suspended = _auto_suspend(b, member, n)
    return A.jsonify({'success': True, 'count': n, 'member': member.name if member else '',
                      'suspended': suspended})


@A.app.route('/admin/api/bookings/<int:bid>/undo_no_show', methods=['POST'])
def admin_undo_no_show(bid):
    err = A.check_admin()
    if err:
        return err
    b = A.Booking.query.get_or_404(bid)
    if b.status != 'no_show':
        return A.jsonify({'error': '此預約不是未到狀態'}), 400
    b.status = 'confirmed'
    _points_adjust(b, 1, '取消未到標記補回')
    A.db.session.commit()
    m = find_member(b)
    return A.jsonify({'success': True, 'member_blocked': bool(m and m.is_blocked)})
