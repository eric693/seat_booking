#!/usr/bin/env python3
"""完整回歸測試（API 層）。由 tests/run_tests.sh 啟動臨時伺服器後執行，不會碰正式資料。

環境變數：BASE（測試伺服器網址）、DB（臨時資料庫名稱）、ADMIN_PW、LINE_SECRET、
          MODE（block＝時段制｜hourly＝按小時）、V2_HOST（新版前台網域，SEO 測試用）
"""
import base64, hashlib, hmac, io, json, os, secrets, subprocess, sys, threading, time
from datetime import datetime, timedelta, timezone
import requests

B = os.environ['BASE']; DB = os.environ['DB']; ADMIN_PW = os.environ['ADMIN_PW']
LINE_SECRET = os.environ.get('LINE_SECRET', 'qa-line-secret').encode(); MODE = os.environ.get('MODE', 'block')
V2_HOST = os.environ.get('V2_HOST', '')
R = []


def ok(mod, name, cond, extra=''):
    R.append((mod, name, bool(cond)))
    print(('✅' if cond else '❌'), f'[{mod}] {name}', '' if cond else f'  → {str(extra)[:200]}')


def j(r):
    try: return r.json()
    except Exception: return {}


def psql(q):
    return subprocess.run(['sudo', '-n', '-u', 'postgres', 'psql', '-d', DB, '-Atc', q], capture_output=True, text=True).stdout.strip()


def tw_date(days=0):
    return (datetime.now(timezone.utc) + timedelta(hours=8, days=days)).strftime('%Y-%m-%d')


def img():
    # 1x1 PNG
    return base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')


def line_sender(uid):
    def send(text):
        body = json.dumps({'events': [{'type': 'message', 'replyToken': 'r', 'source': {'type': 'user', 'userId': uid},
                                       'timestamp': int(time.time() * 1000), 'message': {'type': 'text', 'id': '1', 'text': text}}]},
                          ensure_ascii=False).encode()
        sig = base64.b64encode(hmac.new(LINE_SECRET, body, hashlib.sha256).digest()).decode()
        r = requests.post(f'{B}/webhook/line', data=body, headers={'Content-Type': 'application/json', 'X-Line-Signature': sig})
        time.sleep(0.3)
        st = psql(f"select booking_session from line_users where line_user_id='{uid}'")
        return r.status_code, (json.loads(st).get('step') if st else None)
    return send


A = requests.Session()
ok('登入', '後台登入', A.post(f'{B}/admin/api/login', json={'username': 'admin', 'password': ADMIN_PW}).ok)
A.post(f'{B}/admin/api/site-content', json={
    'member_modules': json.dumps({k: 'all' for k in ['card', 'coupons', 'points', 'redemption', 'consumption', 'carrier', 'home_features', 'booking_coupon', 'terms', 'support']}),
    'auto_confirm': '0', 'payment_online_enabled': '0',
    # 測試用：清除正式資料帶來的預約限制（只影響臨時測試資料庫）
    'booking_min_days_ahead': '0', 'booking_max_days_ahead': '0', 'booking_limit_per_month': '0',
    'booking_limit_per_day': '0', 'booking_limit_active': '0'})

# ── 空間與照片 ──
r = A.post(f'{B}/admin/api/rooms', json={'name': 'QA室', 'room_type': '測試', 'capacity': 6, 'hourly_rate': 300, 'amenities': ['WiFi']})
rid = j(r).get('id'); ok('空間', '新增', r.status_code == 201 and rid, r.text)
ok('空間', '編輯', A.put(f'{B}/admin/api/rooms/{rid}', json={'name': 'QA室2', 'capacity': 8, 'advance_minutes': 0, 'min_hours': 1}).ok)
ok('空間', '防呆：負數價格被擋', A.post(f'{B}/admin/api/rooms', json={'name': 'x', 'room_type': 'y', 'hourly_rate': -1}).status_code == 400)
ph = [A.post(f'{B}/admin/api/rooms/{rid}/photos', files={'photo': (f'p{i}.png', img(), 'image/png')}) for i in range(3)]
ok('照片', '上傳 3 張', all(x.ok for x in ph), ph[-1].text)
ok('照片', '無副檔名也能上傳', A.post(f'{B}/admin/api/upload-photo', files={'photo': ('blob', img(), 'image/png')}).ok)
ok('照片', '非圖片被擋', A.post(f'{B}/admin/api/upload-photo', files={'photo': ('x.txt', b'hi', 'text/plain')}).status_code == 400)
ok('照片', '設封面', A.put(f'{B}/admin/api/rooms/{rid}/photos/cover', json={'index': 1}).ok)
photos = j(A.get(f'{B}/admin/api/rooms/{rid}/photos')); photos = photos.get('photos', photos) if isinstance(photos, dict) else photos
r = A.put(f'{B}/admin/api/rooms/{rid}/photos/reorder', json={'order': list(reversed(photos))})
p2 = j(A.get(f'{B}/admin/api/rooms/{rid}/photos')); p2 = p2.get('photos', p2) if isinstance(p2, dict) else p2
ok('照片', '排序', r.ok and p2 == list(reversed(photos)), r.text)
ok('照片', '刪除', A.delete(f'{B}/admin/api/rooms/{rid}/photos/0').ok)

# ── 設定類 ──
ff = j(A.get(f'{B}/admin/api/site-content')).get('form_fields')
ok('設定', '表單欄位儲存', A.post(f'{B}/admin/api/site-content', json={'form_fields': ff}).ok)
ok('設定', '文字內容儲存並同步前台', A.post(f'{B}/admin/api/site-content', json={'site_subtitle': 'QA 副標'}).ok and j(requests.get(f'{B}/api/site-content'))['site_subtitle'] == 'QA 副標')
_dash = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static/admin_dashboard.html'), encoding='utf-8').read()
import re
_tk = re.findall(r"'(\w+)'", _dash[_dash.index('const _TIER_KEYS'):].split('];')[0])
TS = f'{B}/admin/api/tier-settings'; ts = j(A.get(TS)); _orig = dict(ts)
ok('等級', f'後台 {len(_tk)} 個等級欄位後端全部認得', len(_tk) > 40 and not set(_tk) - set(ts), set(_tk) - set(ts))
_new = {k: ('7' if str(ts[k]).replace('.', '').isdigit() else f'QA-{k}') for k in _tk}; _new.update(green_threshold='100', black_threshold='1000', weekly_discount='90')
r = A.post(TS, json=_new); _back = j(A.get(TS))
ok('等級', '每個欄位都真的存得進去', r.ok and all(_back[k] == v for k, v in _new.items()), [k for k in _new if _back.get(k) != _new[k]])
ok('等級', '防呆：黑卡門檻要大於綠卡、數值不可為文字', A.post(TS, json={'black_threshold': '50'}).status_code == 400 and A.post(TS, json={'pts_rate_green': 'abc'}).status_code == 400)
_front = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static/index.html'), encoding='utf-8').read()
ok('等級', '條款不再承諾結帳沒有的等級預約折扣', not re.search('空間預約享|空間預約專屬折扣|booking_discount', _front + _dash) and not [k for k in ts if 'booking_discount' in k])
def tstat(): return j(A.get(f'{B}/admin/api/membership/stats'))
def scan(mid, amt): return j(A.post(f'{B}/admin/api/scan/earn-points', json={'member_id': mid, 'amount': amt}))
A.post(TS, json={**_orig, 'pts_rate_green': '3'}); A.post(f'{B}/admin/api/site-content', json={'points_per_amount': '10'})
_tm = j(A.post(f'{B}/admin/api/members', json={'name': 'QA等級', 'phone': '0911777888'}))['member']['id']; s0 = tstat()
ok('等級', '統計有白／綠／黑且加總等於會員數', s0.get('total') and s0['white'] + s0['green'] + s0['black'] == s0['total'], s0)
_gt, _bt = float(_orig['green_threshold']), float(_orig['black_threshold'])
r1 = scan(_tm, _gt); s1 = tstat()
ok('等級', '消費達門檻升綠卡，統計同步', r1.get('tier') == 'white' and s1['green'] == s0['green'] + 1 and s1['white'] == s0['white'] - 1, (r1, s1))
r2 = scan(_tm, 100); ok('等級', '後台設定的綠卡點數倍率生效', r2.get('tier') == 'green' and r2.get('earned') == 30, r2)
psql(f"insert into bookings (booking_number,room_id,customer_name,customer_phone,date,start_time,end_time,status,total_price) values ('QATIER',{rid},'QA','0911777888','2026-01-02','09:00','10:00','completed',{int(_bt)})")
ok('等級', '已完成的預約也計入消費，升黑卡', tstat()['black'] == s0['black'] + 1, tstat())
psql("delete from bookings where booking_number='QATIER'"); A.post(TS, json=_orig)
ok('設定', '會員等級讀寫', A.post(TS, json=ts).ok)
cfg = j(requests.get(f'{B}/api/block-config'))
bad = json.loads(json.dumps(cfg)); bad['blocks'][1]['start'] = '11:00'
ok('設定', '防呆：時段重疊被擋', A.post(f'{B}/admin/api/site-content', json={'block_config': json.dumps(bad)}).status_code == 400)

# ── 封鎖時段 ──
ok('封鎖時段', '新增', A.post(f'{B}/admin/api/blocked-slots', json={'date': '2027-09-01', 'start_time': '09:00', 'end_time': '10:00', 'room_id': rid, 'reason': 'QA'}).status_code == 201)
bl = [x for x in j(A.get(f'{B}/admin/api/blocked-slots?from=2027-09-01')) if x['reason'] == 'QA'][0]
ok('封鎖時段', '編輯', A.put(f"{B}/admin/api/blocked-slots/{bl['id']}", json={'reason': 'QA2'}).ok)
ok('封鎖時段', '防呆：結束早於開始被擋', A.post(f'{B}/admin/api/blocked-slots', json={'date': '2027-09-01', 'start_time': '10:00', 'end_time': '09:00'}).status_code == 400)
ok('封鎖時段', '刪除', A.delete(f"{B}/admin/api/blocked-slots/{bl['id']}").ok)

# ── 會員 ──
r = A.post(f'{B}/admin/api/members', json={'name': 'QA會員', 'email': 'qam@x.tw', 'phone': '0933000111', 'password': 'pw123456'})
mid = j(r).get('member', {}).get('id'); ok('會員', '新增', r.status_code == 201, r.text)
ok('會員', '搜尋', any(m['id'] == mid for m in j(A.get(f'{B}/admin/api/members?q=qam@'))))
ok('會員', '停用後無法登入', A.post(f'{B}/admin/api/members/{mid}/block', json={'reason': 'QA'}).ok and
   requests.post(f'{B}/api/members/login', json={'account': 'qam@x.tw', 'password': 'pw123456'}).status_code == 403)
ok('會員', '解除停用', A.post(f'{B}/admin/api/members/{mid}/unblock').ok)
M = requests.Session()
ok('會員', '登入', M.post(f'{B}/api/members/login', json={'account': 'qam@x.tw', 'password': 'pw123456'}).ok)
ok('會員', '修改資料', M.patch(f'{B}/api/members/profile', json={'name': 'QA會員', 'birthday': '1990-01-01'}).ok)
ok('會員', '修改密碼後可登入', M.post(f'{B}/api/members/change-password', json={'old_password': 'pw123456', 'new_password': 'pw654321'}).ok and
   requests.post(f'{B}/api/members/login', json={'account': 'qam@x.tw', 'password': 'pw654321'}).ok)

# ── 註冊／隱私權／忘記密碼 ──
ok('註冊', '防呆：Email 與手機不能同時隱藏', A.post(f'{B}/admin/api/site-content', json={'reg_show_email': '0', 'reg_show_phone': '0'}).status_code == 400)
A.post(f'{B}/admin/api/site-content', json={'reg_show_email': '1', 'reg_show_phone': '0'})
ok('註冊', '隱藏手機時，只填 Email 即可註冊', requests.post(f'{B}/api/members/register', json={'name': '只Email', 'email': 'onlyemail@x.tw', 'password': 'pw123456', 'privacy_agree': True}).status_code == 201)
A.post(f'{B}/admin/api/site-content', json={'reg_show_email': '1', 'reg_show_phone': '1'})
P = requests.Session()
ok('註冊', '未勾選隱私權政策被擋', P.post(f'{B}/api/members/register', json={'name': '新客', 'email': 'newc@x.tw', 'phone': '0944000222', 'password': 'pw123456'}).status_code == 400)
ok('註冊', '註冊', P.post(f'{B}/api/members/register', json={'name': '新客', 'email': 'newc@x.tw', 'phone': '0944000222', 'password': 'pw123456', 'privacy_agree': True}).status_code == 201)
ok('註冊', '記錄同意時間', psql("select privacy_agreed_at is not null from members where email='newc@x.tw'") == 't')
ok('註冊', '未驗證 Email 不能登入', P.post(f'{B}/api/members/login', json={'account': 'newc@x.tw', 'password': 'pw123456'}).status_code == 403)
tok = psql("select email_verify_token from members where email='newc@x.tw'")
P.get(f'{B}/api/members/verify-email?token={tok}', allow_redirects=False)
ok('註冊', 'Email 驗證後可登入', P.post(f'{B}/api/members/login', json={'account': 'newc@x.tw', 'password': 'pw123456'}).ok)
requests.post(f'{B}/api/members/forgot-password', json={'account': 'newc@x.tw'})
rt = psql("select reset_token from members where email='newc@x.tw'")
ok('忘記密碼', '重設後新密碼可登入', requests.post(f'{B}/api/members/reset-password', json={'token': rt, 'password': 'pw999999'}).ok and
   requests.post(f'{B}/api/members/login', json={'account': 'newc@x.tw', 'password': 'pw999999'}).ok)
ml = j(A.get(f'{B}/admin/api/email-logs?q=newc@x.tw'))
ok('寄信紀錄', '註冊驗證信有記錄（收件人、類型）', any(l['to_addr'] == 'newc@x.tw' and l['category'] == '帳號驗證' for l in ml.get('logs', [])), ml)
ok('寄信紀錄', '可依結果篩選', A.get(f'{B}/admin/api/email-logs?result=0').ok)
ok('隱私權', '政策頁', requests.get(f'{B}/privacy').ok and '隱私權政策' in requests.get(f'{B}/privacy').text)

# ── 預約：網站 ──
D1 = tw_date(40)
def book(sess, **kw):
    base = dict(room_id=rid, date=D1, name='QA會員', phone='0933000111', email='qam@x.tw')
    base.update(kw)
    if MODE == 'hourly' and 'blocks' not in kw and 'start_time' not in kw:
        base.update(start_time='09:00', end_time='11:00')
    elif 'start_time' not in kw and 'blocks' not in kw:
        base['blocks'] = ['morning']
    return sess.post(f'{B}/api/book', json=base)
M.post(f'{B}/api/members/login', json={'account': 'qam@x.tw', 'password': 'pw654321'})
ok('預約', '防呆：Email 格式錯誤', book(M, email='bad').status_code == 400)
ok('預約', '防呆：不能訂過去日期', book(M, date='2020-01-01').status_code == 400)
r = book(M); b1 = j(r).get('booking', {}); ok('預約', '網站預約成立（待審核）', r.status_code == 201 and b1.get('status') == 'pending', r.text)
ok('預約', '重疊時段被擋', book(M).status_code == 400)
ok('同步', '後台列表', any(x['id'] == b1.get('id') for x in j(A.get(f'{B}/admin/api/bookings'))))
fs = j(A.get(f"{B}/admin/api/floor-status?date={D1}"))
ok('同步', '後台看板', any(c['booking_id'] == b1.get('id') for rr in fs['rooms'] if rr['id'] == rid for c in rr['cells']))
ok('同步', '會員我的預約', any(x['id'] == b1.get('id') for x in j(M.get(f'{B}/api/bookings/by-member'))))
ok('預約', '後台確認', A.post(f"{B}/admin/api/bookings/{b1['id']}/confirm", json={}).ok)
ok('點數', '確認後自動累點', psql(f"select count(*) from point_transactions where booking_id={b1['id']} and type='earn'") == '1')
ok('預約', '後台編輯', A.patch(f"{B}/admin/api/bookings/{b1['id']}", json={'note': 'QA'}).ok)
ok('預約', '標記完成', A.post(f"{B}/admin/api/bookings/{b1['id']}/complete", json={}).ok)
r = A.post(f'{B}/admin/api/bookings', json={'room_id': rid, 'date': tw_date(41), 'start_time': '13:00', 'end_time': '14:00', 'name': '電話客', 'phone': '0955000333'})
ok('預約', '後台新增', r.status_code in (200, 201), r.text)
b2 = int(psql("select id from bookings where customer_phone='0955000333' order by id desc limit 1"))
ok('預約', '後台取消後時段釋出', A.post(f'{B}/admin/api/bookings/{b2}/cancel', json={}).ok)
ok('預約', '後台刪除', A.delete(f'{B}/admin/api/bookings/{b2}').ok)

# ── 自動確認 ──
A.post(f'{B}/admin/api/site-content', json={'auto_confirm': '1'})
r = book(M, date=tw_date(42)); ok('自動確認', '開啟後新預約直接成立', j(r).get('booking', {}).get('status') == 'confirmed', r.text)
A.post(f'{B}/admin/api/site-content', json={'auto_confirm': '0'})

# ── 前一天提醒 ──
token = open(os.environ['CRON_TOKEN_FILE']).read().strip()
def remind(): return j(requests.post(f'{B}/internal/cron/reminders', headers={'X-Cron-Token': token})).get('sent')
A.post(f'{B}/admin/api/site-content', json={'reminder_enabled': '0'})   # 正式站可能關閉提醒，測試自行控制開關
# 明天可能已有正式資料的預約或封鎖：依序嘗試不同時段直到成功
_cands = [{'blocks': [x]} for x in ('morning', 'afternoon', 'night')] if MODE != 'hourly' else \
         [{'start_time': f'{h:02d}:00', 'end_time': f'{h + 1:02d}:00'} for h in range(8, 21)]
for _c in _cands:
    r = book(M, date=tw_date(1), **_c)
    if r.status_code == 201:
        break
if r.status_code != 201:
    # 明天整天封鎖（例如公休）：在其他日期建立後，直接把臨時資料庫中的日期改成明天
    r = book(M, date=tw_date(47))
    if r.status_code == 201:
        psql(f"update bookings set date='{tw_date(1)}' where id={j(r)['booking']['id']}")
bt = j(r).get('booking', {}).get('id')
ok('提醒', '建立明天的預約', r.status_code == 201, r.text)
RS = f'select reminder_sent_at is not null from bookings where id={bt}'
remind(); ok('提醒', '後台關閉提醒時不寄', psql(RS) == 'f')
A.post(f'{B}/admin/api/site-content', json={'reminder_enabled': '1'})
rr = requests.post(f'{B}/internal/cron/reminders', headers={'X-Cron-Token': token})
ok('提醒', '排程執行', rr.ok, rr.text)
ok('提醒', '已標記寄出（不會重複寄）', psql(RS) == 't')
_at = psql(f'select reminder_sent_at from bookings where id={bt}'); remind()
ok('提醒', '再次執行不重複寄', psql(f'select reminder_sent_at from bookings where id={bt}') == _at)
A.patch(f'{B}/admin/api/bookings/{bt}', json={'note': '只改備註'}); ok('提醒', '沒改日期不會重寄', psql(RS) == 't')
r = A.patch(f'{B}/admin/api/bookings/{bt}', json={'date': tw_date(48)}); ok('提醒', '改期後會重新提醒', r.ok and psql(RS) == 'f', r.text)
ok('提醒', '錯誤 token 被拒', requests.post(f'{B}/internal/cron/reminders', headers={'X-Cron-Token': 'x'}).status_code == 403)

# ── 線上付款（綠界測試環境）──
A.post(f'{B}/admin/api/site-content', json={'payment_online_enabled': '1', 'payment_amount_mode': 'full', 'payment_timeout_minutes': '30'})
r = book(M, date=tw_date(43)); d = j(r); bp = d.get('booking', {})
ok('付款', '預約後回傳付款連結', d.get('payment_url') and bp.get('payment_status') == 'unpaid', r.text)
pu = d.get('payment_url', '').replace(os.environ.get('SITE_URL', ''), B)
pg = requests.get(pu)
ok('付款', '付款頁產生綠界表單', pg.ok and 'CheckMacValue' in pg.text and 'payment-stage.ecpay.com.tw' in pg.text, pg.status_code)
ok('付款', '錯誤付款連結被拒', requests.get(pu.split('?')[0] + '?t=bad').status_code == 403)
import re as _re
form = dict(_re.findall(r'name="([^"]+)" value="([^"]*)"', pg.text))
sys.path.insert(0, os.environ['APP_DIR'])
def mac(params):
    conf = {'hash_key': 'pwFHCqoQZGmho4w6', 'hash_iv': 'EkRm7iFT261dpevs'}
    import urllib.parse
    items = sorted(((k, v) for k, v in params.items() if k != 'CheckMacValue'), key=lambda kv: kv[0].lower())
    raw = f"HashKey={conf['hash_key']}&" + '&'.join(f'{k}={v}' for k, v in items) + f"&HashIV={conf['hash_iv']}"
    enc = urllib.parse.quote_plus(raw).lower()
    for x, y in (('%2d', '-'), ('%5f', '_'), ('%2e', '.'), ('%21', '!'), ('%2a', '*'), ('%28', '('), ('%29', ')')):
        enc = enc.replace(x, y)
    return hashlib.sha256(enc.encode()).hexdigest().upper()
ok('付款', '我們的簽章與綠界演算法一致', form.get('CheckMacValue') == mac({k: v.replace('&amp;', '&') for k, v in form.items()}))
notify = {'MerchantID': '3002607', 'MerchantTradeNo': form.get('MerchantTradeNo', ''), 'RtnCode': '1', 'RtnMsg': '交易成功',
          'TradeNo': '2311000001', 'TradeAmt': form.get('TotalAmount', '0'), 'PaymentDate': '2026/11/29 10:00:00',
          'PaymentType': 'Credit_CreditCard', 'PaymentTypeChargeFee': '0', 'TradeDate': '2026/11/29 09:59:00', 'SimulatePaid': '0'}
bad_n = dict(notify, CheckMacValue='BAD')
ok('付款', '偽造的付款通知被拒', requests.post(f'{B}/payment/ecpay/notify', data=bad_n).text.startswith('0') and
   psql(f"select payment_status from bookings where id={bp.get('id')}") == 'unpaid')
notify['CheckMacValue'] = mac(notify)
rn = requests.post(f'{B}/payment/ecpay/notify', data=notify)
ok('付款', '綠界付款成功通知 → 回覆 1|OK', rn.text == '1|OK', rn.text)
ok('付款', '付款後訂單已付款且自動確認', psql(f"select payment_status||','||status from bookings where id={bp.get('id')}") == 'paid,confirmed')
ok('付款', '重複通知不會重複處理', requests.post(f'{B}/payment/ecpay/notify', data=notify).text == '1|OK' and
   psql(f"select count(*) from point_transactions where booking_id={bp.get('id')} and type='earn'") in ('0', '1'))
r = book(M, date=tw_date(44)); bx = j(r).get('booking', {}).get('id')
psql(f"update bookings set created_at = created_at - interval '2 hours' where id={bx}")
rr = requests.post(f'{B}/internal/cron/expire-unpaid', headers={'X-Cron-Token': token})
ok('付款', '逾時未付款自動取消', psql(f"select status||','||payment_status from bookings where id={bx}") == 'cancelled,expired', rr.text)
r = book(M, date=tw_date(45)); by = j(r).get('booking', {}).get('id')
ok('付款', '後台手動標記已付款並確認', A.post(f'{B}/admin/api/bookings/{by}/payment', json={'status': 'paid'}).ok and
   psql(f"select payment_status||','||status from bookings where id={by}") == 'paid,confirmed')
ok('付款', '會員取得付款連結（已付款者不需付）', M.get(f'{B}/api/bookings/{by}/pay-url').status_code == 400)
A.post(f'{B}/admin/api/site-content', json={'payment_online_enabled': '0'})

# ── 每間空間的預約方式與自訂時段 ──
own = {'blocks': [{'id': 'm1', 'name': '上午', 'start': '09:00', 'end': '12:00', 'price': 111},
                  {'id': 'a1', 'name': '下午', 'start': '13:00', 'end': '17:00', 'price': 222}],
       'combos': [{'name': '全日', 'blocks': ['m1', 'a1'], 'price': 300}]}
r = A.post(f'{B}/admin/api/rooms', json={'name': 'QA時段室', 'room_type': 't', 'capacity': 4, 'hourly_rate': 100,
                                          'allow_hourly': False, 'allow_block': True, 'block_config': json.dumps(own, ensure_ascii=False)})
brid = j(r).get('id'); ok('預約方式', '新增只開放時段的空間', r.status_code == 201, r.text)
bl = j(requests.get(f'{B}/api/rooms/{brid}/blocks?date={tw_date(60)}'))
ok('預約方式', '前台讀到此空間自訂的時段', [b['name'] for b in bl.get('blocks', [])] == ['上午', '下午'], bl)
ok('預約方式', '自訂組合價', j(requests.get(f'{B}/api/rooms/{brid}/block-quote?blocks=m1,a1')).get('price') == 300)
ok('預約方式', '只開放時段時，按小時預約被擋', book(M, room_id=brid, date=tw_date(60), start_time='09:00', end_time='11:00').status_code == 400)
r = book(M, room_id=brid, date=tw_date(60), blocks=['m1'])
ok('預約方式', '時段預約成立且金額正確', r.status_code == 201 and j(r).get('booking', {}).get('total_price') == 111, r.text)
ok('預約方式', '防呆：兩種都關閉被擋', A.put(f'{B}/admin/api/rooms/{brid}', json={'allow_hourly': False, 'allow_block': False}).status_code == 400)
A.put(f'{B}/admin/api/rooms/{brid}', json={'allow_hourly': True, 'allow_block': False})
ok('預約方式', '關閉時段後，時段預約被擋', book(M, room_id=brid, date=tw_date(61), blocks=['a1']).status_code == 400)

# ── 封鎖整天：日曆灰色、時段顯示「不開放」 ──
DC = tw_date(120)
A.post(f'{B}/admin/api/blocked-slots', json={'date': DC, 'start_time': '00:00', 'end_time': '23:59', 'reason': 'QA 公休'})
cd = j(requests.get(f'{B}/api/rooms/{rid}/closed-dates?days=180'))
ok('封鎖', '整天封鎖的日期出現在不開放清單', DC in cd.get('closed', []), cd)
ok('封鎖', '未封鎖的日期不在清單', tw_date(121) not in cd.get('closed', []))
bs = j(requests.get(f'{B}/api/rooms/{rid}/blocks?date={DC}')).get('blocks', [])
ok('封鎖', '封鎖日時段標示「不開放」（不是額滿）', bs and all(b['status'] == 'closed' for b in bs), [b.get('status') for b in bs])

# ── 預約限制 ──
L = requests.Session()
A.post(f'{B}/admin/api/members', json={'name': '限制測試', 'email': 'lim@x.tw', 'phone': '0966111222', 'password': 'pw123456'})
L.post(f'{B}/api/members/login', json={'account': 'lim@x.tw', 'password': 'pw123456'})
def lbook(date, **kw):
    return book(L, room_id=rid, date=date, name='限制測試', phone='0966111222', email='lim@x.tw', **kw)
A.post(f'{B}/admin/api/site-content', json={'booking_min_days_ahead': '1', 'booking_max_days_ahead': '1'})
ok('預約限制', '只能訂隔天：今天被擋', lbook(tw_date(0)).status_code == 400)
ok('預約限制', '只能訂隔天：後天被擋', lbook(tw_date(2)).status_code == 400)
ok('預約限制', '前台讀得到日期範圍', j(requests.get(f'{B}/api/site-content')).get('booking_max_days_ahead') == '1')
A.post(f'{B}/admin/api/site-content', json={'booking_min_days_ahead': '0', 'booking_max_days_ahead': '0', 'booking_limit_active': '2'})
r1, r2 = lbook(tw_date(70)), lbook(tw_date(71))
r3 = lbook(tw_date(72))
ok('預約限制', '同時最多保留 2 筆：第 3 筆被擋', r1.status_code == 201 and r2.status_code == 201 and r3.status_code == 400 and '2 筆' in j(r3).get('error', ''), (r1.status_code, r2.status_code, r3.text))
L.post(f"{B}/api/bookings/{j(r1)['booking']['id']}/cancel")
ok('預約限制', '取消一筆後可再訂', lbook(tw_date(72)).status_code == 201)
A.post(f'{B}/admin/api/site-content', json={'booking_limit_active': '0', 'booking_limit_per_day': '1'})
ok('預約限制', '同一天最多 1 次', lbook(tw_date(71), **({'start_time': '19:00', 'end_time': '20:00'} if MODE == 'hourly' else {'blocks': ['night']})).status_code == 400)
A.post(f'{B}/admin/api/site-content', json={'booking_limit_per_day': '0', 'booking_limit_per_month': '1'})
_m = tw_date(200)[:7]
r = lbook(_m + '-03'); r2 = lbook(_m + '-04')
ok('預約限制', '每月最多 1 次：同月第 2 次被擋', r.status_code == 201 and r2.status_code == 400, (r.text[:80], r2.text[:120]))
ok('預約限制', '後台代客預約不受限制', A.post(f'{B}/admin/api/bookings', json={'room_id': rid, 'date': _m + '-05', 'start_time': '09:00', 'end_time': '10:00', 'name': '限制測試', 'phone': '0966111222'}).status_code in (200, 201))
A.post(f'{B}/admin/api/site-content', json={'booking_limit_per_month': '0'})

# ── 預約須知 10 條／輪播／Logo／網站標題 ──
A.post(f'{B}/admin/api/site-content', json={'notice_10': 'QA第十條', 'hero_slides': '["/static/uploads/qa.jpg"]', 'show_nav_logo': '1', 'site_title': 'QA網站標題'})
_sc = j(requests.get(f'{B}/api/site-content'))
ok('文字內容', '預約須知第 10 條', _sc.get('notice_10') == 'QA第十條')
ok('文字內容', '首頁輪播照片設定', _sc.get('hero_slides') == '["/static/uploads/qa.jpg"]')
ok('文字內容', '選單列 Logo 開關', _sc.get('show_nav_logo') == '1')
ok('文字內容', '網站標題寫入 <title>', '<title>QA網站標題</title>' in requests.get(f'{B}/').text)

# ── 會員停用天數／不可自行刪除帳號 ──
A.post(f'{B}/admin/api/members', json={'name': '停用測試', 'email': 'ns@x.tw', 'phone': '0966333444', 'password': 'pw123456'})
nsid = int(psql("select id from members where email='ns@x.tw'"))
N = requests.Session()
ok('會員停用', '會員不可自行刪除帳號', N.post(f'{B}/api/members/login', json={'account': 'ns@x.tw', 'password': 'pw123456'}).ok
   and N.delete(f'{B}/api/members/me', json={'password': 'pw123456'}).status_code == 403
   and psql(f"select count(*) from members where id={nsid}") == '1')
A.post(f'{B}/admin/api/members/{nsid}/block', json={'reason': 'QA停用', 'days': 7})
_r = requests.post(f'{B}/api/members/login', json={'account': 'ns@x.tw', 'password': 'pw123456'})
ok('會員停用', '停用 7 天：登入被擋並顯示期限與原因', _r.status_code == 403 and '至 ' in j(_r).get('error', '') and 'QA停用' in j(_r).get('error', ''), _r.text)
ok('會員停用', '停用到期日', psql(f"select block_until from members where id={nsid}") == tw_date(6))
A.post(f'{B}/admin/api/members/{nsid}/unblock')
ok('會員停用', '解除停用後清除期限', psql(f"select is_blocked::text || '|' || coalesce(block_until,'') from members where id={nsid}") in ('false|', 'f|'))

# ── 預約未到自動停用 ──
N = requests.Session(); N.post(f'{B}/api/members/login', json={'account': 'ns@x.tw', 'password': 'pw123456'})
A.post(f'{B}/admin/api/site-content', json={'noshow_auto_suspend': '1', 'noshow_limit_per_month': '2', 'noshow_suspend_days': '60'})
_nm = tw_date(240)[:7]
def nbook(day):
    kw = {'start_time': '13:00', 'end_time': '14:00'} if MODE == 'hourly' else {}
    return book(N, date=f'{_nm}-{day}', name='停用測試', phone='0966333444', email='ns@x.tw', **kw)
_b1, _b2 = nbook('10'), nbook('11')
ok('預約未到', '建立兩筆預約', _b1.status_code == 201 and _b2.status_code == 201, (_b1.text[:120], _b2.text[:120]))
_id1, _id2 = j(_b1).get('booking', {}).get('id'), j(_b2).get('booking', {}).get('id')
_r = A.post(f'{B}/admin/api/bookings/{_id1}/no_show')
ok('預約未到', '第 1 次：標記未到、不停用', _r.ok and j(_r).get('count') == 1 and not j(_r).get('suspended'), _r.text)
ok('預約未到', '未到不能再取消', A.post(f'{B}/admin/api/bookings/{_id1}/cancel').status_code == 400)
ok('預約未到', '會員不能取消未到的預約', N.post(f'{B}/api/bookings/{_id1}/cancel').status_code == 400)
_r = A.post(f'{B}/admin/api/bookings/{_id2}/no_show')
ok('預約未到', '當月第 2 次：自動停用 60 天', _r.ok and j(_r).get('count') == 2 and (j(_r).get('suspended') or {}).get('until') == tw_date(59), _r.text)
_r = requests.post(f'{B}/api/members/login', json={'account': 'ns@x.tw', 'password': 'pw123456'})
ok('預約未到', '停用後無法登入，原因寫明未到', _r.status_code == 403 and '未到' in j(_r).get('error', ''), _r.text)
_r = A.post(f'{B}/admin/api/bookings/{_id2}/undo_no_show')
ok('預約未到', '取消未到：改回已確認並提示仍停用', _r.ok and j(_r).get('member_blocked') is True and psql(f"select status from bookings where id={_id2}") == 'confirmed', _r.text)
ok('預約未到', '已確認的預約不能重複取消未到', A.post(f'{B}/admin/api/bookings/{_id2}/undo_no_show').status_code == 400)
A.post(f'{B}/admin/api/members/{nsid}/unblock')

# ── 優惠券 ──
r = A.post(f'{B}/admin/api/coupons', json={'code': 'QA100', 'name': 'QA折100', 'discount_type': 'fixed', 'discount_value': 100, 'is_active': True})
ok('優惠券', '新增', r.ok, r.text); cid = int(psql("select id from coupons where code='QA100'"))
ok('優惠券', '防呆：百分比超過 100 被擋', A.post(f'{B}/admin/api/coupons', json={'code': 'P150', 'name': 'x', 'discount_type': 'percent', 'discount_value': 150}).status_code == 400)
ok('優惠券', '發放給會員', A.post(f'{B}/admin/api/coupons/{cid}/issue', json={'member_ids': [mid]}).ok)
ok('優惠券', '會員看到', any(c['code'] == 'QA100' for c in j(M.get(f'{B}/api/member/coupons'))))
r = book(M, date=tw_date(46), coupon_code='QA100')
ok('優惠券', '預約時折抵', r.status_code == 201 and j(r).get('booking', {}).get('discount_amount') == 100, r.text)

# ── 點數／掃碼／兌換 ──
ok('點數', '手動加點', A.post(f'{B}/admin/api/members/{mid}/points', json={'points': 500, 'description': 'QA'}).ok)
ok('點數', '防呆：扣點超過餘額被擋', A.post(f'{B}/admin/api/members/{mid}/points', json={'points': -999999}).status_code == 400)
mn = psql(f"select lpad(id::text,10,'0') from members where id={mid}")
ok('掃碼', '查詢會員', A.get(f'{B}/admin/api/scan/member?code={mn}').ok)
ok('掃碼', '累點', A.post(f'{B}/admin/api/scan/earn-points', json={'member_id': mid, 'amount': 300, 'note': 'QA'}).ok)
A.post(f'{B}/admin/api/redemption/items', json={'name': 'QA商品', 'points_cost': 50, 'stock': 3, 'is_active': True})
iid = int(psql("select id from redemption_items where name='QA商品'"))
ok('兌換', '會員兌換', M.post(f'{B}/api/redemption/redeem', json={'item_id': iid}).ok)
r = A.delete(f'{B}/admin/api/redemption/items/{iid}')
ok('兌換', '刪除已被兌換的商品 → 改為停用', r.ok and j(r).get('deactivated'))

# ── 客服 ──
A.post(f'{B}/admin/api/site-content', json={'show_chat_widget': '0'})
ok('客服', '關閉聊天視窗後無法建立對話', requests.post(f'{B}/api/chat/session', json={'session_key': 'qa_' + secrets.token_hex(12)}).status_code == 403)
ok('客服', '關閉聊天視窗後 AI 不回應', requests.post(f'{B}/api/ai-chat', json={'messages': [{'role': 'user', 'content': '你好'}]}).status_code == 403)
A.post(f'{B}/admin/api/site-content', json={'show_chat_widget': '1', 'ai_auto_reply': '0'})
r = requests.post(f'{B}/api/ai-chat', json={'messages': [{'role': 'user', 'content': '請問怎麼查預約'}]})
ok('客服', '關閉 AI 自動回覆時只回固定訊息', r.ok and '客服人員將盡快回覆' in j(r).get('reply', ''), r.text)
A.post(f'{B}/admin/api/site-content', json={'ai_auto_reply': '1'})
sk = 'qa_' + secrets.token_hex(12)
requests.post(f'{B}/api/chat/session', json={'session_key': sk, 'visitor_name': 'QA訪客'})
requests.post(f'{B}/api/chat/message', json={'session_key': sk, 'content': '你好'})
requests.post(f'{B}/api/chat/message', json={'session_key': sk, 'role': 'bot', 'content': 'AI 自動回覆測試'})
sid = next((x['id'] for x in j(A.get(f'{B}/admin/api/chat/sessions?show=active')) if x['visitor_name'] == 'QA訪客'), None)
ok('客服', 'AI 回覆記為 AI（不會被當成客人訊息）', psql(f"select role from chat_messages where content='AI 自動回覆測試'") == 'assistant')
ok('客服', '後台看到對話', sid)
A.post(f'{B}/admin/api/chat/sessions/{sid}/mode', json={'is_human_mode': True})
A.post(f'{B}/admin/api/chat/sessions/{sid}/reply', json={'content': '您好，請問需要什麼協助？'})
ok('客服', '訪客收到真人回覆', '協助' in json.dumps(j(requests.get(f'{B}/api/chat/poll?session_key={sk}&after_id=0')), ensure_ascii=False))
ok('客服', '刪除對話', A.delete(f'{B}/admin/api/chat/sessions/{sid}').ok)

# ── LINE 聊天預約 ──
send = line_sender('U' + 'c' * 32)
A.post(f'{B}/admin/api/members', json={'name': 'LINE客', 'phone': '0922222222', 'email': 'line@x.tw', 'password': 'pw123456'})
D2 = tw_date(50)
codes = [send(t) for t in ['綁定 0922222222', '預約', f'選房間 {rid}', D2.replace('-', '/')]]
if MODE == 'hourly':
    ok('LINE', '按小時：進入選時段', codes[-1] == (200, 'select_slot'), codes)
    codes += [send(t) for t in ['選時段 13:00 14:00', 'LINE客', 'line@x.tw', '確認送出預約']]
else:
    ok('LINE', '時段制：進入選時段', codes[-1] == (200, 'select_blocks'), codes)
    codes += [send(t) for t in ['選時段 morning', '選時段 afternoon', '確定時段', 'LINE客', 'line@x.tw', '確認送出預約']]
lb = [x for x in j(A.get(f'{B}/admin/api/bookings')) if x['customer_phone'] == '0922222222']
ok('LINE', '預約成立並同步後台', len(lb) == 1, codes)

# ── 同時搶訂 ──
sess = []
for i in range(8):
    A.post(f'{B}/admin/api/members', json={'name': f'R{i}', 'email': f'r{i}@x.tw', 'phone': f'09880000{i:02d}', 'password': 'pw123456'})
    s = requests.Session(); s.post(f'{B}/api/members/login', json={'account': f'r{i}@x.tw', 'password': 'pw123456'}); sess.append((i, s))
res = []; bar = threading.Barrier(len(sess))
def race(i, s):
    bar.wait()
    res.append(book(s, date=tw_date(55), name=f'R{i}', phone=f'09880000{i:02d}', email=f'r{i}@x.tw').status_code)
th = [threading.Thread(target=race, args=x) for x in sess]; [t.start() for t in th]; [t.join() for t in th]
ok('搶訂', '8 人同時訂同一時段只成立 1 筆', sorted(res).count(201) == 1, sorted(res))

# ── 權限與紀錄 ──
A.post(f'{B}/admin/api/accounts', json={'username': 'qastaff', 'password': 'pw123456', 'role': 'staff', 'display_name': 'QA員工', 'permissions': ['bookings'], 'is_active': True})
S = requests.Session(); S.post(f'{B}/admin/api/login', json={'username': 'qastaff', 'password': 'pw123456'})
ok('權限', '員工不能刪登入紀錄', S.delete(f'{B}/admin/api/login-logs/1').status_code == 403)
def staff(name, perms, role='staff'):
    A.post(f'{B}/admin/api/accounts', json={'username': name, 'password': 'pw123456', 'role': role, 'permissions': perms})
    x = requests.Session(); x.post(f'{B}/admin/api/login', json={'username': name, 'password': 'pw123456'}); return x
_mid = j(A.post(f'{B}/admin/api/members', json={'name': 'QA權限', 'email': 'qaperm@example.com', 'phone': '0911222333'}))['member']['id']
MU = f'{B}/admin/api/members/{_mid}'
MEMBER_OPS = {
    'members.bookings': lambda s: s.get(f'{MU}/bookings'),
    'members.create':   lambda s: s.post(f'{B}/admin/api/members', json={}),          # 有權限時回 400（沒填姓名）
    'members.edit':     lambda s: s.patch(MU, json={'name': 'QA權限', 'email': 'qaperm@example.com', 'phone': '0911222333'}),
    'members.area':     lambda s: s.patch(MU, json={'show_member_area': True}),
    'members.vip':      lambda s: s.patch(f'{MU}/vip', json={'vip_discount': 0}),
    'members.block':    lambda s: s.post(f'{MU}/unblock'),
    'members.delete':   lambda s: s.delete(MU),
}
ok('會員權限', '沒有會員管理權限：看不到會員列表', S.get(f'{B}/admin/api/members').status_code == 403)
V = staff('qaview', ['members'])
vc = {k: f(V).status_code for k, f in MEMBER_OPS.items()}
ok('會員權限', '只勾會員管理：所有操作都被後端拒絕', set(vc.values()) == {403}, vc)
vm = next((m for m in j(V.get(f'{B}/admin/api/members')) if m['id'] == _mid), {})
ok('會員權限', '只勾會員管理：看得到列表但聯絡資料遮蔽', vm.get('email') == 'qa***@example.com' and vm.get('phone') == '0911***333', vm)
CT = staff('qacontact', ['members', 'members.contact'])
ok('會員權限', '勾選完整聯絡資料後不遮蔽', any(m['phone'] == '0911222333' for m in j(CT.get(f'{B}/admin/api/members'))))
ok('會員權限', '只有細項、沒勾會員管理：無效', staff('qaorphan', ['members.delete']).delete(MU).status_code == 403)
for _i, _p in enumerate(MEMBER_OPS):   # 刪除排最後
    x = staff(f'qaop{_i}', ['members', _p])
    got = {k: f(x).status_code for k, f in MEMBER_OPS.items() if k != _p}
    ok('會員權限', f'只勾 {_p}：只能做這一項', set(got.values()) == {403} and MEMBER_OPS[_p](x).status_code in (200, 400), got)
ok('會員權限', '一般員工不能改帳號權限', V.get(f'{B}/admin/api/accounts').status_code == 403)
AM = staff('qaaccmgr', ['accounts', 'members'], 'admin')
_ids = {u['username']: u['id'] for u in j(A.get(f'{B}/admin/api/accounts'))}
AU = f'{B}/admin/api/accounts'
ok('會員權限', '帳號管理員不能替自己加權限', AM.put(f"{AU}/{_ids['qaaccmgr']}", json={'permissions': ['accounts', 'members', 'members.delete']}).status_code == 403)
ok('會員權限', '帳號管理員不能升自己為超級管理員', AM.put(f"{AU}/{_ids['qaaccmgr']}", json={'role': 'superadmin'}).status_code == 403)
ok('會員權限', '帳號管理員不能改超級管理員密碼', AM.put(f"{AU}/{_ids['admin']}", json={'password': 'hacked123'}).status_code == 403)
ok('會員權限', '帳號管理員不能建立更高權限帳號', AM.post(AU, json={'username': 'qaup', 'password': 'pw123456', 'role': 'admin'}).status_code == 403)
ok('會員權限', '帳號管理員可管理權限較低的帳號', AM.put(f"{AU}/{_ids['qaview']}", json={'display_name': 'x'}).status_code == 200)
ok('會員權限', '被拒絕後權限沒有改變', next(u for u in j(A.get(AU)) if u['username'] == 'qaaccmgr')['permissions'] == ['accounts', 'members'])
# ── 各頁面的後端權限：每一支後台 API × 每一種頁面權限 ──
import re, types
from concurrent.futures import ThreadPoolExecutor
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
def _rules():
    """不啟動網站，直接讀 features/permissions.py 的對照表。"""
    dummy = types.SimpleNamespace(before_request=lambda f: f)
    sys.modules['app'] = types.SimpleNamespace(app=dummy)
    fl = types.ModuleType('flask'); fl.request = None; old = sys.modules.get('flask'); sys.modules['flask'] = fl
    try:
        ns = {}; exec(open(f'{_root}/features/permissions.py', encoding='utf-8').read(), ns); return ns
    finally:
        del sys.modules['app']; sys.modules.pop('flask')
        if old: sys.modules['flask'] = old
P = _rules(); RULES = P['RULES']
src = [f'{_root}/app.py'] + [f'{_root}/features/{f}' for f in os.listdir(f'{_root}/features') if f.endswith('.py')]
routes = {(m, u) for f in src for u, rest in re.findall(r"^@(?:A\.)?app\.route\('(/admin/api/[^']+)'(.*)\)", open(f, encoding='utf-8').read(), re.M)
          for m in (re.findall(r"'([A-Z]+)'", rest) or ['GET'])} - {('POST', '/admin/api/login'), ('POST', '/admin/api/logout')}
ok('頁面權限', f'{len(routes)} 支後台 API 全部已登記權限', len(routes) > 70 and routes == set(RULES), routes ^ set(RULES))
def hit(s, m, u, **kw):
    u = re.sub(r'<uid>', 'nouser', re.sub(r'<int:\w+>', '999999', u))
    return s.request(m, B + u, **({'json': {}} if m != 'GET' and not kw else kw)).status_code
none = staff('qanone', [])
bad = {k: c for k, n in RULES.items() if n != P['ANY'] and (c := hit(none, *k)) != 403}
ok('頁面權限', '沒有任何權限的帳號：全部被擋', not bad, bad)
bad = {k: c for k in RULES if (c := hit(requests, *k)) != 401}
ok('頁面權限', '未登入：全部 401', not bad, bad)
PAGES = sorted({p for n in RULES.values() if isinstance(n, tuple) and not callable(n) for p in n})
def only(p):
    x = staff(f'qapg_{p}', [p]); out = {}
    for k, n in RULES.items():
        if isinstance(n, tuple):
            c = hit(x, *k)
            if (c == 403) == (p in n) or c >= 500: out[(p,) + k] = c
    return out
with ThreadPoolExecutor(4) as ex: bad = {k: v for d in ex.map(only, PAGES) for k, v in d.items()}
ok('頁面權限', f'{len(PAGES)} 種單一頁面權限：只能用該頁的 API', not bad, bad)
SC = f'{B}/admin/api/site-content'
def one(p): x = requests.Session(); x.post(f'{B}/admin/api/login', json={'username': f'qapg_{p}', 'password': 'pw123456'}); return x
def sc(s, **kw): return s.post(SC, json=kw).status_code
CO, PY, SN, BL, RM, LC = one('content'), one('payment'), one('scan'), one('blocked'), one('rooms'), staff('qalc', ['linecontent'])
ok('頁面權限', '文字內容不能改付款設定', sc(CO, payment_config='{}') == 403 and sc(CO, payment_online_enabled='1') == 403)
ok('頁面權限', '夾帶其他頁欄位整筆拒絕', sc(CO, footer_text='HACK', payment_config='{}') == 403 and j(A.get(SC)).get('footer_text') != 'HACK')
ok('頁面權限', '各頁能存自己的設定', [sc(CO, hero_badge='x'), sc(PY, payment_timeout_minutes='30'), sc(SN, points_per_amount='10'), sc(LC, line_ai_hint='x')] == [200] * 4)
ok('頁面權限', 'LINE 訊息文字不能改網站文字', sc(LC, hero_badge='x') == 403)
A.post(SC, json={'payment_config': json.dumps({'ecpay': {'hash-key': 'SECRETKEY'}})})
ok('頁面權限', '金流金鑰只有付款設定權限看得到', 'SECRETKEY' not in CO.get(SC).text and 'SECRETKEY' in PY.get(SC).text)
RU = f'{B}/admin/api/rooms/{rid}'; _tc = next(x for x in j(A.get(f'{B}/admin/api/rooms')) if x['id'] == rid).get('time_config') or ''
ok('頁面權限', '封鎖時段只能改空間的時段設定', BL.put(RU, json={'time_config': _tc}).ok and BL.put(RU, json={'time_config': _tc, 'hourly_rate': 1}).status_code == 403)
ok('頁面權限', '會議室管理可改空間', RM.put(RU, json={'floor': '1F'}).ok)
ll = j(CO.get(f'{B}/admin/api/login-logs?per=200')).get('logs', [])
ok('頁面權限', '沒有登入紀錄權限：只看得到自己的', ll and {l['username'] for l in ll} == {'qapg_content'}, len(ll))
A.post(f'{B}/admin/api/accounts', json={'username': 'qamgr', 'password': 'pw123456', 'role': 'manager'})
_mg = next((u for u in j(A.get(f'{B}/admin/api/accounts')) if u['username'] == 'qamgr'), {})
ok('頁面權限', '店長角色可儲存並自動帶入預設權限', _mg.get('role') == 'manager' and 'rooms' in _mg.get('permissions', []), _mg)
ok('頁面權限', '舊帳號有文字內容的已自動帶入 LINE 訊息文字', psql("select count(*) from admin_users where username not like 'qa%' and role<>'superadmin' and permissions like '%\"content\"%' and permissions not like '%linecontent%'") == '0')
codes = [requests.post(f'{B}/admin/api/login', json={'username': 'nobody', 'password': 'x'}).status_code for _ in range(6)]
ok('安全', '後台登入失敗 5 次後鎖定', codes[-1] == 429, codes)
au = j(A.get(f'{B}/admin/api/audit-logs?q=優惠券'))
ok('操作紀錄', '後台新增優惠券有記錄', au.get('total', 0) >= 1, au)
au2 = j(A.get(f'{B}/admin/api/audit-logs?user=admin&q=會員'))
ok('操作紀錄', '密碼內容已遮蔽', all('pw123456' not in l['detail'] for l in au2.get('logs', [])))

# ── 訂單編號 ──
def _abk(i, h=9): return A.post(f'{B}/admin/api/bookings', json={'room_id': rid, 'date': tw_date(200 + i), 'start_time': f'{h:02d}:00', 'end_time': f'{h + 1:02d}:00', 'name': '編號', 'phone': '0955000444'})
_b3 = [_abk(i) for i in range(3)]; _first = int(psql("select min(id) from bookings where customer_phone='0955000444'"))
A.delete(f'{B}/admin/api/bookings/{_first}'); r = _abk(3)
ok('訂單編號', '刪除當天較早的預約後，仍可繼續預約', all(x.ok for x in _b3) and r.ok, r.text[:200])
with ThreadPoolExecutor(12) as ex: _rn = [x.status_code for x in ex.map(lambda i: _abk(10 + i), range(12))]
ok('訂單編號', '12 筆不同日期同時預約全部成功、編號不重複', all(c in (200, 201) for c in _rn), _rn)
psql("delete from bookings where customer_phone='0955000444'")

# ── 會員權益（條款寫的都要做到）──
_bt0 = j(A.get(TS)); _today = datetime.now(timezone.utc) + timedelta(hours=8)
def cron(t='member-daily'): return j(requests.post(f'{B}/internal/cron/{t}', headers={'X-Cron-Token': open(os.environ['CRON_TOKEN_FILE']).read().strip()}))
def tset(**k): return A.post(TS, json={**_bt0, **k})
def newm(tag, phone, bday=''):
    c = requests.Session(); c.post(f'{B}/api/members/register', json={'name': f'權益{tag}', 'email': f'ben{tag}@x.tw'.lower(), 'phone': phone, 'password': 'pw123456', 'privacy_agree': True})
    psql(f"update members set is_verified_email=true, birthday='{bday}' where phone='{phone}'")
    c.post(f'{B}/api/members/login', json={'account': f'ben{tag}@x.tw'.lower(), 'password': 'pw123456'})
    return c, int(psql(f"select id from members where phone='{phone}'"))
def cps(c): return j(c.get(f'{B}/api/member/coupons'))
def me(c): return j(c.get(f'{B}/api/members/me')).get('membership', {})
def pay(m, amt, ago, bid='null'): psql(f"insert into point_transactions(member_id,type,points,amount,description,booking_id,created_at) values({m},'earn',0,{amt},'QA',{bid},now()+interval '8 hour'-interval '{ago}')")
ok('權益', '每日排程需要密碼', requests.post(f'{B}/internal/cron/member-daily').status_code == 403)
A.post(f'{B}/admin/api/site-content', json={'points_per_amount': '10', 'auto_confirm': '0', 'booking_max_days_ahead': '0'}); _bt0 = j(A.get(TS))
tset(weekly_discount='')
_mon = next(d for d in (tw_date(i) for i in range(50, 60)) if datetime.strptime(d, '%Y-%m-%d').weekday() == 0); _tue = (datetime.strptime(_mon, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')
_tm1 = _today.strftime('%m'); W, wid = newm('W', '0922000001')
jc = cps(W)
ok('入會禮', '金額與門檻同條款設定，且只發一張', len(jc) == 1 and jc[0]['discount_value'] == float(_bt0['join_coupon_amount']) and jc[0]['min_spend'] == float(_bt0['join_coupon_min']) and not jc[0]['end_date'], jc)
ok('入會禮', '沒獲贈的會員輸入代碼也不能用', not j(M.get(f'{B}/api/coupon/validate?code={jc[0]["code"]}&amount=5000')).get('valid') and M.post(f'{B}/api/member/coupons/claim', json={'code': jc[0]['code']}).status_code == 400)
ok('入會禮', '新會員不能再重複領舊的 WELCOME100', W.post(f'{B}/api/member/coupons/claim', json={'code': 'WELCOME100'}).status_code == 400)
def pv(c, amt, d, cp=''): return j(c.get(f'{B}/api/price-preview?amounts={amt}&date={d}&coupon={cp}&room_id={rid}'))
ok('週一三五', '沒設定折扣時不打折', pv(W, 1000, _mon)['total'] == 1000)
ok('週一三五', '防呆：折扣只能 1–99', tset(weekly_discount='150').status_code == 400)
tset(weekly_discount='90', weekly_discount_min='777')
ok('週一三五', '滿額週一 9 折；未滿額、週二原價', (pv(W, 1000, _mon)['total'], pv(W, 700, _mon)['total'], pv(W, 1000, _tue)['total']) == (900, 700, 1000), pv(W, 1000, _mon))
ok('週一三五', '拆單逐筆計算、券只折一次', pv(W, '1000,700', _mon, jc[0]['code'])['total'] == 900 + 700 - int(jc[0]['discount_value']), pv(W, '1000,700', _mon, jc[0]['code']))
psql(f"update rooms set hourly_rate=1000,allow_hourly=true,time_config=null where id={rid}"); psql("delete from blocked_slots")
def bk(c, d, s, e, **k): return c.post(f'{B}/api/book', json={'room_id': rid, 'date': d, 'start_time': s, 'end_time': e, 'name': '權益', 'phone': '0922000001', 'email': 'benw@x.tw', **k})
r = bk(W, _mon, '09:00', '10:00', coupon_code=jc[0]['code']); b = j(r).get('booking', {})
ok('週一三五', '實際訂單與試算金額一致（可疊加優惠券）', r.status_code == 201 and b['total_price'] == pv(W, 1000, _mon)['total'] - int(jc[0]['discount_value']) and '週一/三/五' in b['coupon_code'], r.text)
ok('入會禮', '用過就不能再用', bk(W, _tue, '09:00', '10:00', coupon_code=jc[0]['code']).status_code == 400 and cps(W)[0]['is_used'])
W.post(f'{B}/api/bookings/{b["id"]}/cancel', json={})
ok('入會禮', '取消預約後退還', not cps(W)[0]['is_used'], cps(W))
_u0 = psql(f"select used_count from coupons where code='{jc[0]['code']}'")
with ThreadPoolExecutor(6) as ex: _rs = list(ex.map(lambda i: bk(W, tw_date(61 + i), '09:00', '10:00', coupon_code=jc[0]['code']).status_code, range(6)))
ok('優惠券', '同一張券同時送 6 筆：只有 1 筆成功', _rs.count(201) == 1 and set(_rs) == {201, 400} and int(psql(f"select used_count from coupons where code='{jc[0]['code']}'")) == int(_u0) + 1, _rs)
psql(f"update members set vip_discount=80 where id={wid}")
ok('週一三五', '有鼎極卡時擇優不重複打折', pv(W, 1000, _mon)['total'] == 800 and 'VIP' in pv(W, 1000, _mon)['auto_label'])
psql(f"update members set vip_discount=0 where id={wid}"); psql("delete from bookings where customer_phone='0922000001'")
psql(f"update rooms set allow_block=true where id={rid}"); _lu = line_sender('Uqaben'); _lu('你好'); _lr = {}
_bc = j(requests.get(f'{B}/api/rooms/{rid}/blocks?date={_mon}'))['blocks'][0]
for _nm_, _ex in (('小時制', {'start_time': '19:00', 'end_time': '20:00'}), ('時段制', {'blocks': [_bc['id']], 'start_time': _bc['start'], 'end_time': _bc['end']})):
    _js = json.dumps({'step': 'confirm', 'last_step_at': (datetime.now(timezone.utc) + timedelta(hours=8)).replace(tzinfo=None).isoformat(), 'room_id': rid, 'room_name': 'QA', 'date': _mon, 'hourly_rate': 1000, 'name': '權益', 'phone': '0922000001', 'email': 'benw@x.tw', **_ex})
    psql("delete from bookings where customer_phone='0922000001'"); psql(f"update line_users set booking_session='{_js}' where line_user_id='Uqaben'"); _lu('確認送出預約')
    _lr[_nm_] = psql("select original_price||'/'||total_price||'/'||coupon_code from bookings where customer_phone='0922000001'")
_want = float(_bc['price']); _bw = f"{int(_want)}/{int(_want - round(_want * 0.1)) if _want >= 777 else int(_want)}/"
ok('週一三五', 'LINE 下單也套用同樣折扣', _lr['小時制'].startswith('1000/900/週一') and _lr['時段制'].startswith(_bw), (_lr, _bw))
psql("delete from bookings where customer_phone='0922000001'")
q = j(requests.get(f'{B}/api/rooms/{rid}/block-quote?blocks=&date={_mon}')); ok('週一三五', '時段報價含折扣欄位', {'price', 'total', 'discount', 'discount_label'} <= set(q), q)

G_, gid_ = newm('G', '0922000002', f'1990-{_tm1}-15')
pay(gid_, float(_bt0['green_threshold']), '1 day')
ok('會籍', '達門檻升綠卡，有效期 2 年', me(G_).get('tier') == 'green' and me(G_)['expires'][:4] == str((_today - timedelta(days=1)).year + int(float(_bt0['green_validity_years']))), me(G_))
gc = [c for c in cps(G_) if 'JOIN' not in c['code']]; on = [c for c in gc if not c['store_only']]; st = [c for c in gc if c['store_only']]
ok('生日禮', '綠卡：線上券金額正確＋門市券 2 張，限生日當月', len(on) == 1 and on[0]['discount_value'] == float(_bt0['bday_green_amount']) and on[0]['min_spend'] == float(_bt0['bday_green_min']) and len(st) == 2 and on[0]['start_date'][:7] == on[0]['end_date'][:7] == _today.strftime('%Y-%m'), gc)
cps(G_); cron(); ok('生日禮', '重複執行、重新整理都不會多發', len(cps(G_)) == 4, len(cps(G_)))
G_.patch(f'{B}/api/members/profile', json={'birthday': f'1991-{_tm1}-20'}); ok('生日禮', '改生日也不會重複領', len(cps(G_)) == 4)
ok('生日禮', '白卡只有線上券、沒有門市券', (lambda c: [x['discount_value'] for x in cps(c) if 'JOIN' not in x['code']] == [float(_bt0['bday_white_amount'])])(newm('B', '0922000003', f'1980-{_tm1}-01')[0]))
_om = '01' if _tm1 != '01' else '02'; ok('生日禮', '不是生日月份不會發', len(cps(newm('N', '0922000004', f'1980-{_om}-01')[0])) == 1)
ok('門市券', '不能線上折抵', '門市' in j(G_.get(f'{B}/api/coupon/validate?code={st[0]["code"]}&amount=5000')).get('error', ''))
_sc = j(A.get(f'{B}/admin/api/scan/member?code={gid_}')).get('store_coupons', []); UC = f'{B}/admin/api/scan/use-coupon'
r1_, r2_ = A.post(UC, json={'id': _sc[0]['id']}), A.post(UC, json={'id': _sc[0]['id']})
ok('門市券', '店員核銷一張剩一張，同一張不能再核銷', len(_sc) == 2 and r1_.ok and len(j(r1_)['store_coupons']) == 1 and r2_.status_code == 400, (r1_.text, r2_.text))
_onid = psql(f"select mc.id from member_coupons mc join coupons c on c.id=mc.coupon_id where mc.member_id={gid_} and not c.store_only limit 1")
ok('門市券', '線上券不能在門市核銷；沒登入不能核銷', A.post(UC, json={'id': int(_onid)}).status_code == 400 and requests.post(UC, json={'id': 1}).status_code == 401)

_g, _k = float(_bt0['green_threshold']), float(_bt0['black_threshold'])
def tier_of(*pays):
    psql(f"delete from point_transactions where member_id={wid}"); psql(f"update members set created_at=now()-interval '20 year' where id={wid}")
    for amt, ago in pays: pay(wid, amt, ago)
    return me(W).get('tier')
ok('會籍', '綠卡滿 2 年沒續卡 → 白卡', tier_of((_g, '25 month')) == 'white', me(W))
ok('會籍', '綠卡期間再累積滿額 → 續卡', tier_of((_g, '25 month'), (_g, '12 month')) == 'green', me(W))
ok('會籍', '綠卡期間累計達黑卡門檻 → 黑卡', tier_of((_g, '20 month'), (_k - _g, '2 month')) == 'black', me(W))
ok('會籍', '黑卡到期：滿額續黑卡、滿綠卡門檻轉綠卡、都沒有轉白卡', (tier_of((_k, '25 month'), (_k, '3 month')), tier_of((_k, '25 month'), (_g, '3 month')), tier_of((_k, '25 month'))) == ('black', 'green', 'white'))
ok('會籍', '年限設 0＝永久有效', tset(green_validity_years='0').ok and tier_of((_g, '15 year')) == 'green'); tset()
def pts(): return int(psql(f'select points from members where id={wid}'))
tier_of((100, '61 month')); psql(f"insert into point_transactions(member_id,type,points,created_at) values({wid},'adjust',30,now()-interval '1 month')"); psql(f'update members set points=30 where id={wid}')
_n0 = len([c for c in cps(W)]); cron(); _cu = [c for c in cps(W) if not c['is_used']]
ok('會籍', '白卡 5 年沒消費 → 點數歸零、優惠券失效、帳號仍可登入', pts() == 0 and len(cps(W)) == _n0 and all(c['end_date'] and c['end_date'] < _today.strftime('%Y-%m-%d') for c in _cu) and W.get(f'{B}/api/members/me').ok, (pts(), _cu))
_e0 = psql(f"select count(*) from member_benefits where member_id={wid} and kind='white_end'"); cron(); ok('會籍', '終止只會執行一次', _e0 == '1' == psql(f"select count(*) from member_benefits where member_id={wid} and kind='white_end'"))

def setpts(rows, bal):
    psql(f"delete from point_transactions where member_id={wid}"); psql(f"delete from member_benefits where member_id={wid}"); psql(f"update members set points={bal}, created_at=now()-interval '1 year' where id={wid}")
    for t, p, ago in rows: psql(f"insert into point_transactions(member_id,type,points,created_at) values({wid},'{t}',{p},now()+interval '8 hour'-interval '{ago}')")
tset(points_expiry_months='24')
setpts([('earn', 100, '25 month'), ('earn', 50, '3 month'), ('spend', -30, '2 month')], 120); _ex = j(W.get(f'{B}/api/member/points'))['expiring']; cron()
ok('點數到期', '只扣到期且沒用完的（100−30＝70），新的 50 點保留', pts() == 50 and psql(f"select points from point_transactions where member_id={wid} and type='expire'") == '-70', pts())
cron(); ok('點數到期', '重複執行不會多扣，明細合計等於餘額', pts() == 50 == int(psql(f"select sum(points) from point_transactions where member_id={wid}")))
ok('點數到期', '會員中心顯示各年到期點數', sum(_ex.values()) == 120 and sum(j(W.get(f'{B}/api/member/points'))['expiring'].values()) == 50, _ex)
tset(points_expiry_months='0'); setpts([('earn', 100, '99 month')], 100); cron(); ok('點數到期', '設 0＝永久有效', pts() == 100 and j(W.get(f'{B}/api/member/points'))['expiring'] is None); tset()

_pm = (_today.replace(day=1) - timedelta(days=1)); _pp = _pm.strftime('%Y-%m'); psql('delete from bday_draws'); L_ = []
for i in range(3):
    c, x = newm(f'L{i}', f'092200001{i}', f'1985-{_pm:%m}-10'); L_.append((c, x))
    if i < 2: psql(f"insert into point_transactions(member_id,type,points,amount,created_at) values({x},'earn',1,100,'{_pp}-15')")
r = cron(); _w = json.loads(psql(f"select winners from bday_draws where period='{_pp}'") or '[]'); _ids = {x for _, x in L_[:2]}
_others = int(psql(f"select entrants from bday_draws where period='{_pp}'")) - 2
ok('生日抽獎', '只有生日當月有消費的白卡會員參加，抽出 1 名', r.get('winners') == 1 == len(_w) and _others >= 0 and _w[0]['id'] != L_[2][1], (r, _w))
_wc = next((c for c, x in L_ if x == _w[0]['id']), None)
ok('生日抽獎', '得獎者升綠卡、沒得獎的維持白卡', _others > 0 or (me(_wc)['tier'] == 'green' and [me(c)['tier'] for c, x in L_ if x != _w[0]['id']] == ['white'] * 2))
cron(); ok('生日抽獎', '每月只抽一次', json.loads(psql(f"select winners from bday_draws where period='{_pp}'")) == _w)
_bs = j(A.get(f'{B}/admin/api/benefits')); ok('生日抽獎', '後台看得到得獎名單', _bs['draws'][0]['winners'] == [_w[0]['name']], _bs)
ok('權益', '排程沒有錯誤', cron().get('errors') == 0)
psql(f"insert into redemption_items(name,points_cost,stock,is_active) values('QA搶兌',60,5,true)"); _ri = int(psql("select id from redemption_items where name='QA搶兌'")); psql(f"update members set points=100 where id={wid}")
with ThreadPoolExecutor(6) as ex: _rr = list(ex.map(lambda i: W.post(f'{B}/api/redemption/redeem', json={'item_id': _ri}).status_code, range(6)))
ok('兌換', '100 點同時兌換 60 點商品 6 次：只成功 1 次', _rr.count(200) == 1 and pts() == 40 and psql(f'select stock from redemption_items where id={_ri}') == '4', (_rr, pts()))
ok('權益', '有權益紀錄的會員可刪除', A.delete(f'{B}/admin/api/members/{gid_}?force=1').ok and A.delete(f'{B}/admin/api/members/{_w[0]["id"]}?force=1').ok)
A.post(TS, json=_bt0)

# ── 即時同步 ──
def _sync(c=A, u='/admin/api/sync'):
    time.sleep(1.2)   # 超過伺服器 1 秒共用快取
    return j(c.get(f'{B}{u}'))
def _chg(a, b): return {k for k in b if a.get(k) != b[k]}
ok('即時同步', '未登入不能查後台版本', requests.get(f'{B}/admin/api/sync').status_code == 401)
_a, _p = _sync(), _sync(requests, '/api/sync')
ok('即時同步', '只回傳短雜湊，不含資料內容', all(re.fullmatch('[0-9a-f]{16}', v) for v in [*_a.values(), *_p.values()]) and set(_p) == {'slots', 'rooms', 'settings'}, _p)
ok('即時同步', '沒有變動時版本不變', _sync(requests, '/api/sync') == _p and all(_a[k] == v for k, v in _sync().items()))
psql("insert into bookings(booking_number,room_id,customer_name,customer_phone,date,start_time,end_time,status,total_price,created_at) "
     f"values('SYNCQA',{rid},'同步測試','0900111222','2031-01-06','10:00','11:00','pending',0,now())")
_a2, _p2 = _sync(), _sync(requests, '/api/sync')
ok('即時同步', '新增預約：後台與前台時段都偵測得到', _chg(_a, _a2) == {'bookings'} and _chg(_p, _p2) == {'slots'}, (_chg(_a, _a2), _chg(_p, _p2)))
psql("update bookings set status='confirmed' where booking_number='SYNCQA'")
_a3 = _sync()
ok('即時同步', '只改狀態也偵測得到', _chg(_a2, _a3) == {'bookings'}, _chg(_a2, _a3))
psql("delete from bookings where booking_number='SYNCQA'")
_a4 = _sync()
ok('即時同步', '刪除預約也偵測得到', _a4['bookings'] == _a['bookings'])
A.post(f'{B}/admin/api/site-content', json={'hero_title': '同步測試標題'})
_p3 = _sync(requests, '/api/sync')
ok('即時同步', '改網站文字：前台偵測得到', 'settings' in _chg(_p, _p3), _chg(_p, _p3))

_t = time.time(); [requests.get(f'{B}/api/sync') for _ in range(20)]; _ms = (time.time() - _t) * 50
ok('即時同步', '同步查詢耗時平均低於 50 毫秒', _ms < 50, f'{_ms:.1f} ms')

# ── SEO ──
if V2_HOST:
    h = requests.get(f'{B}/', headers={'Host': V2_HOST}).text
    ok('SEO', '新版首頁有描述與分享卡片', 'og:title' in h and 'name="description"' in h and 'application/ld+json' in h)
ok('SEO', '預設不收錄：首頁回傳 noindex', 'noindex' in requests.get(f'{B}/').headers.get('X-Robots-Tag', ''))
ok('SEO', 'robots.txt 擋後台', 'Disallow: /admin' in requests.get(f'{B}/robots.txt').text)
A.post(f'{B}/admin/api/site-content', json={'search_indexing': '0'})
r0 = requests.get(f'{B}/')
ok('SEO', '關閉收錄：首頁回傳 noindex 標頭', 'noindex' in r0.headers.get('X-Robots-Tag', ''), r0.headers)
ok('SEO', '關閉收錄：robots 不擋爬取、不提供 sitemap', 'Sitemap:' not in requests.get(f'{B}/robots.txt').text and 'Disallow: /\n' not in requests.get(f'{B}/robots.txt').text)
ok('SEO', '關閉收錄：sitemap 不列網址', '<loc>' not in requests.get(f'{B}/sitemap.xml').text)
A.post(f'{B}/admin/api/site-content', json={'search_indexing': '1', 'google_verification_file': 'google0123abcd.html'})
ok('SEO', '開啟收錄：首頁無 noindex', 'noindex' not in requests.get(f'{B}/').headers.get('X-Robots-Tag', ''))
ok('SEO', 'Google 驗證檔可讀取', requests.get(f'{B}/google0123abcd.html').text == 'google-site-verification: google0123abcd.html')
ok('SEO', '後台一律 noindex', 'noindex' in requests.get(f'{B}/admin').headers.get('X-Robots-Tag', ''))
A.post(f'{B}/admin/api/site-content', json={'show_line_promo': '0'})
ok('LINE', '前台讀得到「加入 LINE 提示」開關', j(requests.get(f'{B}/api/site-content')).get('show_line_promo') == '0')
ok('SEO', 'sitemap.xml', '<urlset' in requests.get(f'{B}/sitemap.xml').text)

# ── 刪除（含歷史紀錄）──
r = A.delete(f'{B}/admin/api/members/{mid}?force=1')
ok('會員', '刪除有點數／優惠券／兌換紀錄的會員', r.ok, r.text)

bad = [x for x in R if not x[2]]
print(f'\n總計 {len(R)} 項：通過 {len(R) - len(bad)}，失敗 {len(bad)}')
for b in bad:
    print('  失敗：', b[0], b[1])
sys.exit(1 if bad else 0)
