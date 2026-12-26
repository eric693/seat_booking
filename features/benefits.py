"""會員權益：把條款頁寫的優惠真的做到（網站、LINE、排程共用同一套計算）。

  訂單折扣   週一／三／五滿額折扣、VIP 鼎極卡（兩者取較優惠的一個），再疊加一張優惠券
  會籍       綠卡／黑卡有年限，到期依期間消費續卡或降級；白卡連續多年無消費則會籍終止
  點數       取得後 N 個月到期，先到期的先扣
  禮券       入會禮、生日禮（線上券＋綠／黑卡門市券）
  抽獎       白卡生日當月有消費 → 次月自動抽出升等綠卡

會籍每次由消費紀錄重新推算，不另存等級，所以取消預約、修改金額都會自動反映。
數值都在後台「會員等級設定」。每日排程 member-daily 可重複執行，不會重複發放。
"""
import json
import random
from datetime import date, datetime, timedelta

from flask import jsonify, request, session
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

import app as A
from .common import site_url, tw_now

db = A.db


class MemberBenefit(db.Model):
    """已發放的權益（同一會員、同一種類、同一期只會有一筆）。"""
    __tablename__ = 'member_benefits'
    __table_args__ = (db.UniqueConstraint('member_id', 'kind', 'period', name='uq_member_benefit'),)
    id         = db.Column(db.Integer, primary_key=True)
    member_id  = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=False)
    kind       = db.Column(db.String(20), nullable=False)   # join | bday | lottery_green | white_end
    period     = db.Column(db.String(10), nullable=False, default='')
    created_at = db.Column(db.DateTime, default=tw_now)


class BdayDraw(db.Model):
    """每月一次的生日升等抽獎結果。"""
    __tablename__ = 'bday_draws'
    id         = db.Column(db.Integer, primary_key=True)
    period     = db.Column(db.String(7), unique=True, nullable=False)   # YYYY-MM
    entrants   = db.Column(db.Integer, default=0)
    winners    = db.Column(db.Text, default='[]')                        # [{id, name}]
    created_at = db.Column(db.DateTime, default=tw_now)


# ── 小工具 ─────────────────────────────────────────────────
def _f(ts, key, default=0.0):
    try:
        return float(ts.get(key) or default)
    except (TypeError, ValueError):
        return float(default)


def _add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    last = (date(y + (m == 11), (m + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return d.replace(year=y, month=m + 1, day=min(d.day, last))


def zhe(pct):
    """90 → 9折、85 → 85折"""
    pct = int(pct)
    return f'{pct // 10 if pct % 10 == 0 else pct}折'


def _parse_date(s):
    try:
        return datetime.strptime((s or '')[:10], '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


# ── 會籍 ───────────────────────────────────────────────────
def _identity(m):
    c = []
    if m.phone: c.append(A.Booking.customer_phone == m.phone)
    if m.email: c.append(A.Booking.customer_email == m.email)
    return or_(*c) if c else None


def _spend_events(m):
    """[(日期, 金額)]：已確認／已完成的預約（以下單日計）＋掃碼登記的消費。"""
    out = []
    who = _identity(m)
    if who is not None:
        for created, d, amt in db.session.query(A.Booking.created_at, A.Booking.date, A.Booking.total_price).filter(
                who, A.Booking.status.in_(['confirmed', 'completed'])):
            out.append(((created.date() if created else _parse_date(d)) or tw_now().date(), amt or 0))
    P = A.PointTransaction
    for created, amt in db.session.query(P.created_at, P.amount).filter(
            P.member_id == m.id, P.type == 'earn', P.amount > 0, P.booking_id.is_(None)):
        out.append((created.date() if created else tw_now().date(), amt))
    return out


def membership(m, ts=None, today=None):
    """推算目前會籍：{tier, since, expires, spent（升等累計）, term_spent（本期累計，續卡用）, last_spend}"""
    ts = ts or A._get_all_tier_settings()
    today = today or tw_now().date()
    G, B = _f(ts, 'green_threshold', 6000), _f(ts, 'black_threshold', 20000)
    years = {'green': int(_f(ts, 'green_validity_years', 2)), 'black': int(_f(ts, 'black_validity_years', 2))}
    ev = [(d, 0, amt) for d, amt in _spend_events(m)]
    last_spend = max((d for d, _, amt in ev if amt > 0), default=None)
    for b in MemberBenefit.query.filter(MemberBenefit.member_id == m.id,
                                        MemberBenefit.kind.in_(['lottery_green', 'white_end'])):
        ev.append((b.created_at.date(), 1, b.kind))
    ev.sort(key=lambda e: (e[0], e[1]))
    s = {'tier': 'white', 'since': m.created_at.date() if m.created_at else today, 'expires': None, 'spent': 0, 'term': 0}

    def enter(tier, d):
        y = years.get(tier, 0)
        s.update(tier=tier, since=d, term=0, expires=_add_months(d, 12 * y) if y > 0 else None)

    def roll(d):   # 會籍到期：依期間消費續卡、降級
        while s['expires'] and d > s['expires']:
            nxt = s['expires'] + timedelta(days=1)
            keep = 'black' if s['tier'] == 'black' and s['term'] >= B else 'green' if s['term'] >= G else 'white'
            enter(keep, nxt)
            s['spent'] = 0

    for d, _, x in ev:
        roll(d)
        if x == 'lottery_green':
            if s['tier'] == 'white': enter('green', d)
        elif x == 'white_end':
            s.update(spent=0, since=d)
        else:
            s['spent'] += x; s['term'] += x
            if s['tier'] != 'black' and s['spent'] >= B: enter('black', d)
            elif s['tier'] == 'white' and s['spent'] >= G: enter('green', d)
    roll(today)
    return {'tier': s['tier'], 'since': s['since'], 'expires': s['expires'], 'spent': int(s['spent']),
            'term_spent': int(s['term']), 'last_spend': last_spend}


def membership_dict(m):
    r = membership(m)
    return {**r, **{k: r[k].isoformat() if r[k] else '' for k in ('since', 'expires', 'last_spend')}}


# ── 訂單折扣 ───────────────────────────────────────────────
def auto_discount(member, original, date_str, web=False):
    """不需優惠碼的折扣：回傳 (說明, 折抵金額)。鼎極卡與週一／三／五優惠取較優惠的一個。
    web=True：網站下單一定是會員，未登入時也先顯示會員價。"""
    best = ('', 0)
    vip = int(member.vip_discount or 0) if member else 0
    if vip > 0:
        best = (f'VIP鼎極卡{vip}折', round(original * (1 - vip / 100)))
    ts, d = A._get_all_tier_settings(), _parse_date(date_str)
    pct = int(_f(ts, 'weekly_discount'))
    if (member or web) and 0 < pct < 100 and d and d.weekday() in (0, 2, 4) and original >= _f(ts, 'weekly_discount_min'):
        off = round(original * (1 - pct / 100))
        if off > best[1]:
            best = (f'週一/三/五 {zhe(pct)}', off)
    return best


def coupon_off(c, price):
    return min(price, round(price * c.discount_value / 100) if c.discount_type == 'percent' else int(c.discount_value or 0))


def check_coupon(code, member, original, room_id='', start_time='', phone='', email=''):
    """檢查優惠券能不能用在這筆訂單。回傳 (coupon, member_coupon, 錯誤訊息)。"""
    c = A.Coupon.query.filter_by(code=code, is_active=True).first()
    if not c:
        return None, None, '優惠碼不存在或已停用'
    if c.store_only:
        return c, None, '此券限門市使用，請到門市出示給店員'
    mcs = A.MemberCoupon.query.filter_by(member_id=member.id, coupon_id=c.id).all() if member else []
    mc = next((x for x in mcs if not x.is_used), None)
    if mcs and any(x.is_used for x in mcs):
        return c, None, '您已使用過此優惠券'
    if c.issue_only and not mc:
        return c, None, '此優惠券僅限獲贈的會員使用' if member else '請先登入再使用此優惠券'
    today = tw_now().strftime('%Y-%m-%d')
    if c.start_date and today < c.start_date:
        return c, mc, f'優惠券 {c.start_date} 才開始'
    end = coupon_end(c, mc)
    if end and today > end:
        return c, mc, '優惠券已過期'
    if c.max_uses and (c.used_count or 0) >= c.max_uses:
        return c, mc, '優惠券已達使用上限'
    if c.min_tier:
        need = A.norm_tier(c.min_tier)
        tier = membership(member)['tier'] if member else 'white'
        if A.TIER_ORDER.get(tier, 0) < A.TIER_ORDER.get(need, 0):
            return c, mc, f'此優惠券限{A.TIER_LABELS.get(need, need)}以上會員使用'
    if c.first_booking_only:
        conds = [A.Booking.customer_phone == p for p in {phone, member.phone if member else ''} if p] + \
                [A.Booking.customer_email == e for e in {email, member.email if member else ''} if e]
        if conds and A.Booking.query.filter(or_(*conds), A.Booking.status != 'cancelled').count():
            return c, mc, '此優惠券僅限首次預約使用'
    if c.room_ids and room_id and str(room_id) not in [r.strip() for r in c.room_ids.split(',') if r.strip()]:
        return c, mc, '此優惠券不適用於所選會議室'
    if c.valid_time_from and c.valid_time_to and start_time and not (c.valid_time_from <= start_time <= c.valid_time_to):
        return c, mc, f'此優惠券僅限 {c.valid_time_from}–{c.valid_time_to} 時段使用'
    if c.min_spend and original and original < c.min_spend:
        return c, mc, f'此優惠券需單筆消費滿 NT${int(c.min_spend)} 才可使用'
    return c, mc, ''


def coupon_end(c, mc):
    return min([x for x in (c.end_date, mc.expires_on if mc else '') if x], default='')


def consume_coupon(member_id, coupon_id, booking_id):
    """把優惠券標記為已使用；同一張券同時送出多筆預約時只有一筆會成功。回傳錯誤訊息或 ''。"""
    A.Member.query.filter_by(id=member_id).with_for_update().populate_existing().first()
    c = A.Coupon.query.filter_by(id=coupon_id).with_for_update().populate_existing().first()
    mcs = A.MemberCoupon.query.filter_by(member_id=member_id, coupon_id=coupon_id).populate_existing().all()
    if any(x.is_used for x in mcs):
        return '您已使用過此優惠券'
    if c.max_uses and (c.used_count or 0) >= c.max_uses:
        return '優惠券已達使用上限'
    mc = mcs[0] if mcs else A.MemberCoupon(member_id=member_id, coupon_id=coupon_id)
    if not mcs:
        db.session.add(mc)
    mc.is_used, mc.used_at, mc.booking_id = True, tw_now(), booking_id
    c.used_count = (c.used_count or 0) + 1
    return ''


@A.app.route('/api/price-preview')
def price_preview():
    """結帳前試算（與實際下單同一套計算）。amounts：各筆訂單原價，優惠券用在金額最高的一筆。"""
    a = request.args
    try:
        amounts = [max(0, int(float(x))) for x in (a.get('amounts') or '').split(',') if x][:30]
    except (ValueError, OverflowError):
        return jsonify({'error': '金額格式錯誤'}), 400
    if not amounts:
        return jsonify({'error': '缺少金額'}), 400
    m = A.Member.query.get(session['member_id']) if session.get('member_id') else None
    autos = [auto_discount(m, x, a.get('date'), web=True) for x in amounts]
    top = max(range(len(amounts)), key=lambda i: amounts[i])
    code, off, err = (a.get('coupon') or '').strip().upper(), 0, ''
    if code and A.member_module_enabled(m, 'booking_coupon'):
        c, _, err = check_coupon(code, m, amounts[top], a.get('room_id') or '', a.get('start_time') or '')
        off = 0 if err else coupon_off(c, amounts[top] - autos[top][1])
    auto = sum(x[1] for x in autos)
    return jsonify({'original': sum(amounts), 'auto_label': next((x[0] for x in autos if x[1]), ''), 'auto_discount': auto,
                    'coupon_discount': off, 'coupon_error': err, 'total': sum(amounts) - auto - off})


# ── 點數到期 ───────────────────────────────────────────────
def point_lots(m):
    """目前餘額由哪些日期取得的點數組成：[[取得日, 剩餘點數]]，先取得的先扣。"""
    groups, lots, used = {}, [], 0
    for t in A.PointTransaction.query.filter_by(member_id=m.id).order_by(A.PointTransaction.created_at, A.PointTransaction.id):
        k = ('b', t.booking_id) if t.booking_id else ('t', t.id)   # 取消預約扣回的點數，算在原本那筆
        g = groups.setdefault(k, [(t.created_at or tw_now()).date(), 0]); g[1] += t.points or 0
    for d, pts in sorted(groups.values(), key=lambda g: g[0]):
        if pts > 0: lots.append([d, pts])
        else: used -= pts
    used += max(0, sum(x[1] for x in lots) - used - (m.points or 0))   # 以實際餘額為準
    for x in lots:
        n = min(x[1], used); x[1] -= n; used -= n
    return [x for x in lots if x[1] > 0]


def _expiry_months():
    return int(_f(A._get_all_tier_settings(), 'points_expiry_months'))


def expiring_points(m):
    """{到期年份: 點數}；未設定期限時回傳 None。"""
    n = _expiry_months()
    if n <= 0:
        return None
    out = {}
    for d, pts in point_lots(m):
        y = str(_add_months(d, n).year); out[y] = out.get(y, 0) + pts
    return out


def expire_points(m, today):
    n = _expiry_months()
    if n <= 0 or (m.points or 0) <= 0:
        return 0
    pts = min(m.points, sum(p for d, p in point_lots(m) if _add_months(d, n) <= today))
    if pts > 0:
        m.points -= pts
        db.session.add(A.PointTransaction(member_id=m.id, type='expire', points=-pts, description=f'點數到期（取得滿 {n} 個月）'))
    return pts


# ── 發放 ───────────────────────────────────────────────────
def _once(m, kind, period):
    """登記發放；已發過則回傳 False。"""
    try:
        with db.session.begin_nested():
            db.session.add(MemberBenefit(member_id=m.id, kind=kind, period=period))
        return True
    except IntegrityError:
        return False


def _system_coupon(code, **kw):
    """取得（或建立）系統發放的優惠券；代碼含金額，所以後台改金額只影響之後發放的券。"""
    c = A.Coupon.query.filter_by(code=code).first()
    if c:
        return c
    try:
        with db.session.begin_nested():
            db.session.add(A.Coupon(code=code, issue_only=True, is_active=True, **kw))
    except IntegrityError:
        pass   # 另一個程序剛建立
    return A.Coupon.query.filter_by(code=code).first()


def grant_join(m):
    """入會禮：金額與門檻依後台「會員等級設定」，與條款頁相同。"""
    ts = A._get_all_tier_settings()
    amt, low = int(_f(ts, 'join_coupon_amount')), int(_f(ts, 'join_coupon_min'))
    if amt <= 0 or not _once(m, 'join', ''):
        return
    c = _system_coupon(f'JOIN{amt}-{low}', name=f'新會員入會禮 NT${amt}', discount_type='fixed', discount_value=amt, min_spend=low,
                       description=f'新會員入會禮，單筆消費滿 NT${low} 可折抵 NT${amt}。')
    db.session.add(A.MemberCoupon(member_id=m.id, coupon_id=c.id))
    db.session.commit()


def grant_birthday(m, today=None):
    """生日當月發放生日禮（每年一次）。回傳發放的優惠券名稱。"""
    today = today or tw_now().date()
    b = _parse_date(m.birthday)
    if not b or b.month != today.month or m.is_blocked or not A.member_module_enabled(m, 'coupons'):
        return []
    last = MemberBenefit.query.filter_by(member_id=m.id, kind='bday').order_by(MemberBenefit.created_at.desc()).first()
    if last and (today - last.created_at.date()).days < 300:   # 避免改生日重複領取
        return []
    ts, tier = A._get_all_tier_settings(), membership(m, today=today)['tier']
    amt, low, pct = int(_f(ts, f'bday_{tier}_amount')), int(_f(ts, f'bday_{tier}_min')), int(_f(ts, 'store_discount'))
    first = today.replace(day=1); end = _add_months(first, 1) - timedelta(days=1)
    span, ym = {'start_date': first.isoformat(), 'end_date': end.isoformat()}, first.strftime('%y%m')
    if not _once(m, 'bday', str(today.year)):
        return []
    names = []
    if amt > 0:
        c = _system_coupon(f'BD{ym}{tier[0].upper()}{amt}-{low}', name=f'{A.TIER_LABELS[tier]}生日禮 NT${amt}', discount_type='fixed',
                           discount_value=amt, min_spend=low, description=f'生日當月使用，單筆消費滿 NT${low} 可折抵 NT${amt}。', **span)
        db.session.add(A.MemberCoupon(member_id=m.id, coupon_id=c.id)); names.append(c.name)
    if tier in ('green', 'black') and 0 < pct < 100:
        c = _system_coupon(f'BDSTORE{ym}-{pct}', name=f'門市{zhe(pct)}生日券', discount_type='percent', discount_value=100 - pct,
                           store_only=True, description='生日當月於門市消費時，出示給店員核銷。', **span)
        db.session.add_all([A.MemberCoupon(member_id=m.id, coupon_id=c.id) for _ in range(2)]); names.append(f'{c.name} 2 張')
    db.session.commit()
    if names:
        _notify(m, '【生日快樂】您的生日禮已送達', f'{m.name} 您好，生日快樂！\n您的生日禮：{"、".join(names)}\n請於 {end.isoformat()} 前到會員中心使用。')
    return names


def _notify(m, subject, text):
    from html import escape
    try:
        if m.email and m.is_verified_email is not False:
            A.send_email(m.email, subject, '<div style="font-family:sans-serif;font-size:15px;line-height:1.8;">'
                         + escape(text).replace('\n', '<br>') + f'<br><br><a href="{site_url()}">{site_url()}</a></div>')
        elif m.line_user_id:
            A.push_line(m.line_user_id, [{'type': 'text', 'text': text}])
    except Exception as e:
        print(f'[benefits notify] {e}')


def end_white(m, today, ts):
    """白卡連續 N 年無消費：會籍終止（點數歸零、未用優惠券失效、累計重新計算；帳號仍可登入）。"""
    n = int(_f(ts, 'white_inactive_years'))
    r = membership(m, ts, today)
    if n <= 0 or r['tier'] != 'white' or max(filter(None, [r['since'], r['last_spend']])) > _add_months(today, -12 * n):
        return False
    if not _once(m, 'white_end', today.isoformat()):
        return False
    if m.points:
        db.session.add(A.PointTransaction(member_id=m.id, type='expire', points=-m.points, description=f'連續 {n} 年無消費，會籍終止'))
        m.points = 0
    for mc in A.MemberCoupon.query.filter_by(member_id=m.id, is_used=False):
        mc.expires_on = (today - timedelta(days=1)).isoformat()
    return True


# ── 生日升等抽獎 ───────────────────────────────────────────
def lottery_entrants(period, ts=None):
    """period（YYYY-MM）生日、當月有消費的白卡會員。"""
    ts, out = ts or A._get_all_tier_settings(), []
    P, start = A.PointTransaction, _parse_date(period + '-01')
    for m in A.Member.query.filter(A.Member.birthday.like(f'____-{period[5:]}-%'), A.Member.is_blocked.isnot(True)):
        who = _identity(m)
        spent = who is not None and A.Booking.query.filter(who, A.Booking.date.like(period + '-%'), A.Booking.total_price > 0,
                                                           A.Booking.status.in_(['confirmed', 'completed'])).first()
        spent = spent or P.query.filter(P.member_id == m.id, P.type == 'earn', P.amount > 0, P.booking_id.is_(None),
                                        P.created_at >= start, P.created_at < _add_months(start, 1)).first()
        if spent and membership(m, ts)['tier'] == 'white':
            out.append(m)
    return out


def draw_lottery(today, ts):
    """抽出上個月的得獎者（每月只抽一次）。回傳得獎人數。"""
    n, period = int(_f(ts, 'bday_lottery_winners')), _add_months(today.replace(day=1), -1).strftime('%Y-%m')
    if n <= 0 or BdayDraw.query.filter_by(period=period).first():
        return 0
    pool = lottery_entrants(period, ts)
    win = random.SystemRandom().sample(pool, min(n, len(pool)))
    db.session.add(BdayDraw(period=period, entrants=len(pool), winners=json.dumps([{'id': m.id, 'name': m.name} for m in win], ensure_ascii=False)))
    for m in win:
        db.session.add(MemberBenefit(member_id=m.id, kind='lottery_green', period=period))
    try:
        db.session.commit()
    except IntegrityError:   # 另一個程序剛抽完
        db.session.rollback()
        return 0
    for m in win:
        _notify(m, '【恭喜中獎】您已升等為綠卡會員', f'{m.name} 您好，恭喜您在 {period} 生日升等抽獎中獎！\n您已升等為綠卡會員，即日起享有綠卡權益。')
    return len(win)


# ── 每日排程 ───────────────────────────────────────────────
def run_daily():
    ts, today, out = A._get_all_tier_settings(), tw_now().date(), {'gifts': 0, 'expired_points': 0, 'ended': 0, 'winners': 0, 'errors': 0}
    for (mid,) in db.session.query(A.Member.id).order_by(A.Member.id).all():
        try:
            m = A.Member.query.filter_by(id=mid).with_for_update().populate_existing().first()
            if not m:
                continue
            pts, ended = expire_points(m, today), end_white(m, today, ts)
            db.session.commit()
            out['expired_points'] += pts; out['ended'] += ended
            out['gifts'] += bool(grant_birthday(m, today))
        except Exception as e:
            db.session.rollback(); out['errors'] += 1
            print(f'[member-daily] 會員 {mid}: {type(e).__name__}: {e}')
    try:
        out['winners'] = draw_lottery(today, ts)
    except Exception as e:
        db.session.rollback(); out['errors'] += 1
        print(f'[member-daily] 抽獎: {type(e).__name__}: {e}')
    return {'sent': sum(out.values()), **out}


# ── 門市券核銷、後台總覽 ───────────────────────────────────
def store_coupons(m):
    today, out = tw_now().strftime('%Y-%m-%d'), []
    for mc, c in db.session.query(A.MemberCoupon, A.Coupon).join(A.Coupon, A.Coupon.id == A.MemberCoupon.coupon_id).filter(
            A.MemberCoupon.member_id == m.id, A.MemberCoupon.is_used.isnot(True), A.Coupon.store_only.is_(True), A.Coupon.is_active.is_(True)):
        end = coupon_end(c, mc)
        if (not c.start_date or c.start_date <= today) and (not end or end >= today):
            out.append({'id': mc.id, 'name': c.name, 'end_date': end})
    return out


@A.app.route('/admin/api/scan/use-coupon', methods=['POST'])
def scan_use_coupon():
    err = A.check_admin()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    mc = A.MemberCoupon.query.filter_by(id=d.get('id')).with_for_update().first() if isinstance(d.get('id'), int) else None
    m = A.Member.query.get(mc.member_id) if mc else None
    if not m or m.is_blocked or mc.id not in [x['id'] for x in store_coupons(m)]:
        return jsonify({'error': '此券已使用、已過期或不是門市券'}), 400
    mc.is_used, mc.used_at = True, tw_now()
    c = A.Coupon.query.get(mc.coupon_id); c.used_count = (c.used_count or 0) + 1
    db.session.commit()
    return jsonify({'success': True, 'store_coupons': store_coupons(m)})


@A.app.route('/admin/api/benefits')
def admin_benefits():
    err = A.check_admin()
    if err:
        return err
    period = tw_now().strftime('%Y-%m')
    return jsonify({'period': period, 'entrants': [m.name for m in lottery_entrants(period)],
                    'no_birthday': A.Member.query.filter(or_(A.Member.birthday.is_(None), A.Member.birthday == '')).count(),
                    'members': A.Member.query.count(),
                    'draws': [{'period': x.period, 'entrants': x.entrants, 'winners': [w['name'] for w in json.loads(x.winners or '[]')]}
                              for x in BdayDraw.query.order_by(BdayDraw.period.desc()).limit(12)]})


def on_member_purge(m):
    MemberBenefit.query.filter_by(member_id=m.id).delete(synchronize_session=False)
