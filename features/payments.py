"""線上付款（綠界 ECPay 全方位金流 AIO）。

設定（環境變數，正式上線時填入綠界商店資料）：
  ECPAY_MERCHANT_ID / ECPAY_HASH_KEY / ECPAY_HASH_IV
  ECPAY_ENV = prod（正式）｜其他值或未設定 = 測試環境（使用綠界公開測試商店，不會真的扣款）
後台設定（site_content）：
  payment_online_enabled  '1' 開啟線上付款
  payment_amount_mode     'full' 全額｜'deposit' 訂金
  payment_deposit_percent 訂金百分比（預設 30）
  payment_timeout_minutes 付款期限（分鐘，逾時自動取消，預設 30）
"""
import hashlib
import hmac
import html
import math
import os
import secrets
import urllib.parse

from flask import jsonify, redirect, request, session

import app as A
from .common import setting, setting_on, site_url, tw_now

db = A.db

# 綠界官方公開的測試商店（stage），只能用於測試
_STAGE = {'merchant_id': '3002607', 'hash_key': 'pwFHCqoQZGmho4w6', 'hash_iv': 'EkRm7iFT261dpevs'}


def ecpay_conf():
    prod = os.environ.get('ECPAY_ENV', '').lower() == 'prod' and os.environ.get('ECPAY_MERCHANT_ID')
    if prod:
        return {'merchant_id': os.environ['ECPAY_MERCHANT_ID'], 'hash_key': os.environ.get('ECPAY_HASH_KEY', ''),
                'hash_iv': os.environ.get('ECPAY_HASH_IV', ''), 'test': False,
                'url': 'https://payment.ecpay.com.tw/Cashier/AioCheckOut/V5'}
    return {**_STAGE, 'test': True, 'url': 'https://payment-stage.ecpay.com.tw/Cashier/AioCheckOut/V5'}


def online_payment_enabled():
    return setting_on('payment_online_enabled')


def check_mac_value(params, conf=None):
    """綠界 CheckMacValue（SHA256）。"""
    conf = conf or ecpay_conf()
    items = sorted(((k, v) for k, v in params.items() if k != 'CheckMacValue'), key=lambda kv: kv[0].lower())
    raw = f"HashKey={conf['hash_key']}&" + '&'.join(f'{k}={v}' for k, v in items) + f"&HashIV={conf['hash_iv']}"
    enc = urllib.parse.quote_plus(raw).lower()
    for a, b in (('%2d', '-'), ('%5f', '_'), ('%2e', '.'), ('%21', '!'), ('%2a', '*'), ('%28', '('), ('%29', ')')):
        enc = enc.replace(a, b)
    return hashlib.sha256(enc.encode('utf-8')).hexdigest().upper()


def _pay_token(bn):
    return hmac.new((A.app.secret_key or 'x').encode(), f'pay:{bn}'.encode(), hashlib.sha256).hexdigest()[:24]


def pay_url(b):
    return f'{site_url()}/pay/{b.booking_number}?t={_pay_token(b.booking_number)}'


def amount_due(b):
    total = int(b.total_price or 0)
    if setting('payment_amount_mode', 'full') == 'deposit':
        pct = max(1, min(100, int(float(setting('payment_deposit_percent', '30') or 30))))
        return max(1, int(math.ceil(total * pct / 100)))
    return total


def deadline(b):
    from datetime import timedelta
    mins = int(setting('payment_timeout_minutes', '30') or 30)
    base = b.created_at or tw_now()
    return base + timedelta(minutes=mins)


def start_payment(b):
    """預約建立後：標記待付款，回傳付款連結。"""
    b.payment_status = 'unpaid'
    b.payment_amount = amount_due(b)
    db.session.commit()
    return {'payment_url': pay_url(b), 'payment_deadline': deadline(b).strftime('%Y-%m-%d %H:%M')}


def _page(title, body):
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>body{{font-family:"Noto Sans TC",sans-serif;background:#fdfbf8;color:#2d2d2d;'
            f'display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;padding:20px}}'
            f'.box{{background:#fff;border-radius:14px;padding:32px 28px;max-width:420px;width:100%;text-align:center;box-shadow:0 8px 30px rgba(0,0,0,.06)}}'
            f'a.btn,button{{display:inline-block;margin-top:18px;background:#2d2d2d;color:#fff;border:none;border-radius:999px;padding:12px 28px;font-size:15px;text-decoration:none;cursor:pointer}}'
            f'.muted{{color:#777;font-size:14px}}.warn{{background:#fff4e5;color:#8e6a25;border-radius:8px;padding:8px 12px;font-size:13px;margin-top:12px}}</style></head>'
            f'<body><div class="box">{body}</div></body></html>')


@A.app.route('/pay/<bn>')
def pay_page(bn):
    """付款頁：檢查訂單後自動送到綠界。"""
    if not hmac.compare_digest(request.args.get('t', ''), _pay_token(bn)):
        return _page('付款連結無效', '<h2>付款連結無效</h2><p class="muted">請從預約紀錄重新點選付款。</p>'), 403
    b = A.Booking.query.filter_by(booking_number=bn).first()
    if not b:
        return _page('找不到預約', '<h2>找不到這筆預約</h2>'), 404
    if b.payment_status == 'paid':
        return _page('已付款', f'<h2>這筆預約已完成付款</h2><p class="muted">預約編號 {html.escape(bn)}</p><a class="btn" href="{site_url()}/">回首頁</a>')
    if b.status == 'cancelled' or b.payment_status == 'expired':
        return _page('預約已取消', '<h2>此預約已取消</h2><p class="muted">可能已超過付款期限，請重新預約。</p>'
                     f'<a class="btn" href="{site_url()}/">重新預約</a>')
    if tw_now() > deadline(b):
        return _page('已超過付款期限', '<h2>已超過付款期限</h2><p class="muted">系統將自動取消此預約，請重新預約。</p>'
                     f'<a class="btn" href="{site_url()}/">重新預約</a>')
    conf = ecpay_conf()
    trade_no = (bn.replace('-', '') + secrets.token_hex(2).upper())[:20]
    b.payment_ref = trade_no
    if not b.payment_amount:
        b.payment_amount = amount_due(b)
    db.session.commit()
    room = (b.room.name if b.room else '空間').replace('#', '')
    params = {
        'MerchantID': conf['merchant_id'], 'MerchantTradeNo': trade_no,
        'MerchantTradeDate': tw_now().strftime('%Y/%m/%d %H:%M:%S'), 'PaymentType': 'aio',
        'TotalAmount': str(int(b.payment_amount)), 'TradeDesc': '空間預約',
        'ItemName': f'{room} {b.date} 預約 {bn}'[:200], 'ReturnURL': f'{site_url()}/payment/ecpay/notify',
        'OrderResultURL': f'{site_url()}/payment/ecpay/result', 'ClientBackURL': f'{site_url()}/',
        'ChoosePayment': setting('payment_choose', 'Credit'), 'EncryptType': '1', 'CustomField1': str(b.id),
        'NeedExtraPaidInfo': 'N',
    }
    params['CheckMacValue'] = check_mac_value(params, conf)
    inputs = ''.join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in params.items())
    warn = '<div class="warn">目前為「測試模式」，不會真的扣款。測試卡號 4311-9522-2222-2222，有效期限任意未來日期，安全碼 222。</div>' if conf['test'] else ''
    return _page('前往付款', f'<h2>前往付款</h2><p class="muted">預約編號 {html.escape(bn)}｜金額 NT$ {int(b.payment_amount):,}</p>{warn}'
                 f'<form id="f" method="post" action="{conf["url"]}">{inputs}<button type="submit">前往綠界付款</button></form>'
                 '<script>setTimeout(function(){document.getElementById("f").submit()},800)</script>')


def _apply_result(form):
    """驗證綠界回傳並更新訂單。回傳 (booking, 是否成功)。"""
    conf = ecpay_conf()
    data = {k: v for k, v in form.items()}
    if not data.get('CheckMacValue') or not hmac.compare_digest(data['CheckMacValue'].upper(), check_mac_value(data, conf)):
        print('[ecpay] CheckMacValue 驗證失敗')
        return None, False
    b = A.Booking.query.filter_by(payment_ref=data.get('MerchantTradeNo', '')).first()
    if not b:
        return None, False
    if data.get('SimulatePaid') == '1' and not conf['test']:
        return b, False  # 正式環境不接受模擬付款
    if str(data.get('RtnCode')) == '1':
        if int(float(data.get('TradeAmt', 0) or 0)) != int(b.payment_amount or 0):
            print(f'[ecpay] 金額不符 {data.get("TradeAmt")} vs {b.payment_amount}')
            return b, False
        if b.payment_status != 'paid':
            b.payment_status = 'paid'
            b.paid_at = tw_now()
            b.payment_method = (data.get('PaymentType') or '')[:40]
            db.session.commit()
            from .automation import confirm_and_notify
            confirm_and_notify(b)
        return b, True
    return b, False


@A.app.route('/payment/ecpay/notify', methods=['POST'])
def ecpay_notify():
    """綠界伺服器端通知（ReturnURL）：必須回覆 1|OK。"""
    try:
        _, ok = _apply_result(request.form)
        return ('1|OK' if ok else '0|FAIL'), 200, {'Content-Type': 'text/plain'}
    except Exception as e:
        db.session.rollback()
        print(f'[ecpay notify] {e}')
        return '0|ERROR', 200, {'Content-Type': 'text/plain'}


@A.app.route('/payment/ecpay/result', methods=['POST', 'GET'])
def ecpay_result():
    """付款完成後瀏覽器導回（OrderResultURL）。"""
    try:
        b, ok = _apply_result(request.form) if request.method == 'POST' else (None, False)
    except Exception:
        db.session.rollback()
        b, ok = None, False
    bn = b.booking_number if b else ''
    return redirect(f'{site_url()}/?pay={"success" if ok else "fail"}&bn={urllib.parse.quote(bn)}')


@A.app.route('/api/bookings/<int:bid>/pay-url')
def member_pay_url(bid):
    """會員在「我的預約」取得付款連結（未付款且未逾期）。"""
    m = A._member_session_check()
    if not m:
        return jsonify({'error': '請先登入'}), 401
    b = A.Booking.query.get_or_404(bid)
    owner = (m.phone and b.customer_phone == m.phone) or (m.email and b.customer_email == m.email) or \
            (m.line_user_id and b.line_user_id == m.line_user_id)
    if not owner:
        return jsonify({'error': '無權限'}), 403
    if b.payment_status != 'unpaid' or b.status != 'pending':
        return jsonify({'error': '此預約不需付款'}), 400
    if tw_now() > deadline(b):
        return jsonify({'error': '已超過付款期限'}), 400
    return jsonify({'payment_url': pay_url(b), 'payment_deadline': deadline(b).strftime('%Y-%m-%d %H:%M')})


@A.app.route('/admin/api/bookings/<int:bid>/payment', methods=['POST'])
def admin_set_payment(bid):
    """後台手動標記付款狀態（現場收現金、已退款等）。"""
    err = A.check_admin()
    if err:
        return err
    b = A.Booking.query.get_or_404(bid)
    st = (request.get_json() or {}).get('status')
    if st not in ('paid', 'unpaid', 'refunded'):
        return jsonify({'error': '付款狀態不正確'}), 400
    b.payment_status = st
    if st == 'paid':
        b.paid_at = b.paid_at or tw_now()
        b.payment_method = b.payment_method or '後台標記'
        if not b.payment_amount:
            b.payment_amount = int(b.total_price or 0)
    db.session.commit()
    if st == 'paid' and b.status == 'pending':
        from .automation import confirm_and_notify
        confirm_and_notify(b)
    return jsonify({'success': True, 'booking': b.to_dict()})


@A.app.route('/admin/api/payment-status')
def admin_payment_status():
    err = A.check_admin()
    if err:
        return err
    c = ecpay_conf()
    return jsonify({'test_mode': c['test'], 'merchant_id': c['merchant_id'], 'enabled': online_payment_enabled()})
