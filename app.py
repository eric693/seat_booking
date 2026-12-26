# -*- coding: utf-8 -*-
import os
import json
import uuid
import hashlib
import hmac
import base64
import requests as http_requests
from datetime import datetime, timezone, timedelta
import secrets
from werkzeug.security import generate_password_hash, check_password_hash
import random

def tw_now():
    """回傳台灣時間（UTC+8）的 naive datetime，用於所有 default 時間欄位"""""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=8)
from flask import Flask, request, jsonify, send_from_directory, session, redirect, abort
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from sqlalchemy import func
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'meeting-room-booking-2026')

# 資料庫：優先用環境變數 DATABASE_URL（PostgreSQL），否則本地 SQLite
import sys
_default_db = 'sqlite:///meeting_rooms.db'
DATABASE_URL = os.environ.get('DATABASE_URL', _default_db)
# Render PostgreSQL URL 開頭是 postgres://，SQLAlchemy 2.x 要求 postgresql://
# 使用 psycopg3 (psycopg)，dialect 為 postgresql+psycopg
if DATABASE_URL.startswith('postgres://'):
    DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql+psycopg://', 1)
elif DATABASE_URL.startswith('postgresql://') and '+' not in DATABASE_URL.split('://')[0]:
    DATABASE_URL = DATABASE_URL.replace('postgresql://', 'postgresql+psycopg://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
# 資料庫重啟後連線池裡的舊連線會失效：取用前先檢查，避免第一個請求回 500
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True, 'pool_recycle': 1800}
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB

UPLOAD_FOLDER = os.environ.get('UPLOAD_DIR') or os.path.join(os.path.dirname(__file__), 'static', 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'heic', 'heif'}
_MIME_EXT = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/gif': 'gif',
             'image/webp': 'webp', 'image/heic': 'heic', 'image/heif': 'heif'}
CLOUDINARY_FOLDER = os.environ.get('CLOUDINARY_FOLDER', 'menyuyu')
# LINE 聊天預約方式：block＝時段制（早／午／晚）；hourly＝按小時選時段
LINE_BOOKING_MODE = os.environ.get('LINE_BOOKING_MODE', 'block').strip().lower()

CORS(app)
db = SQLAlchemy(app)

ADMIN_PASSWORD            = os.environ.get('ADMIN_PASSWORD', 'admin123')
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
LINE_CHANNEL_SECRET       = os.environ.get('LINE_CHANNEL_SECRET', '')

# ── 預約建立鎖（防止 race condition）──
import threading
_booking_locks: dict = {}
_booking_locks_lock = threading.Lock()

class _BookingGuard:
    """同一空間＋日期的預約互斥鎖。
    程序內用 threading.Lock；PostgreSQL 再加 pg_advisory_xact_lock，
    讓多個 gunicorn worker 之間也互斥（交易 commit／rollback 時自動釋放）。"""
    def __init__(self, tlock, key):
        self.tlock, self.key = tlock, key

    def acquire(self):
        self.tlock.acquire()
        try:
            if db.engine.dialect.name == 'postgresql':
                import zlib as _zlib
                db.session.execute(db.text('SELECT pg_advisory_xact_lock(:k)'),
                                   {'k': _zlib.crc32(self.key.encode())})
        except Exception:
            self.tlock.release()
            raise
        return True

    def release(self):
        self.tlock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def _get_booking_lock(room_id: int, date: str) -> '_BookingGuard':
    key = f'{room_id}:{date}'
    with _booking_locks_lock:
        if key not in _booking_locks:
            _booking_locks[key] = threading.Lock()
        return _BookingGuard(_booking_locks[key], f'booking:{key}')

# ── 速率限制（in-memory，重啟清空）──
from collections import defaultdict
import threading
_rate_lock   = threading.Lock()
_rate_store  = defaultdict(list)   # ip -> [timestamp, ...]

def _rate_check(key: str, max_hits: int, window_sec: int) -> bool:
    """回傳 True 表示允許；False 表示超過限制。"""
    now = datetime.now(timezone.utc).timestamp()
    with _rate_lock:
        hits = [t for t in _rate_store[key] if now - t < window_sec]
        if len(hits) >= max_hits:
            _rate_store[key] = hits
            return False
        hits.append(now)
        _rate_store[key] = hits
        return True
LINE_PUSH_URL  = 'https://api.line.me/v2/bot/message/push'
LINE_REPLY_URL = 'https://api.line.me/v2/bot/message/reply'
SITE_URL       = os.environ.get('SITE_URL', 'https://seat-booking-rlf2.onrender.com')
LIFF_URL       = os.environ.get('LIFF_URL', 'https://liff.line.me/2009193434-BpOSKuw9')
LIFF_ID        = os.environ.get('LIFF_ID', '')

OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '')
# ── Email 通知（Gmail API OAuth2 優先，SendGrid 次之）──────
SENDGRID_API_KEY     = os.environ.get('SENDGRID_API_KEY', '')
RESEND_API_KEY       = os.environ.get('RESEND_API_KEY', '')
GMAIL_USER           = os.environ.get('GMAIL_USER', '')
GMAIL_APP_PASS       = os.environ.get('GMAIL_APP_PASS', '')
MAIL_FROM            = os.environ.get('MAIL_FROM', GMAIL_USER)
# Gmail API OAuth2
GOOGLE_CLIENT_ID     = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')
GOOGLE_REFRESH_TOKEN = os.environ.get('GOOGLE_REFRESH_TOKEN', '')
USE_GMAIL_API  = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN)
USE_GMAIL      = bool(GMAIL_USER and GMAIL_APP_PASS) and not USE_GMAIL_API
USE_SENDGRID   = bool(SENDGRID_API_KEY) and not USE_GMAIL_API and not USE_GMAIL
USE_RESEND     = bool(RESEND_API_KEY) and not USE_GMAIL_API and not USE_GMAIL and not USE_SENDGRID
USE_EMAIL      = USE_GMAIL_API or USE_GMAIL or USE_SENDGRID or USE_RESEND

# ── TwSMS 簡訊（台灣本地，穩定）────────────────────
TWSMS_USER = os.environ.get('TWSMS_USER', '')
TWSMS_PASS = os.environ.get('TWSMS_PASS', '')
USE_TWSMS  = bool(TWSMS_USER and TWSMS_PASS)

# 保留 Twilio 設定（備援）
TWILIO_SID   = os.environ.get('TWILIO_SID', '')
TWILIO_TOKEN = os.environ.get('TWILIO_TOKEN', '')
TWILIO_FROM  = os.environ.get('TWILIO_FROM', '')
USE_TWILIO   = bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM)

# ── Cloudinary（選用）────────────────────────
# 設定後照片上傳至 Cloudinary，Render 重啟也不會消失
# 未設定則 fallback 存本地 static/uploads/
CLOUDINARY_CLOUD_NAME = os.environ.get('CLOUDINARY_CLOUD_NAME', '')
CLOUDINARY_API_KEY    = os.environ.get('CLOUDINARY_API_KEY', '')
CLOUDINARY_API_SECRET = os.environ.get('CLOUDINARY_API_SECRET', '')
USE_CLOUDINARY = all([CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET])


# ─────────────────────────────────────────────
# LINE Helpers
# ─────────────────────────────────────────────

def _line_headers():
    return {'Content-Type': 'application/json',
            'Authorization': f'Bearer {LINE_CHANNEL_ACCESS_TOKEN}'}


def verify_line_signature(body: bytes, signature: str) -> bool:
    if not LINE_CHANNEL_SECRET:
        return False  # 未設定 secret 一律拒絕
    digest = hmac.new(LINE_CHANNEL_SECRET.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


def push_line(user_id: str, messages: list):
    if not LINE_CHANNEL_ACCESS_TOKEN or not user_id:
        return
    try:
        http_requests.post(LINE_PUSH_URL,
                           headers=_line_headers(),
                           json={'to': user_id, 'messages': messages},
                           timeout=10)
    except Exception as e:
        print(f'[LINE push error] {e}')


def reply_line(reply_token: str, messages: list):
    if not LINE_CHANNEL_ACCESS_TOKEN or not reply_token:
        return
    try:
        http_requests.post(LINE_REPLY_URL,
                           headers=_line_headers(),
                           json={'replyToken': reply_token, 'messages': messages},
                           timeout=10)
    except Exception as e:
        print(f'[LINE reply error] {e}')

# ─────────────────────────────────────────────
# Gmail + SMS Helpers
# ─────────────────────────────────────────────

EMAIL_PROVIDER = os.environ.get('EMAIL_PROVIDER', '').strip().lower()   # 'resend' 時優先使用 Resend


def send_email(to_addr: str, subject: str, body_html: str) -> bool:
    """寄送 HTML 信件：Gmail API > Gmail SMTP > SendGrid > Resend。回傳 True 表示成功。
    EMAIL_PROVIDER=resend 時改為優先使用 Resend（需在 Resend 驗證寄件網域），失敗再走原本順序。"""
    if not to_addr:
        return False
    if EMAIL_PROVIDER == 'resend' and USE_RESEND:
        try:
            if _send_via_resend(to_addr, subject, body_html):
                return True
        except Exception as _re_err:
            print(f'[email] Resend 失敗，改用其他方式：{_re_err}')
    if USE_GMAIL_API:
        try:
            _send_via_gmail_api(to_addr, subject, body_html)
            return True
        except Exception as e:
            print(f'[Gmail API] 失敗，自動切換備援：{e}')
            if USE_GMAIL:
                return _send_via_gmail(to_addr, subject, body_html)
            elif USE_SENDGRID:
                return _send_via_sendgrid(to_addr, subject, body_html)
            elif USE_RESEND:
                return _send_via_resend(to_addr, subject, body_html)
            return False
    if USE_GMAIL:
        return _send_via_gmail(to_addr, subject, body_html)
    elif USE_SENDGRID:
        return _send_via_sendgrid(to_addr, subject, body_html)
    elif USE_RESEND:
        return _send_via_resend(to_addr, subject, body_html)
    else:
        print('[Email] 未設定任何 Email 服務，略過寄信')
        return False


def _send_via_gmail_api(to_addr: str, subject: str, body_html: str):
    """透過 Gmail API（OAuth2 Refresh Token）寄信 — 100% 不進垃圾桶"""
    import base64
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    try:
        # Step 1: 用 refresh token 換 access token
        token_resp = http_requests.post(
            'https://oauth2.googleapis.com/token',
            data={
                'client_id':     GOOGLE_CLIENT_ID,
                'client_secret': GOOGLE_CLIENT_SECRET,
                'refresh_token': GOOGLE_REFRESH_TOKEN,
                'grant_type':    'refresh_token',
            },
            timeout=10
        )
        token_data = token_resp.json()
        access_token = token_data.get('access_token')
        if not access_token:
            raise Exception(f'[Gmail API] 取得 access token 失敗：{token_data}')

        # Step 2: 組裝 MIME 郵件
        from_addr = MAIL_FROM or GMAIL_USER
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From']    = from_addr
        msg['To']      = to_addr
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode('utf-8')

        # Step 3: 透過 Gmail API 發送
        resp = http_requests.post(
            'https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type':  'application/json',
            },
            json={'raw': raw},
            timeout=15
        )
        if resp.status_code == 200:
            print(f'[Gmail API] sent to {to_addr}')
        else:
            raise Exception(f'[Gmail API error] {resp.status_code}: {resp.text[:300]}')
    except Exception as e:
        print(f'[Gmail API error] {e}')
        raise  # 讓 send_email fallback 接手


def _send_via_sendgrid(to_addr: str, subject: str, body_html: str) -> bool:
    """透過 SendGrid API 寄信"""
    from_addr = MAIL_FROM or 'noreply@example.com'
    payload = {
        'personalizations': [{'to': [{'email': to_addr}]}],
        'from': {'email': from_addr},
        'subject': subject,
        'content': [{'type': 'text/html', 'value': body_html}],
    }
    try:
        resp = http_requests.post(
            'https://api.sendgrid.com/v3/mail/send',
            headers={
                'Authorization': f'Bearer {SENDGRID_API_KEY}',
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=15
        )
        if resp.status_code in (200, 202):
            print(f'[SendGrid] sent to {to_addr}')
            return True
        else:
            print(f'[SendGrid error] {resp.status_code}: {resp.text[:500]}')
            # 403 = sender not verified; 401 = wrong API key
            if resp.status_code == 403:
                print('[SendGrid] ★ 寄件人未驗證！請至 SendGrid → Settings → Sender Authentication 驗證寄件人')
            elif resp.status_code == 401:
                print('[SendGrid] ★ API Key 錯誤，請確認 SENDGRID_API_KEY 環境變數')
            return False
    except Exception as e:
        print(f'[SendGrid error] {e}')
        return False


def _send_via_resend(to_addr: str, subject: str, body_html: str) -> bool:
    """透過 Resend API 寄信（備援，API Key 不會過期）
    注意：Resend 免費版 onboarding@resend.dev 只能寄給自己帳號的 email，
    若要寄給任意用戶請設定自訂網域，並在 MAIL_FROM 環境變數填入 your@yourdomain.com。
    """
    from_addr = os.environ.get('RESEND_FROM') or (MAIL_FROM if MAIL_FROM else 'onboarding@resend.dev')
    try:
        resp = http_requests.post(
            'https://api.resend.com/emails',
            headers={
                'Authorization': f'Bearer {RESEND_API_KEY}',
                'Content-Type': 'application/json',
            },
            json={
                'from': from_addr,
                'to': [to_addr],
                'subject': subject,
                'html': body_html,
            },
            timeout=15
        )
        data = resp.json()
        if resp.status_code in (200, 201):
            print(f'[Resend] 寄信成功 → {to_addr}')
            return True
        else:
            print(f'[Resend] 寄信失敗：{data}')
            if from_addr == 'onboarding@resend.dev':
                print('[Resend] ★ 免費版 onboarding@resend.dev 只能寄給帳號本人，請設定 MAIL_FROM 並驗證自訂網域')
            return False
    except Exception as e:
        print(f'[Resend] 例外錯誤：{e}')
        return False


def _send_via_gmail(to_addr: str, subject: str, body_html: str) -> bool:
    """透過 Gmail SMTP 寄信（SSL port 465，失敗自動改 STARTTLS port 587）
    需在 Gmail 帳號開啟「應用程式密碼」，並設定環境變數：
      GMAIL_USER     = yourname@gmail.com
      GMAIL_APP_PASS = 16 碼應用程式密碼（非 Gmail 登入密碼）
    注意：Render 免費方案封鎖 SMTP，請改用 Gmail API（設定 OAuth2 三個環境變數）。
    """
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from_addr = MAIL_FROM or GMAIL_USER

    def _build_msg():
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From']    = from_addr
        msg['To']      = to_addr
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))
        return msg

    # 先嘗試 SSL port 465
    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=15) as s:
            s.login(GMAIL_USER, GMAIL_APP_PASS)
            s.sendmail(from_addr, to_addr, _build_msg().as_string())
        print(f'[Gmail SMTP/465] sent to {to_addr}')
        return True
    except Exception as e:
        print(f'[Gmail SMTP/465] 失敗，改試 port 587：{e}')

    # 備用：STARTTLS port 587
    try:
        with smtplib.SMTP('smtp.gmail.com', 587, timeout=15) as s:
            s.ehlo()
            s.starttls()
            s.login(GMAIL_USER, GMAIL_APP_PASS)
            s.sendmail(from_addr, to_addr, _build_msg().as_string())
        print(f'[Gmail SMTP/587] sent to {to_addr}')
        return True
    except Exception as e:
        print(f'[Gmail SMTP/587] 失敗：{e}')
        return False


def send_sms(to_phone: str, body: str):
    """發送 SMS：TwSMS 優先，備援 Twilio"""
    if not to_phone:
        return
    # 統一格式：09xx → +886 9xx
    phone = to_phone.strip().replace('-', '').replace(' ', '')
    if phone.startswith('0'):
        phone = '+886' + phone[1:]
    elif not phone.startswith('+'):
        phone = '+886' + phone

    # ── 1. TwSMS（台灣本地，優先）──
    if USE_TWSMS:
        try:
            resp = http_requests.get(
                'https://api.twsms.com/json/sms_send.php',
                params={
                    'username': TWSMS_USER,
                    'password': TWSMS_PASS,
                    'mobile':   phone,
                    'message':  body,
                },
                timeout=10
            )
            data = resp.json()
            if data.get('code') == '00000':
                print(f'[TwSMS] 發送成功 → {phone}')
                return
            else:
                print(f'[TwSMS] 發送失敗：{data}')
                # 失敗則 fallback 到 Twilio
        except Exception as e:
            print(f'[TwSMS error] {e}')

    # ── 2. Twilio（備援）──
    if USE_TWILIO:
        try:
            resp = http_requests.post(
                f'https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages.json',
                auth=(TWILIO_SID, TWILIO_TOKEN),
                data={'From': TWILIO_FROM, 'To': phone, 'Body': body},
                timeout=15
            )
            data = resp.json()
            if resp.status_code >= 400:
                print(f'[Twilio error] {data}')
            else:
                print(f'[Twilio] SMS sent to {phone}')
        except Exception as e:
            print(f'[Twilio error] {e}')
        return

    print(f'[SMS] 未設定任何簡訊服務，略過發送 → {phone}')

def _booking_email_html(booking) -> str:
    """預約確認 Email HTML 內容"""
    room = booking.room.name if booking.room else '—'
    from datetime import datetime as dt
    try:
        d = dt.strptime(booking.date, '%Y-%m-%d')
        weekdays = ['一','二','三','四','五','六','日']
        date_fmt = f'{d.year}/{d.month}/{d.day}（週{weekdays[d.weekday()]}）'
    except Exception:
        date_fmt = booking.date
    dur_str = _fmt_duration(booking.duration)
    price_str = f'NT$ {booking.total_price:,}'
    return f'''<!DOCTYPE html>
<html lang="zh-TW"><head><meta charset="UTF-8">
<style>
  body{{font-family:sans-serif;background:#f5f2ed;margin:0;padding:20px;}}
  .wrap{{max-width:540px;margin:0 auto;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);}}
  .hd{{background:#1a3333;padding:28px 32px;}}
  .hd-chip{{display:inline-block;background:#2A6B6B;color:#fff;font-size:12px;font-weight:700;padding:4px 14px;border-radius:20px;margin-bottom:12px;}}
  .hd h1{{color:#fff;font-size:22px;margin:0 0 4px;}}
  .hd p{{color:rgba(255,255,255,.6);font-size:13px;margin:0;}}
  .bd{{padding:28px 32px;}}
  .row{{display:flex;justify-content:space-between;padding:14px 0;border-bottom:1px solid #f0f0f0;font-size:15px;}}
  .row:last-child{{border-bottom:none;}}
  .lbl{{color:#999;min-width:64px;}}
  .val{{color:#111;font-weight:600;text-align:right;}}
  .price{{background:#1a1a1a;border-radius:8px;padding:20px 24px;margin-top:16px;}}
  .price .pl{{color:#888;font-size:12px;margin-bottom:6px;display:block;}}
  .price .pv{{color:#B8965A;font-size:26px;font-weight:700;display:block;}}
  .ft{{text-align:center;padding:16px;color:#aaa;font-size:12px;background:#f8f8f8;}}
</style></head><body>
<div class="wrap">
  <div class="hd">
    <div class="hd-chip">{'預約已確認' if booking.status == 'confirmed' else '預約待審核'}</div>
    <h1>{room}</h1>
    <p>預約編號：{booking.booking_number}</p>
  </div>
  <div class="bd">
    <div class="row"><span class="lbl">日期</span><span class="val">{date_fmt}</span></div>
    <div class="row"><span class="lbl">時段</span><span class="val">{_fmt_segments(booking)}</span></div>
    <div class="row"><span class="lbl">時長</span><span class="val">{dur_str}</span></div>
    <div class="row"><span class="lbl">聯絡人</span><span class="val">{booking.customer_name}</span></div>
    <div class="row"><span class="lbl">手機</span><span class="val">{booking.customer_phone}</span></div>
    <div class="row"><span class="lbl">目的</span><span class="val">{booking.purpose or '—'}</span></div>
    <div class="price">
      <span class="pl">總費用</span>
      <span class="pv">{price_str}</span>
    </div>
  </div>
  <div class="ft">如需取消請提前 2 小時聯繫，謝謝您的預約。</div>
</div>
</body></html>'''


def _booking_sms_body(booking) -> str:
    """預約 SMS 內文（依狀態顯示待審核或已確認）"""
    room = booking.room.name if booking.room else '—'
    tag = '【預約待審核】' if getattr(booking, 'status', 'pending') == 'pending' else '【預約確認】'
    return (f'{tag}{room}\n'
            f'日期：{booking.date} {_fmt_segments(booking)}\n'
            f'編號：{booking.booking_number}\n'
            f'如需取消請提前 2 小時告知。')


def _cancel_sms_body(booking) -> str:
    room = booking.room.name if booking.room else '—'
    return (f'【預約取消】{room}\n'
            f'日期：{booking.date} {booking.start_time}–{booking.end_time}\n'
            f'編號：{booking.booking_number}\n'
            f'預約已取消，如有疑問請聯繫管理員。')


def _cancel_email_html(booking) -> str:
    room = booking.room.name if booking.room else '—'
    return f'''<!DOCTYPE html><html lang="zh-TW"><head><meta charset="UTF-8">
<style>body{{font-family:sans-serif;background:#f5f2ed;margin:0;padding:20px;}}
.wrap{{max-width:540px;margin:0 auto;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);}}
.hd{{background:#2d0f0f;padding:28px 32px;}}
.hd-chip{{display:inline-block;background:#C44B3A;color:#fff;font-size:12px;font-weight:700;padding:4px 14px;border-radius:20px;margin-bottom:12px;}}
.hd h1{{color:#fff;font-size:22px;margin:0 0 4px;}}
.hd p{{color:rgba(255,255,255,.6);font-size:13px;margin:0;}}
.bd{{padding:24px 32px;font-size:14px;color:#555;line-height:1.7;}}
.ft{{text-align:center;padding:16px;color:#aaa;font-size:12px;background:#f8f8f8;}}</style></head><body>
<div class="wrap">
  <div class="hd"><div class="hd-chip">預約已取消</div><h1>{room}</h1><p>編號：{booking.booking_number}</p></div>
  <div class="bd">您的預約（{booking.date} {booking.start_time}–{booking.end_time}）已取消。<br>如有疑問請聯繫管理員。</div>
  <div class="ft">感謝您的使用。</div>
</div></body></html>'''


# ─────────────────────────────────────────────
# Flex Message 元件
# ─────────────────────────────────────────────

def _info_row(label: str, value: str, value_color: str = '#1a1a1a', bold: bool = False):
    """兩欄資訊列"""
    return {
        'type': 'box', 'layout': 'horizontal',
        'contents': [
            {'type': 'text', 'text': label,
             'size': 'sm', 'color': '#aaaaaa', 'flex': 3, 'gravity': 'center'},
            {'type': 'text', 'text': str(value),
             'size': 'sm', 'color': value_color, 'flex': 7,
             'wrap': True, 'weight': 'bold' if bold else 'regular', 'gravity': 'center'},
        ]
    }


def _divider():
    return {'type': 'box', 'layout': 'vertical', 'margin': 'md',
            'contents': [{'type': 'separator', 'color': '#eeeeee'}]}


def _chip(text: str, bg: str = '#e8f4f4', color: str = '#2A6B6B') -> dict:
    """小標籤膠囊"""
    return {
        'type': 'box', 'layout': 'vertical',
        'backgroundColor': bg, 'cornerRadius': '20px',
        'paddingAll': '6px', 'paddingStart': '14px', 'paddingEnd': '14px',
        'contents': [{'type': 'text', 'text': text,
                      'size': 'xs', 'color': color, 'weight': 'bold'}]
    }


def _hero_gradient_box(top_label: str, top_color: str, title: str,
                        subtitle: str, bg: str) -> dict:
    """頂部視覺 box（模擬漸層 header）"""
    return {
        'type': 'box', 'layout': 'vertical',
        'backgroundColor': bg, 'paddingAll': '24px', 'paddingBottom': '20px',
        'contents': [
            {'type': 'box', 'layout': 'horizontal', 'contents': [
                {'type': 'box', 'layout': 'vertical',
                 'backgroundColor': top_color, 'cornerRadius': '4px',
                 'paddingAll': '4px', 'paddingStart': '10px', 'paddingEnd': '10px',
                 'contents': [{'type': 'text', 'text': top_label,
                               'size': 'xs', 'color': '#ffffff', 'weight': 'bold'}]},
            ]},
            {'type': 'text', 'text': title,
             'color': '#ffffff', 'size': 'xl', 'weight': 'bold', 'margin': 'md', 'wrap': True},
            {'type': 'text', 'text': subtitle,
             'color': '#B3D9D9', 'size': 'sm', 'margin': 'sm', 'wrap': True},
        ]
    }


def _multi_time_badges(booking) -> list:
    """產生多段時段的 badge list，供 Flex 使用"""
    import json as _json
    segs = []
    if booking.segments:
        try: segs = _json.loads(booking.segments)
        except Exception as _e: print(f'[segments parse] {_e}')
    if not segs:
        segs = [{'start': booking.start_time, 'end': booking.end_time}]
    if len(segs) == 1:
        return [_time_badge(segs[0]['start'], segs[0]['end'])]
    # 多段：每段一個 badge
    badges = []
    for seg in segs:
        badges.append(_time_badge(seg['start'], seg['end']))
    return badges


def _fmt_segments(booking) -> str:
    """將 booking 的時段格式化成字串，支援多段"""
    import json as _json
    if booking.segments:
        try:
            segs = _json.loads(booking.segments)
            if segs and len(segs) > 1:
                return '、'.join(f'{s["start"]}–{s["end"]}' for s in segs)
            elif segs:
                return f'{segs[0]["start"]} – {segs[0]["end"]}'
        except Exception:
            pass
    return f'{booking.start_time} – {booking.end_time}'


def _time_badge(start: str, end: str) -> dict:
    """時段高亮顯示"""
    return {
        'type': 'box', 'layout': 'horizontal',
        'backgroundColor': '#f0f9f9', 'cornerRadius': '8px',
        'paddingAll': '12px', 'margin': 'md',
        'contents': [
            {'type': 'box', 'layout': 'vertical', 'flex': 1, 'alignItems': 'center',
             'contents': [
                 {'type': 'text', 'text': '開始', 'size': 'xxs', 'color': '#aaaaaa'},
                 {'type': 'text', 'text': start, 'size': 'xl',
                  'color': '#2A6B6B', 'weight': 'bold'},
             ]},
            {'type': 'box', 'layout': 'vertical', 'flex': 0,
             'justifyContent': 'center', 'paddingStart': '8px', 'paddingEnd': '8px',
             'contents': [
                 {'type': 'text', 'text': '→', 'size': 'md', 'color': '#cccccc'}
             ]},
            {'type': 'box', 'layout': 'vertical', 'flex': 1, 'alignItems': 'center',
             'contents': [
                 {'type': 'text', 'text': '結束', 'size': 'xxs', 'color': '#aaaaaa'},
                 {'type': 'text', 'text': end, 'size': 'xl',
                  'color': '#2A6B6B', 'weight': 'bold'},
             ]},
        ]
    }


def _fmt_duration(duration) -> str:
    """Format duration in hours to readable string"""
    if not duration:
        return '—'
    if duration < 1:
        return f'{int(duration * 60)} 分鐘'
    if duration == int(duration):
        return f'{int(duration)} 小時'
    # e.g. 1.5 -> 1 小時 30 分鐘
    h = int(duration)
    m = int((duration - h) * 60)
    return f'{h} 小時 {m} 分鐘' if m else f'{h} 小時'


def _price_block(price: int, duration) -> dict:
    """費用顯示區塊"""
    dur_str = _fmt_duration(duration)
    return {
        'type': 'box', 'layout': 'horizontal',
        'backgroundColor': '#1a1a1a', 'cornerRadius': '8px',
        'paddingAll': '14px', 'margin': 'md',
        'contents': [
            {'type': 'box', 'layout': 'vertical', 'flex': 1,
             'contents': [
                 {'type': 'text', 'text': '總費用', 'size': 'xs', 'color': '#888888'},
                 {'type': 'text', 'text': f'NT$ {price:,}',
                  'size': 'xl', 'color': '#B8965A', 'weight': 'bold'},
             ]},
            {'type': 'box', 'layout': 'vertical', 'flex': 0,
             'justifyContent': 'center', 'alignItems': 'flex-end',
             'contents': [
                 {'type': 'text', 'text': dur_str, 'size': 'sm',
                  'color': '#cccccc', 'align': 'end'},
             ]},
        ]
    }


# ─────────────────────────────────────────────
# 三種 Flex Message
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# LINE Flex Message 設計系統
# ─────────────────────────────────────────────

_C = {
    'dark':    '#1A3333',
    'teal':    '#2A6B6B',
    'gold':    '#B8965A',
    'red':     '#C44B3A',
    'white':   '#FFFFFF',
    'ink':     '#1A1A1A',
    'ink60':   '#888888',
    'bg':      '#F5F2ED',
    'border':  '#E0DAD0',
}


def _row(label: str, value: str) -> dict:
    return {
        'type': 'box', 'layout': 'horizontal',
        'paddingTop': '8px', 'paddingBottom': '8px',
        'contents': [
            {'type': 'text', 'text': label, 'size': 'sm',
             'color': _C['ink60'], 'flex': 2},
            {'type': 'text', 'text': value, 'size': 'sm',
             'color': _C['ink'], 'flex': 3, 'wrap': True, 'weight': 'bold'},
        ]
    }


def _btn(label: str, action_type: str, data_or_uri: str,
         bg: str = None, color: str = None) -> dict:
    bg    = bg    or _C['teal']
    color = color or _C['white']
    action = ({'type': 'uri',     'label': label, 'uri': data_or_uri}
              if action_type == 'uri' else
              {'type': 'message', 'label': label, 'text': data_or_uri})
    return {
        'type': 'button', 'action': action,
        'style': 'primary', 'color': bg,
        'height': 'sm',
        'margin': 'sm',
    }


def _header_box(title: str, subtitle: str = '', bg: str = None) -> dict:
    bg = bg or _C['dark']
    contents = [
        {'type': 'text', 'text': title, 'color': _C['white'],
         'size': 'lg', 'weight': 'bold', 'wrap': True},
    ]
    if subtitle:
        contents.append(
            {'type': 'text', 'text': subtitle, 'color': '#99C8C8',
             'size': 'xs', 'margin': 'xs', 'wrap': True}
        )
    return {
        'type': 'box', 'layout': 'vertical',
        'backgroundColor': bg,
        'paddingAll': '20px',
        'contents': contents,
    }



def _divider() -> dict:
    return {'type': 'separator', 'color': _C['border'], 'margin': 'md'}


def _fmt_duration(dur_hours) -> str:
    try:
        d = float(dur_hours)
    except Exception:
        return str(dur_hours)
    if d < 1:
        return f'{int(d*60)} 分鐘'
    elif d == int(d):
        return f'{int(d)} 小時'
    else:
        h = int(d)
        return f'{h} 小時 {int((d-h)*60)} 分鐘'


# ─── LINE 訊息文字設定（可由後台調整）────────────────────
_LINE_CONTENT_DEFAULTS = {
    'line_sys_name':         '會議室預約系統',
    'line_welcome_subtitle': '歡迎使用',
    'line_welcome_body':     '您可以直接在 LINE 上查詢時段、完成預約，並接收預約通知。',
    'line_welcome_step1':    '已有帳號？輸入「綁定 手機號碼」\n例：綁定 0912345678',
    'line_welcome_step2':    '尚未註冊？點下方按鈕前往網站註冊',
    'line_welcome_step3':    '綁定後直接輸入「預約」開始預約',
    'line_menu_title':       '請選擇您要執行的操作',
    'line_menu_desc':        '點選下方按鈕，或直接輸入指令操作。',
    'line_bind_body':        '往後預約成立或取消時，將自動推播通知給您。',
    'line_timeout_msg':      '預約流程已逾時（超過 2 分鐘），已自動結束。\n如需重新預約請點選「預約」，或直接輸入問題由 AI 為您解答。',
    'line_not_member_msg':   '請先至網站完成會員註冊並驗證 Email，才能使用預約功能。',
    'line_blocked_msg':      '您的帳號已被停用，無法進行預約。如有疑問請聯繫管理員。',
    'line_email_unverified': '您的帳號尚未完成 Email 驗證，請先至信箱點擊驗證連結，完成驗證後才能預約。',
    'line_ai_hint':          '',
}

def _lc(key: str) -> str:
    """取得 LINE 訊息文字，優先用後台設定，否則回預設值"""
    return SiteContent.get(key, _LINE_CONTENT_DEFAULTS.get(key, ''))


# ─── 主選單 Flex（歡迎 / 說明）────────────────────
def flex_main_menu() -> dict:
    sys_name = _lc('line_sys_name')
    return {
        'type': 'flex', 'altText': f'{sys_name} — 主選單',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box(sys_name, _lc('line_menu_title')),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'none',
                'contents': [
                    # 說明文字
                    {'type': 'text',
                     'text': _lc('line_menu_desc'),
                     'size': 'sm', 'color': _C['ink60'], 'wrap': True,
                     'margin': 'none'},
                    _divider(),
                    # 指令說明列表
                    {'type': 'box', 'layout': 'vertical', 'margin': 'md',
                     'spacing': 'sm', 'contents': [
                        _cmd_row('前往預約', '開啟網站完成預約'),
                        _cmd_row('我的預約', '查詢最近 3 筆預約記錄'),
                        _cmd_row('時段 2026-03-15', '查詢指定日期各房間時段'),
                        _cmd_row('查詢 MR2026XXXXXX', '依預約編號查詢詳情'),
                        _cmd_row('綁定 0912345678', '綁定手機以接收通知'),
                    ]},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px', 'spacing': 'sm',
                'contents': [
                    _btn('開始預約', 'uri', LIFF_URL),
                    _btn('我的預約', 'message', '我的預約',
                         bg='#2D2D2D'),
                ]
            }
        }
    }


def _cmd_row(cmd: str, desc: str) -> dict:
    return {
        'type': 'box', 'layout': 'horizontal',
        'paddingTop': '6px', 'paddingBottom': '6px',
        'contents': [
            {'type': 'text', 'text': cmd,  'size': 'sm', 'color': _C['teal'],
             'weight': 'bold', 'flex': 4, 'wrap': True},
            {'type': 'text', 'text': desc, 'size': 'xs', 'color': _C['ink60'],
             'flex': 5, 'wrap': True, 'align': 'end'},
        ]
    }


# ─── 時段查詢 Flex ─────────────────────────────────
def flex_timeslot(date_str: str, rooms_data: list) -> dict:
    """
    rooms_data: [{'name': str, 'slots': [{'start':..,'end':..}]}]
    """
    from datetime import datetime as _dt
    try:
        d = _dt.strptime(date_str, '%Y-%m-%d')
        weekdays = ['一','二','三','四','五','六','日']
        date_fmt = f'{d.month}/{d.day} 週{weekdays[d.weekday()]}'
    except Exception:
        date_fmt = date_str

    room_rows = []
    for r in rooms_data:
        slots = r['slots']
        if slots:
            slot_str = '  '.join(f"{s['start']}–{s['end']}" for s in slots)
            status_color = _C['red']
            status_text  = '已有預約'
        else:
            slot_str     = '全天可預約'
            status_color = '#2E7D32'
            status_text  = '可預約'

        room_rows.append({
            'type': 'box', 'layout': 'vertical',
            'paddingTop': '10px', 'paddingBottom': '10px',
            'contents': [
                {'type': 'box', 'layout': 'horizontal', 'contents': [
                    {'type': 'text', 'text': r['name'], 'size': 'sm',
                     'weight': 'bold', 'color': _C['ink'], 'flex': 4},
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': status_color,
                     'cornerRadius': '10px',
                     'paddingTop': '2px', 'paddingBottom': '2px',
                     'paddingStart': '8px', 'paddingEnd': '8px',
                     'flex': 0,
                     'contents': [
                         {'type': 'text', 'text': status_text,
                          'size': 'xxs', 'color': _C['white']}
                     ]},
                ]},
                {'type': 'text', 'text': slot_str, 'size': 'xs',
                 'color': _C['ink60'], 'margin': 'sm', 'wrap': True},
            ]
        })

    return {
        'type': 'flex', 'altText': f'{date_str} 時段狀態',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box(f'{date_fmt}  時段狀態', '以下為各會議室預約狀況'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'none',
                'contents': room_rows or [
                    {'type': 'text', 'text': '目前沒有可用的會議室',
                     'size': 'sm', 'color': _C['ink60']}
                ],
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px',
                'contents': [
                    _btn('開始預約', 'uri', LIFF_URL),
                ]
            }
        }
    }


# ─── 綁定成功 Flex ─────────────────────────────────
def flex_bind_success(phone: str) -> dict:
    return {
        'type': 'flex', 'altText': '手機號碼綁定成功',
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('綁定成功', bg=_C['teal']),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'md',
                'contents': [
                    _row('綁定號碼', phone),
                    _row('通知項目', '預約成立 / 取消'),
                    {'type': 'text',
                     'text': _lc('line_bind_body'),
                     'size': 'sm', 'color': _C['ink60'],
                     'margin': 'md', 'wrap': True},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px',
                'contents': [_btn('開始預約', 'uri', LIFF_URL)]
            }
        }
    }


# ─── 查無預約 Flex ─────────────────────────────────
def flex_not_found(msg: str, hint: str = '') -> dict:
    return {
        'type': 'flex', 'altText': msg,
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('查無資料', bg='#4A4A4A'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'sm',
                'contents': [
                    {'type': 'text', 'text': msg, 'size': 'sm',
                     'color': _C['ink'], 'wrap': True},
                    *([{'type': 'text', 'text': hint, 'size': 'xs',
                        'color': _C['ink60'], 'wrap': True, 'margin': 'sm'}]
                      if hint else []),
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px',
                'contents': [_btn('返回主選單', 'message', '說明')]
            }
        }
    }


# ─── 歡迎加入 Flex ─────────────────────────────────
def flex_welcome() -> dict:
    return {
        'type': 'flex', 'altText': '歡迎使用會議室預約系統',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['dark'],
                'paddingAll': '24px',
                'contents': [
                    {'type': 'text', 'text': _lc('line_welcome_subtitle'),
                     'color': '#80B8B8',
                     'size': 'sm'},
                    {'type': 'text', 'text': _lc('line_sys_name'),
                     'color': _C['white'], 'size': 'xl',
                     'weight': 'bold', 'margin': 'xs'},
                ]
            },
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'md',
                'contents': [
                    {'type': 'text',
                     'text': _lc('line_welcome_body'),
                     'size': 'sm', 'color': _C['ink60'], 'wrap': True},
                    _divider(),
                    {'type': 'text', 'text': '快速開始：',
                     'size': 'sm', 'weight': 'bold', 'color': _C['ink'],
                     'margin': 'md'},
                    _step_row('1', _lc('line_welcome_step1')),
                    _step_row('2', _lc('line_welcome_step2')),
                    _step_row('3', _lc('line_welcome_step3')),
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px', 'spacing': 'sm',
                'contents': [
                    _btn('開始預約', 'uri', LIFF_URL),
                    _btn('查看所有指令', 'message', '說明', bg='#2D2D2D'),
                ]
            }
        }
    }


def _step_row(num: str, text: str) -> dict:
    return {
        'type': 'box', 'layout': 'horizontal',
        'margin': 'sm', 'spacing': 'md',
        'contents': [
            {'type': 'box', 'layout': 'vertical',
             'backgroundColor': _C['teal'], 'cornerRadius': '20px',
             'width': '22px', 'height': '22px',
             'justifyContent': 'center', 'alignItems': 'center',
             'contents': [{'type': 'text', 'text': num, 'size': 'xs',
                           'color': _C['white'], 'align': 'center'}]},
            {'type': 'text', 'text': text, 'size': 'sm',
             'color': _C['ink'], 'flex': 1, 'wrap': True,
             'gravity': 'center'},
        ]
    }


def flex_booking_confirm(booking) -> dict:
    """
    預約成立通知（給使用者）
    ┌──────────────────────────┐
    │   深青色 header        │
    │  預約成立 · 編號          │
    ├──────────────────────────┤
    │  會議室名稱 (大字)        │
    │   日期   人數   樓層│
    │  ┌── 時段視覺化 ──┐      │
    │  │  09:00  →  12:00     │
    │  └──────────────┘       │
    │  ─────────────          │
    │  資訊列 × 4             │
    │  ─────────────          │
    │  NT$ 3,000  /  3 小時   │
    ├──────────────────────────┤
    │  [查詢預約] 按鈕          │
    └──────────────────────────┘
    """
    room     = booking.room.name if booking.room else '—'
    floor    = (booking.room.floor or '') if booking.room else ''
    room_type= (booking.room.room_type or '') if booking.room else ''
    site_url = SiteContent.get('site_url', 'https://seat-booking-rlf2.onrender.com')

    # 日期格式化 + 過期判斷
    try:
        from datetime import datetime as dt, timezone, timedelta
        d = dt.strptime(booking.date, '%Y-%m-%d')
        weekdays = ['一', '二', '三', '四', '五', '六', '日']
        date_fmt = f'{d.month}/{d.day}（週{weekdays[d.weekday()]}）'
        tw_today = (dt.now(timezone.utc) + timedelta(hours=8)).date()
        is_expired = (booking.status in ('cancelled',) or
                      (d.date() < tw_today and booking.status != 'completed'))
        is_completed = booking.status == 'completed'
    except Exception:
        date_fmt = booking.date
        is_expired = False
        is_completed = False

    return {
        'type': 'flex',
        'altText': f'{"【預約待審核】" if booking.status == "pending" else "【預約確認】"}{room}｜{booking.date} {_fmt_segments(booking)}｜編號 {booking.booking_number}',
        'contents': {
            'type': 'bubble',
            'size': 'kilo',
            'header': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#3a3a3a' if is_expired else ('#1a3350' if booking.status == 'pending' else '#1a3333'),
                'paddingAll': '0px',
                'contents': [
                    # 頂部色條
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': '#888888' if is_expired else ('#1d4ed8' if booking.status == 'pending' else '#2A6B6B'), 'height': '4px',
                     'contents': []},
                    # 主 header 內容
                    {'type': 'box', 'layout': 'vertical',
                     'paddingAll': '20px',
                     'contents': [
                         # 狀態標籤（上排）
                         {'type': 'box', 'layout': 'horizontal',
                          'contents': [
                             {'type': 'box', 'layout': 'vertical',
                              'backgroundColor': '#888888' if is_expired else ('#1d4ed8' if booking.status == 'pending' else '#2A6B6B'), 'cornerRadius': '20px',
                              'paddingAll': '4px', 'paddingStart': '12px', 'paddingEnd': '12px',
                              'flex': 0,
                              'contents': [{'type': 'text', 'text': '已過期' if is_expired else ('已完成' if is_completed else ('預約待審核' if booking.status == 'pending' else '預約已確認')),
                                            'size': 'xs', 'color': '#ffffff', 'weight': 'bold'}]},
                         ]},
                         # 預約編號（獨立一行，完整顯示）
                         {'type': 'text', 'text': booking.booking_number,
                          'size': 'xs', 'color': '#66AAAA',
                          'margin': 'sm', 'wrap': False},
                         # 會議室名稱
                         {'type': 'text', 'text': room,
                          'size': 'xl', 'color': '#ffffff', 'weight': 'bold',
                          'margin': 'lg', 'wrap': True},
                         # 副標籤列
                         {'type': 'box', 'layout': 'horizontal', 'margin': 'sm',
                          'contents': [
                              {'type': 'text', 'text': f'{room_type}',
                               'size': 'xs', 'color': '#8CBFBF'},
                              {'type': 'text', 'text': floor or '',
                               'size': 'xs', 'color': '#8CBFBF'},
                          ]},
                     ]},
                ]
            },
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#ffffff',
                'paddingAll': '18px', 'spacing': 'none',
                'contents': [
                    # 日期 + 人數 chips
                    {'type': 'box', 'layout': 'horizontal', 'spacing': 'sm', 'contents': [
                        _chip(f'{date_fmt}'),
                        _chip(f'{booking.attendees} 人'),
                    ]},
                    # 時段視覺化
                    *(_multi_time_badges(booking)),
                    _divider(),
                    # 資訊列
                    {'type': 'box', 'layout': 'vertical', 'spacing': 'sm',
                     'margin': 'md', 'contents': [
                         _info_row('聯絡人', booking.customer_name, bold=True),
                         _info_row('目的',   booking.purpose or '—'),
                     ]},
                    # 費用區塊
                    _price_block(booking.total_price, booking.duration),
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#f8f8f8',
                'paddingAll': '14px', 'spacing': 'sm',
                'contents': [
                    {'type': 'button',
                     'action': {'type': 'message', 'label': '查詢此預約',
                                'text': f'查詢 {booking.booking_number}'},
                     'style': 'primary', 'color': '#888888' if is_expired else ('#1d4ed8' if booking.status == 'pending' else '#2A6B6B'),
                     'height': 'sm'},
                    *([{'type': 'button',
                     'action': {'type': 'message', 'label': '取消此預約',
                                'text': f'取消預約 {booking.booking_number}'},
                     'style': 'secondary', 'height': 'sm',
                     'color': '#C44B3A'}] if not is_expired else []),
                ]
            }
        }
    }


def flex_booking_cancel(booking) -> dict:
    """
    預約取消通知（給使用者）
    ┌──────────────────────────┐
    │   深紅 header          │
    │  預約已取消              │
    ├──────────────────────────┤
    │  會議室 / 日期 / 時段     │
    │  編號                    │
    ├──────────────────────────┤
    │  重新預約 按鈕            │
    └──────────────────────────┘
    """
    room     = booking.room.name if booking.room else '—'
    floor    = (booking.room.floor or '') if booking.room else ''
    site_url = SiteContent.get('site_url', 'https://seat-booking-rlf2.onrender.com')

    try:
        from datetime import datetime as dt
        d = dt.strptime(booking.date, '%Y-%m-%d')
        weekdays = ['一', '二', '三', '四', '五', '六', '日']
        date_fmt = f'{d.month}/{d.day}（週{weekdays[d.weekday()]}）'
    except Exception:
        date_fmt = booking.date

    return {
        'type': 'flex',
        'altText': f'【預約取消】{room}｜{booking.date}｜編號 {booking.booking_number}',
        'contents': {
            'type': 'bubble',
            'size': 'kilo',
            'header': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#2d0f0f',
                'paddingAll': '0px',
                'contents': [
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': '#C44B3A', 'height': '4px', 'contents': []},
                    {'type': 'box', 'layout': 'vertical', 'paddingAll': '20px',
                     'contents': [
                         {'type': 'box', 'layout': 'horizontal', 'contents': [
                             {'type': 'box', 'layout': 'vertical',
                              'backgroundColor': '#C44B3A', 'cornerRadius': '20px',
                              'paddingAll': '4px', 'paddingStart': '12px', 'paddingEnd': '12px',
                              'contents': [{'type': 'text', 'text': '預約已取消',
                                            'size': 'xs', 'color': '#ffffff', 'weight': 'bold'}]},
                         ]},
                         {'type': 'text', 'text': room,
                          'size': 'xl', 'color': '#ffffff', 'weight': 'bold',
                          'margin': 'lg', 'wrap': True},
                         {'type': 'text', 'text': f'{date_fmt} {_fmt_segments(booking)}',
                          'size': 'sm', 'color': '#8CBFBF', 'margin': 'sm'},
                     ]},
                ]
            },
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#ffffff', 'paddingAll': '18px', 'spacing': 'sm',
                'contents': [
                    _info_row('預約編號', booking.booking_number),
                    _info_row('樓層',     floor or '—'),
                    _divider(),
                    {'type': 'text',
                     'text': '此預約已由管理員取消，如有疑問請聯繫管理員。',
                     'size': 'xs', 'color': '#aaaaaa', 'wrap': True, 'margin': 'md'},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#f8f8f8', 'paddingAll': '14px',
                'contents': [
                    {'type': 'button',
                     'action': {'type': 'message', 'label': '重新預約',
                                'text': '預約'},
                     'style': 'primary', 'color': '#2A6B6B', 'height': 'sm'},
                ]
            }
        }
    }


def flex_admin_notify(booking) -> dict:
    """
    新預約管理員通知
    ┌──────────────────────────┐
    │   金色 header          │
    │   新預約通知  時間戳   │
    ├──────────────────────────┤
    │  姓名（大字）部門         │
    │  電話                    │
    │  ─────                  │
    │  會議室 / 日期 / 時段     │
    │  時段視覺化              │
    │  ─────                  │
    │  人數 / 目的 / 備註       │
    │  費用區塊                │
    └──────────────────────────┘
    """
    room      = booking.room.name if booking.room else '—'
    floor     = (booking.room.floor or '') if booking.room else ''
    room_type = (booking.room.room_type or '') if booking.room else ''
    created   = booking.created_at.strftime('%m/%d %H:%M') if booking.created_at else ''

    try:
        from datetime import datetime as dt
        d = dt.strptime(booking.date, '%Y-%m-%d')
        weekdays = ['一', '二', '三', '四', '五', '六', '日']
        date_fmt = f'{d.month}/{d.day}（週{weekdays[d.weekday()]}）'
    except Exception:
        date_fmt = booking.date

    note_contents = []
    if booking.note and booking.note.strip():
        note_contents = [
            _divider(),
            {'type': 'box', 'layout': 'vertical', 'margin': 'md',
             'backgroundColor': '#fffbf0', 'cornerRadius': '8px', 'paddingAll': '10px',
             'contents': [
                 {'type': 'text', 'text': '備註', 'size': 'xs',
                  'color': '#B8965A', 'weight': 'bold'},
                 {'type': 'text', 'text': booking.note, 'size': 'sm',
                  'color': '#555555', 'wrap': True, 'margin': 'sm'},
             ]},
        ]

    return {
        'type': 'flex',
        'altText': f'【新預約】{booking.customer_name}・{room}｜{booking.date} {_fmt_segments(booking)}',
        'contents': {
            'type': 'bubble',
            'size': 'kilo',
            'header': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#1f1600',
                'paddingAll': '0px',
                'contents': [
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': '#B8965A', 'height': '4px', 'contents': []},
                    {'type': 'box', 'layout': 'vertical', 'paddingAll': '20px',
                     'contents': [
                         {'type': 'box', 'layout': 'horizontal', 'contents': [
                             {'type': 'box', 'layout': 'vertical',
                              'backgroundColor': '#B8965A', 'cornerRadius': '20px',
                              'paddingAll': '4px', 'paddingStart': '12px', 'paddingEnd': '12px',
                              'contents': [{'type': 'text', 'text': '新預約通知',
                                            'size': 'xs', 'color': '#ffffff', 'weight': 'bold'}]},
                             {'type': 'filler'},
                             {'type': 'text', 'text': created, 'flex': 0,
                              'size': 'xs', 'color': '#66AAAA', 'gravity': 'center',
                              'align': 'end'},
                         ]},
                         # 顧客姓名
                         {'type': 'text', 'text': booking.customer_name,
                          'size': 'xl', 'color': '#ffffff', 'weight': 'bold', 'margin': 'lg'},
                         {'type': 'box', 'layout': 'horizontal', 'margin': 'sm', 'contents': [
                             {'type': 'text', 'text': booking.customer_phone,
                              'size': 'xs', 'color': '#99C8C8'},
    
                         ]},
                     ]},
                ]
            },
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': '#ffffff', 'paddingAll': '18px', 'spacing': 'none',
                'contents': [
                    # 會議室資訊
                    {'type': 'box', 'layout': 'horizontal', 'spacing': 'sm', 'contents': [
                        _chip(f'{room}', bg='#e8f4f4', color='#2A6B6B'),
                        _chip(f'{date_fmt}', bg='#f5f2ed', color='#B8965A'),
                    ]},
                    # 時段視覺化
                    *(_multi_time_badges(booking)),
                    _divider(),
                    # 詳細資訊
                    {'type': 'box', 'layout': 'vertical', 'spacing': 'sm',
                     'margin': 'md', 'contents': [
                         _info_row('會議室',   f'{room} {floor}'),
                         _info_row('出席人數', f'{booking.attendees} 人'),
                         _info_row('會議目的', booking.purpose or '—'),
                         _info_row('預約編號', booking.booking_number),
                     ]},
                    # 備註（有才顯示）
                    *note_contents,
                    # 費用
                    _price_block(booking.total_price, booking.duration),
                ]
            }
        }
    }


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class Room(db.Model):
    __tablename__ = 'rooms'
    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(100), nullable=False)
    room_type   = db.Column(db.String(50), nullable=False)
    capacity    = db.Column(db.Integer, default=10)   # 最大容納
    capacity_min = db.Column(db.Integer, default=0)   # 最少人數（0=不設下限）
    hourly_rate = db.Column(db.Integer, default=500)
    description = db.Column(db.Text)
    amenities   = db.Column(db.Text)
    photo_url   = db.Column(db.String(500))
    photos      = db.Column(db.Text)   # JSON: ["url1","url2",...] 最多5張
    cover_index = db.Column(db.Integer, default=0)  # 主封面為第幾張
    is_active   = db.Column(db.Boolean, default=True)
    floor       = db.Column(db.String(20))
    min_hours        = db.Column(db.Float, default=1.0)   # 最低預約時數（0=不限)
    cleaning_buffer  = db.Column(db.Integer, default=0)   # 清潔緩衝時間（分鐘）
    advance_minutes  = db.Column(db.Integer, default=0)   # 最短提前預約分鐘數（0=不限）
    prevent_fragment = db.Column(db.Boolean, default=False)  # 禁止預約後留下不足最低時數的零碎空檔（後台逐間開啟）
    block_prices     = db.Column(db.Text)   # 時段制：此空間自訂價格 JSON {"blocks":{id:價},"combos":{索引:價}}；空＝用全站價格
    block_config     = db.Column(db.Text)   # 時段制：此空間自訂的完整時段方案（名稱／時間／價格／組合），優先於全站設定
    allow_hourly     = db.Column(db.Boolean, default=True)    # 前台開放「按小時」預約
    allow_block      = db.Column(db.Boolean, default=lambda: LINE_BOOKING_MODE == 'block')  # 前台開放「時段」預約
    sort_order  = db.Column(db.Integer, default=0)
    created_at  = db.Column(db.DateTime, default=tw_now)
    time_config = db.Column(db.Text)

    def get_photos(self):
        """回傳照片陣列（含舊 photo_url 相容）"""
        if self.photos:
            try:
                arr = json.loads(self.photos)
                if arr: return arr
            except Exception as _e:
                print(f'[photos parse] room={self.id} err={_e}')
        if self.photo_url:
            return [self.photo_url]
        return []

    def get_cover(self):
        """回傳主封面 URL"""
        photos = self.get_photos()
        if not photos: return ''
        idx = self.cover_index or 0
        return photos[idx] if idx < len(photos) else photos[0]

    def to_dict(self):
        photos = self.get_photos()
        return {
            'id': self.id, 'name': self.name, 'room_type': self.room_type,
            'capacity': self.capacity,
            'capacity_min': self.capacity_min or 0,
            'capacity_label': (
                f'{self.capacity_min}~{self.capacity} 人'
                if self.capacity_min and self.capacity_min > 0
                else f'{self.capacity} 人'
            ),
            'hourly_rate': self.hourly_rate,
            'description': self.description,
            'amenities': json.loads(self.amenities) if self.amenities else [],
            'photo_url': self.get_cover(),
            'photos': photos,
            'cover_index': self.cover_index or 0,
            'is_active': self.is_active, 'floor': self.floor,
            'min_hours': float(self.min_hours or 1.0),
            'cleaning_buffer': int(self.cleaning_buffer or 0),
            'advance_minutes': int(self.advance_minutes or 0),
            'prevent_fragment': bool(self.prevent_fragment),
            'block_prices': self.block_prices or '',
            'allow_hourly': self.allow_hourly is not False,
            'allow_block': bool(self.allow_block),
            'block_config': self.block_config or '',
            **_room_block_summary(self),
            'sort_order': self.sort_order or 0,
            'time_config': self.time_config or '',
        }


class Booking(db.Model):
    __tablename__ = 'bookings'
    id             = db.Column(db.Integer, primary_key=True)
    booking_number = db.Column(db.String(20), unique=True)
    room_id        = db.Column(db.Integer, db.ForeignKey('rooms.id'))
    customer_name  = db.Column(db.String(50), nullable=False)
    customer_phone = db.Column(db.String(20), nullable=False)
    customer_email = db.Column(db.String(100))
    department     = db.Column(db.String(100))
    date           = db.Column(db.String(10), nullable=False)
    start_time     = db.Column(db.String(5), nullable=False)
    end_time       = db.Column(db.String(5), nullable=False)
    duration       = db.Column(db.Float, default=1)
    segments       = db.Column(db.Text)   # JSON: [{"start":"08:30","end":"10:00"},...]
    total_price    = db.Column(db.Integer, default=0)
    original_price = db.Column(db.Integer, default=0)   # 折扣前原價
    coupon_code    = db.Column(db.String(50), default='')
    discount_amount= db.Column(db.Integer, default=0)   # 實際折抵金額
    attendees      = db.Column(db.Integer, default=1)
    purpose        = db.Column(db.Text)
    status         = db.Column(db.String(20), default='pending')
    note           = db.Column(db.Text)
    line_user_id   = db.Column(db.String(100))   # 綁定 LINE userId
    created_at     = db.Column(db.DateTime, default=tw_now)
    reminder_sent_at = db.Column(db.DateTime)                  # 前一天提醒已寄出時間
    payment_status = db.Column(db.String(20), default='')     # ''＝不需線上付款｜unpaid｜paid｜refunded｜expired
    payment_amount = db.Column(db.Integer, default=0)         # 應付（已付）金額
    paid_at        = db.Column(db.DateTime)
    payment_ref    = db.Column(db.String(40), default='')     # 綠界 MerchantTradeNo
    payment_method = db.Column(db.String(40), default='')
    room           = db.relationship('Room', backref='bookings')

    def to_dict(self):
        return {
            'id': self.id, 'booking_number': self.booking_number,
            'room_id': self.room_id,
            'room_name': self.room.name if self.room else '',
            'room_type': self.room.room_type if self.room else '',
            'customer_name': self.customer_name, 'customer_phone': self.customer_phone,
            'customer_email': self.customer_email, 'department': self.department,
            'date': self.date, 'start_time': self.start_time, 'end_time': self.end_time,
            'segments': self.segments,
            'duration': self.duration, 'total_price': self.total_price,
            'original_price': self.original_price or self.total_price,
            'coupon_code': self.coupon_code or '',
            'discount_amount': self.discount_amount or 0,
            'attendees': self.attendees, 'purpose': self.purpose,
            'status': self.status, 'note': self.note,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'payment_status': self.payment_status or '',
            'payment_amount': self.payment_amount or 0,
            'paid_at': self.paid_at.strftime('%Y-%m-%d %H:%M') if self.paid_at else '',
            'payment_method': self.payment_method or '',
        }


class SiteContent(db.Model):
    __tablename__ = 'site_content'
    id         = db.Column(db.Integer, primary_key=True)
    key        = db.Column(db.String(100), unique=True, nullable=False)
    value      = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=tw_now, onupdate=tw_now)

    @staticmethod
    def get(key, default=''):
        obj = SiteContent.query.filter_by(key=key).first()
        return obj.value if obj else default

    @staticmethod
    def set(key, value):
        obj = SiteContent.query.filter_by(key=key).first()
        if obj:
            obj.value = value
            obj.updated_at = datetime.now()
        else:
            obj = SiteContent(key=key, value=value)
            db.session.add(obj)
        db.session.commit()

class LineQA(db.Model):
    __tablename__ = 'line_qa'
    id         = db.Column(db.Integer, primary_key=True)
    keywords   = db.Column(db.String(500), nullable=False)  # 逗號分隔
    reply      = db.Column(db.Text, nullable=False)
    sort_order = db.Column(db.Integer, default=10)
    is_active  = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=tw_now)

    def to_dict(self):
        return {
            'id': self.id, 'keywords': self.keywords,
            'reply': self.reply, 'sort_order': self.sort_order,
            'is_active': self.is_active,
        }

class BlockedSlot(db.Model):
    """管理員封鎖的時段（不開放預約）"""
    __tablename__ = 'blocked_slots'
    id         = db.Column(db.Integer, primary_key=True)
    room_id    = db.Column(db.Integer, db.ForeignKey('rooms.id'), nullable=True)  # None = 全館
    date       = db.Column(db.String(10), nullable=False)   # YYYY-MM-DD
    start_time = db.Column(db.String(5), nullable=False)    # HH:MM
    end_time   = db.Column(db.String(5), nullable=False)    # HH:MM
    reason     = db.Column(db.String(200), default='')
    created_at = db.Column(db.DateTime, default=tw_now)
    room       = db.relationship('Room', backref='blocked_slots')

    def to_dict(self):
        return {
            'id': self.id, 'room_id': self.room_id,
            'room_name': self.room.name if self.room else '全館',
            'date': self.date, 'start_time': self.start_time, 'end_time': self.end_time,
            'reason': self.reason,
        }



# 後台權限代碼：頁面級（選單）＋「會員管理」頁內的細項操作。
# 'members' 本身只代表「能看會員列表」；每個操作要另外勾選，沒勾的後端會直接拒絕。
PAGE_PERM_LABELS = {
    'dashboard': '儀表板', 'bookings': '預約管理', 'rooms': '會議室管理', 'content': '文字內容',
    'photos': '照片管理', 'formfields': '表單欄位', 'blocked': '封鎖時段', 'lineusers': 'LINE用戶',
    'members': '會員管理', 'tier': '會員等級設定', 'redemption': '點數兌換管理', 'coupons': '優惠券管理',
    'points': '點數專區', 'consumption': '消費紀錄', 'scan': '掃碼累點', 'chat': '聊天記錄',
    'lineqa': 'LINE問答', 'linecontent': 'LINE訊息文字', 'payment': '付款設定', 'accounts': '帳號管理', 'logs': '登入紀錄',
}
MEMBER_ACTION_PERMS = {
    'members.contact':  '查看完整 Email／手機',
    'members.bookings': '查看預約記錄',
    'members.create':   '新增會員',
    'members.edit':     '編輯會員資料',
    'members.area':     '開放／關閉會員專區',
    'members.vip':      '設定鼎極卡',
    'members.block':    '停用／解除停用會員',
    'members.delete':   '刪除會員',
}
ADMIN_ALL_PERMS = list(PAGE_PERM_LABELS) + list(MEMBER_ACTION_PERMS)


class AdminUser(db.Model):
    __tablename__ = 'admin_users'
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(50), unique=True, nullable=False)
    password_hash  = db.Column(db.String(256), nullable=False)
    password_plain = db.Column(db.String(128), default='')  # 明文（供後台顯示用）
    display_name  = db.Column(db.String(50), default='')
    role          = db.Column(db.String(20), default='staff')
    permissions   = db.Column(db.Text, default='')
    is_active     = db.Column(db.Boolean, default=True)
    created_at    = db.Column(db.DateTime, default=tw_now)
    created_by    = db.Column(db.String(50), default='')

    def set_password(self, pw):
        self.password_hash  = generate_password_hash(pw)
        self.password_plain = pw

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

    def get_permissions(self):
        import json as _j
        ALL = list(ADMIN_ALL_PERMS)
        if self.role == 'superadmin':
            return ALL
        if self.permissions:
            try:
                return _j.loads(self.permissions)
            except Exception:
                pass
        defaults = {
            'admin':   ALL,
            'manager': ['dashboard','bookings','rooms','members','consumption'],
            'staff':   ['dashboard','bookings'],
        }
        return defaults.get(self.role, ['dashboard'])

    def to_dict(self):
        return {
            'id': self.id, 'username': self.username,
            'display_name': self.display_name, 'role': self.role,
            'permissions': self.get_permissions(),
            'is_active': self.is_active,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'created_by': self.created_by,
            'password_plain': self.password_plain or '',
        }


class AdminLoginLog(db.Model):
    __tablename__ = 'admin_login_logs'
    id          = db.Column(db.Integer, primary_key=True)
    username    = db.Column(db.String(50), nullable=False)
    success     = db.Column(db.Boolean, default=True)
    ip_address  = db.Column(db.String(50), default='')
    country     = db.Column(db.String(100), default='')
    city        = db.Column(db.String(100), default='')
    user_agent  = db.Column(db.String(300), default='')
    login_at    = db.Column(db.DateTime, default=tw_now)
    note        = db.Column(db.String(200), default='')

    def to_dict(self):
        return {
            'id': self.id, 'username': self.username,
            'success': self.success, 'ip_address': self.ip_address,
            'country': self.country, 'city': self.city,
            'user_agent': self.user_agent[:80] if self.user_agent else '',
            'login_at': self.login_at.strftime('%Y-%m-%d %H:%M:%S') if self.login_at else '',
            'note': self.note,
        }


class LineUser(db.Model):
    """LINE Bot 使用者記錄"""
    __tablename__ = 'line_users'
    id              = db.Column(db.Integer, primary_key=True)
    line_user_id    = db.Column(db.String(100), unique=True, nullable=False)
    phone           = db.Column(db.String(20))
    display_name    = db.Column(db.String(100))
    is_admin        = db.Column(db.Boolean, default=False)
    created_at      = db.Column(db.DateTime, default=tw_now)
    booking_session = db.Column(db.Text)  # JSON：儲存預約對話進度

    def to_dict(self):
        return {
            'line_user_id': self.line_user_id, 'phone': self.phone,
            'display_name': self.display_name, 'is_admin': self.is_admin,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
        }

class Member(db.Model):
    __tablename__ = 'members'
    id                    = db.Column(db.Integer, primary_key=True)
    name                  = db.Column(db.String(50), nullable=False)
    phone                 = db.Column(db.String(20), unique=True)
    email                 = db.Column(db.String(100), unique=True)
    password_hash         = db.Column(db.String(256))
    is_verified_email     = db.Column(db.Boolean, default=False)
    is_verified_phone     = db.Column(db.Boolean, default=False)
    is_blocked            = db.Column(db.Boolean, default=False)
    block_reason          = db.Column(db.String(200), default='')
    block_until           = db.Column(db.String(10), default='')   # 停用到哪天（含）；空白＝永久
    email_verify_token    = db.Column(db.String(100))
    email_token_expires   = db.Column(db.DateTime)
    phone_verify_code     = db.Column(db.String(6))
    phone_verify_attempts = db.Column(db.Integer, default=0)
    phone_code_expires    = db.Column(db.DateTime)
    reset_token           = db.Column(db.String(100))
    reset_token_expires   = db.Column(db.DateTime)
    line_user_id          = db.Column(db.String(100))
    points                = db.Column(db.Integer, default=0)
    carrier_code          = db.Column(db.String(20), default='')
    created_at            = db.Column(db.DateTime, default=tw_now)
    last_login            = db.Column(db.DateTime)
    # 擴充會員資料欄位
    birthday              = db.Column(db.String(20), default='')
    gender                = db.Column(db.String(10), default='')   # male/female/other
    id_number             = db.Column(db.String(30), default='')
    home_phone            = db.Column(db.String(30), default='')   # JSON: {area,number,ext}
    residence             = db.Column(db.String(20), default='')   # taiwan/mainland/hk/other
    address               = db.Column(db.String(200), default='')
    invite_code           = db.Column(db.String(30), default='')
    vip_discount          = db.Column(db.Integer, default=0)       # 0=無; 85=85折; 90=9折
    vip_card_note         = db.Column(db.String(200), default='')
    # 會員專區（會員卡/優惠券/點數/消費紀錄）是否對此會員開放；全站預設隱藏
    show_member_area      = db.Column(db.Boolean, default=False)
    privacy_agreed_at     = db.Column(db.DateTime)                  # 同意隱私權政策時間

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        if not self.password_hash:   # LINE 登入建立的會員沒有密碼
            return False
        return check_password_hash(self.password_hash, pw)

    def to_dict(self):
        return {
            'id': self.id, 'name': self.name,
            'phone': self.phone, 'email': self.email,
            'member_number': str(self.id).zfill(10),
            'carrier_code': self.carrier_code or '',
            'is_verified_email': self.is_verified_email,
            'is_verified_phone': self.is_verified_phone,
            'is_blocked': self.is_blocked,
            'block_reason': self.block_reason or '',
            'block_until': self.block_until or '',
            'points': self.points or 0,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'last_login': self.last_login.strftime('%Y-%m-%d %H:%M') if self.last_login else '',
            'birthday': self.birthday or '',
            'gender': self.gender or '',
            'id_number': self.id_number or '',
            'home_phone': self.home_phone or '',
            'residence': self.residence or '',
            'address': self.address or '',
            'invite_code': self.invite_code or '',
            'vip_discount': self.vip_discount or 0,
            'vip_card_note': self.vip_card_note or '',
            'show_member_area': bool(self.show_member_area),
            **_member_module_fields(self),
        }


# ── 會員專區各區塊顯示設定（後台 site_content: member_modules，JSON）──
# 每個區塊的模式：'all' = 所有人可見；'vip' = 僅開放「會員專區」的指定會員；'off' = 全部隱藏
MEMBER_MODULES = ['card', 'coupons', 'points', 'redemption', 'consumption', 'carrier',
                  'home_features', 'booking_coupon', 'terms', 'support']
_MODULE_MODES = ('all', 'vip', 'off')
_MODULE_DEFAULT_ALL = {'support'}   # 非會員專屬功能，預設所有人可見


def member_module_modes():
    """回傳 {區塊: 模式}。未設定時預設 'vip'；舊設定 member_area_public='1' 視為全部 'all'。
    同一個 request 內快取，避免列出大量會員時重複查詢。"""
    try:
        from flask import g as _g, has_request_context as _hrc
        if _hrc() and getattr(_g, '_member_modes', None) is not None:
            return dict(_g._member_modes)
    except Exception:
        _hrc = None
    import json as _json
    try:
        legacy_all = (SiteContent.get('member_area_public') or '0') == '1'
        raw = _json.loads(SiteContent.get('member_modules') or '{}')
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        legacy_all, raw = False, {}
    def _default(k):
        if legacy_all or k in _MODULE_DEFAULT_ALL:
            return 'all'
        return 'vip'
    modes = {k: (raw.get(k) if raw.get(k) in _MODULE_MODES else _default(k)) for k in MEMBER_MODULES}
    try:
        from flask import g as _g, has_request_context as _hrc2
        if _hrc2():
            _g._member_modes = dict(modes)
    except Exception:
        pass
    return modes


def member_modules_for(m, modes=None):
    """回傳 {區塊: 是否可見}，依會員是否被個別開放而定。"""
    modes = modes or member_module_modes()
    vip = bool(m is not None and getattr(m, 'show_member_area', False))
    return {k: (v == 'all' or (v == 'vip' and vip)) for k, v in modes.items()}


def member_module_enabled(m, key):
    return member_modules_for(m).get(key, False)


def member_area_enabled_for(m):
    """會員中心是否以完整模式呈現（任一會員專屬區塊可見）。"""
    mods = member_modules_for(m)
    return any(mods[k] for k in ('card', 'coupons', 'points', 'redemption', 'consumption', 'carrier'))


def _member_module_fields(m):
    mods = member_modules_for(m)
    return {
        'modules': mods,
        'member_area_enabled': any(mods[k] for k in ('card', 'coupons', 'points', 'redemption', 'consumption', 'carrier')),
    }


class Coupon(db.Model):
    __tablename__ = 'coupons'
    id             = db.Column(db.Integer, primary_key=True)
    code           = db.Column(db.String(50), unique=True, nullable=False)
    name           = db.Column(db.String(100), nullable=False)
    description    = db.Column(db.Text, default='')
    discount_type  = db.Column(db.String(20), default='fixed')   # 'fixed' | 'percent'
    discount_value = db.Column(db.Float, default=0)
    min_spend      = db.Column(db.Float, default=0)
    max_uses       = db.Column(db.Integer, default=0)
    used_count     = db.Column(db.Integer, default=0)
    start_date     = db.Column(db.String(20))
    end_date       = db.Column(db.String(20))
    is_active      = db.Column(db.Boolean, default=True)
    min_tier       = db.Column(db.String(20), default='')    # '' = 不限；'green'、'black'（舊代碼見 _LEGACY_TIERS）
    first_booking_only = db.Column(db.Boolean, default=False)
    room_ids       = db.Column(db.Text, default='')          # comma-separated room IDs, '' = all rooms
    valid_time_from = db.Column(db.String(5), default='')    # 'HH:MM', '' = no restriction
    valid_time_to   = db.Column(db.String(5), default='')
    created_at     = db.Column(db.DateTime, default=tw_now)

    def to_dict(self):
        return {
            'id': self.id, 'code': self.code, 'name': self.name,
            'description': self.description or '',
            'discount_type': self.discount_type,
            'discount_value': self.discount_value,
            'min_spend': self.min_spend or 0,
            'max_uses': self.max_uses or 0,
            'used_count': self.used_count or 0,
            'start_date': self.start_date or '',
            'end_date': self.end_date or '',
            'is_active': self.is_active,
            'min_tier': self.min_tier or '',
            'first_booking_only': self.first_booking_only or False,
            'room_ids': self.room_ids or '',
            'valid_time_from': self.valid_time_from or '',
            'valid_time_to': self.valid_time_to or '',
            'created_at': self.created_at.strftime('%Y-%m-%d') if self.created_at else '',
        }


class MemberCoupon(db.Model):
    __tablename__ = 'member_coupons'
    id         = db.Column(db.Integer, primary_key=True)
    member_id  = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=False)
    coupon_id  = db.Column(db.Integer, db.ForeignKey('coupons.id'), nullable=False)
    is_used    = db.Column(db.Boolean, default=False)
    used_at    = db.Column(db.DateTime)
    booking_id = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=tw_now)


class PointTransaction(db.Model):
    __tablename__ = 'point_transactions'
    id          = db.Column(db.Integer, primary_key=True)
    member_id   = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=False)
    type        = db.Column(db.String(20), default='earn')  # earn | spend | adjust
    points      = db.Column(db.Integer, default=0)
    amount      = db.Column(db.Integer, default=0)  # 對應消費金額（NT$），用於升等累計
    description = db.Column(db.String(200), default='')
    booking_id  = db.Column(db.Integer)
    created_at  = db.Column(db.DateTime, default=tw_now)


class ChatSession(db.Model):
    __tablename__ = 'chat_sessions'
    id           = db.Column(db.Integer, primary_key=True)
    session_key  = db.Column(db.String(64), unique=True, nullable=False)  # 前端 uuid
    visitor_name = db.Column(db.String(50), default='訪客')
    is_human_mode = db.Column(db.Boolean, default=False)  # True=真人接管
    is_resolved  = db.Column(db.Boolean, default=False)
    created_at   = db.Column(db.DateTime, default=tw_now)
    updated_at   = db.Column(db.DateTime, default=tw_now, onupdate=tw_now)
    messages     = db.relationship('ChatMessage', backref='session', lazy=True,
                                   order_by='ChatMessage.created_at')

    def to_dict(self):
        msgs = [m.to_dict() for m in self.messages]
        return {
            'id': self.id,
            'session_key': self.session_key,
            'visitor_name': self.visitor_name,
            'is_human_mode': self.is_human_mode,
            'is_resolved': self.is_resolved,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'updated_at': self.updated_at.strftime('%Y-%m-%d %H:%M') if self.updated_at else '',
            'message_count': len(msgs),
            'last_message': msgs[-1]['content'][:40] if msgs else '',
        }


class ChatMessage(db.Model):
    __tablename__ = 'chat_messages'
    id         = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey('chat_sessions.id'))
    role       = db.Column(db.String(10), nullable=False)  # 'user' | 'bot' | 'human'
    content    = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=tw_now)

    def to_dict(self):
        return {
            'id': self.id,
            'role': self.role,
            'content': self.content,
            'created_at': self.created_at.strftime('%H:%M') if self.created_at else '',
        }


class RedemptionItem(db.Model):
    __tablename__ = 'redemption_items'
    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(100), nullable=False)
    category    = db.Column(db.String(50), default='其他')
    description = db.Column(db.Text, default='')
    points_cost = db.Column(db.Integer, nullable=False, default=100)
    stock       = db.Column(db.Integer, default=-1)   # -1 = 無限
    image_url   = db.Column(db.String(300), default='')
    sort_order  = db.Column(db.Integer, default=0)
    is_active   = db.Column(db.Boolean, default=True)
    created_at  = db.Column(db.DateTime, default=tw_now)

    def to_dict(self):
        return {
            'id': self.id, 'name': self.name, 'category': self.category,
            'description': self.description or '',
            'points_cost': self.points_cost,
            'stock': self.stock,
            'image_url': self.image_url or '',
            'sort_order': self.sort_order or 0,
            'is_active': self.is_active,
            'created_at': self.created_at.strftime('%Y-%m-%d') if self.created_at else '',
        }


class RedemptionRecord(db.Model):
    __tablename__ = 'redemption_records'
    id          = db.Column(db.Integer, primary_key=True)
    member_id   = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=False)
    item_id     = db.Column(db.Integer, db.ForeignKey('redemption_items.id'), nullable=False)
    item_name   = db.Column(db.String(100), default='')
    points_cost = db.Column(db.Integer, default=0)
    status      = db.Column(db.String(20), default='pending')  # pending | completed | cancelled
    note        = db.Column(db.String(200), default='')
    created_at  = db.Column(db.DateTime, default=tw_now)

    item   = db.relationship('RedemptionItem', backref='records', lazy=True)
    member = db.relationship('Member', backref='redemption_records', lazy=True)

    def to_dict(self):
        return {
            'id': self.id, 'member_id': self.member_id,
            'item_id': self.item_id,
            'item_name': self.item_name or '',
            'points_cost': self.points_cost,
            'status': self.status,
            'note': self.note or '',
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'image_url': self.item.image_url if self.item else '',
        }


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def check_admin():
    uid = session.get('admin_user_id')
    if uid is not None:
        if uid == 0:
            return None
        u = AdminUser.query.get(uid)
        if u and u.is_active:
            return None
        session.clear()
        return jsonify({'error': 'Unauthorized'}), 401
    # 只接受登入後的 session（不再接受以密碼放在 header 的舊驗證方式）
    return jsonify({'error': 'Unauthorized'}), 401


# ── 防呆：共用驗證 ──
import re as _re_v
_TIME_RE  = _re_v.compile(r'^([01]\d|2[0-3]):[0-5]\d$')
_DATE_RE  = _re_v.compile(r'^\d{4}-\d{2}-\d{2}$')
_EMAIL_RE = _re_v.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]{2,}$')
_PHONE_RE = _re_v.compile(r'^\+?[0-9]{8,15}$')


def _num(d, key, lo=None, hi=None, label=None, integer=False):
    """檢查 d[key] 是否為範圍內的數字；回傳錯誤訊息或空字串（未提供則略過）。"""
    if key not in d or d[key] in (None, ''):
        return ''
    try:
        v = float(d[key])
        if integer and v != int(v):
            raise ValueError
    except (TypeError, ValueError):
        return f'「{label or key}」必須是{"整數" if integer else "數字"}'
    if lo is not None and v < lo:
        return f'「{label or key}」不可小於 {lo}'
    if hi is not None and v > hi:
        return f'「{label or key}」不可大於 {hi}'
    return ''


def _valid_date(v):
    if not v or not _DATE_RE.match(str(v)):
        return False
    try:
        datetime.strptime(v, '%Y-%m-%d'); return True
    except ValueError:
        return False


def _validate_room(d):
    for args in [('capacity', 1, 10000, '容納人數', True), ('capacity_min', 0, 10000, '最少人數', True),
                 ('hourly_rate', 0, 1000000, '每小時費率', True), ('min_hours', 0, 24, '最低預約時數'),
                 ('cleaning_buffer', 0, 480, '清潔緩衝時間', True), ('advance_minutes', 0, 60 * 24 * 60, '提前預約時間', True),
                 ('sort_order', -10000, 10000, '排序', True)]:
        e = _num(d, *args[:4], integer=(len(args) > 4 and args[4]))
        if e: return e
    try:
        if d.get('capacity_min') and d.get('capacity') and int(d['capacity_min']) > int(d['capacity']):
            return '最少人數不可大於最多人數'
    except (TypeError, ValueError):
        pass
    if 'name' in d and not str(d.get('name') or '').strip():
        return '請填寫會議室名稱'
    if d.get('block_config'):
        _e = _validate_block_config(d['block_config'])
        if _e: return _e
    if 'allow_hourly' in d and 'allow_block' in d and not d['allow_hourly'] and not d['allow_block']:
        return '「按小時」與「時段」預約至少要開放一種'
    if d.get('block_prices'):
        try:
            bp = json.loads(d['block_prices'])
            for grp in ('blocks', 'combos'):
                for k, v in (bp.get(grp) or {}).items():
                    if float(v) < 0: return '時段價格不可為負數'
        except Exception:
            return '時段價格格式錯誤'
    return ''


def _validate_block_config(raw):
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return '時段方案格式錯誤'
    blocks = cfg.get('blocks') or []
    if not blocks:
        return '時段方案至少要有一個時段'
    ids, names = set(), set()
    for b in blocks:
        nm = str(b.get('name') or '').strip()
        if not nm: return '每個時段都需要名稱'
        if nm in names: return f'時段名稱「{nm}」重複'
        names.add(nm)
        if not b.get('id') or b['id'] in ids: return '時段代號重複，請重新整理後再試'
        ids.add(b['id'])
        if not _TIME_RE.match(str(b.get('start', ''))) or not _TIME_RE.match(str(b.get('end', ''))):
            return f'時段「{nm}」的時間格式錯誤'
        if b['start'] == b['end']: return f'時段「{nm}」的開始與結束時間不可相同'
        try:
            if float(b.get('price', 0)) < 0: return f'時段「{nm}」的價格不可為負數'
        except (TypeError, ValueError):
            return f'時段「{nm}」的價格必須是數字'
    rng = sorted((_seg_range(b['start'], b['end']), b['name']) for b in blocks)
    for (r1, n1), (r2, n2) in zip(rng, rng[1:]):
        if r2[0] < r1[1]: return f'時段「{n1}」與「{n2}」的時間重疊'
    for c in cfg.get('combos') or []:
        cb = c.get('blocks') or []
        if len(cb) < 2: return '每個組合至少要包含 2 個時段'
        if any(x not in ids for x in cb): return '組合中有已刪除的時段，請重新勾選'
        try:
            if float(c.get('price', 0)) < 0: return '組合價格不可為負數'
        except (TypeError, ValueError):
            return '組合價格必須是數字'
    return ''


def require_superadmin():
    """僅超級管理員可執行（刪除帳務／稽核紀錄等）。回傳錯誤 response 或 None。"""
    err = check_admin()
    if err:
        return err
    if session.get('admin_user_id') == 0:
        return None
    u = get_current_admin()
    if u and getattr(u, 'role', '') == 'superadmin':
        return None
    return jsonify({'error': '此操作僅限超級管理員'}), 403


def _is_superadmin():
    if session.get('admin_user_id') == 0:
        return True
    u = get_current_admin()
    return bool(u and u.role == 'superadmin')


def admin_has_perm(perm):
    """目前登入的後台帳號是否有某項權限。細項（members.xxx）必須同時有 members 頁面權限。"""
    if _is_superadmin():
        return True
    u = get_current_admin()
    perms = u.get_permissions() if u else []
    return perm in perms and perm.split('.')[0] in perms


def require_perm(*perms):
    """已登入且具備其中任一權限才放行。回傳錯誤 response 或 None。"""
    err = check_admin()
    if err:
        return err
    if any(admin_has_perm(p) for p in perms):
        return None
    label = MEMBER_ACTION_PERMS.get(perms[0]) or PAGE_PERM_LABELS.get(perms[0])
    return jsonify({'error': f'您的帳號沒有「{label}」的權限' if label else '您的帳號沒有此功能的權限'}), 403


def _my_perm_limit():
    """目前帳號可授予的權限上限；None＝不限（超級管理員）。
    必須在修改帳號「之前」取得：改自己的帳號時，操作者與被改的是同一筆資料。"""
    if _is_superadmin():
        return None
    me = get_current_admin()
    return set(me.get_permissions()) if me else set()


def _within_perms(u, limit):
    """非超級管理員只能管理「權限不超過自己」的帳號，避免替自己或別人加權限。"""
    return limit is None or (u.role != 'superadmin' and set(u.get_permissions()) <= limit)


def _can_see_member_contact():
    return admin_has_perm('members.contact') or admin_has_perm('members.edit')   # 能編輯就必須看得到


def _mask_phone(v):
    v = v or ''
    return (v[:4] + '***' + v[-3:]) if len(v) >= 9 else ('***' if v else v)


def _mask_email(v):
    if not v:
        return v
    name, _, dom = v.partition('@')
    return name[:2] + '***' + (f'@{dom}' if dom else '')


def member_admin_dict(m):
    """後台用的會員資料：沒有「查看完整 Email／手機」權限時遮蔽聯絡方式與個資。"""
    d = m.to_dict()
    if not _can_see_member_contact():
        d['email'], d['phone'] = _mask_email(d['email']), _mask_phone(d['phone'])
        for k in ('carrier_code', 'birthday', 'id_number', 'home_phone', 'address'):
            d[k] = ''
    return d


def get_current_admin():
    if session.get('admin_user_id') is not None:
        uid = session['admin_user_id']
        if uid == 0:
            return AdminUser.query.filter_by(username='admin').first()
        return AdminUser.query.get(uid)
    return None

def get_client_ip():
    for h in ['X-Forwarded-For', 'X-Real-IP', 'CF-Connecting-IP']:
        v = request.headers.get(h)
        if v:
            return v.split(',')[0].strip()
    return request.remote_addr or ''


def get_ip_location(ip):
    CC_MAP = {
        'TW':'台灣','CN':'中國','US':'美國','JP':'日本','KR':'韓國',
        'HK':'香港','SG':'新加坡','GB':'英國','DE':'德國','FR':'法國',
        'AU':'澳洲','CA':'加拿大','IN':'印度','BR':'巴西','TH':'泰國',
        'VN':'越南','ID':'印尼','MY':'馬來西亞','PH':'菲律賓','RU':'俄羅斯',
        'NL':'荷蘭','IT':'義大利','ES':'西班牙',
    }
    CITY_MAP = {
        'Taipei':'台北市','Taipei City':'台北市',
        'New Taipei City':'新北市','New Taipei':'新北市',
        'Taichung':'台中市','Taichung City':'台中市',
        'Kaohsiung':'高雄市','Kaohsiung City':'高雄市',
        'Tainan':'台南市','Tainan City':'台南市',
        'Hsinchu':'新竹市','Hsinchu City':'新竹市',
        'Keelung':'基隆市','Taoyuan':'桃園市','Taoyuan City':'桃園市',
        'Zhongli':'中壢區','Banqiao':'板橋區','Xinzhuang':'新莊區',
        'Sanchong':'三重區','Xindian':'新店區','Bade':'八德區',
        'Bade District':'八德區','Zhubei':'竹北市',
        'Hualien':'花蓮市','Yilan':'宜蘭市','Pingtung':'屏東市',
        'Chiayi':'嘉義市','Changhua':'彰化市','Yunlin':'雲林縣',
        'Nantou':'南投市','Miaoli':'苗栗市','Taitung':'台東市',
    }
    if not ip or ip in ('127.0.0.1', '::1', 'localhost'):
        return '本機', ''
    try:
        r = http_requests.get(
            f'http://ip-api.com/json/{ip}?fields=status,country,countryCode,city',
            timeout=3)
        d = r.json()
        if d.get('status') == 'success':
            cc = d.get('countryCode', '')
            country = CC_MAP.get(cc, d.get('country', ''))
            city_en = d.get('city', '')
            city = CITY_MAP.get(city_en, city_en)
            return country, city
    except Exception:
        pass
    return '', ''



def generate_booking_number():
    today = tw_now().strftime('%Y%m%d')
    count = Booking.query.filter(Booking.booking_number.like(f'MR{today}%')).count()
    return f'MR{today}{str(count + 1).zfill(4)}'


def _upload_ext(f):
    """由檔名或 MIME 判斷副檔名；不支援回傳空字串。"""
    fn = (getattr(f, 'filename', '') or '').lower()
    if '.' in fn and fn.rsplit('.', 1)[1] in ALLOWED_EXTENSIONS:
        return 'jpg' if fn.rsplit('.', 1)[1] == 'jpeg' else fn.rsplit('.', 1)[1]
    return _MIME_EXT.get((getattr(f, 'mimetype', '') or '').lower(), '')


def allowed_file(fn):
    return '.' in fn and fn.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def store_upload(f, prefix=''):
    """儲存上傳圖片：優先 Cloudinary（HEIC 轉 JPG），失敗則存本機 static/uploads。
    回傳 (url, 錯誤訊息)。"""
    if not f or not getattr(f, 'filename', None) and not getattr(f, 'mimetype', None):
        return '', '未選擇檔案'
    ext = _upload_ext(f)
    if not ext:
        return '', '不支援的檔案格式（支援 JPG、PNG、GIF、WEBP、HEIC）'
    if USE_CLOUDINARY:
        url = _upload_to_cloudinary(f, to_jpg=ext in ('heic', 'heif'))
        if url:
            return url, ''
        print('[upload] Cloudinary 失敗，改存本機')
    if ext in ('heic', 'heif'):
        return '', 'HEIC 照片目前無法處理，請改用 JPG 或 PNG'
    try:
        if hasattr(f, 'stream') and hasattr(f.stream, 'seek'):
            f.stream.seek(0)
        os.makedirs(UPLOAD_FOLDER, exist_ok=True)
        filename = f'{prefix}{uuid.uuid4().hex}.{ext}'
        f.save(os.path.join(UPLOAD_FOLDER, filename))
        return f'/static/uploads/{filename}', ''
    except Exception as e:
        print(f'[upload] 本機儲存失敗：{e}')
        return '', '檔案儲存失敗，請稍後再試'


def _parse_booking_segments(b):
    """解析預約的 segments JSON，若無則用 start/end_time 組成單段。"""
    if b.segments:
        try:
            segs = json.loads(b.segments)
            if segs:
                return segs
        except Exception:
            pass
    return [{'start': b.start_time, 'end': b.end_time}]


def _load_slot_context(room_id, date, exclude_id=None):
    """一次性載入可用性所需資料（3 queries），供 check / get_booked_slots 共用。
    回傳 (buffer_minutes, [(booking, segments), ...], [blocked_slot, ...])
    """
    room = Room.query.get(room_id)
    buffer = int(room.cleaning_buffer or 0) if room else 0
    bookings = Booking.query.filter_by(room_id=room_id, date=date).filter(
        Booking.status.in_(['pending', 'confirmed', 'completed'])).all()
    if exclude_id:
        bookings = [b for b in bookings if b.id != exclude_id]
    bookings_with_segs = [(b, _parse_booking_segments(b)) for b in bookings]
    blocked = BlockedSlot.query.filter_by(date=date).filter(
        (BlockedSlot.room_id == room_id) | (BlockedSlot.room_id.is_(None))
    ).all()
    return buffer, bookings_with_segs, blocked


def _seg_range(start_time, end_time):
    """時段轉分鐘；結束 ≤ 開始視為跨日（例：18:00–02:00 → 1080–1560）。"""
    def m(t): h, mn = map(int, t.split(':')); return h*60+mn
    s, e = m(start_time), m(end_time)
    if e <= s:
        e += 24 * 60
    return s, e


def check_availability(room_id, date, start_time, end_time, exclude_id=None, ignore_buffer=False):
    """檢查單一時段是否可用（含清潔緩衝及封鎖時段）。時段制（固定場次）不套用清潔緩衝。"""
    s, e = _seg_range(start_time, end_time)
    buffer, bws, blocked = _load_slot_context(room_id, date, exclude_id)
    if ignore_buffer:
        buffer = 0
    for _, segs in bws:
        for seg in segs:
            ss, se = _seg_range(seg['start'], seg['end'])
            if not (e <= ss or s >= se + buffer):
                return False
    for bl in blocked:
        bs, be = _seg_range(bl.start_time, bl.end_time)
        if not (e <= bs or s >= be):
            return False
    return True


def check_segments_availability(room_id, date, segments, exclude_id=None, ignore_buffer=False):
    """批次檢查多段時段是否全部可用（只查一次資料庫）。"""
    buffer, bws, blocked = _load_slot_context(room_id, date, exclude_id)
    if ignore_buffer:
        buffer = 0
    for seg in segments:
        s, e = _seg_range(seg['start'], seg['end'])
        for _, existing_segs in bws:
            for eseg in existing_segs:
                es, ee = _seg_range(eseg['start'], eseg['end'])
                if not (e <= es or s >= ee + buffer):
                    return False, seg
        for bl in blocked:
            bs, be = _seg_range(bl.start_time, bl.end_time)
            if not (e <= bs or s >= be):
                return False, seg
    return True, None


def _segment_fills_gap(room, date, start_time, end_time):
    """判斷時段是否已填滿一段被夾住的空檔。

    若時段前後相鄰的 30 分鐘都不可預約（已預約 / 清潔緩衝 / 封鎖 /
    非開放時間 / 超出 08:00–22:00 格線），代表使用者不可能再選更長，
    此時豁免最低預約時數限制，讓孤立的短空檔仍可被預約。"""
    def m(t): h, mn = map(int, t.split(':')); return h*60+mn
    def t(mins): return f'{mins//60:02d}:{mins%60:02d}'
    open_periods = _get_open_periods(room, date)

    def side_unavailable(s, e):
        if s < 8 * 60 or e > 22 * 60:
            return True
        if open_periods and not any(
                m(p['start']) <= s and e <= m(p['end']) for p in open_periods):
            return True
        return not check_availability(room.id, date, t(s), t(e))

    s, e = m(start_time), m(end_time)
    return side_unavailable(s - 30, s) and side_unavailable(e, e + 30)


def _fragment_violation(room, date, segments):
    """防止零碎空檔：預約後，前後剩下的空檔必須是 0 或 ≥ 最低預約時數。

    規則與現有可用性一致：既有預約之後需保留清潔緩衝；新預約可緊接在下一筆預約之前。
    - 前方空檔＝上一個不可預約時間點 → 本段開始
    - 後方空檔＝本段結束＋清潔緩衝 → 下一個不可預約時間點
    回傳 None（通過）或 dict(start, end, side, gap, min)。"""
    if not room or not room.prevent_fragment:
        return None
    min_h = float(room.min_hours or 0)
    if min_h <= 0:
        return None
    min_m = int(round(min_h * 60))

    def m(t): h, mn = map(int, t.split(':')); return h*60+mn
    buffer, bws, blocked = _load_slot_context(room.id, date)
    busy = [(0, 8 * 60), (22 * 60, 24 * 60)]                       # 時段格線外
    for _, segs in bws:                                             # 既有預約＋清潔
        for sg in segs:
            busy.append((m(sg['start']), m(sg['end']) + buffer))
    for bl in blocked:                                              # 後台封鎖
        busy.append((m(bl.start_time), m(bl.end_time)))
    periods = sorted((m(p['start']), m(p['end'])) for p in _get_open_periods(room, date))
    if periods:                                                     # 非開放時間
        cur = 0
        for ps, pe in periods:
            if ps > cur: busy.append((cur, ps))
            cur = max(cur, pe)
        busy.append((cur, 24 * 60))
    adv = int(room.advance_minutes or 0)                            # 已過去／未達提前時間
    now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
    today = now_tw.strftime('%Y-%m-%d')
    if date == today:
        busy.append((0, now_tw.hour * 60 + now_tw.minute + adv))
    elif date < today:
        return None
    segs = [(m(sg['start']), m(sg['end'])) for sg in segments]

    for i, (s, e) in enumerate(segs):
        others = [(os_, oe + buffer) for j, (os_, oe) in enumerate(segs) if j != i]
        iv = busy + others
        prev_end = max([b for a, b in iv if b <= s] + [0])
        before = s - prev_end
        a_ = e + buffer
        if any(a <= a_ < b for a, b in iv):
            after = 0
        else:
            nxt = min([a for a, b in iv if a >= a_] + [24 * 60])
            after = nxt - a_
        for side, gap in (('前', before), ('後', after)):
            if 0 < gap < min_m:
                return {'start': f'{s//60:02d}:{s%60:02d}', 'end': f'{e//60:02d}:{e%60:02d}',
                        'side': side, 'gap': gap, 'min': min_h}
    return None


def _fragment_message(v):
    g = v['gap']
    gap_str = (f'{g // 60} 小時' + (f' {g % 60} 分鐘' if g % 60 else '')) if g >= 60 else f'{g} 分鐘'
    min_disp = int(v['min']) if v['min'] == int(v['min']) else v['min']
    tpl = SiteContent.get('msg_fragment_server') or \
        '時段 {start}–{end} 會讓{side}方只剩 {gap} 的空檔（每段最少需 {min} 小時），其他客人將無法預約。請調整開始時間，讓時段緊接在已預約時段或開放時間的前後。'
    return (tpl.replace('{start}', v['start']).replace('{end}', v['end']).replace('{side}', v['side'])
               .replace('{gap}', gap_str).replace('{min}', str(min_disp)))


def _within_open_periods(room, date_str, start_time, end_time):
    """檢查時段是否完全落在該房間當日開放時段內（未設定 time_config 則不限制）。"""
    if not room or not room.time_config:
        return True
    def m(t): h, mn = map(int, t.split(':')); return h*60+mn
    s, e = m(start_time), m(end_time)
    return any(m(p['start']) <= s and e <= m(p['end'])
               for p in _get_open_periods(room, date_str))


def _restore_booking_benefits(b):
    """取消預約時退還優惠券、扣回已發放的點數（呼叫端負責 commit）。"""
    try:
        if b.coupon_code and (b.discount_amount or 0) > 0:
            for code in b.coupon_code.split('+'):
                code = code.strip()
                if not code or code.startswith('VIP'):
                    continue
                c = Coupon.query.filter_by(code=code).first()
                if c and (c.used_count or 0) > 0:
                    c.used_count -= 1
            for mc in MemberCoupon.query.filter_by(booking_id=b.id, is_used=True).all():
                mc.is_used = False
                mc.used_at = None
                mc.booking_id = None
    except Exception as e:
        print(f'[cancel coupon restore error] {e}')
    try:
        earned = PointTransaction.query.filter_by(booking_id=b.id, type='earn').all()
        total = sum(t.points or 0 for t in earned)
        if total > 0:
            member = Member.query.get(earned[0].member_id)
            if member:
                member.points = max(0, (member.points or 0) - total)
                db.session.add(PointTransaction(
                    member_id=member.id, type='adjust', points=-total,
                    amount=b.total_price or 0,
                    description=f'預約取消扣回 #{b.booking_number}',
                    booking_id=b.id))
    except Exception as e:
        print(f'[cancel points restore error] {e}')


def _award_booking_points(b):
    """發放預約點數（同一筆訂單只發一次，confirm / complete 共用）。"""
    try:
        if PointTransaction.query.filter_by(booking_id=b.id, type='earn').first():
            return
        _per = float(SiteContent.get('points_per_amount') or '10') or 10
        _base = max(0, int((b.total_price or 0) // _per))
        if _base > 0:
            member = Member.query.filter_by(phone=b.customer_phone).first()
            if not member and b.customer_email:
                member = Member.query.filter_by(email=b.customer_email).first()
            if member:
                _tier = _calc_member_tier(member)
                _rate = _get_tier_pts_rate(_tier)
                earned = max(0, int(_base * _rate))
                member.points = (member.points or 0) + earned
                tier_label = TIER_LABELS.get(_tier, '')
                db.session.add(PointTransaction(
                    member_id=member.id, type='earn', points=earned,
                    amount=b.total_price or 0,
                    description=f'預約確認 #{b.booking_number}（{tier_label} x{_rate}）',
                    booking_id=b.id))
                db.session.commit()
    except Exception as _pe:
        print(f'[points earn error] {_pe}')


def get_booked_slots(room_id, date):
    def _add_min(t, mins):
        if not mins: return t
        h, mn = map(int, t.split(':'))
        total = h * 60 + mn + mins
        return f'{total//60:02d}:{total%60:02d}'
    buffer, bws, blocked = _load_slot_context(room_id, date)
    result = []
    for b, segs in bws:
        for seg in segs:
            _end = seg['end'] if _seg_range(seg['start'], seg['end'])[1] < 24 * 60 else '23:59'  # 跨日時段：舊版格線只到當日
            result.append({'start': seg['start'],
                           'end': _add_min(_end, buffer) if _end != '23:59' else '23:59',
                           'actual_end': _end,
                           'booking_number': b.booking_number})
    for bl in blocked:
        result.append({'start': bl.start_time, 'end': bl.end_time,
                       'blocked': True, 'reason': bl.reason or '不開放'})
    return result


def admin_line_ids():
    return [u.line_user_id for u in LineUser.query.filter_by(is_admin=True).all()]


def upsert_line_user(user_id, display_name=''):
    lu = LineUser.query.filter_by(line_user_id=user_id).first()
    if not lu:
        lu = LineUser(line_user_id=user_id, display_name=display_name)
        db.session.add(lu)
        db.session.commit()
    return lu


# ─────────────────────────────────────────────
# Static Files
# ─────────────────────────────────────────────

# 新版前台專用網域（首頁直接顯示 /v2）
V2_HOSTS = [h.strip().lower() for h in os.environ.get('V2_HOSTS', 'menyuyu.crownai.ink').split(',') if h.strip()]


def _is_v2_host():
    return (request.host or '').split(':')[0].lower() in V2_HOSTS


@app.route('/')
def index():
    if _is_v2_host() and v2_enabled():
        return render_v2_index()
    # 網站標題（後台「文字內容編輯 → 網站標題」）直接寫進 <title>，LINE／瀏覽器一開啟就顯示正確名稱
    title = (SiteContent.get('site_title') or '').strip()
    if not title:
        return send_from_directory('static', 'index.html')
    import html as _html
    with open(os.path.join(app.root_path, 'static', 'index.html'), encoding='utf-8') as f:
        page = f.read()
    page = page.replace('<title>會議室預約系統</title>', f'<title>{_html.escape(title)}</title>', 1)
    resp = app.response_class(page, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


# ── 新版前台（時段制，靜態檔在 static/v2/）──
@app.route('/v2')
@app.route('/v2/')
def index_v2():
    if not v2_enabled():
        abort(404)
    return render_v2_index()


# ── PWA：manifest／service worker／圖示 ──
# 名稱與圖示跟著後台「文字內容」的 site_title、logo_url 走；logo 不在 Cloudinary 時用內建圖示。
def _pwa_icon_url(kind):
    """kind: icon-192 / icon-512 / maskable-512 / apple-touch-icon"""
    size = {'icon-192': 192, 'icon-512': 512, 'maskable-512': 512, 'apple-touch-icon': 180}[kind]
    logo = (SiteContent.get('logo_url') or '').strip()
    if logo.startswith('https://res.cloudinary.com/') and '/image/upload/' in logo:
        pad = ',c_pad,b_white' if kind == 'maskable-512' else ',c_fill,g_auto'
        return logo.replace('/image/upload/', f'/image/upload/w_{size},h_{size}{pad},f_png/', 1)
    return None


@app.route('/icons/<kind>.png')
def pwa_icon(kind):
    if kind not in ('icon-192', 'icon-512', 'maskable-512', 'apple-touch-icon'):
        return '', 404
    url = _pwa_icon_url(kind)
    if url:
        resp = redirect(url, code=302)
        resp.headers['Cache-Control'] = 'public, max-age=3600'
        return resp
    return send_from_directory('static/icons', f'{kind}.png', max_age=3600)


@app.route('/manifest.webmanifest')
def pwa_manifest():
    is_admin = request.args.get('app') == 'admin'
    title = (SiteContent.get('site_title') or '會議室預約').strip()
    icons = [
        {'src': '/icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/icons/maskable-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
    ]
    if is_admin:
        m = {'id': '/dashboard', 'name': f'{title} 管理後台', 'short_name': '預約後台',
             'start_url': '/admin?source=pwa', 'description': '會議室預約管理後台',
             'theme_color': '#0F0F0F', 'background_color': '#F5F2ED'}
    else:
        m = {'id': '/', 'name': title, 'short_name': title[:12],
             'start_url': '/?source=pwa', 'description': '線上預約會議室',
             'theme_color': '#0F0F0F', 'background_color': '#FFFFFF'}
    m.update({'scope': '/', 'display': 'standalone', 'orientation': 'any', 'lang': 'zh-TW', 'icons': icons})
    resp = jsonify(m)
    resp.headers['Content-Type'] = 'application/manifest+json; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/sw.js')
def pwa_sw():
    resp = send_from_directory('static', 'sw.js', max_age=0)
    resp.headers['Content-Type'] = 'application/javascript; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['Service-Worker-Allowed'] = '/'
    return resp


@app.route('/offline.html')
def pwa_offline():
    return send_from_directory('static', 'offline.html')

@app.route('/admin')
def admin_login_page():
    return send_from_directory('static', 'admin_login.html')

@app.route('/dashboard')
def dashboard():
    return send_from_directory('static', 'admin_dashboard.html')

@app.route('/reset-password')      
def reset_password_page():
    return send_from_directory('static', 'index.html')

@app.route('/static/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


# ─────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────

@app.route('/api/site-content')
def get_site_content():
    keys = ['site_title', 'site_subtitle', 'site_description', 'hero_badge',
            'hero_title',
            'step1_title', 'step2_title', 'step3_title',
            'service_hours', 'contact_phone', 'contact_email', 'footer_text',
            'notice_1', 'notice_2', 'notice_3', 'notice_4', 'notice_5', 'notice_6', 'notice_7', 'notice_8', 'notice_9', 'notice_10', 'logo_url',
            'reg_show_email', 'reg_show_phone', 'show_chat_widget', 'member_area_public',
            'points_per_amount', 'barcode_instructions',
            'label_booked', 'label_cleaning', 'label_blocked',
            'msg_min_hours_alert', 'msg_min_hours_warn', 'msg_min_hours_server', 'msg_advance_alert',
            'msg_fragment_alert', 'msg_fragment_warn', 'msg_fragment_server',
            'booking_min_days_ahead', 'booking_max_days_ahead', 'show_line_promo', 'hero_slides', 'show_nav_logo']

    data = {k: SiteContent.get(k) for k in keys}
    # 會員資料欄位顯示 / 標籤設定（後台「會員管理 → 會員資料欄位顯示設定」）
    for _pk in ['name', 'birthday', 'id_number', 'gender', 'email', 'phone',
                'home_phone', 'residence', 'address', 'invite_code']:
        data[f'pff_show_{_pk}']  = SiteContent.get(f'pff_show_{_pk}')
        data[f'pff_label_{_pk}'] = SiteContent.get(f'pff_label_{_pk}')
    # 預設隱藏聊天視窗（後台可開啟）
    if data.get('show_chat_widget') is None:
        data['show_chat_widget'] = '0'
    # 會員專區預設對一般消費者隱藏（後台可全站開放，或針對個別會員開放）
    if not data.get('member_area_public'):
        data['member_area_public'] = '0'
    data['member_modules'] = __import__('json').dumps(member_module_modes())
    # LIFF 只能在其 Endpoint 網域使用：新版網域需另設 LIFF_ID_V2，未設定時不顯示 LINE 登入
    data['liff_id'] = LIFF_ID_V2 if _is_v2_host() else LIFF_ID
    # chat_quick_replies：若未設定則回傳預設值
    data['chat_quick_replies'] = SiteContent.get('chat_quick_replies') or \
        '[{"label":"查看空間","text":"有哪些空間可以預約？"},{"label":"LINE 預約","text":"如何用LINE預約？"},{"label":"網頁預約","text":"如何用網頁預約？"},{"label":"費用說明","text":"費用怎麼計算？"}]'
    # form_fields：若未設定或為空陣列則回傳預設值
    _DEFAULT_FORM_FIELDS = '[{"id": "name", "label": "聯絡人姓名", "type": "text", "placeholder": "請輸入姓名", "required": true, "system": true, "full": false}, {"id": "phone", "label": "手機號碼", "type": "tel", "placeholder": "0912345678", "required": true, "system": true, "full": false}, {"id": "email", "label": "Email", "type": "email", "placeholder": "your@email.com", "required": true, "system": true, "full": false, "hint": "必填，接收確認信"}, {"id": "department", "label": "部門／公司", "type": "text", "placeholder": "例：行銷部", "required": false, "system": true, "full": false}, {"id": "attendees", "label": "預計出席人數", "type": "select", "options": "1,2,3,4,5,6,8,10,15,20,30,50", "required": false, "system": true, "full": false}, {"id": "purpose", "label": "會議類型", "type": "select", "options": "部門會議,客戶洽談,員工培訓,產品發表,視訊會議,腦力激盪,其他", "required": false, "system": true, "full": false}, {"id": "note", "label": "備註", "type": "textarea", "placeholder": "特殊需求或注意事項...", "required": false, "system": true, "full": true}]'
    _ff = SiteContent.get('form_fields') or ''
    try:
        _ff_parsed = __import__('json').loads(_ff)
        if not _ff_parsed:
            _ff = _DEFAULT_FORM_FIELDS
    except Exception:
        _ff = _DEFAULT_FORM_FIELDS
    data['form_fields'] = _ff
    return jsonify(data)


@app.route('/api/rooms')
def get_rooms():
    rooms = Room.query.filter_by(is_active=True).order_by(
        Room.sort_order.asc(), Room.created_at.asc()
    ).all()
    return jsonify([r.to_dict() for r in rooms])

def _get_open_periods(room, date_str: str) -> list:
    import json as _j
    from datetime import datetime as _dt
    if not room.time_config:
        return []
    try:
        cfg = _j.loads(room.time_config)
    except Exception:
        return []
    periods_def = {p['id']: p for p in cfg.get('periods', [])}
    overrides = cfg.get('overrides', [])
    override_entry = next((ov for ov in overrides if ov.get('date') == date_str), None)
    if override_entry is not None:
        open_ids = override_entry.get('open', [])
    else:
        try:
            py_to_tc = {'0':'1','1':'2','2':'3','3':'4','4':'5','5':'6','6':'0'}
            weekday = str(_dt.strptime(date_str, '%Y-%m-%d').weekday())
            tc_key = py_to_tc.get(weekday, weekday)
            open_ids = cfg.get('weekly', {}).get(tc_key, [])
        except Exception:
            return []
    result = []
    for pid in open_ids:
        p = periods_def.get(pid)
        if p:
            result.append({
                'period_id': pid,
                'label': p.get('label', pid),
                'start': p.get('start', '08:00'),
                'end':   p.get('end',   '22:00'),
            })
    result.sort(key=lambda x: x['start'])
    return result

# ═════════════════════════════════════════════
# 時段制（早／午／晚＋組合優惠）
# ═════════════════════════════════════════════
DEFAULT_BLOCK_CONFIG = {
    'title': '想待多久，就選適合你的時段',
    'desc':  '採時段式收費，選好時段即可線上預約，可一次預約多個時段，組合時段自動套用優惠價。',
    'blocks': [
        {'id': 'morning',   'name': '早', 'start': '07:00', 'end': '12:00', 'price': 130},
        {'id': 'afternoon', 'name': '午', 'start': '12:00', 'end': '18:00', 'price': 180},
        {'id': 'night',     'name': '晚', 'start': '18:00', 'end': '02:00', 'price': 180},
    ],
    'combos': [
        {'name': '雙時段', 'blocks': ['morning', 'afternoon'], 'price': 250},
        {'name': '雙時段', 'blocks': ['afternoon', 'night'], 'price': 250},
        {'name': '全天',   'blocks': ['morning', 'afternoon', 'night'], 'price': 300},
    ],
}


def get_block_config():
    import json as _j
    try:
        cfg = _j.loads(SiteContent.get('block_config') or '{}')
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict) or not cfg.get('blocks'):
        cfg = _j.loads(_j.dumps(DEFAULT_BLOCK_CONFIG))
    cfg.setdefault('title', DEFAULT_BLOCK_CONFIG['title'])
    cfg.setdefault('desc', DEFAULT_BLOCK_CONFIG['desc'])
    cfg.setdefault('combos', [])
    return cfg


def _room_block_summary(room):
    """前台卡片用：此空間生效中的時段方案與最低價。"""
    try:
        cfg = room_block_config(room)
        prices = [int(b['price']) for b in cfg['blocks']]
        return {'block_config_effective': json.dumps(cfg, ensure_ascii=False),
                'block_from_price': min(prices) if prices else 0}
    except Exception:
        return {'block_config_effective': '', 'block_from_price': 0}


def room_block_config(room):
    """此空間生效中的時段方案：空間自訂的完整方案 ＞ 全站方案＋空間自訂價格。"""
    import json as _j
    if room is not None and room.block_config:
        try:
            own = _j.loads(room.block_config)
            if isinstance(own, dict) and own.get('blocks'):
                own.setdefault('combos', [])
                g = get_block_config()
                own.setdefault('title', g.get('title', ''))
                own.setdefault('desc', g.get('desc', ''))
                return own
        except Exception:
            pass
    cfg = get_block_config()
    try:
        ov = _j.loads(room.block_prices) if room is not None and room.block_prices else {}
    except Exception:
        ov = {}
    bp, cp = ov.get('blocks') or {}, ov.get('combos') or {}
    for b in cfg['blocks']:
        if str(bp.get(b['id'], '')).strip() != '':
            b['price'] = int(float(bp[b['id']]))
    for i, c in enumerate(cfg['combos']):
        if str(cp.get(str(i), '')).strip() != '':
            c['price'] = int(float(cp[str(i)]))
    return cfg


def calc_block_price(cfg, block_ids):
    """選取多個時段時的最低價（自動套用最划算的組合優惠）。回傳 (價格, [套用說明])。"""
    blocks = {b['id']: b for b in cfg['blocks']}
    ids = [i for i in dict.fromkeys(block_ids) if i in blocks]
    idx = {bid: n for n, bid in enumerate(ids)}
    items = [(1 << idx[bid], int(blocks[bid]['price']), f"{blocks[bid]['name']}") for bid in ids]
    for c in cfg.get('combos', []):
        if c.get('blocks') and all(x in idx for x in c['blocks']):
            mask = 0
            for x in c['blocks']:
                mask |= 1 << idx[x]
            items.append((mask, int(c['price']),
                          f"{c.get('name', '組合')}（{'＋'.join(blocks[x]['name'] for x in c['blocks'])}）"))
    full = (1 << len(ids)) - 1
    from functools import lru_cache

    @lru_cache(None)
    def best(mask):
        if mask == 0:
            return 0, ()
        low = mask & -mask
        res = None
        for im, price, label in items:
            if im & low and (im & mask) == im:
                sub = best(mask & ~im)
                cand = (price + sub[0], (label,) + sub[1])
                if res is None or cand[0] < res[0]:
                    res = cand
        return res
    total, labels = best(full)
    return total, list(labels)


def block_segments(cfg, block_ids):
    """把選取的時段依時間排序並合併相連的時段，回傳 segments。"""
    blocks = {b['id']: b for b in cfg['blocks']}
    chosen = sorted((blocks[i] for i in dict.fromkeys(block_ids) if i in blocks),
                    key=lambda b: _seg_range(b['start'], b['end'])[0])
    segs = []
    for b in chosen:
        if segs and segs[-1]['end'] == b['start'] and _seg_range(segs[-1]['start'], segs[-1]['end'])[1] < 24 * 60:
            segs[-1]['end'] = b['end']
            segs[-1]['blocks'].append(b['id'])
        else:
            segs.append({'start': b['start'], 'end': b['end'], 'blocks': [b['id']]})
    return segs


def _blocked_by_admin(room, date, start, end, blocked=None):
    """此時間是否被後台「封鎖時段」擋住（含全館封鎖）。"""
    if blocked is None:
        blocked = BlockedSlot.query.filter_by(date=date).filter(
            (BlockedSlot.room_id == room.id) | (BlockedSlot.room_id.is_(None))).all()
    s, e = _seg_range(start, end)
    for bl in blocked:
        bs, be = _seg_range(bl.start_time, bl.end_time)
        if s < be and bs < e:
            return True
    return False


def _block_status(room, date, b, blocked=None):
    """時段狀態：open 可預約／past 已過時間／closed 後台封鎖（不開放）／booked 已被預約（額滿）。"""
    now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
    adv = int(room.advance_minutes or 0)
    start_dt = datetime.strptime(f'{date} {b["start"]}', '%Y-%m-%d %H:%M')
    if start_dt < (now_tw + timedelta(minutes=adv)).replace(tzinfo=None):
        return 'past'
    if _blocked_by_admin(room, date, b['start'], b['end'], blocked):
        return 'closed'
    if not check_availability(room.id, date, b['start'], b['end'], ignore_buffer=True):
        return 'booked'
    return 'open'


def _day_closed(room, date, cfg=None, blocked=None):
    """整天都被後台封鎖（或不在開放時段）→ 前台日曆顯示灰色、不能點。"""
    if blocked is None:
        blocked = BlockedSlot.query.filter_by(date=date).filter(
            (BlockedSlot.room_id == room.id) | (BlockedSlot.room_id.is_(None))).all()
    modes = []
    if room.allow_block:
        cfg = cfg or room_block_config(room)
        modes.append(bool(cfg['blocks']) and all(_blocked_by_admin(room, date, b['start'], b['end'], blocked) for b in cfg['blocks']))
    if room.allow_hourly is not False:
        if room.time_config and not _get_open_periods(room, date):
            modes.append(True)
        else:
            # 封鎖時段是否涵蓋整個 08:00–22:00
            cur = 8 * 60
            for bs, be in sorted(_seg_range(bl.start_time, bl.end_time) for bl in blocked):
                if bs <= cur:
                    cur = max(cur, be)
            modes.append(cur >= 22 * 60)
    return bool(modes) and all(modes)


def _block_open(room, date, b):
    """時段是否可預約：未過期（含提前預約限制）且與既有預約／封鎖不重疊。"""
    s, _ = _seg_range(b['start'], b['end'])
    now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
    adv = int(room.advance_minutes or 0)
    start_dt = datetime.strptime(f'{date} {b["start"]}', '%Y-%m-%d %H:%M')
    if start_dt < (now_tw + timedelta(minutes=adv)).replace(tzinfo=None):
        return False
    return check_availability(room.id, date, b['start'], b['end'], ignore_buffer=True)


@app.route('/api/block-config')
def api_block_config():
    return jsonify(get_block_config())


@app.route('/api/rooms/<int:room_id>/blocks')
def room_blocks(room_id):
    date = request.args.get('date')
    if not date:
        return jsonify({'error': 'Missing date'}), 400
    room = Room.query.get_or_404(room_id)
    cfg = room_block_config(room)
    blocked = BlockedSlot.query.filter_by(date=date).filter(
        (BlockedSlot.room_id == room.id) | (BlockedSlot.room_id.is_(None))).all()
    for b in cfg['blocks']:
        b['status'] = _block_status(room, date, b, blocked)
        b['available'] = b['status'] == 'open'
    return jsonify(cfg)


@app.route('/api/rooms/<int:room_id>/closed-dates')
def room_closed_dates(room_id):
    """今天起 N 天內，整天被後台封鎖的日期（前台日曆顯示灰色）。"""
    room = Room.query.get_or_404(room_id)
    days = max(1, min(int(request.args.get('days', 120) or 120), 366))
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).date()
    end = today + timedelta(days=days)
    rows = BlockedSlot.query.filter(BlockedSlot.date >= today.strftime('%Y-%m-%d'), BlockedSlot.date <= end.strftime('%Y-%m-%d'),
                                    (BlockedSlot.room_id == room.id) | (BlockedSlot.room_id.is_(None))).all()
    by_date = {}
    for bl in rows:
        by_date.setdefault(bl.date, []).append(bl)
    cfg = room_block_config(room) if room.allow_block else None
    closed = []
    candidates = set(by_date)
    if room.time_config:   # 有設定每週開放時段時，逐日檢查
        candidates |= {(today + timedelta(days=i)).strftime('%Y-%m-%d') for i in range(days + 1)}
    for d in sorted(candidates):
        if _day_closed(room, d, cfg, by_date.get(d, [])):
            closed.append(d)
    return jsonify({'closed': closed})


@app.route('/api/rooms/<int:room_id>/block-quote')
def room_block_quote(room_id):
    room = Room.query.get_or_404(room_id)
    ids = [x for x in (request.args.get('blocks') or '').split(',') if x]
    price, labels = calc_block_price(room_block_config(room), ids)
    return jsonify({'price': price, 'applied': labels})


@app.route('/api/rooms/<int:room_id>/availability')
def room_availability(room_id):
    date = request.args.get('date')
    if not date:
        return jsonify({'error': 'Missing date'}), 400
    room = Room.query.get_or_404(room_id)
    return jsonify({
        'booked_slots': get_booked_slots(room_id, date),
        'open_periods': _get_open_periods(room, date),
        'has_time_config': bool(room.time_config),
        'advance_minutes': int(room.advance_minutes or 0),
    })


@app.route('/api/line/bind-profile', methods=['POST'])
def line_bind_profile():
    """LIFF 自動傳入 LINE 用戶資訊，建立或更新 LineUser 記錄"""
    data = request.get_json() or {}
    uid  = data.get('line_user_id', '').strip()
    if not uid:
        return jsonify({'error': 'missing line_user_id'}), 400
    lu = LineUser.query.filter_by(line_user_id=uid).first()
    if not lu:
        lu = LineUser(line_user_id=uid,
                      display_name=data.get('display_name', ''))
        db.session.add(lu)
    else:
        if data.get('display_name'):
            lu.display_name = data['display_name']
    db.session.commit()
    return jsonify({'success': True})


@app.route('/api/book', methods=['POST'])
def create_booking():
    # ── 會員登入驗證 ──
    if not session.get('member_id'):
        return jsonify({'error': '請先登入會員才能完成預約'}), 401
    _booking_member = Member.query.get(session['member_id'])
    if not _booking_member or _booking_member.is_blocked:
        return jsonify({'error': member_block_msg(_booking_member, '您的帳號已被停用，無法預約') if _booking_member else '您的帳號已被停用，無法預約'}), 403
    if _booking_member.is_verified_email is False and _booking_member.email:
        return jsonify({'error': '請先完成 Email 驗證才能預約'}), 403
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': '請求格式錯誤'}), 400

        import json as _json
        room = Room.query.get(data.get('room_id'))
        if not room:
            return jsonify({'error': '找不到此會議室'}), 404
        if not _valid_date(data.get('date')):
            return jsonify({'error': '請選擇正確的日期'}), 400
        if data['date'] < (datetime.now(timezone.utc) + timedelta(hours=8)).strftime('%Y-%m-%d'):
            return jsonify({'error': '不能預約過去的日期'}), 400
        # 預約限制（可預約日期範圍、每月／每日／未使用預約上限）
        _lim = check_booking_limits(data['date'], member=_booking_member,
                                    phone=(data.get('phone') or '').strip(), email=(data.get('email') or '').strip())
        if _lim:
            return jsonify({'error': _lim}), 400

        def _m(t):
            h, mn = map(int, t.split(':'))
            return h * 60 + mn

        # 時段制：前台傳 blocks（時段 id 陣列）
        _block_price = None
        _block_ids = [x for x in (data.get('blocks') or []) if isinstance(x, str)]
        if _block_ids and not room.allow_block:
            return jsonify({'error': '此空間未開放時段預約'}), 400
        if not _block_ids and room.allow_hourly is False:
            return jsonify({'error': '此空間只開放時段預約，請選擇時段'}), 400
        if _block_ids:
            _bcfg = room_block_config(room)
            _bmap = {b['id']: b for b in _bcfg['blocks']}
            _block_ids = sorted((x for x in dict.fromkeys(_block_ids) if x in _bmap),
                                key=lambda x: _seg_range(_bmap[x]['start'], _bmap[x]['end'])[0])
            if not _block_ids:
                return jsonify({'error': '請選擇時段'}), 400
            for _bid in _block_ids:
                if not _block_open(room, data['date'], _bmap[_bid]):
                    return jsonify({'error': f'{_bmap[_bid]["name"]}時段（{_bmap[_bid]["start"]}–{_bmap[_bid]["end"]}）已無法預約，請重新選擇'}), 400
            segments = [{'start': sg['start'], 'end': sg['end']} for sg in block_segments(_bcfg, _block_ids)]
            _block_price, _block_labels = calc_block_price(_bcfg, _block_ids)
            dur = sum(_seg_range(sg['start'], sg['end'])[1] - _seg_range(sg['start'], sg['end'])[0] for sg in segments) / 60
            start_time    = segments[0]['start']
            end_time      = segments[-1]['end']
            segments_json = _json.dumps(segments, ensure_ascii=False)
            if not data.get('note'):
                data['note'] = ''
            data['note'] = (f"[時段] {'、'.join(_bmap[x]['name'] for x in _block_ids)}"
                            f"｜{'＋'.join(_block_labels)}" + (f"\n{data['note']}" if data['note'] else ''))

        # 支援多段時段
        segments = segments if _block_ids else data.get('segments')
        if _block_ids:
            pass
        elif segments and len(segments) > 0:
            ok, conflict = check_segments_availability(room.id, data['date'], segments)
            if not ok:
                return jsonify({'error': f'時段 {conflict["start"]}–{conflict["end"]} 已被預約，請選擇其他時間'}), 400

            # 開放時段檢查（後台 time_config）
            for s in segments:
                if not _within_open_periods(room, data['date'], s['start'], s['end']):
                    return jsonify({'error': f'時段 {s["start"]}–{s["end"]} 不在開放時段內，請重新選擇'}), 400

            dur = sum((_m(s['end']) - _m(s['start'])) for s in segments) / 60

            # 用 total_hours（前台傳來的拆單總時數）或當段 dur 取較大值，上限 24 小時
            total_hours = min(max(float(data.get('total_hours') or dur), dur), 24)

            min_h = float(room.min_hours or 1.0)
            if min_h > 0 and total_hours < min_h:
                # 豁免：所選時段已填滿被夾住的空檔（前後都不可預約）
                fills_gap = all(_segment_fills_gap(room, data['date'], s['start'], s['end'])
                                for s in segments)
                if not fills_gap:
                    min_disp = int(min_h) if min_h == int(min_h) else min_h
                    _sel_min = round(total_hours * 60)
                    _sel_str = (f'{_sel_min // 60} 小時' + (f' {_sel_min % 60} 分鐘' if _sel_min % 60 else '')) if _sel_min >= 60 else f'{_sel_min} 分鐘'
                    _tpl = SiteContent.get('msg_min_hours_server') or '此會議室最少需預約 {min} 小時，目前共選 {selected}'
                    _msg = _tpl.replace('{min}', str(min_disp)).replace('{selected}', _sel_str)
                    return jsonify({'error': _msg}), 400

            _frag = _fragment_violation(room, data['date'], segments)
            if _frag:
                return jsonify({'error': _fragment_message(_frag)}), 400

            start_time    = segments[0]['start']
            end_time      = segments[-1]['end']
            segments_json = _json.dumps(segments, ensure_ascii=False)
        else:
            segments = None
            if not check_availability(room.id, data['date'], data['start_time'], data['end_time']):
                return jsonify({'error': '此時段已被預約，請選擇其他時間'}), 400
            if not _within_open_periods(room, data['date'], data['start_time'], data['end_time']):
                return jsonify({'error': '此時段不在開放時段內，請重新選擇'}), 400

            dur = (_m(data['end_time']) - _m(data['start_time'])) / 60

            min_h = float(room.min_hours or 1.0)
            if min_h > 0 and dur < min_h and not _segment_fills_gap(
                    room, data['date'], data['start_time'], data['end_time']):
                min_disp = int(min_h) if min_h == int(min_h) else min_h
                return jsonify({'error': f'此會議室每次最少預約 {min_disp} 小時'}), 400

            _frag = _fragment_violation(room, data['date'],
                                        [{'start': data['start_time'], 'end': data['end_time']}])
            if _frag:
                return jsonify({'error': _fragment_message(_frag)}), 400

            start_time    = data['start_time']
            end_time      = data['end_time']
            segments_json = None

        # 最短提前預約時間檢查（時段制已於 _block_open 檢查）
        adv = int(room.advance_minutes or 0)
        if adv > 0 and not _block_ids:
            now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
            cutoff = now_tw + timedelta(minutes=adv)
            from datetime import datetime as _dt2
            booking_start_dt = _dt2.strptime(f'{data["date"]} {start_time}', '%Y-%m-%d %H:%M')
            cutoff_naive = cutoff.replace(tzinfo=None)
            if booking_start_dt < cutoff_naive:
                if adv >= 60 and adv % 60 == 0:
                    adv_str = f'{adv // 60} 小時'
                else:
                    adv_str = f'{adv} 分鐘'
                return jsonify({'error': f'此會議室需提前 {adv_str} 預約，請選擇較晚的時段'}), 400

        if not str(data.get('name') or '').strip():
            return jsonify({'error': '請填寫姓名'}), 400
        if len(str(data.get('name'))) > 50:
            return jsonify({'error': '姓名過長'}), 400
        if not data.get('phone', '').strip():
            return jsonify({'error': '請填寫手機號碼'}), 400
        if not _PHONE_RE.match(data['phone'].strip().replace('-', '').replace(' ', '')):
            return jsonify({'error': '手機號碼格式不正確'}), 400
        if not data.get('email', '').strip():
            return jsonify({'error': '請填寫 Email，用於接收預約確認信'}), 400
        if not _EMAIL_RE.match(data['email'].strip()):
            return jsonify({'error': 'Email 格式不正確'}), 400
        if not _valid_date(data.get('date')):
            return jsonify({'error': '日期格式錯誤'}), 400

        if dur <= 0:
            return jsonify({'error': '預約時數必須大於 0'}), 400
        if dur > 24:
            return jsonify({'error': '單次預約不能超過 24 小時'}), 400

        original_price = _block_price if _block_price is not None else max(0, int(dur * room.hourly_rate))
        price = original_price
        coupon_code    = ''
        discount_amount = 0
        # ── VIP 鼎極卡自動折扣 ──
        _mid = session.get('member_id')
        _vip_member = Member.query.get(_mid) if _mid else None
        _vip_pct = (_vip_member.vip_discount or 0) if _vip_member else 0
        if _vip_pct > 0:
            _vip_disc = round(original_price * (1 - _vip_pct / 100))
            discount_amount += _vip_disc
            price = max(0, price - _vip_disc)
            coupon_code = f'VIP鼎極卡{_vip_pct}折'
        # ── 優惠碼套用 ──
        _coupon_code = (data.get('coupon_code') or '').strip().upper()
        if _coupon_code and not member_module_enabled(
                Member.query.get(session.get('member_id')) if session.get('member_id') else None, 'booking_coupon'):
            _coupon_code = ''   # 後台未開放預約優惠碼：忽略
        if _coupon_code:
            _c = Coupon.query.filter_by(code=_coupon_code, is_active=True).first()
            if not _c:
                return jsonify({'error': '優惠碼不存在或已停用'}), 400
            if _c:
                # min_tier check
                if _c.min_tier:
                    _booking_member = Member.query.filter(
                        (Member.phone == data.get('customer_phone', data.get('phone', ''))) |
                        (Member.email == data.get('customer_email', data.get('email', '')))
                    ).first()
                    _member_tier = _calc_member_tier(_booking_member) if _booking_member else 'white'
                    _need = norm_tier(_c.min_tier)
                    if TIER_ORDER.get(_member_tier, 0) < TIER_ORDER.get(_need, 0):
                        _tier_label = TIER_LABELS.get(_need, _need)
                        return jsonify({'success': False, 'error': f'此優惠券限{_tier_label}以上會員使用'}), 400
                # first_booking_only check
                if _c.first_booking_only:
                    _existing = Booking.query.filter(
                        (Booking.customer_phone == data.get('customer_phone', data.get('phone', ''))) |
                        (Booking.customer_email == data.get('customer_email', data.get('email', '')))
                    ).filter(Booking.status != 'cancelled').count()
                    if _existing > 0:
                        return jsonify({'success': False, 'error': '此優惠券僅限首次預約使用'}), 400
                # room_ids check
                if _c.room_ids:
                    _allowed_rooms = [r.strip() for r in _c.room_ids.split(',') if r.strip()]
                    if str(data.get('room_id', '')) not in _allowed_rooms:
                        return jsonify({'success': False, 'error': '此優惠券不適用於所選會議室'}), 400
                # valid_time check
                if _c.valid_time_from and _c.valid_time_to:
                    _bk_start = data.get('start_time', '')
                    if _bk_start and not (_c.valid_time_from <= _bk_start <= _c.valid_time_to):
                        return jsonify({'success': False, 'error': f'此優惠券僅限 {_c.valid_time_from}–{_c.valid_time_to} 時段使用'}), 400
                today_str = tw_now().strftime('%Y-%m-%d')
                # 不符合條件時明確回報，避免默默以原價成立訂單
                if _c.start_date and today_str < _c.start_date:
                    return jsonify({'error': f'優惠券 {_c.start_date} 才開始'}), 400
                if _c.end_date and today_str > _c.end_date:
                    return jsonify({'error': '優惠券已過期'}), 400
                if _c.max_uses and _c.used_count >= _c.max_uses:
                    return jsonify({'error': '優惠券已達使用上限'}), 400
                if _c.min_spend and original_price < _c.min_spend:
                    return jsonify({'error': f'此優惠券需單筆消費滿 NT${int(_c.min_spend)} 才可使用'}), 400
                _mc = MemberCoupon.query.filter_by(
                    member_id=session.get('member_id'), coupon_id=_c.id).first()
                if _mc and _mc.is_used:
                    return jsonify({'error': '您已使用過此優惠券'}), 400
                if not _mc and session.get('member_id'):
                    # 直接輸入優惠碼視同領取，自動加入會員帳戶
                    db.session.add(MemberCoupon(
                        member_id=session['member_id'], coupon_id=_c.id))
                if _c.discount_type == 'percent':
                    _coupon_disc = round(price * (_c.discount_value / 100))
                else:
                    _coupon_disc = min(int(_c.discount_value), price)
                discount_amount += _coupon_disc
                price = max(0, price - _coupon_disc)
                coupon_code = (_coupon_code if not coupon_code
                               else coupon_code + '+' + _coupon_code)

        _me_member = Member.query.get(session['member_id'])
        line_uid = data.get('line_user_id', '') or (_me_member.line_user_id or '')
        # LINE 登入的會員若尚未有手機／Email，以本次預約填寫的資料補上（不與他人重複時）
        _ph = (data.get('phone') or '').strip()
        _em = (data.get('email') or '').strip().lower()
        if _ph and not _me_member.phone and not Member.query.filter(Member.phone == _ph, Member.id != _me_member.id).first():
            _me_member.phone = _ph
        if _em and not _me_member.email and not Member.query.filter(Member.email == _em, Member.id != _me_member.id).first():
            _me_member.email = _em
            if _me_member.line_user_id and not _me_member.password_hash:
                _me_member.is_verified_email = None   # LINE 會員已由 LINE 驗證身分，補上的 Email 不需再驗證
        if not line_uid and data.get('phone'):
            lu = LineUser.query.filter_by(phone=data['phone']).first()
            if lu:
                line_uid = lu.line_user_id
                # 同步 Member.line_user_id（若尚未綁定）
                _m = Member.query.get(session.get('member_id'))
                if _m and not _m.line_user_id:
                    _m.line_user_id = line_uid
        if line_uid and data.get('phone'):
            _lu = LineUser.query.filter_by(line_user_id=line_uid).first()
            if _lu and not _lu.phone:
                _lu.phone = data['phone']

        # ── 排他鎖：重新確認可用性後才寫入，防止 race condition ──
        _book_lock = _get_booking_lock(room.id, data['date'])
        with _book_lock:
            if segments and len(segments) > 0:
                ok2, conflict2 = check_segments_availability(room.id, data['date'], segments,
                                                              ignore_buffer=bool(_block_ids))
                if not ok2:
                    return jsonify({'error': f'時段 {conflict2["start"]}–{conflict2["end"]} 已被搶訂，請重新選擇'}), 400
            else:
                if not check_availability(room.id, data['date'], start_time, end_time):
                    return jsonify({'error': '此時段剛被預約，請重新選擇'}), 400

            booking = Booking(
                booking_number  = generate_booking_number(),
                room_id         = room.id,
                customer_name   = data['name'],
                customer_phone  = data['phone'],
                customer_email  = data.get('email', ''),
                department      = data.get('department', ''),
                date            = data['date'],
                start_time      = start_time,
                end_time        = end_time,
                segments        = segments_json,
                duration        = dur,
                original_price  = original_price,
                total_price     = price,
                coupon_code     = coupon_code,
                discount_amount = discount_amount,
                attendees       = data.get('attendees', 1),
                purpose         = data.get('purpose', ''),
                note            = data.get('note', ''),
                line_user_id    = line_uid,
            )
            db.session.add(booking)
            db.session.flush()  # 取得 booking.id
            # 標記優惠券已使用（coupon_code 可能是 "VIP85折+PROMO100" 等組合，逐一拆解）
            if _coupon_code and discount_amount > 0:
                _c2 = Coupon.query.filter_by(code=_coupon_code).first()
                if _c2:
                    _mc2 = MemberCoupon.query.filter_by(
                        member_id=session.get('member_id'), coupon_id=_c2.id).first()
                    if _mc2:
                        _mc2.is_used = True
                        _mc2.used_at = tw_now()
                        _mc2.booking_id = booking.id
                    _c2.used_count = (_c2.used_count or 0) + 1
            db.session.commit()
        booking = Booking.query.get(booking.id)

        # 預約建立後：線上付款（回傳付款連結，付款完成才通知）或自動確認
        _after = after_booking_created(booking)
        if _after.get('payment_url'):
            return jsonify({'success': True, 'booking': booking.to_dict(), **_after}), 201

        try:
            if booking.line_user_id:
                push_line(booking.line_user_id, [flex_booking_confirm(booking)])
            for aid in admin_line_ids():
                push_line(aid, [flex_admin_notify(booking)])
            if booking.customer_email:
                subj_tag = '【預約待審核】' if booking.status == 'pending' else '【預約確認】'
                room_name = booking.room.name if booking.room else '會議室'
                send_email(booking.customer_email,
                           f'{subj_tag}{room_name} – {booking.date}',
                           _booking_email_html(booking))
            send_sms(booking.customer_phone, _booking_sms_body(booking))
        except Exception as ne:
            print(f'[通知錯誤] {ne}')

        return jsonify({'success': True, 'booking': booking.to_dict()}), 201

    except Exception as e:
        db.session.rollback()
        print(f'[create_booking error] {type(e).__name__}: {e}')
        import traceback; traceback.print_exc()
        return jsonify({'error': f'預約失敗，請稍後再試（{type(e).__name__}）'}), 500
@app.route('/api/bookings/by-member')
def bookings_by_member():
    """登入會員查詢自己的預約記錄（需要 session）"""
    member = _member_session_check()
    if not member:
        return jsonify({'error': '請先登入'}), 401
    conditions = []
    if member.phone:
        conditions.append(Booking.customer_phone == member.phone)
    if member.email:
        conditions.append(Booking.customer_email == member.email)
    if member.line_user_id:
        conditions.append(Booking.line_user_id == member.line_user_id)
    if not conditions:
        return jsonify([])
    q = Booking.query.filter(db.or_(*conditions)) \
        .order_by(Booking.date.desc(), Booking.start_time.desc())
    return jsonify([b.to_dict() for b in q.all()])


@app.route('/api/bookings/<int:bid>/cancel', methods=['POST'])
def member_cancel_booking(bid):
    """會員取消自己的預約"""
    member = _member_session_check()
    if not member:
        return jsonify({'error': '請先登入'}), 401
    b = Booking.query.get_or_404(bid)
    # 確認是本人的預約
    is_owner = (
        (member.phone and b.customer_phone == member.phone) or
        (member.email and b.customer_email == member.email) or
        (member.line_user_id and b.line_user_id == member.line_user_id)
    )
    if not is_owner:
        return jsonify({'error': '無權限取消此預約'}), 403
    if b.status == 'cancelled':
        return jsonify({'error': '此預約已取消'}), 400
    if b.status == 'completed':
        return jsonify({'error': '已完成的預約無法取消'}), 400
    if b.status == 'no_show':
        return jsonify({'error': '此預約已記錄為未到，無法取消'}), 400
    # 2 小時內禁止取消
    try:
        from datetime import datetime as _dt, timezone as _tz, timedelta as _td
        booking_dt = _dt.strptime(f"{b.date} {b.start_time}", '%Y-%m-%d %H:%M')
        now_tw = _dt.now(_tz.utc).replace(tzinfo=None) + _td(hours=8)
        if (booking_dt - now_tw).total_seconds() < 7200:
            return jsonify({'error': '距離使用時間不足 2 小時，如需取消請聯繫管理員'}), 400
    except Exception:
        pass
    b.status = 'cancelled'
    _restore_booking_benefits(b)
    db.session.commit()
    # 通知
    try:
        if b.line_user_id:
            push_line(b.line_user_id, [flex_booking_cancel(b)])
        if b.customer_email:
            send_email(b.customer_email,
                       f'【預約取消】{b.room.name if b.room else ""} – {b.date}',
                       _cancel_email_html(b))
        send_sms(b.customer_phone, _cancel_sms_body(b))
        for aid in admin_line_ids():
            push_line(aid, [flex_admin_notify(b)])
    except Exception as e:
        print(f'[member cancel notify error] {e}')
    return jsonify({'success': True})


@app.route('/api/bookings/check')
def check_booking():
    ip = get_client_ip() or 'unknown'
    if not _rate_check(f'booking_check:{ip}', max_hits=10, window_sec=60):
        return jsonify({'error': '查詢過於頻繁，請稍後再試'}), 429
    phone = (request.args.get('phone') or '').strip().replace('-', '').replace(' ', '')
    if not phone:
        return jsonify({'error': '請提供手機號碼'}), 400
    import re as _re
    if not _re.match(r'^09\d{8}$', phone):
        return jsonify({'error': '手機號碼格式不正確'}), 400
    bookings = Booking.query.filter_by(customer_phone=phone)\
        .order_by(Booking.date.desc(), Booking.start_time.desc()).all()
    if not bookings:
        return jsonify({'error': '找不到此預約'}), 404
    return jsonify([b.to_dict() for b in bookings])


# ─────────────────────────────────────────────
# LINE Webhook
# ─────────────────────────────────────────────

@app.route('/webhook/line', methods=['POST'])
def line_webhook():
    """
    LINE Messaging API Webhook
    Console 設定：Webhook URL = https://<your>.onrender.com/webhook/line
    """
    signature = request.headers.get('X-Line-Signature', '')
    body      = request.get_data()

    if not verify_line_signature(body, signature):
        return jsonify({'error': 'Invalid signature'}), 403

    events = (request.get_json() or {}).get('events', [])
    for event in events:
        etype    = event.get('type')
        uid      = event.get('source', {}).get('userId', '')
        rtok     = event.get('replyToken', '')

        if etype == 'follow':
            upsert_line_user(uid)
            reply_line(rtok, [flex_welcome()])

        elif etype == 'message' and event.get('message', {}).get('type') == 'text':
            _handle_line_text(uid, rtok, event['message']['text'].strip())

    return 'OK', 200


# ─────────────────────────────────────────────
# 預約對話流程 Flex Messages
# ─────────────────────────────────────────────

def _sess(lu) -> dict:
    """取得使用者的 booking session，沒有就回空 dict"""
    try:
        return json.loads(lu.booking_session) if lu.booking_session else {}
    except Exception:
        return {}


def _save_sess(lu, data: dict):
    data['last_step_at'] = tw_now().isoformat()
    lu.booking_session = json.dumps(data, ensure_ascii=False)
    db.session.commit()


def _clear_sess(lu):
    lu.booking_session = None
    db.session.commit()


def flex_select_room(rooms) -> dict:
    """Step 1：選擇會議室 Flex（每間房間一個按鈕）"""
    room_btns = []
    for r in rooms:
        if r.capacity_min and r.capacity_min > 0:
            cap = f'{r.capacity_min}~{r.capacity} 人  ·  NT${r.hourly_rate}/hr'
        else:
            cap = f'{r.capacity} 人  ·  NT${r.hourly_rate}/hr'
        floor_txt = f'{r.floor}  ' if r.floor else ''
        room_btns.append({
            'type': 'box', 'layout': 'vertical',
            'backgroundColor': '#FFFFFF',
            'paddingAll': '14px',
            'margin': 'sm',
            'action': {'type': 'message', 'label': r.name,
                       'text': f'選房間 {r.id}'},
            'contents': [
                {'type': 'text', 'text': r.name, 'size': 'md',
                 'weight': 'bold', 'color': _C['ink']},
                {'type': 'text',
                 'text': f'{floor_txt}{r.room_type}  ·  {cap}',
                 'size': 'xs', 'color': _C['ink60'], 'margin': 'xs', 'wrap': True},
                *([{'type': 'text', 'text': r.description[:40] + ('…' if len(r.description or '') > 40 else ''),
                    'size': 'xs', 'color': _C['ink60'], 'margin': 'xs', 'wrap': True}]
                  if r.description else []),
            ]
        })

    return {
        'type': 'flex', 'altText': '請選擇會議室',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box('預約會議室', 'Step 1 / 7  ·  選擇會議室'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px', 'spacing': 'none',
                'contents': [
                    {'type': 'text', 'text': '請點選下方會議室以繼續預約',
                     'size': 'sm', 'color': _C['teal'], 'weight': 'bold',
                     'margin': 'none', 'wrap': True},
                    {'type': 'separator', 'margin': 'sm'},
                    *(room_btns or [
                    {'type': 'text', 'text': '目前沒有可用的會議室',
                     'color': _C['ink60'], 'size': 'sm'}
                ])
                ],
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'contents': [_btn('取消預約', 'message', '取消預約', bg='#888888')]
            }
        }
    }


def flex_input_date(room_name: str) -> dict:
    """Step 2：輸入日期"""
    from datetime import datetime as _dt, timedelta
    today = _dt.now()
    # 快捷日期：明天 / 後天 / 大後天
    weekdays = ['一','二','三','四','五','六','日']
    shortcuts = []
    for delta in range(1, 8):
        d = today + timedelta(days=delta)
        label = f'{d.month}/{d.day}\n週{weekdays[d.weekday()]}'
        shortcuts.append({
            'type': 'box', 'layout': 'vertical',
            'backgroundColor': '#FFFFFF', 'cornerRadius': '8px',
            'paddingTop': '8px', 'paddingBottom': '8px',
            'paddingStart': '4px', 'paddingEnd': '4px', 'flex': 1,
            'action': {'type': 'message', 'label': f'{d.month}/{d.day} 週{weekdays[d.weekday()]}',
                       'text': d.strftime('%Y-%m-%d')},
            'contents': [
                {'type': 'text', 'text': f'{d.month}/{d.day}',
                 'size': 'sm', 'align': 'center', 'color': _C['teal'], 'weight': 'bold'},
                {'type': 'text', 'text': f'週{weekdays[d.weekday()]}',
                 'size': 'xs', 'align': 'center', 'color': _C['ink60']},
            ]
        })

    return {
        'type': 'flex', 'altText': '請輸入日期',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box(f'{room_name}', 'Step 2 / 7  ·  選擇日期'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'md',
                'contents': [
                    {'type': 'text', 'text': '請直接在下方輸入框輸入日期',
                     'size': 'md', 'color': _C['ink'], 'weight': 'bold', 'wrap': True},
                    {'type': 'text', 'text': '格式：YYYY-MM-DD，例 2026-03-15',
                     'size': 'xs', 'color': _C['ink60'], 'margin': 'xs'},
                    {'type': 'separator', 'margin': 'md'},
                    {'type': 'text', 'text': '或點選下方快捷日期',
                     'size': 'xs', 'color': _C['ink60'], 'margin': 'md'},
                    {'type': 'box', 'layout': 'horizontal',
                     'spacing': 'sm', 'contents': shortcuts[:4]},
                    {'type': 'box', 'layout': 'horizontal',
                     'spacing': 'sm', 'margin': 'sm', 'contents': shortcuts[4:]},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'contents': [_btn('取消預約', 'message', '取消預約', bg='#888888')]
            }
        }
    }


def flex_select_slot(room_name: str, date_str: str,
                     booked: list, room_id: int,
                     advance_minutes: int = 0) -> dict:
    """Step 3：選擇時段（顯示可用 / 已占用 / 清潔中 / 太早）"""
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    try:
        d = _dt.strptime(date_str, '%Y-%m-%d')
        weekdays = ['一','二','三','四','五','六','日']
        date_fmt = f'{d.month}/{d.day} 週{weekdays[d.weekday()]}'
    except Exception:
        date_fmt = date_str

    # 把已占用時段展開成 slot set（區分「已預約」和「清潔中」）
    booked_set  = set()
    cleaning_set = set()
    for b in booked:
        sh, sm = map(int, b['start'].split(':'))
        eh, em = map(int, b['end'].split(':'))
        s_idx = (sh * 60 + sm - 8 * 60) // 30
        e_idx = (eh * 60 + em - 8 * 60) // 30
        # actual_end 是真正預約結束，之後到 end 是清潔緩衝
        ae_idx = e_idx
        if b.get('actual_end') and b['actual_end'] != b['end']:
            aeh, aem = map(int, b['actual_end'].split(':'))
            ae_idx = (aeh * 60 + aem - 8 * 60) // 30
        for i in range(s_idx, ae_idx):
            booked_set.add(i)
        for i in range(ae_idx, e_idx):
            cleaning_set.add(i)
    blocked = booked_set | cleaning_set

    # 計算提前預約截止時間（台灣 UTC+8）
    advance_cutoff_min = -1  # 分鐘數（從 00:00 起算），-1 表示不限
    if advance_minutes > 0:
        now_tw = _dt.now(_tz.utc) + _td(hours=8)
        today_str = now_tw.strftime('%Y-%m-%d')
        if date_str == today_str:
            advance_cutoff_min = now_tw.hour * 60 + now_tw.minute + advance_minutes

    # 產生時段按鈕（長度依房間最低預約時數，範圍 8:00~22:00，與網頁一致）
    import math as _math
    _room_obj = Room.query.get(room_id)
    _span = max(1, int(_math.ceil(float((_room_obj.min_hours if _room_obj else 1) or 1))))
    slot_rows = []
    for h in range(8, 23 - _span):
        s_idx = (h - 8) * 2
        e_idx = s_idx + _span * 2
        is_cleaning = any(i in cleaning_set and i not in booked_set for i in range(s_idx, e_idx))
        is_blocked  = any(i in blocked for i in range(s_idx, e_idx))
        # 提前時間檢查：此小時的開始分鐘數 < 截止時間
        is_too_soon = (advance_cutoff_min >= 0 and h * 60 < advance_cutoff_min)
        start_t = f'{h:02d}:00'
        end_t   = f'{h+_span:02d}:00'
        is_closed = not _within_open_periods(_room_obj, date_str, start_t, end_t)
        label   = f'{start_t} – {end_t}'
        if is_blocked or is_too_soon or is_closed:
            if is_closed:
                tag_text, tag_color, txt_color = '未開放', '#DDDDDD', '#888888'
            elif is_cleaning:
                tag_text, tag_color, txt_color = '清潔中', '#80B8B8', '#2A6B6B'
            elif is_too_soon:
                tag_text, tag_color, txt_color = '太早預約', '#F5D0A9', '#B85C00'
            else:
                tag_text, tag_color, txt_color = '已預約', '#DDDDDD', '#888888'
            slot_rows.append({
                'type': 'box', 'layout': 'horizontal',
                'paddingTop': '8px', 'paddingBottom': '8px',
                'contents': [
                    {'type': 'text', 'text': label, 'size': 'sm',
                     'color': '#AAAAAA', 'flex': 3},
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': tag_color, 'cornerRadius': '10px',
                     'paddingTop': '2px', 'paddingBottom': '2px',
                     'paddingStart': '8px', 'paddingEnd': '8px', 'flex': 0,
                     'contents': [{'type': 'text', 'text': tag_text,
                                   'size': 'xxs', 'color': txt_color}]},
                ]
            })
        else:
            slot_rows.append({
                'type': 'box', 'layout': 'horizontal',
                'paddingTop': '8px', 'paddingBottom': '8px',
                'action': {'type': 'message', 'label': label,
                           'text': f'選時段 {start_t} {end_t}'},
                'contents': [
                    {'type': 'text', 'text': label, 'size': 'sm',
                     'color': _C['teal'], 'weight': 'bold', 'flex': 3},
                    {'type': 'box', 'layout': 'vertical',
                     'backgroundColor': _C['teal'], 'cornerRadius': '10px',
                     'paddingTop': '2px', 'paddingBottom': '2px',
                     'paddingStart': '8px', 'paddingEnd': '8px', 'flex': 0,
                     'contents': [{'type': 'text', 'text': '可預約',
                                   'size': 'xxs', 'color': '#FFFFFF'}]},
                ]
            })

    return {
        'type': 'flex', 'altText': f'{date_fmt} 可用時段',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box(f'{date_fmt}  ·  {room_name}',
                                  'Step 3 / 7  ·  選擇時段'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '12px', 'spacing': 'none',
                'contents': [
                    {'type': 'text', 'text': '請點選下方綠色「可預約」時段',
                     'size': 'sm', 'color': _C['teal'], 'weight': 'bold', 'wrap': True},
                    {'type': 'separator', 'margin': 'sm'},
                    *slot_rows,
                ],
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'contents': [_btn('取消預約', 'message', '取消預約', bg='#888888')]
            }
        }
    }


def _line_block_state(room, date_str, selected):
    """LINE 時段制：回傳 (cfg, 可預約 dict, 已選 id 依時間排序, 價格, 套用說明)。"""
    cfg = room_block_config(room)
    avail = {b['id']: _block_open(room, date_str, b) for b in cfg['blocks']}
    bmap = {b['id']: b for b in cfg['blocks']}
    sel = sorted((x for x in dict.fromkeys(selected or []) if x in bmap),
                 key=lambda x: _seg_range(bmap[x]['start'], bmap[x]['end'])[0])
    price, labels = calc_block_price(cfg, sel) if sel else (0, [])
    return cfg, avail, sel, price, labels


def flex_select_blocks(room, date_str: str, selected: list) -> dict:
    """Step 3（時段制）：點選時段可複選，再按「下一步」"""
    from datetime import datetime as _dt
    try:
        d = _dt.strptime(date_str, '%Y-%m-%d')
        date_fmt = f'{d.month}/{d.day} 週{"一二三四五六日"[d.weekday()]}'
    except Exception:
        date_fmt = date_str
    cfg, avail, sel, price, labels = _line_block_state(room, date_str, selected)
    rows = []
    for b in cfg['blocks']:
        cross = '（隔日）' if _seg_range(b['start'], b['end'])[1] > 24 * 60 else ''
        label = f"{b['name']}  {b['start']}–{b['end']}{cross}"
        on = b['id'] in sel
        if not avail[b['id']]:
            rows.append({'type': 'box', 'layout': 'horizontal', 'paddingTop': '10px', 'paddingBottom': '10px',
                         'contents': [
                             {'type': 'text', 'text': label, 'size': 'sm', 'color': '#AAAAAA', 'flex': 5, 'wrap': True},
                             {'type': 'text', 'text': '已額滿', 'size': 'xs', 'color': '#AAAAAA', 'flex': 2, 'align': 'end'}]})
            continue
        rows.append({'type': 'box', 'layout': 'horizontal', 'paddingAll': '10px', 'cornerRadius': '8px',
                     'margin': 'sm', 'backgroundColor': _C['teal'] if on else '#FFFFFF',
                     'borderWidth': '1px', 'borderColor': _C['teal'] if on else _C['border'],
                     'action': {'type': 'message', 'label': b['name'][:20], 'text': f"選時段 {b['id']}"},
                     'contents': [
                         {'type': 'text', 'text': ('✓ ' if on else '') + label, 'size': 'sm', 'weight': 'bold',
                          'color': '#FFFFFF' if on else _C['teal'], 'flex': 5, 'wrap': True},
                         {'type': 'text', 'text': f"${b['price']}", 'size': 'sm', 'align': 'end',
                          'color': '#FFFFFF' if on else _C['ink'], 'flex': 2}]})
    combos = [f"{c['name']}（{'＋'.join(next((b['name'] for b in cfg['blocks'] if b['id'] == x), x) for x in c['blocks'])}）${c['price']}"
              for c in cfg.get('combos', [])]
    body = [
        {'type': 'text', 'text': '點選時段（可複選，再點一次取消）', 'size': 'sm', 'color': _C['teal'], 'weight': 'bold', 'wrap': True},
        *rows,
    ]
    if combos:
        body += [_divider(), {'type': 'text', 'text': '組合優惠：' + '、'.join(combos), 'size': 'xs',
                              'color': _C['ink60'], 'wrap': True, 'margin': 'md'}]
    if sel:
        body += [_divider(), _row('已選', '、'.join(next(b['name'] for b in cfg['blocks'] if b['id'] == x) for x in sel)),
                 _row('金額', f'NT$ {price:,}' + (f"（{'＋'.join(labels)}）" if labels else ''))]
    footer = ([_btn(f'下一步（NT$ {price:,}）', 'message', '確定時段')] if sel else []) + \
             [_btn('取消預約', 'message', '取消預約', bg='#888888')]
    return {
        'type': 'flex', 'altText': f'{date_fmt} 選擇時段',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box(f'{date_fmt}  ·  {room.name}', 'Step 3 / 7  ·  選擇時段'),
            'body': {'type': 'box', 'layout': 'vertical', 'backgroundColor': _C['bg'],
                     'paddingAll': '12px', 'spacing': 'none', 'contents': body},
            'footer': {'type': 'box', 'layout': 'vertical', 'backgroundColor': _C['bg'],
                       'paddingAll': '12px', 'spacing': 'sm', 'contents': footer},
        }
    }


def flex_payment_link(booking, info) -> dict:
    """LINE：預約已建立、請在期限內完成付款"""
    room = booking.room.name if booking.room else '空間'
    return {
        'type': 'flex', 'altText': f'請完成付款｜預約 {booking.booking_number}',
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('請完成付款', f'預約編號 {booking.booking_number}', bg=_C['gold']),
            'body': {'type': 'box', 'layout': 'vertical', 'backgroundColor': _C['bg'], 'paddingAll': '16px', 'spacing': 'sm',
                     'contents': [_row('空間', room), _row('日期', booking.date), _row('時段', _fmt_segments(booking)),
                                  _row('應付金額', f"NT$ {int(booking.payment_amount or 0):,}"),
                                  _row('付款期限', info.get('payment_deadline') or ''),
                                  {'type': 'text', 'text': '逾期未付款，預約將自動取消。', 'size': 'xs', 'color': _C['ink60'], 'wrap': True, 'margin': 'md'}]},
            'footer': {'type': 'box', 'layout': 'vertical', 'backgroundColor': _C['bg'], 'paddingAll': '12px',
                       'contents': [_btn('前往付款', 'uri', info['payment_url'])]},
        }
    }


def flex_input_name() -> dict:
    """Step 4a：輸入姓名"""
    return {
        'type': 'flex', 'altText': '請輸入聯絡人姓名',
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('聯絡人資料', 'Step 4 / 7  ·  請填寫資料'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '16px',
                'spacing': 'sm',
                'contents': [
                    {'type': 'text', 'text': '請在下方輸入框輸入您的姓名',
                     'size': 'md', 'color': _C['ink'], 'weight': 'bold', 'wrap': True},
                    {'type': 'text', 'text': '例：王小明',
                     'size': 'xs', 'color': _C['ink60'], 'margin': 'xs'},
                    {'type': 'text', 'text': '輸入後直接送出即可，不需要點任何按鈕',
                     'size': 'xs', 'color': _C['ink60'], 'wrap': True, 'margin': 'sm'},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'contents': [_btn('取消預約', 'message', '取消預約', bg='#888888')]
            }
        }
    }


def flex_input_phone() -> dict:
    """Step 4b：輸入手機"""
    return {
        'type': 'flex', 'altText': '請輸入手機號碼',
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('聯絡人資料', 'Step 5 / 7  ·  手機號碼'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '16px',
                'spacing': 'sm',
                'contents': [
                    {'type': 'text', 'text': '請在下方輸入框輸入手機號碼',
                     'size': 'md', 'color': _C['ink'], 'weight': 'bold', 'wrap': True},
                    {'type': 'text', 'text': '格式：10碼，例 0912345678',
                     'size': 'xs', 'color': _C['ink60'], 'margin': 'xs'},
                    {'type': 'text', 'text': '輸入後直接送出即可',
                     'size': 'xs', 'color': _C['ink60'], 'wrap': True, 'margin': 'sm'},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'contents': [_btn('取消預約', 'message', '取消預約', bg='#888888')]
            }
        }
    }


def flex_input_email() -> dict:
    """Step 4c：輸入 Email"""
    return {
        'type': 'flex', 'altText': '請輸入 Email',
        'contents': {
            'type': 'bubble', 'size': 'kilo',
            'header': _header_box('聯絡人資料', 'Step 6 / 7  ·  Email'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '16px',
                'spacing': 'sm',
                'contents': [
                    {'type': 'text', 'text': '請在下方輸入框輸入 Email',
                     'size': 'md', 'color': _C['ink'], 'weight': 'bold', 'wrap': True},
                    {'type': 'text', 'text': '例：name@example.com',
                     'size': 'xs', 'color': _C['ink60'], 'margin': 'xs'},
                    {'type': 'text', 'text': '預約確認信將寄送至此信箱',
                     'size': 'xs', 'color': _C['ink60']},
                    {'type': 'text', 'text': '輸入後直接送出即可，或點「跳過」不填 Email',
                     'size': 'xs', 'color': _C['ink60'], 'wrap': True, 'margin': 'sm'},
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'spacing': 'sm',
                'contents': [
                    _btn('跳過（不填 Email）', 'message', '跳過email', bg=_C['teal']),
                    _btn('取消預約', 'message', '取消預約', bg='#888888'),
                ]
            }
        }
    }


def flex_confirm_booking(sess: dict) -> dict:
    """Step 5：確認預約資料"""
    room_name = sess.get('room_name', '—')
    date_str  = sess.get('date', '—')
    start_t   = sess.get('start_time', '—')
    end_t     = sess.get('end_time', '—')
    name      = sess.get('name', '—')
    phone     = sess.get('phone', '—')
    email     = sess.get('email', '—')
    try:
        from datetime import datetime as _dt
        d = _dt.strptime(date_str, '%Y-%m-%d')
        weekdays = ['一','二','三','四','五','六','日']
        date_fmt = f'{d.month}/{d.day} 週{weekdays[d.weekday()]}'
    except Exception:
        date_fmt = date_str

    if sess.get('blocks'):
        start_t, end_t = sess.get('blocks_text', ''), ''
        price_txt = f"NT$ {int(sess.get('block_price', 0)):,}" + (
            f"（{sess['block_labels']}）" if sess.get('block_labels') else '')
    # 計算金額
    elif True:
      try:
        sh, sm = map(int, start_t.split(':'))
        eh, em = map(int, end_t.split(':'))
        dur = (eh * 60 + em - sh * 60 - sm) / 60
        price = int(dur * sess.get('hourly_rate', 0))
        price_txt = f'NT$ {price:,}  /{  _fmt_duration(dur)}'
      except Exception:
        price_txt = '—'

    return {
        'type': 'flex', 'altText': '請確認預約資料',
        'contents': {
            'type': 'bubble', 'size': 'mega',
            'header': _header_box('確認預約資料', 'Step 7 / 7  ·  請確認後點「確認送出」'),
            'body': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'],
                'paddingAll': '16px', 'spacing': 'sm',
                'contents': [
                    _row('會議室', room_name),
                    _row('日期',   date_fmt),
                    _row('時段',   f'{start_t} – {end_t}' if end_t else start_t),
                    _row('聯絡人', name),
                    _row('手機',   phone),
                    _row('Email',  email),
                    _divider(),
                    _row('費用',   price_txt),
                ]
            },
            'footer': {
                'type': 'box', 'layout': 'vertical',
                'backgroundColor': _C['bg'], 'paddingAll': '12px',
                'spacing': 'sm',
                'contents': [
                    _btn('確認送出', 'message', '確認送出預約'),
                    _btn('取消預約', 'message', '取消預約', bg='#888888'),
                ]
            }
        }
    }


# ─────────────────────────────────────────────
# 預約對話流程主控制器
# ─────────────────────────────────────────────

_BOOKING_TIMEOUT_SECS = 600  # 10 分鐘無操作自動結束預約流程

def _handle_booking_flow(uid: str, rtok: str, text: str, lu):
    """
    回傳 True 表示訊息已被預約流程處理，False 表示不在流程中
    """
    import re as _re
    from datetime import datetime as _dt
    sess = _sess(lu)
    step = sess.get('step', '')

    # ── 超時檢查：2 分鐘內沒有操作，自動結束預約流程 ──
    if step:
        last_at_str = sess.get('last_step_at', '')
        timed_out = False
        if last_at_str:
            try:
                last_at = _dt.fromisoformat(last_at_str)
                elapsed = (tw_now() - last_at).total_seconds()
                if elapsed > _BOOKING_TIMEOUT_SECS:
                    timed_out = True
            except Exception:
                timed_out = True  # 無法解析時間，視為超時
        else:
            timed_out = True  # 舊 session 沒有時間戳，視為超時
        if timed_out:
            _clear_sess(lu)
            reply_line(rtok, [{'type': 'text',
                'text': _lc('line_timeout_msg')}])
            return True

    # ── 全域指令：不論 session 狀態都不攔截，交給一般 handler ──
    GLOBAL_CMDS = ('說明', 'help', '指令', '?', '？', '選單', 'menu',
                   '我的預約', '預約紀錄', '時段', '查詢', '綁定')
    lower_t = text.lower()
    if lower_t in GLOBAL_CMDS or any(lower_t.startswith(c) for c in GLOBAL_CMDS):
        if step:
            _clear_sess(lu)
            # 通知使用者預約流程已中斷（push 先送，reply token 留給後續指令回應）
            push_line(uid, [{'type': 'text',
                             'text': '已中止目前的預約流程。\n如需重新預約，請輸入「預約」。'}])
        return False

    # ── 取消 ──
    if text in ('取消預約', '取消', 'cancel'):
        if step:
            _clear_sess(lu)
            reply_line(rtok, [flex_not_found('已取消預約流程', '如需重新預約，請點選「預約」')])
            return True
        return False  # 不在流程中，交給一般指令處理

    # ── Step 0：開始預約 → 顯示會議室列表（任何時候輸入「預約」都重置流程）──
    if text in ('預約', '開始預約', '我要預約'):

        # ★ 會員驗證：檢查 LINE 用戶是否已綁定會員帳號
        member = None
        if lu.phone:
            member = Member.query.filter_by(phone=lu.phone).first()
        if not member:
            member = Member.query.filter_by(line_user_id=uid).first()

        if not member:
            reply_line(rtok, [{
                'type': 'flex', 'altText': '請先完成會員註冊',
                'contents': {
                    'type': 'bubble', 'size': 'kilo',
                    'header': _header_box('需要先註冊會員', bg='#B8965A'),
                    'body': {
                        'type': 'box', 'layout': 'vertical',
                        'backgroundColor': _C['bg'], 'paddingAll': '16px', 'spacing': 'md',
                        'contents': [
                            {'type': 'text', 'text': _lc('line_not_member_msg'),
                             'size': 'sm', 'color': _C['ink'], 'wrap': True},
                            _divider(),
                            {'type': 'text', 'text': '已有帳號？',
                             'size': 'sm', 'weight': 'bold', 'color': _C['ink'], 'margin': 'sm'},
                            {'type': 'text',
                             'text': '請輸入以下指令綁定您的帳號：\n綁定 手機號碼\n範例：綁定 0912345678',
                             'size': 'xs', 'color': _C['ink60'], 'wrap': True},
                        ]
                    },
                    'footer': {
                        'type': 'box', 'layout': 'vertical',
                        'backgroundColor': _C['bg'], 'paddingAll': '12px', 'spacing': 'sm',
                        'contents': [
                            _btn('前往網站註冊 / 登入', 'uri', SITE_URL),
                            _btn('查看所有指令', 'message', '說明', bg='#2D2D2D'),
                        ]
                    }
                }
            }])
            return True

        if member.is_verified_email is False and member.email:
            reply_line(rtok, [{'type': 'text', 'text': _lc('line_email_unverified')}])
            return True

        if member.is_blocked:
            reply_line(rtok, [{'type': 'text', 'text': _lc('line_blocked_msg')}])
            return True

        rooms = Room.query.filter_by(is_active=True).all()
        if not rooms:
            reply_line(rtok, [flex_not_found('目前沒有可用的會議室', '請稍後再試')])
            return True
        _clear_sess(lu)
        _save_sess(lu, {'step': 'select_room'})
        reply_line(rtok, [flex_select_room(rooms)])
        return True

    # ── Step 1：選房間（任何 step 都可直接選，會重置後續流程）──
    m_room = _re.match(r'^選房間 (\d+)$', text)
    if m_room:
        room_id = int(m_room.group(1))
        room = Room.query.get(room_id)
        if not room or not room.is_active:
            reply_line(rtok, [flex_not_found('找不到此會議室', '請重新選擇')])
            return True
        sess = {'step': 'select_date', 'room_id': room_id,
                'room_name': room.name, 'hourly_rate': room.hourly_rate}
        _save_sess(lu, sess)
        reply_line(rtok, [flex_input_date(room.name)])
        return True

    if step == 'select_room':
        # 在選房間步驟但沒點按鈕，重新顯示列表
        rooms = Room.query.filter_by(is_active=True).all()
        reply_line(rtok, [flex_select_room(rooms)])
        return True

    # ── Step 2：輸入日期 ──
    if step == 'select_date':
        # 解析日期
        date_str = None
        m8 = _re.match(r'^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$', text)
        m4 = _re.match(r'^(\d{1,2})[/-](\d{1,2})$', text)
        if m8:
            date_str = f'{m8.group(1)}-{int(m8.group(2)):02d}-{int(m8.group(3)):02d}'
        elif m4:
            # 未寫年份：以台灣今天判斷，若該日期今年已過則視為明年（12 月輸入 1/5 → 明年 1/5）
            _tw_today = (datetime.now(timezone.utc) + timedelta(hours=8)).date()
            try:
                from datetime import date as _d0
                _cand = _d0(_tw_today.year, int(m4.group(1)), int(m4.group(2)))
                year = _tw_today.year + 1 if _cand < _tw_today else _tw_today.year
            except ValueError:
                year = _tw_today.year
            date_str = f'{year}-{int(m4.group(1)):02d}-{int(m4.group(2)):02d}'
        if not date_str:
            reply_line(rtok, [flex_input_date(sess.get('room_name', ''))])
            return True
        # 不能選過去
        try:
            from datetime import datetime as _dt, date as _date
            chosen = _dt.strptime(date_str, '%Y-%m-%d').date()
            if chosen < (datetime.now(timezone.utc) + timedelta(hours=8)).date():
                reply_line(rtok, [flex_not_found('不能選擇過去的日期', '請重新輸入日期')])
                return True
        except Exception:
            reply_line(rtok, [flex_input_date(sess.get('room_name', ''))])
            return True

        _lim = check_booking_limits(date_str, member=Member.query.filter_by(line_user_id=uid).first(),
                                    phone=lu.phone or '', line_uid=uid)
        if _lim:
            reply_line(rtok, [flex_not_found(_lim, '請重新輸入日期'), flex_input_date(sess.get('room_name', ''))])
            return True
        _lr = Room.query.get(sess['room_id'])
        if _lr is not None and (_lr.allow_hourly is not False) and (LINE_BOOKING_MODE == 'hourly' or not _lr.allow_block):
            # 按小時：顯示可預約的整點時段
            booked = get_booked_slots(sess['room_id'], date_str)
            _room_adv = int((Room.query.get(sess['room_id']) or Room()).advance_minutes or 0)
            sess['step']  = 'select_slot'
            sess['date']  = date_str
            _save_sess(lu, sess)
            reply_line(rtok, [flex_select_slot(
                sess['room_name'], date_str, booked, sess['room_id'], _room_adv)])
            return True
        # 時段制：改為選擇早／午／晚等時段（可複選）
        sess['step']   = 'select_blocks'
        sess['date']   = date_str
        sess['blocks'] = []
        _save_sess(lu, sess)
        reply_line(rtok, [flex_select_blocks(Room.query.get(sess['room_id']), date_str, [])])
        return True

    # ── Step 3（時段制）：點選時段（可複選）──
    if step == 'select_blocks':
        room_obj = Room.query.get(sess['room_id'])
        mb = _re.match(r'^選時段 (\S+)$', text)
        if mb:
            bid = mb.group(1)
            cfg, avail, sel, _, _ = _line_block_state(room_obj, sess['date'], sess.get('blocks'))
            if bid in avail:
                if bid in sel:
                    sel.remove(bid)
                elif avail[bid]:
                    sel.append(bid)
            sess['blocks'] = sel
            _save_sess(lu, sess)
            reply_line(rtok, [flex_select_blocks(room_obj, sess['date'], sel)])
            return True
        if text == '確定時段':
            cfg, avail, sel, price, labels = _line_block_state(room_obj, sess['date'], sess.get('blocks'))
            gone = [x for x in sel if not avail.get(x)]
            if not sel or gone:
                sess['blocks'] = [x for x in sel if avail.get(x)]
                _save_sess(lu, sess)
                reply_line(rtok, [flex_not_found('部分時段剛被預約' if gone else '請先選擇時段', '請重新選擇'),
                                  flex_select_blocks(room_obj, sess['date'], sess['blocks'])])
                return True
            bmap = {b['id']: b for b in cfg['blocks']}
            segs = block_segments(cfg, sel)
            sess['blocks']       = sel
            sess['start_time']   = segs[0]['start']
            sess['end_time']     = segs[-1]['end']
            sess['blocks_text']  = '、'.join(f"{bmap[x]['name']} {bmap[x]['start']}–{bmap[x]['end']}" for x in sel)
            sess['block_price']  = price
            sess['block_labels'] = '＋'.join(labels)
            sess['step'] = 'input_name'
            _save_sess(lu, sess)
            reply_line(rtok, [flex_input_name()])
            return True
        reply_line(rtok, [flex_select_blocks(room_obj, sess['date'], sess.get('blocks'))])
        return True

    # ── Step 3：選時段 ──
    if step == 'select_slot':
        m = _re.match(r'^選時段 (\d{2}:\d{2}) (\d{2}:\d{2})$', text)
        if not m:
            _room_adv = int((Room.query.get(sess['room_id']) or Room()).advance_minutes or 0)
            booked = get_booked_slots(sess['room_id'], sess['date'])
            reply_line(rtok, [flex_select_slot(
                sess['room_name'], sess['date'], booked, sess['room_id'], _room_adv)])
            return True
        start_t, end_t = m.group(1), m.group(2)
        room_obj = Room.query.get(sess['room_id'])
        adv = int((room_obj.advance_minutes or 0) if room_obj else 0)
        # 提前預約時間檢查
        if adv > 0:
            from datetime import timezone as _tz2, timedelta as _td2
            now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
            cutoff = now_tw + timedelta(minutes=adv)
            bk_dt = datetime.strptime(f'{sess["date"]} {start_t}', '%Y-%m-%d %H:%M')
            if bk_dt < cutoff.replace(tzinfo=None):
                adv_str = f'{adv // 60} 小時' if adv >= 60 and adv % 60 == 0 else f'{adv} 分鐘'
                booked = get_booked_slots(sess['room_id'], sess['date'])
                reply_line(rtok, [
                    flex_not_found(f'此時段需提前 {adv_str} 預約', '請選擇較晚的時段'),
                    flex_select_slot(sess['room_name'], sess['date'], booked, sess['room_id'], adv)
                ])
                return True
        # 即時衝突檢查
        if not check_availability(sess['room_id'], sess['date'], start_t, end_t):
            booked = get_booked_slots(sess['room_id'], sess['date'])
            reply_line(rtok, [
                flex_not_found('此時段已被預約', '請選擇其他時段'),
                flex_select_slot(sess['room_name'], sess['date'], booked, sess['room_id'], adv)
            ])
            return True
        # 開放時段檢查（與網頁一致）
        if not _within_open_periods(room_obj, sess['date'], start_t, end_t):
            booked = get_booked_slots(sess['room_id'], sess['date'])
            reply_line(rtok, [
                flex_not_found('此時段不在開放時段內', '請選擇其他時段'),
                flex_select_slot(sess['room_name'], sess['date'], booked, sess['room_id'], adv)
            ])
            return True
        # 最低預約時數檢查（被夾住的短空檔可豁免，與網頁一致）
        _min_h = float((room_obj.min_hours if room_obj else 0) or 0)
        def _lm(t): _h, _mn = map(int, t.split(':')); return _h*60+_mn
        _dur_h = (_lm(end_t) - _lm(start_t)) / 60
        if _min_h > 0 and _dur_h < _min_h and not _segment_fills_gap(
                room_obj, sess['date'], start_t, end_t):
            _min_disp = int(_min_h) if _min_h == int(_min_h) else _min_h
            booked = get_booked_slots(sess['room_id'], sess['date'])
            reply_line(rtok, [
                flex_not_found(f'此會議室最少需預約 {_min_disp} 小時', '請選擇較長的時段'),
                flex_select_slot(sess['room_name'], sess['date'], booked, sess['room_id'], adv)
            ])
            return True
        # 防止零碎空檔（與網頁一致）
        _frag = _fragment_violation(room_obj, sess['date'], [{'start': start_t, 'end': end_t}])
        if _frag:
            booked = get_booked_slots(sess['room_id'], sess['date'])
            reply_line(rtok, [
                flex_not_found('此時段會留下無法預約的零碎空檔', _fragment_message(_frag)),
                flex_select_slot(sess['room_name'], sess['date'], booked, sess['room_id'], adv)
            ])
            return True
        sess['step']       = 'input_name'
        sess['start_time'] = start_t
        sess['end_time']   = end_t
        _save_sess(lu, sess)
        reply_line(rtok, [flex_input_name()])
        return True

    # ── Step 4a：輸入姓名 ──
    if step == 'input_name':
        if not text.strip():
            reply_line(rtok, [flex_input_name()])
            return True
        sess['step'] = 'input_phone'
        sess['name'] = text.strip()
        # 若已綁定手機，自動帶入
        if lu.phone:
            sess['step']  = 'input_email'
            sess['phone'] = lu.phone
            _save_sess(lu, sess)
            reply_line(rtok, [flex_input_email()])
        else:
            _save_sess(lu, sess)
            reply_line(rtok, [flex_input_phone()])
        return True

    # ── Step 4b：輸入手機 ──
    if step == 'input_phone':
        phone = text.strip().replace('-', '').replace(' ', '')
        if not phone.isdigit() or len(phone) < 8:
            reply_line(rtok, [flex_not_found('手機號碼格式不正確', '請輸入 10 碼手機號碼，例：0912345678')])
            return True
        sess['step']  = 'input_email'
        sess['phone'] = phone
        _save_sess(lu, sess)
        reply_line(rtok, [flex_input_email()])
        return True

    # ── Step 4c：輸入 Email ──
    if step == 'input_email':
        import re as _re2
        # 跳過 Email
        if text.strip() in ('跳過email', '跳過', 'skip', '略過'):
            sess['step']  = 'confirm'
            sess['email'] = ''
            _save_sess(lu, sess)
            reply_line(rtok, [flex_confirm_booking(sess)])
            return True
        if not _re2.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', text.strip()):
            reply_line(rtok, [flex_not_found('Email 格式不正確',
                '請重新輸入，例：name@example.com，或點「跳過」不填')])
            return True
        sess['step']  = 'confirm'
        sess['email'] = text.strip()
        _save_sess(lu, sess)
        reply_line(rtok, [flex_confirm_booking(sess)])
        return True

    # ── Step 5：確認送出 ──
    if step == 'confirm' and text == '確認送出預約' and sess.get('blocks'):
        return _line_submit_block_booking(uid, rtok, lu, sess)

    if step == 'confirm' and text == '確認送出預約':
        _lim = check_booking_limits(sess['date'], member=Member.query.filter_by(line_user_id=uid).first(),
                                    phone=sess.get('phone', ''), email=sess.get('email', ''), line_uid=uid)
        if _lim:
            _clear_sess(lu)
            reply_line(rtok, [flex_not_found(_lim, '如有需要請洽客服')])
            return True
        # 同一空間＋日期加鎖，防止 LINE 與網站同時搶同一時段
        with _get_booking_lock(sess['room_id'], sess['date']):
            # 最終衝突再確認（防止兩人同時搶同一時段）
            if not check_availability(sess['room_id'], sess['date'],
                                      sess['start_time'], sess['end_time']):
                _clear_sess(lu)
                reply_line(rtok, [flex_not_found(
                    '很抱歉，此時段剛被其他人預約',
                    '請重新開始預約，輸入「預約」繼續')])
                return True

            # 計算費用（含 VIP 鼎極卡自動折扣，與網頁預約一致）
            sh, sm = map(int, sess['start_time'].split(':'))
            eh, em = map(int, sess['end_time'].split(':'))
            dur   = (eh * 60 + em - sh * 60 - sm) / 60
            original = max(0, int(dur * sess.get('hourly_rate', 0)))
            price = original
            _cp_code, _cp_disc = '', 0
            _vip_m = Member.query.filter_by(phone=sess['phone']).first() or \
                     Member.query.filter_by(line_user_id=uid).first()
            _vip_pct = (_vip_m.vip_discount or 0) if _vip_m else 0
            if _vip_pct > 0:
                _cp_disc = round(original * (1 - _vip_pct / 100))
                price = max(0, price - _cp_disc)
                _cp_code = f'VIP鼎極卡{_vip_pct}折'

            # 建立預約
            booking = Booking(
                booking_number  = generate_booking_number(),
                room_id         = sess['room_id'],
                customer_name   = sess['name'],
                customer_phone  = sess['phone'],
                customer_email  = sess['email'],
                department      = '',
                date            = sess['date'],
                start_time      = sess['start_time'],
                end_time        = sess['end_time'],
                duration        = dur,
                total_price     = price,
                original_price  = original,
                coupon_code     = _cp_code,
                discount_amount = _cp_disc,
                attendees       = 1,
                purpose         = 'LINE 預約',
                note            = '',
                line_user_id    = uid,
            )
            db.session.add(booking)
            # 綁定手機
            lu.phone = sess['phone']
            db.session.commit()
            booking = Booking.query.get(booking.id)
            # ★ 同步更新會員的 line_user_id
            member = Member.query.filter_by(phone=sess['phone']).first()
            if member and not member.line_user_id:
                member.line_user_id = uid
                db.session.commit()
            
            _clear_sess(lu)

            _after = after_booking_created(booking)
            if _after.get('payment_url'):
                reply_line(rtok, [flex_payment_link(booking, _after)])
                return True

            # 通知
            try:
                reply_line(rtok, [flex_booking_confirm(booking)])
                for aid in admin_line_ids():
                    push_line(aid, [flex_admin_notify(booking)])
                if booking.customer_email:
                    room_name = booking.room.name if booking.room else '會議室'
                    send_email(booking.customer_email,
                               f'【預約確認】{room_name} – {booking.date}',
                               _booking_email_html(booking))
                send_sms(booking.customer_phone, _booking_sms_body(booking))
            except Exception as ne:
                print(f'[LINE 預約通知錯誤] {ne}')
            return True

    return False  # 不在流程中


def _line_submit_block_booking(uid, rtok, lu, sess):
    """LINE 時段制預約送出：重新檢查、計價（組合優惠＋VIP）後建立訂單。"""
    _lim = check_booking_limits(sess['date'], member=Member.query.filter_by(line_user_id=uid).first(),
                                phone=sess.get('phone', ''), email=sess.get('email', ''), line_uid=uid)
    if _lim:
        _clear_sess(lu)
        reply_line(rtok, [flex_not_found(_lim, '如有需要請洽客服')])
        return True
    room = Room.query.get(sess['room_id'])
    with _get_booking_lock(room.id, sess['date']):
        cfg, avail, sel, price, labels = _line_block_state(room, sess['date'], sess.get('blocks'))
        if not sel or any(not avail.get(x) for x in sel):
            _clear_sess(lu)
            reply_line(rtok, [flex_not_found('很抱歉，所選時段剛被其他人預約', '請輸入「預約」重新選擇')])
            return True
        bmap = {b['id']: b for b in cfg['blocks']}
        segs = [{'start': g['start'], 'end': g['end']} for g in block_segments(cfg, sel)]
        dur = sum(_seg_range(g['start'], g['end'])[1] - _seg_range(g['start'], g['end'])[0] for g in segs) / 60
        original = price
        _cp_code, _cp_disc = '', 0
        _vip_m = Member.query.filter_by(phone=sess['phone']).first() or \
                 Member.query.filter_by(line_user_id=uid).first()
        _vip_pct = (_vip_m.vip_discount or 0) if _vip_m else 0
        if _vip_pct > 0:
            _cp_disc = round(original * (1 - _vip_pct / 100))
            price = max(0, price - _cp_disc)
            _cp_code = f'VIP鼎極卡{_vip_pct}折'
        booking = Booking(
            booking_number  = generate_booking_number(),
            room_id         = room.id,
            customer_name   = sess['name'],
            customer_phone  = sess['phone'],
            customer_email  = sess.get('email', ''),
            department      = '',
            date            = sess['date'],
            start_time      = segs[0]['start'],
            end_time        = segs[-1]['end'],
            segments        = json.dumps(segs, ensure_ascii=False),
            duration        = dur,
            total_price     = price,
            original_price  = original,
            coupon_code     = _cp_code,
            discount_amount = _cp_disc,
            attendees       = 1,
            purpose         = 'LINE 預約',
            note            = f"[時段] {'、'.join(bmap[x]['name'] for x in sel)}｜{'＋'.join(labels)}",
            line_user_id    = uid,
        )
        db.session.add(booking)
        lu.phone = sess['phone']
        db.session.commit()
    booking = Booking.query.get(booking.id)
    member = Member.query.filter_by(phone=sess['phone']).first()
    if member and not member.line_user_id:
        member.line_user_id = uid
        db.session.commit()
    _clear_sess(lu)
    _after = after_booking_created(booking)
    if _after.get('payment_url'):
        reply_line(rtok, [flex_payment_link(booking, _after)])
        return True
    try:
        reply_line(rtok, [flex_booking_confirm(booking)])
        for aid in admin_line_ids():
            push_line(aid, [flex_admin_notify(booking)])
        if booking.customer_email:
            room_name = booking.room.name if booking.room else '空間'
            send_email(booking.customer_email, f'【預約確認】{room_name} – {booking.date}',
                       _booking_email_html(booking))
        send_sms(booking.customer_phone, _booking_sms_body(booking))
    except Exception as ne:
        print(f'[LINE 預約通知錯誤] {ne}')
    return True


_line_ai_sessions = {}   # { line_user_id: [{'role':..., 'content':...}, ...] }
 
def _get_qa_rules_text():
    """取得後台 Q&A 列表，組成 AI 規則文字"""
    try:
        qa_items = LineQA.query.filter_by(is_active=True).order_by(
            LineQA.sort_order, LineQA.id).all()
        if not qa_items:
            return ''
        lines = ['【常見問題與標準回覆（請嚴格依照以下規則回答，不可自行修改或捏造）】']
        for qa in qa_items:
            kws = '、'.join(k.strip() for k in qa.keywords.split(',') if k.strip())
            lines.append(f'・關鍵字「{kws}」→ 回覆：{qa.reply}')
        return '\n'.join(lines)
    except Exception:
        return ''


def _get_availability_text(days: int = 3) -> str:
    """回傳未來 N 天各會議室可預約時段的文字摘要，供 AI 參考"""
    try:
        from datetime import date as _date, timedelta as _td
        tw_today = (datetime.now(timezone.utc) + timedelta(hours=8)).date()
        rooms = Room.query.filter_by(is_active=True).order_by(
            Room.sort_order.asc(), Room.created_at.asc()).all()
        if not rooms:
            return ''
        weekdays = ['一', '二', '三', '四', '五', '六', '日']
        lines = ['【即時可預約時段（台灣時間）】']
        for offset in range(days):
            d = tw_today + _td(days=offset)
            date_str = d.strftime('%Y-%m-%d')
            prefix = '今天' if offset == 0 else ('明天' if offset == 1 else '')
            day_label = f'{prefix} {d.month}/{d.day}（週{weekdays[d.weekday()]}）'.strip()
            lines.append(f'\n{day_label}')
            for room in rooms:
                booked = get_booked_slots(room.id, date_str)
                if booked:
                    slots_str = '、'.join(
                        f"{s['start']}–{s['end']}" for s in booked)
                    lines.append(f'  ・{room.name}：已佔用 {slots_str}（其餘時段可預約）')
                else:
                    lines.append(f'  ・{room.name}：全天可預約')
        return '\n'.join(lines)
    except Exception as e:
        print(f'[availability_text error] {e}')
        return ''


def _get_ai_system_prompt():
    """建立 AI 系統提示，包含空間與預約資訊"""
    try:
        rooms = Room.query.filter_by(is_active=True).order_by(
            Room.sort_order.asc(), Room.created_at.asc()
        ).all()
        rooms_info = '\n'.join([
            f'・{r.name}（{r.room_type}，{r.capacity}人，NT${r.hourly_rate}/hr'
            + (f'，最少{r.min_hours}小時' if r.min_hours > 0 else '')
            + (f'，{r.floor}' if r.floor else '')
            + f'）\n  {r.description or ""}'
            for r in rooms
        ])
    except Exception:
        rooms_info = '（空間資料暫時無法取得）'

    site_url = SiteContent.get('site_url', 'https://seat-booking-rlf2.onrender.com')
    liff_url  = os.environ.get('LIFF_URL', 'https://liff.line.me/2009193434-BpOSKuw9')
    service_hours = SiteContent.get('service_hours', '')
    contact_phone = SiteContent.get('contact_phone', '')
    qa_rules = _get_qa_rules_text()
    availability_text = _get_availability_text(3)
    ai_hint = _lc('line_ai_hint')

    return f"""你是預約空間的 LINE 官方帳號助理，請用繁體中文、親切口語的方式回覆。

【你能做的事】
- 介紹各個空間、說明費用、協助了解預約流程
- 回答使用者關於時段、費用、空間的問題
- 查詢並告知目前可預約時段

【預約方式】
1. LINE 預約：在此對話直接輸入「預約」即可開始預約流程
2. 網頁預約：{site_url}（可查看空間照片、選擇時段）
3. LINE LIFF：{liff_url}

【目前可預約空間】
{rooms_info}

{availability_text}

【服務資訊】
服務時間：{service_hours}
聯絡電話：{contact_phone}

{qa_rules}
{('【補充說明】\n' + ai_hint) if ai_hint else ''}

【回覆規則】
- 簡潔親切，每則回覆 150 字以內
- 若使用者想預約，請告訴他輸入「預約」開始
- 若使用者想看照片，請引導到網頁：{site_url}
- 不要捏造不存在的資訊
- 無法回答的問題請說「請來電 {contact_phone} 詢問」"""

_CHAT_WHITELIST = {
    'hi', 'hello', 'hey', '你好', '嗨', '哈囉', '哈喽',
    '早', '早安', '午安', '晚安', '晚上好',
    '謝謝', '感謝', '好的', '好', 'ok', 'okay', '了解', '收到',
    '哈哈', '😊', '👍', '🙏', '呵呵',
    '?', '？', '！', '!',
}
 
# 訊息中含有這些詞，代表明確「不想現在預約」，直接回 False
_DENY_KEYWORDS = (
    '還沒要', '先不', '不用預約', '不想預約', '不要預約',
    '先問', '先詢問', '先了解', '再決定', '考慮看看',
    '只是問問', '只是詢問', '只是想知道',
)

def _detect_booking_intent(text: str) -> bool:
    """
    用 OpenAI 快速判斷用戶訊息是否含有預約意圖。
    回傳 True = 有預約意圖，False = 只是一般聊天。
 
    防呆設計（依序檢查）：
    1. 白名單短路：問候語直接回 False
    2. 長度限制：≤2 字元直接回 False
    3. 否定關鍵字：含有「還沒要」「先問」等詞直接回 False
    4. 呼叫 OpenAI 判斷
    5. 沒有設定 OPENAI_API_KEY 永遠回 False
    """
    if not OPENAI_API_KEY:
        return False
 
    stripped = text.strip().lower()
 
    # 第一層：白名單短路
    if stripped in _CHAT_WHITELIST:
        return False
 
    # 第二層：太短的訊息
    if len(stripped) <= 2:
        return False
 
    # 第三層：明確否定預約的關鍵字
    for kw in _DENY_KEYWORDS:
        if kw in text:
            return False
 
    try:
        resp = http_requests.post(
            'https://api.openai.com/v1/chat/completions',
            headers={
                'Authorization': f'Bearer {OPENAI_API_KEY}',
                'Content-Type': 'application/json',
            },
            json={
                'model': 'gpt-4o-mini',
                'max_tokens': 5,
                'temperature': 0,
                'messages': [
                    {
                        'role': 'system',
                        'content': (
                            '你是意圖分類器，只能回答 YES 或 NO，不得有其他文字。\n'
                            '\n'
                            '判斷標準：用戶訊息是否「明確表達想要立刻預約/訂房間/訂會議室/租場地」。\n'
                            '必須是「想要採取預約行動」才算 YES。\n'
                            '單純詢問資訊、問候、閒聊、表示還不確定、說明自己只是想問問，都是 NO。\n'
                            '\n'
                            '=== YES（明確想立刻預約）===\n'
                            '・我想訂會議室\n'
                            '・幫我預約明天下午\n'
                            '・想租一個空間\n'
                            '・可以幫我訂3號嗎\n'
                            '・我要借場地辦活動\n'
                            '・想預訂洽談室\n'
                            '\n'
                            '=== NO（詢問、閒聊、或明確說還不要預約）===\n'
                            '・Hi / 你好 / 哈囉\n'
                            '・費用多少\n'
                            '・幾點可以使用\n'
                            '・有哪些設備\n'
                            '・我想了解一下會議室\n'
                            '・你們有什麼房間\n'
                            '・還沒要預約，需要先詢問事情再決定\n'  # ← 明確否定
                            '・先問一下再說\n'
                            '・考慮看看\n'
                            '・只是想問問\n'
                        )
                    },
                    {'role': 'user', 'content': text}
                ]
            },
            timeout=8
        )
        if resp.status_code != 200:
            return False
        answer = resp.json()['choices'][0]['message']['content'].strip().upper()
        return answer.startswith('YES')
    except Exception as e:
        print(f'[Intent detection error] {e}')
        return False
def _line_ai_reply(uid: str, text: str) -> str:
    """呼叫 OpenAI，回傳給 LINE 的文字回覆"""
    if not OPENAI_API_KEY or not _ai_reply_on():
        return ''   # 沒設定或後台關閉 AI 自動回覆：不用 AI，走原本流程（顯示選單）
 
    # 取得或初始化對話記憶（最多保留 12 則）
    history = _line_ai_sessions.get(uid, [])
    history.append({'role': 'user', 'content': text})
    if len(history) > 12:
        history = history[-12:]
 
    try:
        resp = http_requests.post(
            'https://api.openai.com/v1/chat/completions',
            headers={
                'Authorization': f'Bearer {OPENAI_API_KEY}',
                'Content-Type': 'application/json',
            },
            json={
                'model': 'gpt-4o-mini',
                'max_tokens': 300,
                'temperature': 0.6,
                'messages': [
                    {'role': 'system', 'content': _get_ai_system_prompt()},
                    *history
                ]
            },
            timeout=15
        )
        if resp.status_code != 200:
            print(f'[LINE AI] OpenAI error {resp.status_code}: {resp.text[:200]}')
            return ''
 
        reply = resp.json()['choices'][0]['message']['content'].strip()
        history.append({'role': 'assistant', 'content': reply})
        _line_ai_sessions[uid] = history
        return reply
 
    except Exception as e:
        print(f'[LINE AI] Exception: {e}')
        return ''
 
 
 

def _handle_line_text(uid, rtok, text):
    lower = text.lower()
    lu = upsert_line_user(uid)

    # ── 預約對話流程攔截（最高優先）──
    if _handle_booking_flow(uid, rtok, text, lu):
        return

    # ── 說明 / 主選單 ──
    if lower in ('說明', 'help', '指令', '?', '？', '選單', 'menu'):
        reply_line(rtok, [flex_main_menu()])
        return

    # ── 查詢預約編號 ──
    if lower.startswith('查詢'):
        number = text[2:].strip().upper()
        if not number:
            reply_line(rtok, [flex_not_found(
                '請輸入預約編號',
                '範例：查詢 MR2026030100001')])
            return
        b = Booking.query.filter_by(booking_number=number).first()
        if not b:
            reply_line(rtok, [flex_not_found(
                f'找不到預約編號 {number}',
                '請確認編號是否正確，或前往網站查詢。')])
        else:
            reply_line(rtok, [flex_booking_confirm(b)])
        return

    # ── 我的預約 ──
    if lower in ('我的預約', '預約紀錄'):
        q_uid   = Booking.query.filter_by(line_user_id=uid)
        q_phone = (Booking.query.filter_by(customer_phone=lu.phone)
                   if lu and lu.phone else None)
        seen, bs = set(), []
        for b in (q_uid.order_by(Booking.created_at.desc()).limit(10).all()):
            if b.id not in seen:
                seen.add(b.id); bs.append(b)
        if q_phone:
            for b in q_phone.order_by(Booking.created_at.desc()).limit(10).all():
                if b.id not in seen:
                    seen.add(b.id); bs.append(b)
        bs = sorted(bs, key=lambda b: b.created_at or b.id, reverse=True)[:3]
        if not bs:
            hint = '前往網站預約，或在 LINE 輸入「預約」開始。'
            if not (lu and lu.phone):
                hint = '也可輸入「綁定 0912345678」連結網頁預約紀錄。'
            reply_line(rtok, [flex_not_found('目前沒有預約紀錄', hint)])
        else:
            reply_line(rtok, [flex_booking_confirm(b) for b in bs])
        return

    # ── 時段查詢 ──
    if lower.startswith('時段'):
        import re as _re
        raw_date = text[2:].strip()
        date_str = None
        m8 = _re.match(r'^(\d{4})[/-]?(\d{2})[/-]?(\d{2})$', raw_date)
        m4 = _re.match(r'^(\d{1,2})[/-](\d{1,2})$', raw_date)
        if m8:
            date_str = f'{m8.group(1)}-{m8.group(2)}-{m8.group(3)}'
        elif m4:
            from datetime import datetime as _dt
            year = _dt.now().year
            date_str = f'{year}-{int(m4.group(1)):02d}-{int(m4.group(2)):02d}'
        if not date_str:
            reply_line(rtok, [flex_not_found(
                '日期格式不正確',
                '請輸入：時段 2026-03-15  或  時段 3/15')])
            return
        rooms = Room.query.filter_by(is_active=True).all()
        rooms_data = []
        for room in rooms:
            slots = get_booked_slots(room.id, date_str)
            rooms_data.append({'name': room.name, 'slots': slots})
        reply_line(rtok, [flex_timeslot(date_str, rooms_data)])
        return

    # ── 取消特定預約 ──
    if lower.startswith('取消預約 '):
        number = text[5:].strip().upper()
        b = Booking.query.filter_by(booking_number=number).first()
        if not b:
            reply_line(rtok, [flex_not_found(
                f'找不到預約編號 {number}',
                '請確認編號是否正確')])
            return
        lu_member = Member.query.filter_by(line_user_id=uid).first()
        is_owner = (b.line_user_id == uid or
                    (lu and lu.phone and b.customer_phone == lu.phone) or
                    (lu_member and lu_member.email and b.customer_email == lu_member.email))
        if not is_owner:
            reply_line(rtok, [flex_not_found('無法取消此預約', '只能取消您自己的預約')])
            return
        if b.status == 'cancelled':
            reply_line(rtok, [flex_not_found('此預約已取消', '如有疑問請聯繫管理員')])
            return
        if b.status == 'completed':
            reply_line(rtok, [flex_not_found('已完成的預約無法取消', '如有疑問請聯繫管理員')])
            return
        from datetime import datetime as _dt, timezone as _tz2, timedelta as _td2
        try:
            booking_dt = _dt.strptime(f"{b.date} {b.start_time}", '%Y-%m-%d %H:%M')
            now_tw = _dt.now(_tz2.utc).replace(tzinfo=None) + _td2(hours=8)
            if (booking_dt - now_tw).total_seconds() < 7200:
                reply_line(rtok, [flex_not_found(
                    '距離使用時間不足 2 小時',
                    '請直接聯繫管理員處理')])
                return
        except Exception:
            reply_line(rtok, [flex_not_found('取消失敗', '無法解析預約時間，請聯繫管理員處理')])
            return
        b.status = 'cancelled'
        _restore_booking_benefits(b)
        db.session.commit()
        reply_line(rtok, [flex_booking_cancel(b)])
        try:
            for aid in admin_line_ids():
                push_line(aid, [flex_admin_notify(b)])
            if b.customer_email:
                room_name = b.room.name if b.room else '會議室'
                send_email(b.customer_email,
                           f'【預約取消】{room_name} – {b.date}',
                           _cancel_email_html(b))
            send_sms(b.customer_phone, _cancel_sms_body(b))
        except Exception as ne:
            print(f'[LINE 取消通知錯誤] {ne}')
        return

    # ── 綁定手機 / Email ──
    if lower.startswith('綁定'):
        identifier = text[2:].strip().replace('-', '').replace(' ', '')
        
        # 判斷是 Email 還是手機
        import re as _re
        is_email = bool(_re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', identifier))
        is_phone = identifier.isdigit() and len(identifier) >= 8

        if not is_email and not is_phone:
            reply_line(rtok, [flex_not_found(
                '格式不正確',
                '請輸入手機號碼或 Email\n例：綁定 0912345678\n例：綁定 your@email.com')])
            return

        # 查找對應會員
        if is_email:
            member = Member.query.filter_by(email=identifier.lower()).first()
        else:
            member = Member.query.filter_by(phone=identifier).first()

        if not member:
            reply_line(rtok, [flex_not_found(
                '找不到對應的會員帳號',
                '請確認您已在網站完成註冊，並輸入正確的手機號碼或 Email。')])
            return

        if member.is_verified_email is False and member.email:
            reply_line(rtok, [{'type': 'text', 'text':
                '此帳號尚未完成 Email 驗證，請先至信箱完成驗證後再綁定。'}])
            return

        if member.is_blocked:
            reply_line(rtok, [{'type': 'text', 'text':
                '此帳號已被停用，無法綁定。'}])
            return

        # 更新綁定
        member.line_user_id = uid
        if is_phone:
            lu.phone = identifier
            Booking.query.filter_by(customer_phone=identifier, line_user_id=None).update(
                {'line_user_id': uid})
        else:
            # Email 綁定：同步手機號到 LineUser（若會員有手機）
            if member.phone and not lu.phone:
                lu.phone = member.phone
            # 回補相關預約的 line_user_id
            Booking.query.filter_by(customer_email=identifier, line_user_id=None).update(
                {'line_user_id': uid})
        db.session.commit()

        display = member.phone or identifier
        reply_line(rtok, [flex_bind_success(display)])
        return

    # ════════════════════════════════════════════
    # ── 未識別指令：Q&A → 預約意圖偵測 → AI 聊天 ──
    # ════════════════════════════════════════════

    # 1. 比對後台設定的 Q&A 關鍵字（優先於 AI）
    try:
        qa_items = LineQA.query.filter_by(is_active=True).order_by(
            LineQA.sort_order, LineQA.id).all()
        for qa in qa_items:
            for kw in qa.keywords.split(','):
                kw = kw.strip()
                if kw and kw in text:
                    reply_line(rtok, [{'type': 'text', 'text': qa.reply}])
                    return
    except Exception as e:
        print(f'[Q&A match error] {e}')

    # 2. 用 AI 偵測是否有預約意圖
    if _detect_booking_intent(text):
        # 同樣需要會員驗證
        _member = None
        if lu and lu.phone:
            _member = Member.query.filter_by(phone=lu.phone).first()
        if not _member:
            _member = Member.query.filter_by(line_user_id=uid).first()
        if not _member:
            reply_line(rtok, [{
                'type': 'flex', 'altText': '請先完成會員註冊',
                'contents': {
                    'type': 'bubble', 'size': 'kilo',
                    'header': _header_box('需要先註冊會員', bg='#B8965A'),
                    'body': {
                        'type': 'box', 'layout': 'vertical',
                        'backgroundColor': _C['bg'], 'paddingAll': '16px', 'spacing': 'md',
                        'contents': [
                            {'type': 'text', 'text': _lc('line_not_member_msg'),
                             'size': 'sm', 'color': _C['ink'], 'wrap': True},
                            _divider(),
                            {'type': 'text', 'text': '已有帳號？',
                             'size': 'sm', 'weight': 'bold', 'color': _C['ink'], 'margin': 'sm'},
                            {'type': 'text',
                             'text': '請輸入以下指令綁定您的帳號：\n綁定 手機號碼\n範例：綁定 0912345678',
                             'size': 'xs', 'color': _C['ink60'], 'wrap': True},
                        ]
                    },
                    'footer': {
                        'type': 'box', 'layout': 'vertical',
                        'backgroundColor': _C['bg'], 'paddingAll': '12px', 'spacing': 'sm',
                        'contents': [
                            _btn('前往網站註冊 / 登入', 'uri', SITE_URL),
                            _btn('查看所有指令', 'message', '說明', bg='#2D2D2D'),
                        ]
                    }
                }
            }])
            return
        if _member.is_verified_email is False and _member.email:
            reply_line(rtok, [{'type': 'text', 'text':
                '您的帳號尚未完成 Email 驗證，請先至信箱點擊驗證連結，完成驗證後才能預約。'}])
            return
        if _member.is_blocked:
            reply_line(rtok, [{'type': 'text', 'text':
                '您的帳號已被停用，無法進行預約。如有疑問請聯繫管理員。'}])
            return
        rooms = Room.query.filter_by(is_active=True).all()
        if not rooms:
            reply_line(rtok, [flex_not_found('目前沒有可用的會議室', '請稍後再試')])
            return
        _clear_sess(lu)
        _save_sess(lu, {'step': 'select_room'})
        reply_line(rtok, [
            {'type': 'text', 'text': '好的，為您開始預約流程，請先選擇會議室'},
            flex_select_room(rooms)
        ])
        return

    # 3. 無預約意圖 → 走 AI 一般聊天
    ai_reply = _line_ai_reply(uid, text)
    if ai_reply:
        reply_line(rtok, [{'type': 'text', 'text': ai_reply}])
    else:
        reply_line(rtok, [flex_main_menu()])

# ─────────────────────────────────────────────
# Admin Login
# ─────────────────────────────────────────────

@app.route('/admin/api/login', methods=['POST'])
def admin_login():
    data  = request.get_json()
    uname = data.get('username', 'admin').strip()
    pw    = data.get('password', '').strip()
    ip    = get_client_ip()
    ua    = request.headers.get('User-Agent', '')[:300]

    def _log(success, note=''):
        try:
            country, city = ('', '')
            if success:
                country, city = get_ip_location(ip)
            from datetime import timezone, timedelta
            tw_now = datetime.now(timezone.utc) + timedelta(hours=8)
            tw_now = tw_now.replace(tzinfo=None)  # 存 naive datetime
            log = AdminLoginLog(username=uname, success=success,
                                ip_address=ip, country=country, city=city,
                                user_agent=ua, note=note,
                                login_at=tw_now)
            db.session.add(log)
            db.session.commit()
        except Exception as e:
            print(f'[login log error] {e}')

    _since = (datetime.now(timezone.utc) + timedelta(hours=8)).replace(tzinfo=None) - timedelta(minutes=15)
    _fails = AdminLoginLog.query.filter(
        AdminLoginLog.success.is_(False), AdminLoginLog.login_at >= _since,
        (AdminLoginLog.username == uname) | (AdminLoginLog.ip_address == ip)).count()
    if _fails >= 5:
        _log(False, '嘗試次數過多，暫時鎖定')
        return jsonify({'error': '登入失敗次數過多，請 15 分鐘後再試'}), 429

    user = AdminUser.query.filter_by(username=uname).first()
    if user and user.is_active and user.check_password(pw):
        session['admin_user_id'] = user.id
        session['admin_username'] = user.username
        session['admin_role'] = user.role
        _log(True)
        return jsonify({'success': True, 'user': user.to_dict()})

    _log(False, '密碼錯誤')
    return jsonify({'error': '帳號或密碼錯誤'}), 401


@app.route('/admin/api/logout', methods=['POST'])
def admin_api_logout():
    session.clear()
    return jsonify({'success': True})


@app.route('/admin/api/me', methods=['GET'])
def admin_me():
    err = check_admin()
    if err: return err
    u = get_current_admin()
    if u:
        return jsonify(u.to_dict())
    return jsonify({'username': 'admin', 'role': 'superadmin',
                    'permissions': list(ADMIN_ALL_PERMS)})


# ─────────────────────────────────────────────
# Admin — Rooms
# ─────────────────────────────────────────────

@app.route('/admin/api/floor-status')
def admin_floor_status():
    """樓層時段看板：每間會議室 08:00–22:00 共 28 格（每格 30 分鐘）的狀態。

    cells[i] = {state, booking_id, blocked_id}
      state: free / pending / confirmed / completed / blocked / closed
    """
    err = check_admin()
    if err: return err
    import json as _json
    date_str = request.args.get('date') or tw_now().strftime('%Y-%m-%d')
    def _m(t):
        h, mn = map(int, t.split(':')); return h * 60 + mn
    # 看板範圍：預設 08:00–22:00；時段制的時段更早或跨日時自動延伸（最多到隔日 02:00）
    GS, GE = 480, 1320
    try:
        for _b in get_block_config().get('blocks', []):
            _bs, _be = _seg_range(_b['start'], _b['end'])
            GS, GE = min(GS, _bs), max(GE, min(_be, 26 * 60))
    except Exception:
        pass
    GS -= GS % 30
    N = (GE - GS + 29) // 30
    def _idx(t):
        return (_m(t) - GS) // 30
    def _span(st, et):
        a, b = _seg_range(st, et)
        return range(max(0, (a - GS) // 30), min(N, -(-(b - GS) // 30)))
    rooms = Room.query.filter_by(is_active=True).order_by(Room.floor, Room.name).all()
    all_blocked = BlockedSlot.query.filter_by(date=date_str).all()
    result = []
    for r in rooms:
        bookings = Booking.query.filter_by(
            room_id=r.id, date=date_str).filter(
            Booking.status.in_(['pending', 'confirmed', 'completed'])).all()
        cells = [{'state': 'free', 'booking_id': None, 'blocked_id': None} for _ in range(N)]
        # 非服務時段（後台 time_config；沒設定代表全天開放）
        periods = _get_open_periods(r, date_str)
        if periods:
            for i in range(N):
                s = (GS + i * 30) % 1440
                if not any(_m(p['start']) <= s and s + 30 <= _m(p['end']) for p in periods):
                    cells[i]['state'] = 'closed'
        # 封鎖時段（room_id 為空 = 全館）
        blocked = [bl for bl in all_blocked if bl.room_id in (None, r.id)]
        for bl in blocked:
            for i in _span(bl.start_time, bl.end_time):
                cells[i].update(state='blocked', blocked_id=bl.id, booking_id=None)
        # 預約（展開多段時段，預約優先於封鎖顯示）
        bk_out = []
        for b in bookings:
            segs = []
            if b.segments:
                try: segs = _json.loads(b.segments)
                except Exception as _e: print(f'[floor_status segments] booking={b.id} err={_e}')
            if not segs:
                segs = [{'start': b.start_time, 'end': b.end_time}]
            for seg in segs:
                for i in _span(seg['start'], seg['end']):
                    cells[i].update(state=b.status, booking_id=b.id, blocked_id=None)
            bk_out.append({
                'id': b.id, 'number': b.booking_number, 'status': b.status,
                'name': b.customer_name, 'phone': b.customer_phone,
                'email': b.customer_email or '', 'department': b.department or '',
                'start': b.start_time, 'end': b.end_time, 'segments': segs,
                'attendees': b.attendees, 'purpose': b.purpose or '', 'note': b.note or '',
                'total_price': b.total_price or 0,
            })
        result.append({
            'id': r.id, 'name': r.name,
            'floor': r.floor or '未分層',
            'capacity': r.capacity,
            'capacity_label': (f'{r.capacity_min}~{r.capacity} 人' if r.capacity_min else f'{r.capacity} 人'),
            'room_type': r.room_type or '',
            'hourly_rate': r.hourly_rate or 0,
            'slots': [c['state'] != 'free' for c in cells],   # 舊欄位，保留相容
            'cells': cells,
            'bookings': bk_out,
            'blocked': [{'id': bl.id, 'start': bl.start_time, 'end': bl.end_time,
                         'reason': bl.reason or '', 'all_rooms': bl.room_id is None}
                        for bl in blocked],
        })
    return jsonify({'date': date_str, 'rooms': result, 'grid_start': GS, 'slot_count': N})


@app.route('/admin/api/bookings', methods=['POST'])
def admin_create_booking():
    """後台直接建立預約（電話／現場預約）。

    不套用前台限制（最低時數、提前預約、開放時段），但仍檢查與既有預約、
    清潔緩衝、封鎖時段的衝突。預設不通知客人，勾選 notify 才發送。"""
    err = check_admin()
    if err: return err
    import re as _re
    d = request.get_json() or {}
    room = Room.query.get(d.get('room_id'))
    if not room:
        return jsonify({'error': '找不到此會議室'}), 404
    date_s  = (d.get('date') or '').strip()
    start_t = (d.get('start_time') or '').strip()
    end_t   = (d.get('end_time') or '').strip()
    if not _re.match(r'^\d{4}-\d{2}-\d{2}$', date_s):
        return jsonify({'error': '日期格式錯誤'}), 400
    if not (_re.match(r'^\d{2}:\d{2}$', start_t) and _re.match(r'^\d{2}:\d{2}$', end_t)):
        return jsonify({'error': '時間格式錯誤'}), 400
    def _m(t):
        h, mn = map(int, t.split(':')); return h * 60 + mn
    if _m(end_t) <= _m(start_t):
        return jsonify({'error': '結束時間必須晚於開始時間'}), 400
    name  = (d.get('name') or '').strip()
    phone = (d.get('phone') or '').strip()
    if not name or not phone:
        return jsonify({'error': '請填寫姓名與電話'}), 400
    status = d.get('status') if d.get('status') in ('pending', 'confirmed') else 'confirmed'
    dur = (_m(end_t) - _m(start_t)) / 60
    original_price = max(0, int(dur * (room.hourly_rate or 0)))
    price = original_price
    if d.get('total_price') not in (None, ''):
        try: price = max(0, int(d['total_price']))
        except (TypeError, ValueError): return jsonify({'error': '金額格式錯誤'}), 400
    lu = LineUser.query.filter_by(phone=phone).first()
    with _get_booking_lock(room.id, date_s):
        if not check_availability(room.id, date_s, start_t, end_t):
            return jsonify({'error': '此時段與既有預約、清潔緩衝或封鎖時段衝突'}), 400
        b = Booking(
            booking_number=generate_booking_number(), room_id=room.id,
            customer_name=name, customer_phone=phone,
            customer_email=(d.get('email') or '').strip(),
            department=(d.get('department') or '').strip(),
            date=date_s, start_time=start_t, end_time=end_t, duration=dur,
            original_price=original_price, total_price=price,
            discount_amount=max(0, original_price - price),
            attendees=int(d.get('attendees') or 1),
            purpose=(d.get('purpose') or '').strip(),
            note=(d.get('note') or '').strip() or '後台建立',
            status=status,
            line_user_id=lu.line_user_id if lu else None,
        )
        db.session.add(b)
        db.session.commit()
    if status == 'confirmed':
        _award_booking_points(b)
    if d.get('notify'):
        try:
            if b.line_user_id:
                push_line(b.line_user_id, [flex_booking_confirm(b)])
            if b.customer_email:
                tag = '【預約待審核】' if b.status == 'pending' else '【預約確認】'
                send_email(b.customer_email, f'{tag}{room.name} – {b.date}', _booking_email_html(b))
            send_sms(b.customer_phone, _booking_sms_body(b))
        except Exception as ne:
            print(f'[admin_create_booking notify] {ne}')
    return jsonify({'success': True, 'booking': b.to_dict()}), 201


@app.route('/admin/api/rooms', methods=['GET'])
def admin_get_rooms():
    err = check_admin()
    if err: return err
    return jsonify([r.to_dict() for r in Room.query.order_by(Room.created_at.desc()).all()])

@app.route('/admin/api/rooms', methods=['POST'])
def admin_add_room():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    if not d.get('name') or not d.get('room_type'):
        return jsonify({'error': '請填寫會議室名稱與類型'}), 400
    _e = _validate_room(d)
    if _e: return jsonify({'error': _e}), 400
    amenities = d.get('amenities', [])
    if not isinstance(amenities, list):
        amenities = []
    try:
        r = Room(name=d['name'].strip(), room_type=d['room_type'].strip(),
                 capacity=int(d.get('capacity', 10)), capacity_min=int(d.get('capacity_min', 0)),
                 hourly_rate=int(d.get('hourly_rate', 500)),
                 min_hours=float(d.get('min_hours', 1.0)),
                 cleaning_buffer=int(d.get('cleaning_buffer', 0)),
                 advance_minutes=int(d.get('advance_minutes', 0)),
                 prevent_fragment=bool(d.get('prevent_fragment', False)),
                 block_prices=d.get('block_prices') or None,
                 block_config=d.get('block_config') or None,
                 allow_hourly=bool(d.get('allow_hourly', True)),
                 allow_block=bool(d.get('allow_block', LINE_BOOKING_MODE == 'block')),
                 description=d.get('description',''),
                 amenities=json.dumps(amenities, ensure_ascii=False),
                 floor=d.get('floor',''), photo_url=d.get('photo_url',''),
                 photos=(json.dumps([d['photo_url']]) if d.get('photo_url') else None),
                 is_active=d.get('is_active', True))
        db.session.add(r)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'新增失敗：{e}'}), 500
    return jsonify(r.to_dict()), 201

@app.route('/admin/api/rooms/<int:rid>', methods=['PUT'])
def admin_update_room(rid):
    err = check_admin()
    if err: return err
    room = Room.query.get_or_404(rid)
    d = request.get_json() or {}
    _e = _validate_room(d)
    if _e: return jsonify({'error': _e}), 400
    try:
        for f in ['name','room_type','capacity','capacity_min','hourly_rate','min_hours','cleaning_buffer',
                  'advance_minutes','prevent_fragment','block_prices','block_config','allow_hourly','allow_block','description','floor','is_active','sort_order','time_config']:
            if f in d:
                setattr(room, f, d[f])
        # 封面照片：同步進 photos 陣列並設為封面（前台以 photos 為準）
        if 'photo_url' in d:
            new_url = (d['photo_url'] or '').strip()
            if new_url:
                photos = room.get_photos()
                if new_url in photos:
                    room.cover_index = photos.index(new_url)
                elif len(photos) < 5:
                    photos.append(new_url)
                    room.cover_index = len(photos) - 1
                else:
                    photos[room.cover_index or 0] = new_url
                room.photos = json.dumps(photos, ensure_ascii=False)
                room.photo_url = room.get_cover()
            else:
                room.photo_url = ''
        if 'amenities' in d:
            amenities = d['amenities'] if isinstance(d['amenities'], list) else []
            room.amenities = json.dumps(amenities, ensure_ascii=False)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'更新失敗：{e}'}), 500
    return jsonify(room.to_dict())

@app.route('/admin/api/rooms/<int:rid>', methods=['DELETE'])
def admin_delete_room(rid):
    err = check_admin()
    if err: return err
    room = Room.query.get_or_404(rid)
    active_bookings = Booking.query.filter(Booking.room_id==rid, Booking.status.in_(['pending','confirmed'])).count()
    if active_bookings > 0:
        return jsonify({'success': False, 'error': f'此會議室有 {active_bookings} 筆待確認預約，請先取消或完成後再刪除。'}), 400
    db.session.delete(room)
    db.session.commit()
    return jsonify({'success': True})


# ─────────────────────────────────────────────
# Admin — Photo Upload
# ─────────────────────────────────────────────

@app.route('/admin/api/rooms/<int:rid>/photos', methods=['GET'])
def admin_get_room_photos(rid):
    err = check_admin(); 
    if err: return err
    r = Room.query.get_or_404(rid)
    return jsonify({'photos': r.get_photos(), 'cover_index': r.cover_index or 0})

@app.route('/admin/api/rooms/<int:rid>/photos', methods=['POST'])
def admin_add_room_photo(rid):
    """上傳照片並加入 room.photos（最多5張）"""
    err = check_admin()
    if err: return err
    r = Room.query.get_or_404(rid)
    if 'photo' not in request.files:
        return jsonify({'error': '未選擇檔案'}), 400
    f = request.files['photo']
    photos = r.get_photos()
    if len(photos) >= 5:
        return jsonify({'error': '最多只能上傳 5 張照片，請先刪除舊照片'}), 400
    url, uerr = store_upload(f)
    if not url:
        return jsonify({'error': uerr}), 400
    photos.append(url)
    r.photos = json.dumps(photos, ensure_ascii=False)
    r.photo_url = r.get_cover()
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'儲存失敗：{e}'}), 500
    return jsonify({'success': True, 'photos': photos, 'cover_index': r.cover_index or 0})

@app.route('/admin/api/rooms/<int:rid>/photos/<int:idx>', methods=['DELETE'])
def admin_delete_room_photo(rid, idx):
    """刪除指定索引的照片"""
    err = check_admin()
    if err: return err
    r = Room.query.get_or_404(rid)
    photos = r.get_photos()
    if idx < 0 or idx >= len(photos):
        return jsonify({'error': '無效的照片索引'}), 400
    photos.pop(idx)
    cover = r.cover_index or 0
    if cover >= len(photos):
        cover = 0
    r.photos = json.dumps(photos, ensure_ascii=False)
    r.cover_index = cover
    r.photo_url = photos[cover] if photos else ''
    db.session.commit()
    return jsonify({'success': True, 'photos': photos, 'cover_index': cover})

@app.route('/admin/api/rooms/<int:rid>/photos/cover', methods=['PUT'])
def admin_set_cover_photo(rid):
    """設定主封面（傳 index）"""
    err = check_admin()
    if err: return err
    r = Room.query.get_or_404(rid)
    data = request.get_json()
    idx = data.get('index', 0)
    photos = r.get_photos()
    if idx < 0 or idx >= len(photos):
        return jsonify({'error': '無效的索引'}), 400
    r.cover_index = idx
    r.photo_url = photos[idx]
    db.session.commit()
    return jsonify({'success': True, 'cover_index': idx})

@app.route('/admin/api/rooms/<int:rid>/photos/reorder', methods=['PUT'])
def admin_reorder_photos(rid):
    """重新排列照片順序（傳入新的 URL 陣列）"""
    err = check_admin()
    if err: return err
    r = Room.query.get_or_404(rid)
    data = request.get_json()
    new_order = data.get('order', [])
    photos = r.get_photos()
    if len(new_order) != len(photos):
        return jsonify({'error': '照片數量不符'}), 400
    old_cover_url = photos[r.cover_index or 0] if photos else ''
    r.photos = json.dumps(new_order, ensure_ascii=False)
    if old_cover_url and old_cover_url in new_order:
        r.cover_index = new_order.index(old_cover_url)
    else:
        r.cover_index = 0
    r.photo_url = new_order[r.cover_index] if new_order else ''
    db.session.commit()
    return jsonify({'success': True, 'photos': new_order, 'cover_index': r.cover_index})
@app.route('/admin/api/site-logo', methods=['POST'])
def admin_upload_logo():
    """上傳 Logo 圖片，儲存至 SiteContent"""
    err = check_admin()
    if err: return err
    if 'photo' not in request.files:
        return jsonify({'error': '未選擇檔案'}), 400
    url, uerr = store_upload(request.files['photo'], 'logo_')
    if not url:
        return jsonify({'error': uerr}), 400
    SiteContent.query.filter_by(key='logo_url').delete()
    db.session.add(SiteContent(key='logo_url', value=url))
    db.session.commit()
    return jsonify({'success': True, 'logo_url': url})

@app.route('/admin/api/upload-photo', methods=['POST'])
def upload_photo():
    err = check_admin()
    if err: return err
    if 'photo' not in request.files:
        return jsonify({'error': '未選擇檔案'}), 400
    photo_url, uerr = store_upload(request.files['photo'])
    if not photo_url:
        return jsonify({'error': uerr}), 400
    return jsonify({'success': True, 'photo_url': photo_url})


def _upload_to_cloudinary(file_storage, to_jpg=False) -> str:
    """上傳檔案至 Cloudinary，回傳安全 URL；失敗回傳空字串"""
    import hashlib as _hashlib, time as _time
    timestamp = str(int(_time.time()))
    folder    = CLOUDINARY_FOLDER
    # 簽章：參數依字母排序後串接 API secret
    params_to_sign = f'folder={folder}' + ('&format=jpg' if to_jpg else '') + f'&timestamp={timestamp}'
    sig = _hashlib.sha1(
        (params_to_sign + CLOUDINARY_API_SECRET).encode()
    ).hexdigest()

    upload_url = f'https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/image/upload'
    try:
        # 確保 stream 從頭讀
        if hasattr(file_storage, 'stream') and hasattr(file_storage.stream, 'seek'):
            file_storage.stream.seek(0)
        _data = {
            'api_key':   CLOUDINARY_API_KEY,
            'timestamp': timestamp,
            'folder':    folder,
            'signature': sig,
        }
        if to_jpg:
            _data['format'] = 'jpg'
        resp = http_requests.post(upload_url, data=_data, files={'file': (file_storage.filename or 'upload', file_storage.stream,
                           file_storage.mimetype or 'image/jpeg')},
        timeout=30)
        data = resp.json()
        if 'secure_url' in data:
            return data['secure_url']
        print(f'[Cloudinary] 上傳失敗 HTTP {resp.status_code}: {data}')
        return ''
    except Exception as e:
        print(f'[Cloudinary error] {e}')
        return ''


# ─────────────────────────────────────────────
# Admin — Bookings
# ─────────────────────────────────────────────

@app.route('/admin/api/bookings', methods=['GET'])
def admin_get_bookings():
    err = check_admin()
    if err: return err
    q = Booking.query
    # 單日篩選（舊）
    if v := request.args.get('date'):      q = q.filter_by(date=v)
    # 日期範圍篩選
    if v := request.args.get('date_from'): q = q.filter(Booking.date >= v)
    if v := request.args.get('date_to'):   q = q.filter(Booking.date <= v)
    # 時間範圍篩選（依 start_time 欄位）
    if v := request.args.get('time_from'): q = q.filter(Booking.start_time >= v)
    if v := request.args.get('time_to'):   q = q.filter(Booking.start_time <= v)
    if v := request.args.get('status'):    q = q.filter_by(status=v)
    if v := request.args.get('room_id'):   q = q.filter_by(room_id=int(v))
    if v := request.args.get('q'):
        kw = f'%{v}%'
        q = q.filter(db.or_(Booking.customer_name.ilike(kw), Booking.customer_phone.ilike(kw), Booking.customer_email.ilike(kw), Booking.booking_number.ilike(kw)))
    return jsonify([b.to_dict() for b in q.order_by(Booking.created_at.desc()).all()])

@app.route('/admin/api/bookings/<int:bid>/cancel', methods=['POST'])
def admin_cancel_booking(bid):
    err = check_admin()
    if err: return err
    b = Booking.query.get_or_404(bid)
    if b.status == 'cancelled':
        return jsonify({'error': '此預約已經是取消狀態'}), 400
    if b.status == 'completed':
        return jsonify({'error': '已完成的預約無法取消'}), 400
    if b.status == 'no_show':
        return jsonify({'error': '此預約已標記未到，請先「取消未到」再操作'}), 400
    b.status = 'cancelled'
    _restore_booking_benefits(b)
    db.session.commit()
    if b.line_user_id:
        push_line(b.line_user_id, [flex_booking_cancel(b)])
    # Email 取消通知
    if b.customer_email:
        send_email(
            b.customer_email,
            f'【預約取消】{b.room.name if b.room else ""} – {b.date}',
            _cancel_email_html(b)
        )
    # SMS 取消通知
    send_sms(b.customer_phone, _cancel_sms_body(b))
    return jsonify({'success': True})

@app.route('/admin/api/bookings/<int:bid>/complete', methods=['POST'])
def admin_complete_booking(bid):
    err = check_admin()
    if err: return err
    b = Booking.query.get_or_404(bid)
    if b.status == 'completed':
        return jsonify({'error': '此預約已經是完成狀態'}), 400
    if b.status in ('cancelled', 'no_show'):
        return jsonify({'error': '已取消或未到的預約無法標記為完成'}), 400
    b.status = 'completed'
    db.session.commit()
    # 點數累積（若確認階段已發放則不重複）
    _award_booking_points(b)
    return jsonify({'success': True})


@app.route('/admin/api/bookings/<int:bid>/confirm', methods=['POST'])
def admin_confirm_booking(bid):
    err = check_admin()
    if err: return err
    b = Booking.query.get_or_404(bid)
    if b.status != 'pending':
        return jsonify({'error': '只有待審核的預約可以確認'}), 400
    b.status = 'confirmed'
    db.session.commit()
    # 點數累積：依後台比率 × 會員等級倍率計算（同單不重複發放）
    _award_booking_points(b)
    # 發送確認通知
    try:
        if b.line_user_id:
            push_line(b.line_user_id, [flex_booking_confirm(b)])
        if b.customer_email:
            room_name = b.room.name if b.room else '會議室'
            send_email(b.customer_email,
                       f'【預約確認】{room_name} – {b.date}',
                       _booking_email_html(b))
        send_sms(b.customer_phone, _booking_sms_body(b))
    except Exception as e:
        print(f'[admin confirm notify error] {e}')
    return jsonify({'success': True})


# ─────────────────────────────────────────────
# Admin — LINE Users
# ─────────────────────────────────────────────

@app.route('/admin/api/line-users', methods=['GET'])
def admin_get_line_users():
    err = check_admin()
    if err: return err
    return jsonify([u.to_dict() for u in
                    LineUser.query.order_by(LineUser.created_at.desc()).all()])

@app.route('/admin/api/line-users/<uid>/admin', methods=['POST'])
def admin_toggle_line_admin(uid):
    err = check_admin()
    if err: return err
    lu = LineUser.query.filter_by(line_user_id=uid).first_or_404()
    lu.is_admin = not lu.is_admin
    db.session.commit()
    return jsonify(lu.to_dict())

@app.route('/admin/api/line-users', methods=['POST'])
def admin_create_line_user():
    """手動新增 LINE 用戶（需提供 LINE userId，例：U 開頭 33 碼）"""
    err = check_admin()
    if err: return err
    import re as _re
    d = request.get_json() or {}
    uid = (d.get('line_user_id') or '').strip()
    if not _re.match(r'^U[0-9a-f]{32}$', uid):
        return jsonify({'error': 'LINE userId 格式不正確（U 開頭，共 33 碼）'}), 400
    if LineUser.query.filter_by(line_user_id=uid).first():
        return jsonify({'error': '此 LINE 用戶已存在'}), 400
    ph = (d.get('phone') or '').strip().replace('-', '').replace(' ', '') or None
    if ph and (not ph.isdigit() or len(ph) < 8):
        return jsonify({'error': '手機號碼格式不正確'}), 400
    lu = LineUser(line_user_id=uid, display_name=(d.get('display_name') or '').strip()[:100], phone=ph)
    db.session.add(lu)
    db.session.commit()
    return jsonify({'success': True, 'user': lu.to_dict()}), 201


@app.route('/admin/api/line-users/<uid>', methods=['PATCH'])
def admin_update_line_user(uid):
    """編輯 LINE 用戶（顯示名稱、綁定手機）"""
    err = check_admin()
    if err: return err
    lu = LineUser.query.filter_by(line_user_id=uid).first_or_404()
    d = request.get_json() or {}
    if 'display_name' in d:
        lu.display_name = (d.get('display_name') or '').strip()[:100]
    if 'phone' in d:
        ph = (d.get('phone') or '').strip().replace('-', '').replace(' ', '')
        if ph and (not ph.isdigit() or len(ph) < 8):
            return jsonify({'error': '手機號碼格式不正確'}), 400
        lu.phone = ph or None
    db.session.commit()
    return jsonify({'success': True, 'user': lu.to_dict()})


@app.route('/admin/api/line-users/<uid>', methods=['DELETE'])
def admin_delete_line_user(uid):
    err = check_admin()
    if err: return err
    lu = LineUser.query.filter_by(line_user_id=uid).first_or_404()
    db.session.delete(lu)
    db.session.commit()
    return jsonify({'success': True})
 
@app.route('/admin/api/line-broadcast', methods=['POST'])
def admin_broadcast():
    """廣播文字訊息給所有（或僅管理員）LINE 使用者"""
    err = check_admin()
    if err: return err
    d       = request.get_json()
    msg     = d.get('message', '').strip()
    admonly = d.get('admins_only', False)
    if not msg:
        return jsonify({'error': '訊息不能為空'}), 400
    q = LineUser.query
    if admonly:
        q = q.filter_by(is_admin=True)
    users = q.all()
    for u in users:
        push_line(u.line_user_id, [{'type': 'text', 'text': msg}])
    return jsonify({'success': True, 'sent': len(users)})


# ─────────────────────────────────────────────
# Admin — Site Content
# ─────────────────────────────────────────────

@app.route('/admin/api/site-content', methods=['GET'])
def admin_get_site_content():
    err = check_admin()
    if err: return err
    data = {i.key: i.value for i in SiteContent.query.all()}
    _DEFAULT_FF = '[{"id": "name", "label": "聯絡人姓名", "type": "text", "placeholder": "請輸入姓名", "required": true, "system": true, "full": false}, {"id": "phone", "label": "手機號碼", "type": "tel", "placeholder": "0912345678", "required": true, "system": true, "full": false}, {"id": "email", "label": "Email", "type": "email", "placeholder": "your@email.com", "required": true, "system": true, "full": false, "hint": "必填，接收確認信"}, {"id": "department", "label": "部門／公司", "type": "text", "placeholder": "例：行銷部", "required": false, "system": true, "full": false}, {"id": "attendees", "label": "預計出席人數", "type": "select", "options": "1,2,3,4,5,6,8,10,15,20,30,50", "required": false, "system": true, "full": false}, {"id": "purpose", "label": "會議類型", "type": "select", "options": "部門會議,客戶洽談,員工培訓,產品發表,視訊會議,腦力激盪,其他", "required": false, "system": true, "full": false}, {"id": "note", "label": "備註", "type": "textarea", "placeholder": "特殊需求或注意事項...", "required": false, "system": true, "full": true}]'
    try:
        if not __import__('json').loads(data.get('form_fields') or '[]'):
            data['form_fields'] = _DEFAULT_FF
    except Exception:
        data['form_fields'] = _DEFAULT_FF
    data['member_modules'] = __import__('json').dumps(member_module_modes())
    if not admin_has_perm('payment'):
        data.pop('payment_config', None)   # 內含金流金鑰
    return jsonify(data)

@app.route('/admin/api/site-content', methods=['POST'])
def admin_update_site_content():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    if not isinstance(d, dict):
        return jsonify({'error': '資料格式錯誤'}), 400
    if d.get('reg_show_email') == '0' and d.get('reg_show_phone') == '0':
        return jsonify({'error': '會員註冊欄位：Email 與手機號碼至少要開啟一個，否則客人無法註冊'}), 400
    if 'block_config' in d:
        _e = _validate_block_config(d['block_config'])
        if _e: return jsonify({'error': _e}), 400
    if 'member_modules' in d:
        try:
            if not isinstance(json.loads(d['member_modules']), dict): raise ValueError
        except Exception:
            return jsonify({'error': '會員專區設定格式錯誤'}), 400
    for k, v in d.items():
        SiteContent.set(k, v)
    return jsonify({'success': True})


# ─────────────────────────────────────────────
# Admin — Stats
# ─────────────────────────────────────────────

@app.route('/admin/api/storage-status', methods=['GET'])
def admin_storage_status():
    err = check_admin()
    if err: return err
    return jsonify({
        'use_cloudinary': USE_CLOUDINARY,
        'cloud_name': CLOUDINARY_CLOUD_NAME if USE_CLOUDINARY else '',
    })


@app.route('/admin/api/stats', methods=['GET'])
def admin_get_stats():
    err = check_admin()
    if err: return err
    from datetime import timezone, timedelta as _td
    tw_now   = datetime.now(timezone.utc) + _td(hours=8)
    tw_today = tw_now.strftime('%Y-%m-%d')
    tw_time   = tw_now.strftime('%H:%M:%S')
    date_from = request.args.get('date_from', '')
    date_to   = request.args.get('date_to',   '')
    time_from = request.args.get('time_from', '')
    time_to   = request.args.get('time_to',   '')

    def apply_range(q):
        if date_from: q = q.filter(Booking.date >= date_from)
        if date_to:   q = q.filter(Booking.date <= date_to)
        if time_from: q = q.filter(Booking.start_time >= time_from)
        if time_to:   q = q.filter(Booking.start_time <= time_to)
        return q

    pending_base   = apply_range(Booking.query.filter_by(status='pending'))
    confirmed_base = apply_range(Booking.query.filter_by(status='confirmed'))
    cancelled_base = apply_range(Booking.query.filter_by(status='cancelled'))
    completed_base = apply_range(Booking.query.filter_by(status='completed'))
    revenue_base   = apply_range(db.session.query(func.sum(Booking.total_price))
                        .filter(Booking.status.in_(['pending', 'confirmed'])))

    return jsonify({
        'total_bookings': pending_base.count() + confirmed_base.count(),
        'today_bookings': Booking.query.filter(
            Booking.date == tw_today,
            Booking.status.in_(['pending', 'confirmed'])).count(),
        'total_rooms':    Room.query.filter_by(is_active=True).count(),
        'total_revenue':  revenue_base.scalar() or 0,
        'pending':     pending_base.count(),
        'confirmed':   confirmed_base.count(),
        'cancelled':   cancelled_base.count(),
        'completed':   completed_base.count(),
        'line_users':  LineUser.query.count(),
        'tw_today':    tw_today,
        'tw_time':     tw_time,
    })


# ─────────────────────────────────────────────
# Seed
# ─────────────────────────────────────────────

DEFAULT_CONTENT = {
    'site_title':       '會議室預約系統',
    'site_subtitle':    '企業空間 · 即時預約',
    'site_description': '提供多種類型會議室，彈性時段預約，滿足各種商務需求。',
    'hero_badge':       '專業會議空間',
    'service_hours':    '週一至週五 08:00 – 22:00 ／ 週六 09:00 – 18:00',
    'contact_phone':    '02-1234-5678',
    'contact_email':    'booking@example.com',
    'site_url':         'https://seat-booking-rlf2.onrender.com',
    'notice_1': '請提前 15 分鐘辦理入場手續',
    'notice_2': '取消或更改請提前 2 小時通知',
    'notice_3': '禁止攜帶食物進入精緻會議室',
    'notice_4': '使用後請恢復設備原始設定',
    'notice_5': '逾時使用將依時薪計費',
    'footer_text': '© 2026 會議室預約系統 · 版權所有',
}

ROOM_SEED = [
    {'name':'創意腦力激盪室','room_type':'腦力激盪','capacity':8,'hourly_rate':600,
     'description':'開放式空間設計，配備白板牆面，激發創意思維。',
     'amenities':['白板牆','磁性貼紙','活動式座椅','投影機','WiFi','充電站'],'floor':'3F'},
    {'name':'精緻洽談室 A','room_type':'洽談室','capacity':4,'hourly_rate':400,
     'description':'私密安靜的小型洽談空間，皮革座椅搭配木質桌面。',
     'amenities':['螢幕共享','視訊攝影機','噪音隔絕','WiFi','白板','咖啡機'],'floor':'2F'},
    {'name':'大型簡報廳','room_type':'簡報廳','capacity':50,'hourly_rate':2000,
     'description':'專業簡報空間，配備劇院式座椅、雙螢幕投影、麥克風系統。',
     'amenities':['雙投影幕','麥克風系統','劇院座椅','燈光控制','錄影設備','舞台'],'floor':'2F'},
    {'name':'視訊會議中心','room_type':'視訊會議','capacity':12,'hourly_rate':1000,
     'description':'4K 攝影機搭配環繞音響，遠端與現場皆有絕佳體驗。',
     'amenities':['4K 攝影機','環繞音響','自動追蹤','雙顯示器','噪音抑制麥克風','WiFi 6'],'floor':'3F'},
    {'name':'主管行政套房','room_type':'行政套房','capacity':6,'hourly_rate':1500,
     'description':'頂層行政會議室，俯瞰城市景觀，適合董事會議、VIP 接待。',
     'amenities':['城市景觀','高端家具','私人衛浴','秘書服務','餐飲服務','私人停車'],'floor':'3F'},
    {'name':'多功能培訓教室','room_type':'培訓教室','capacity':30,'hourly_rate':1200,
     'description':'彈性空間配置，適合員工培訓、研討會、工作坊。',
     'amenities':['電子白板','個人顯示器','彈性座位','錄音設備','茶水站','停車場'],'floor':'2F'},
]


def seed():
    for k, v in DEFAULT_CONTENT.items():
        if not SiteContent.query.filter_by(key=k).first():
            db.session.add(SiteContent(key=k, value=v))
    if Room.query.count() == 0:
        for r in ROOM_SEED:
            db.session.add(Room(
                name=r['name'], room_type=r['room_type'],
                capacity=r['capacity'], hourly_rate=r['hourly_rate'],
                description=r['description'],
                amenities=json.dumps(r['amenities'], ensure_ascii=False),
                floor=r['floor'], is_active=True
            ))
    # 更新現有房間樓層（確保舊資料也套用正確樓層）
    floor_updates = {
        '多功能培訓教室': '2F',
        '精緻洽談室 A':   '2F',
        '大型簡報廳':     '2F',
        '視訊會議中心':   '3F',
        '行政套房':       '3F',
        '主管行政套房':   '3F',
        '創意腦力激盪室': '3F',
    }
    for name, floor in floor_updates.items():
        Room.query.filter_by(name=name).update({'floor': floor})
    # 兜底：把所有不是 2F/3F 的房間都改成 3F
    from sqlalchemy import not_, or_
    Room.query.filter(
        ~Room.floor.in_(['2F', '3F'])
    ).update({'floor': '3F'}, synchronize_session=False)
    # ── 範例優惠券 ──
    if Coupon.query.count() == 0:
        _today = tw_now().strftime('%Y-%m-%d')
        _yr = tw_now().year
        _sample_coupons = [
            {'code': 'WELCOME100', 'name': '新會員入會禮 NT$100',
             'description': '完成會員註冊即可使用，折抵首次預約空間費用 NT$100。',
             'discount_type': 'fixed', 'discount_value': 100.0, 'min_spend': 500.0,
             'max_uses': 0, 'start_date': _today, 'end_date': f'{_yr}-12-31', 'is_active': True},
            {'code': 'MEMBER9', 'name': '會員9折優惠券',
             'description': '預約任意空間享 9 折折扣，限當月使用。',
             'discount_type': 'percent', 'discount_value': 10.0, 'min_spend': 1000.0,
             'max_uses': 200, 'start_date': _today, 'end_date': f'{_yr}-12-31', 'is_active': True},
            {'code': 'VIP200', 'name': '貴賓專屬折抵 NT$200',
             'description': '會員專屬優惠，單筆消費滿 NT$2,000 可折抵 NT$200。',
             'discount_type': 'fixed', 'discount_value': 200.0, 'min_spend': 2000.0,
             'max_uses': 100, 'start_date': _today, 'end_date': f'{_yr}-12-31', 'is_active': True},
            {'code': 'SUMMER150', 'name': '夏季活動 NT$150 折扣',
             'description': '夏季限定活動優惠，單筆滿 NT$800 折抵 NT$150。',
             'discount_type': 'fixed', 'discount_value': 150.0, 'min_spend': 800.0,
             'max_uses': 50, 'start_date': _today, 'end_date': f'{_yr}-08-31', 'is_active': True},
        ]
        for sc in _sample_coupons:
            db.session.add(Coupon(**sc))
    # ── 兌換商品範例資料 ──
    _rdm_images = {
        '空間折扣券 NT$100':   'https://images.unsplash.com/photo-1497366216548-37526070297c?w=600&q=80',
        '空間折扣券 NT$200':   'https://images.unsplash.com/photo-1497366811353-6870744d04b2?w=600&q=80',
        '飲料兌換券':          'https://images.unsplash.com/photo-1544145945-f90425340c7e?w=600&q=80',
        '咖啡組合禮盒':        'https://images.unsplash.com/photo-1447933601403-0c6688de566e?w=600&q=80',
        '停車優惠券（3小時）': 'https://images.unsplash.com/photo-1573348722427-f1d6819fdf98?w=600&q=80',
        '會員等級升等禮券':    'https://images.unsplash.com/photo-1601597111158-2fceff292cdc?w=600&q=80',
    }
    if RedemptionItem.query.count() == 0:
        _sample_items = [
            {'name': '空間折扣券 NT$100', 'category': '空間優惠', 'description': '預約空間時可折抵 NT$100，每次預約限用一張。', 'points_cost': 500, 'stock': -1, 'sort_order': 1, 'image_url': _rdm_images['空間折扣券 NT$100']},
            {'name': '空間折扣券 NT$200', 'category': '空間優惠', 'description': '預約空間時可折抵 NT$200，每次預約限用一張。', 'points_cost': 900, 'stock': -1, 'sort_order': 2, 'image_url': _rdm_images['空間折扣券 NT$200']},
            {'name': '飲料兌換券', 'category': '餐飲好禮', 'description': '可至合作餐廳兌換精選飲料一杯（熱/冷自選）。', 'points_cost': 300, 'stock': 50, 'sort_order': 3, 'image_url': _rdm_images['飲料兌換券']},
            {'name': '咖啡組合禮盒', 'category': '餐飲好禮', 'description': '精選單品咖啡豆 100g + 手沖濾杯組，適合居家或辦公使用。', 'points_cost': 1200, 'stock': 20, 'sort_order': 4, 'image_url': _rdm_images['咖啡組合禮盒']},
            {'name': '停車優惠券（3小時）', 'category': '交通優惠', 'description': '本大樓停車場使用，可折抵 3 小時停車費。', 'points_cost': 200, 'stock': 100, 'sort_order': 5, 'image_url': _rdm_images['停車優惠券（3小時）']},
            {'name': '會員等級升等禮券', 'category': '會員專屬', 'description': '憑此券可申請一次會員等級快速升等評估，由客服人員協助辦理。', 'points_cost': 2000, 'stock': 10, 'sort_order': 6, 'image_url': _rdm_images['會員等級升等禮券']},
        ]
        for item in _sample_items:
            db.session.add(RedemptionItem(**item))
    else:
        # 補上現有資料庫中 image_url 為空的商品圖片
        for _ri in RedemptionItem.query.filter(
                (RedemptionItem.image_url == None) | (RedemptionItem.image_url == '')).all():
            if _ri.name in _rdm_images:
                _ri.image_url = _rdm_images[_ri.name]
    db.session.commit()
    print('資料庫初始化完成')


import features  # noqa: E402  新功能模組（需在建立資料表前載入）

with app.app_context():
    db.create_all()
    # ── 欄位遷移：補上舊資料庫缺少的欄位 ──
    try:
        with db.engine.connect() as conn:
            existing = db.engine.dialect.get_columns(conn, 'line_users')
            col_names = [c['name'] for c in existing]
            if 'booking_session' not in col_names:
                conn.execute(db.text(
                    'ALTER TABLE line_users ADD COLUMN booking_session TEXT'))
                conn.commit()
                print('[migrate] 新增 line_users.booking_session 欄位')
            # bookings.segments
            bk_cols = [c['name'] for c in db.engine.dialect.get_columns(conn, 'bookings')]
            if 'segments' not in bk_cols:
                conn.execute(db.text('ALTER TABLE bookings ADD COLUMN segments TEXT'))
                conn.commit()
                print('[migrate] 新增 bookings.segments 欄位')
            # rooms.photos / cover_index
            rm_cols = [c['name'] for c in db.engine.dialect.get_columns(conn, 'rooms')]
            if 'photos' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN photos TEXT'))
                conn.commit()
                print('[migrate] 新增 rooms.photos 欄位')
            if 'cover_index' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN cover_index INTEGER DEFAULT 0'))
                conn.commit()
                print('[migrate] 新增 rooms.cover_index 欄位')
            # blocked_slots table
            inspector = db.inspect(db.engine)
            existing_tables = inspector.get_table_names()
            if 'blocked_slots' not in existing_tables:
                db.create_all()
                print('[migrate] 新增 blocked_slots table')
            # admin_users.password_plain
            au_cols = [c[1] for c in conn.execute(db.text("PRAGMA table_info(admin_users)")).fetchall()] if 'sqlite' in str(db.engine.url) else [r[0] for r in conn.execute(db.text("SELECT column_name FROM information_schema.columns WHERE table_name='admin_users'")).fetchall()]
            if 'password_plain' not in au_cols:
                try:
                    conn.execute(db.text('ALTER TABLE admin_users ADD COLUMN password_plain VARCHAR(128) DEFAULT \'\''))
                    conn.commit()
                    print('[migrate] 新增 admin_users.password_plain 欄位')
                except Exception as me:
                    print(f'[migrate] password_plain 已存在或錯誤: {me}')

            if 'capacity_min' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN capacity_min INTEGER DEFAULT 0'))
                conn.commit()
                print('[migrate] 新增 rooms.capacity_min 欄位')
            if 'min_hours' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN min_hours FLOAT DEFAULT 1.0'))
                conn.commit()
                print('[migrate] 新增 rooms.min_hours 欄位')
            if 'sort_order' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN sort_order INTEGER DEFAULT 0'))
                conn.commit()
                print('[migrate] 新增 rooms.sort_order 欄位')
            if 'time_config' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN time_config TEXT'))
                conn.commit()
                print('[migrate] 新增 rooms.time_config 欄位')
            if 'cleaning_buffer' not in rm_cols:
                conn.execute(db.text('ALTER TABLE rooms ADD COLUMN cleaning_buffer INTEGER DEFAULT 0'))
                conn.commit()
                print('[migrate] 新增 rooms.cleaning_buffer 欄位')            
            if 'line_qa' not in existing_tables:
                db.create_all()
                print('[migrate] 新增 line_qa table')
            if 'members' not in existing_tables:
                db.create_all()
                print('[migrate] 新增 members table')
            # members 欄位補齊
            mb_cols_query = "PRAGMA table_info(members)" if 'sqlite' in str(db.engine.url) else "SELECT column_name FROM information_schema.columns WHERE table_name='members'"
            mb_cols = [r[1] for r in conn.execute(db.text(mb_cols_query)).fetchall()] if 'sqlite' in str(db.engine.url) else [r[0] for r in conn.execute(db.text(mb_cols_query)).fetchall()]
            if 'email_token_expires' not in mb_cols:
                _ts_type = 'DATETIME' if 'sqlite' in str(db.engine.url) else 'TIMESTAMP'
                conn.execute(db.text(f'ALTER TABLE members ADD COLUMN email_token_expires {_ts_type}'))
                conn.commit()
                print('[migrate] 新增 members.email_token_expires 欄位')
            if 'phone_verify_attempts' not in mb_cols:
                conn.execute(db.text('ALTER TABLE members ADD COLUMN phone_verify_attempts INTEGER DEFAULT 0'))
                conn.commit()
                print('[migrate] 新增 members.phone_verify_attempts 欄位')
            if 'chat_sessions' not in existing_tables:
                db.create_all()
                print('[migrate] 新增 chat_sessions / chat_messages tables')
    except Exception as e:
        print(f'[migrate] 欄位檢查略過：{e}')
    try:
        db.create_all()
        print('[migrate] db.create_all() done')
    except Exception as e:
        print(f'[migrate] create_all error: {e}')
    # ── members 欄位補齊（獨立執行，確保 PostgreSQL 也能補上）──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        _ts    = 'TIMESTAMP' if _is_pg else 'DATETIME'
        _mb_q  = ("SELECT column_name FROM information_schema.columns WHERE table_name='members'"
                  if _is_pg else "PRAGMA table_info(members)")
        with db.engine.connect() as _conn:
            if _is_pg:
                _mb_cols = [r[0] for r in _conn.execute(db.text(_mb_q)).fetchall()]
            else:
                _mb_cols = [r[1] for r in _conn.execute(db.text(_mb_q)).fetchall()]
            _member_cols = {
                'email_token_expires':    f'ALTER TABLE members ADD COLUMN email_token_expires {_ts}',
                'phone_verify_attempts':  'ALTER TABLE members ADD COLUMN phone_verify_attempts INTEGER DEFAULT 0',
                'phone_code_expires':     f'ALTER TABLE members ADD COLUMN phone_code_expires {_ts}',
                'reset_token_expires':    f'ALTER TABLE members ADD COLUMN reset_token_expires {_ts}',
                'line_user_id':           'ALTER TABLE members ADD COLUMN line_user_id VARCHAR(100)',
                'last_login':             f'ALTER TABLE members ADD COLUMN last_login {_ts}',
                'is_verified_phone':      'ALTER TABLE members ADD COLUMN is_verified_phone BOOLEAN DEFAULT FALSE',
                'block_reason':           "ALTER TABLE members ADD COLUMN block_reason VARCHAR(200) DEFAULT ''",
                'points':                 'ALTER TABLE members ADD COLUMN points INTEGER DEFAULT 0',
                'carrier_code':           "ALTER TABLE members ADD COLUMN carrier_code VARCHAR(20) DEFAULT ''",
                'birthday':               "ALTER TABLE members ADD COLUMN birthday VARCHAR(20) DEFAULT ''",
                'gender':                 "ALTER TABLE members ADD COLUMN gender VARCHAR(10) DEFAULT ''",
                'id_number':              "ALTER TABLE members ADD COLUMN id_number VARCHAR(30) DEFAULT ''",
                'home_phone':             "ALTER TABLE members ADD COLUMN home_phone VARCHAR(30) DEFAULT ''",
                'residence':              "ALTER TABLE members ADD COLUMN residence VARCHAR(20) DEFAULT ''",
                'address':                "ALTER TABLE members ADD COLUMN address VARCHAR(200) DEFAULT ''",
                'invite_code':            "ALTER TABLE members ADD COLUMN invite_code VARCHAR(30) DEFAULT ''",
                'vip_discount':           'ALTER TABLE members ADD COLUMN vip_discount INTEGER DEFAULT 0',
                'vip_card_note':          "ALTER TABLE members ADD COLUMN vip_card_note VARCHAR(200) DEFAULT ''",
                'show_member_area':       'ALTER TABLE members ADD COLUMN show_member_area BOOLEAN DEFAULT FALSE',
            }
            for col, sql in _member_cols.items():
                if col not in _mb_cols:
                    try:
                        _conn.execute(db.text(sql))
                        _conn.commit()
                        print(f'[migrate] 新增 members.{col} 欄位')
                    except Exception as _ce:
                        print(f'[migrate] members.{col} 略過：{_ce}')
    except Exception as e:
        print(f'[migrate] members 欄位檢查失敗：{e}')
    # ── rooms 欄位補齊（cleaning_buffer, advance_minutes）──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        _rm_q  = ("SELECT column_name FROM information_schema.columns WHERE table_name='rooms'"
                  if _is_pg else "PRAGMA table_info(rooms)")
        with db.engine.connect() as _conn:
            if _is_pg:
                _rm_cols = [r[0] for r in _conn.execute(db.text(_rm_q)).fetchall()]
            else:
                _rm_cols = [r[1] for r in _conn.execute(db.text(_rm_q)).fetchall()]
            if 'cleaning_buffer' not in _rm_cols:
                _conn.execute(db.text('ALTER TABLE rooms ADD COLUMN cleaning_buffer INTEGER DEFAULT 0'))
                _conn.commit()
                print('[migrate] 新增 rooms.cleaning_buffer 欄位')
            if 'advance_minutes' not in _rm_cols:
                _conn.execute(db.text('ALTER TABLE rooms ADD COLUMN advance_minutes INTEGER DEFAULT 0'))
                _conn.commit()
                print('[migrate] 新增 rooms.advance_minutes 欄位')
            for _col, _ddl in (('block_config', 'TEXT'), ('allow_hourly', 'BOOLEAN DEFAULT TRUE'),
                               ('allow_block', 'BOOLEAN DEFAULT ' + ('TRUE' if LINE_BOOKING_MODE == 'block' else 'FALSE'))):
                if _col not in _rm_cols:
                    _conn.execute(db.text(f'ALTER TABLE rooms ADD COLUMN {_col} {_ddl}'))
                    _conn.commit()
                    print(f'[migrate] 新增 rooms.{_col} 欄位')
            if 'block_prices' not in _rm_cols:
                _conn.execute(db.text('ALTER TABLE rooms ADD COLUMN block_prices TEXT'))
                _conn.commit()
                print('[migrate] 新增 rooms.block_prices 欄位')
            if 'prevent_fragment' not in _rm_cols:
                _conn.execute(db.text('ALTER TABLE rooms ADD COLUMN prevent_fragment BOOLEAN DEFAULT FALSE'))
                _conn.commit()
                print('[migrate] 新增 rooms.prevent_fragment 欄位')
    except Exception as e:
        print(f'[migrate] rooms 欄位補齊略過：{e}')
    # ── bookings 欄位補齊（status, coupon, discount）──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        _bk_q  = ("SELECT column_name FROM information_schema.columns WHERE table_name='bookings'"
                  if _is_pg else "PRAGMA table_info(bookings)")
        with db.engine.connect() as _conn:
            if _is_pg:
                _bk_cols = [r[0] for r in _conn.execute(db.text(_bk_q)).fetchall()]
            else:
                _bk_cols = [r[1] for r in _conn.execute(db.text(_bk_q)).fetchall()]
            _bk_new = {
                'status':          "ALTER TABLE bookings ADD COLUMN status VARCHAR(20) DEFAULT 'pending'",
                'original_price':  'ALTER TABLE bookings ADD COLUMN original_price INTEGER DEFAULT 0',
                'coupon_code':     "ALTER TABLE bookings ADD COLUMN coupon_code VARCHAR(50) DEFAULT ''",
                'discount_amount': 'ALTER TABLE bookings ADD COLUMN discount_amount INTEGER DEFAULT 0',
            }
            for col, sql in _bk_new.items():
                if col not in _bk_cols:
                    try:
                        _conn.execute(db.text(sql))
                        _conn.commit()
                        print(f'[migrate] 新增 bookings.{col} 欄位')
                    except Exception as _ce:
                        print(f'[migrate] bookings.{col} 略過：{_ce}')
    except Exception as e:
        print(f'[migrate] bookings 欄位略過：{e}')
    # ── coupons 欄位補齊（min_tier, first_booking_only, room_ids, valid_time） ──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        _cp_q  = ("SELECT column_name FROM information_schema.columns WHERE table_name='coupons'"
                  if _is_pg else "PRAGMA table_info(coupons)")
        with db.engine.connect() as _conn:
            _cp_cols = ([r[0] for r in _conn.execute(db.text(_cp_q)).fetchall()] if _is_pg
                        else [r[1] for r in _conn.execute(db.text(_cp_q)).fetchall()])
            _cp_new = {
                'min_tier':          "ALTER TABLE coupons ADD COLUMN min_tier VARCHAR(20) DEFAULT ''",
                'first_booking_only':"ALTER TABLE coupons ADD COLUMN first_booking_only BOOLEAN DEFAULT FALSE",
                'room_ids':          "ALTER TABLE coupons ADD COLUMN room_ids TEXT DEFAULT ''",
                'valid_time_from':   "ALTER TABLE coupons ADD COLUMN valid_time_from VARCHAR(5) DEFAULT ''",
                'valid_time_to':     "ALTER TABLE coupons ADD COLUMN valid_time_to VARCHAR(5) DEFAULT ''",
            }
            for col, sql in _cp_new.items():
                if col not in _cp_cols:
                    try:
                        _conn.execute(db.text(sql))
                        _conn.commit()
                        print(f'[migrate] 新增 coupons.{col} 欄位')
                    except Exception as _ce:
                        print(f'[migrate] coupons.{col} 略過：{_ce}')
    except Exception as e:
        print(f'[migrate] coupons 欄位略過：{e}')
    # ── point_transactions.amount 欄位補齊 ──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        _pt_q  = ("SELECT column_name FROM information_schema.columns WHERE table_name='point_transactions'"
                  if _is_pg else "PRAGMA table_info(point_transactions)")
        with db.engine.connect() as _conn:
            _pt_cols = ([r[0] for r in _conn.execute(db.text(_pt_q)).fetchall()] if _is_pg
                        else [r[1] for r in _conn.execute(db.text(_pt_q)).fetchall()])
            if 'amount' not in _pt_cols:
                _conn.execute(db.text('ALTER TABLE point_transactions ADD COLUMN amount INTEGER DEFAULT 0'))
                _conn.commit()
                print('[migrate] 新增 point_transactions.amount 欄位')
    except Exception as e:
        print(f'[migrate] point_transactions.amount 略過：{e}')
    # ── admin_users.password_hash 欄位加長（VARCHAR(128) → VARCHAR(256)）──
    try:
        _is_pg = 'sqlite' not in str(db.engine.url)
        if _is_pg:
            with db.engine.connect() as _conn:
                _conn.execute(db.text(
                    'ALTER TABLE admin_users ALTER COLUMN password_hash TYPE VARCHAR(256)'))
                _conn.commit()
                print('[migrate] admin_users.password_hash 擴充為 VARCHAR(256)')
    except Exception as e:
        print(f'[migrate] admin_users.password_hash 擴充略過（可能已是正確長度）：{e}')
    # ── 高頻查詢複合索引 ──
    try:
        with db.engine.connect() as _conn:
            _conn.execute(db.text(
                'CREATE INDEX IF NOT EXISTS ix_booking_room_date_status '
                'ON bookings (room_id, date, status)'))
            _conn.execute(db.text(
                'CREATE INDEX IF NOT EXISTS ix_blocked_slot_date '
                'ON blocked_slots (date)'))
            _conn.commit()
            print('[migrate] 確認查詢索引 OK')
    except Exception as e:
        print(f'[migrate] 索引建立略過：{e}')
    try:
        db.session.rollback()  # 確保 session 乾淨
        su = AdminUser.query.filter_by(username='admin').first()
        if not su:
            su = AdminUser(username='admin', display_name='超級管理員',
                           role='superadmin', is_active=True, created_by='system')
            su.set_password(ADMIN_PASSWORD)
            su.password_plain = ADMIN_PASSWORD
            db.session.add(su)
            db.session.commit()
            print('[migrate] superadmin created')
        elif not su.check_password(ADMIN_PASSWORD):
            # 環境變數 ADMIN_PASSWORD 已更新，同步 hash
            su.set_password(ADMIN_PASSWORD)
            su.password_plain = ADMIN_PASSWORD
            db.session.commit()
            print('[migrate] superadmin password synced to ADMIN_PASSWORD')
    except Exception as e:
        db.session.rollback()
        print(f'[migrate] superadmin error: {e}')
    # 一次性：「LINE 訊息文字」以前不在權限清單、人人可用；改為需勾選後，自動帶入給原本就能改「文字內容」的帳號
    try:
        if not SiteContent.query.filter_by(key='migrated_linecontent_perm').first():
            for u in AdminUser.query.filter(AdminUser.role != 'superadmin').all():
                perms = u.get_permissions()
                if u.permissions and 'content' in perms and 'linecontent' not in perms:
                    u.permissions = json.dumps(perms + ['linecontent'], ensure_ascii=False)
            db.session.add(SiteContent(key='migrated_linecontent_perm', value='1'))
            db.session.commit()
    except Exception as e:   # 多個程序同時啟動時，另一個程序可能已完成
        db.session.rollback()
        print(f'[migrate] linecontent 權限略過：{e}')
    seed()

# ─────────────────────────────────────────────
# Admin -- Accounts & Login Logs
# ─────────────────────────────────────────────

@app.route('/admin/api/accounts', methods=['GET'])
def admin_get_accounts():
    err = require_perm('accounts')
    if err: return err
    users = AdminUser.query.order_by(AdminUser.created_at).all()
    _me = get_current_admin()
    _is_super = session.get('admin_user_id') == 0 or (_me and _me.role == 'superadmin')
    out = []
    for u in users:
        d = u.to_dict()
        if not _is_super:
            d['password_plain'] = ''   # 明碼密碼僅超級管理員可見
        out.append(d)
    return jsonify(out)

@app.route('/admin/api/accounts', methods=['POST'])
def admin_create_account():
    err = require_perm('accounts')
    if err: return err
    limit = _my_perm_limit()
    d = request.get_json() or {}
    if not d.get('username', '').strip():
        return jsonify({'error': '請填寫帳號'}), 400
    pw = d.get('password', '').strip()
    if not pw or len(pw) < 6:
        return jsonify({'error': '請設定至少 6 碼的密碼'}), 400
    if AdminUser.query.filter_by(username=d['username'].strip()).first():
        return jsonify({'error': '帳號已存在'}), 400
    creator = get_current_admin()
    allowed_roles = {'staff', 'manager', 'admin', 'superadmin'}
    u = AdminUser(
        username     = d['username'].strip(),
        display_name = d.get('display_name', '').strip(),
        role         = d.get('role', 'staff') if d.get('role') in allowed_roles else 'staff',
        is_active    = d.get('is_active', True),
        created_by   = creator.username if creator else 'admin',
    )
    u.set_password(pw)
    if d.get('permissions') is not None:
        import json as _j
        u.permissions = _j.dumps(d['permissions'], ensure_ascii=False)
    if not _within_perms(u, limit):
        return jsonify({'error': '不能建立權限比自己高的帳號'}), 403
    try:
        db.session.add(u)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'建立失敗：{e}'}), 500
    return jsonify({'success': True, 'user': u.to_dict()}), 201

@app.route('/admin/api/accounts/<int:uid>', methods=['PUT'])
def admin_update_account(uid):
    err = require_perm('accounts')
    if err: return err
    limit = _my_perm_limit()
    u = AdminUser.query.get_or_404(uid)
    if not _within_perms(u, limit):
        return jsonify({'error': '不能修改權限比自己高的帳號'}), 403
    d = request.get_json() or {}
    import json as _j
    allowed_roles = {'staff', 'manager', 'admin', 'superadmin'}
    if 'display_name' in d: u.display_name = d['display_name']
    if 'role' in d and d['role'] in allowed_roles: u.role = d['role']
    if 'is_active' in d: u.is_active = d['is_active']
    if 'password' in d and d['password']:
        pw = str(d['password']).strip()
        if len(pw) < 6:
            return jsonify({'error': '密碼至少 6 碼'}), 400
        u.set_password(pw)
    if 'permissions' in d: u.permissions = _j.dumps(d['permissions'], ensure_ascii=False)
    if not _within_perms(u, limit):
        db.session.rollback()
        return jsonify({'error': '不能給予自己沒有的權限'}), 403
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'更新失敗：{e}'}), 500
    return jsonify({'success': True, 'user': u.to_dict()})

@app.route('/admin/api/accounts/<int:uid>', methods=['DELETE'])
def admin_delete_account(uid):
    err = require_perm('accounts')
    if err: return err
    limit = _my_perm_limit()
    u = AdminUser.query.get_or_404(uid)
    if not _within_perms(u, limit):
        return jsonify({'error': '不能刪除權限比自己高的帳號'}), 403
    if session.get('admin_user_id') == u.id:
        return jsonify({'error': '不能刪除目前登入的帳號'}), 400
    if u.role == 'superadmin' and AdminUser.query.filter_by(role='superadmin').count() <= 1:
        return jsonify({'error': '至少保留一個超級管理員'}), 400
    db.session.delete(u)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/admin/api/bookings/<int:bid>', methods=['PATCH'])
def admin_update_booking(bid):
    err = check_admin()
    if err: return err
    import re as _re
    b = Booking.query.get_or_404(bid)
    d = request.get_json() or {}
    if 'date' in d:
        date_val = (d['date'] or '').strip()
        if date_val and not _re.match(r'^\d{4}-\d{2}-\d{2}$', date_val):
            return jsonify({'error': '日期格式錯誤，請使用 YYYY-MM-DD'}), 400
    if 'start_time' in d:
        st = (d['start_time'] or '').strip()
        if st and not _re.match(r'^\d{2}:\d{2}$', st):
            return jsonify({'error': '開始時間格式錯誤，請使用 HH:MM'}), 400
    if 'end_time' in d:
        et = (d['end_time'] or '').strip()
        if et and not _re.match(r'^\d{2}:\d{2}$', et):
            return jsonify({'error': '結束時間格式錯誤，請使用 HH:MM'}), 400
    # ── 時段衝突檢查（改了會議室／日期／時間才檢查；已取消的預約不佔時段）──
    import json as _json
    new_room  = int(d['room_id']) if d.get('room_id') else b.room_id
    new_date  = (d.get('date') or '').strip() or b.date
    new_start = (d.get('start_time') or '').strip() or b.start_time
    new_end   = (d.get('end_time') or '').strip() or b.end_time
    def _mm(t):
        h, mn = map(int, t.split(':')); return h * 60 + mn
    if _mm(new_end) <= _mm(new_start):
        return jsonify({'error': '結束時間必須晚於開始時間'}), 400
    times_changed = (new_start, new_end) != (b.start_time, b.end_time)
    slot_changed  = times_changed or new_room != b.room_id or new_date != b.date
    # 分段預約：只搬會議室／日期時保留分段；改了起訖時間就合併成一段連續時段
    old_segs = []
    if b.segments:
        try: old_segs = _json.loads(b.segments) or []
        except Exception: old_segs = []
    new_segs = old_segs if (old_segs and not times_changed) else [{'start': new_start, 'end': new_end}]
    lock = _get_booking_lock(new_room, new_date)
    lock.acquire()
    try:
        if slot_changed and b.status != 'cancelled' and not d.get('force'):
            conflict = _describe_slot_conflict(new_room, new_date, new_segs, exclude_id=b.id)
            if conflict:
                return jsonify({'error': f'時段衝突：{conflict}', 'conflict': conflict}), 409
        if times_changed:
            b.segments = None
            b.duration = (_mm(new_end) - _mm(new_start)) / 60
        return _apply_booking_patch(b, d)
    finally:
        lock.release()


def _describe_slot_conflict(room_id, date, segs, exclude_id=None):
    """回傳第一個衝突的說明文字；沒有衝突回傳 None。規則同 check_availability（含清潔緩衝、封鎖）。"""
    def m(t): h, mn = map(int, t.split(':')); return h * 60 + mn
    buffer, bws, blocked = _load_slot_context(room_id, date, exclude_id)
    for seg in segs:
        s, e = m(seg['start']), m(seg['end'])
        for ob, osegs in bws:
            for os_ in osegs:
                if not (e <= m(os_['start']) or s >= m(os_['end']) + buffer):
                    tail = f'（含清潔緩衝 {buffer} 分鐘）' if buffer and s >= m(os_['end']) else ''
                    return (f'與 {ob.booking_number} {ob.customer_name} '
                            f'{os_["start"]}–{os_["end"]} 重疊{tail}')
        for bl in blocked:
            if not (e <= m(bl.start_time) or s >= m(bl.end_time)):
                scope = '全館' if bl.room_id is None else '此會議室'
                why = f'：{bl.reason}' if bl.reason else ''
                return f'{scope}封鎖時段 {bl.start_time}–{bl.end_time}{why}'
    return None


def _apply_booking_patch(b, d):
    if 'customer_name'  in d: b.customer_name  = (d['customer_name'] or '').strip()
    if 'customer_phone' in d: b.customer_phone = (d['customer_phone'] or '').strip()
    if 'customer_email' in d: b.customer_email = (d['customer_email'] or '').strip() or None
    if 'department'     in d: b.department     = (d['department'] or '').strip() or None
    if 'date' in d and (d['date'] or '').strip() != b.date:
        b.reminder_sent_at = None   # 改期後，新日期的前一天要重新提醒
    if 'date'           in d: b.date           = (d['date'] or '').strip()
    if 'start_time'     in d: b.start_time     = (d['start_time'] or '').strip()
    if 'end_time'       in d: b.end_time       = (d['end_time'] or '').strip()
    if 'attendees'      in d: b.attendees      = int(d['attendees'] or 1)
    if 'purpose'        in d: b.purpose        = (d['purpose'] or '').strip() or None
    if 'note'           in d: b.note           = (d['note'] or '').strip() or None
    if 'room_id'        in d and d['room_id']:  b.room_id = int(d['room_id'])
    if 'total_price'    in d: b.total_price    = int(d['total_price'] or 0)
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'更新失敗：{e}'}), 500
    return jsonify({'success': True, 'booking': b.to_dict()})


@app.route('/admin/api/bookings/<int:bid>', methods=['DELETE'])
def admin_delete_booking(bid):
    err = check_admin()
    if err: return err
    b = Booking.query.get_or_404(bid)
    db.session.delete(b)
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/login-logs', methods=['GET'])
def admin_get_login_logs():
    err = check_admin()
    if err: return err
    page    = int(request.args.get('page', 1))
    per     = int(request.args.get('per', 50))
    uname   = request.args.get('username', '').strip()
    success = request.args.get('success', '')   # '1' / '0' / ''
    q = AdminLoginLog.query.order_by(AdminLoginLog.login_at.desc())
    if not admin_has_perm('logs'):   # 沒有「登入紀錄」權限：只看得到自己的（左下角顯示本次／上次登入）
        me = get_current_admin()
        q = q.filter(AdminLoginLog.username == (me.username if me else ''))
    if uname:
        q = q.filter(AdminLoginLog.username.ilike(f'%{uname}%'))
    if success == '1':
        q = q.filter(AdminLoginLog.success == True)
    elif success == '0':
        q = q.filter(AdminLoginLog.success == False)
    if v := request.args.get('date_from'): q = q.filter(AdminLoginLog.login_at >= v)
    if v := request.args.get('date_to'):   q = q.filter(AdminLoginLog.login_at <= v + ' 23:59:59')
    if v := request.args.get('ip'):        q = q.filter(AdminLoginLog.ip_address.ilike(f'%{v}%'))
    total = q.count()
    logs  = q.offset((page-1)*per).limit(per).all()
    return jsonify({'total': total, 'logs': [l.to_dict() for l in logs]})


@app.route('/admin/api/line-qa', methods=['GET'])
def admin_get_line_qa():
    err = check_admin()
    if err: return err
    items = LineQA.query.order_by(LineQA.sort_order, LineQA.id).all()
    return jsonify([i.to_dict() for i in items])

@app.route('/admin/api/line-qa', methods=['POST'])
def admin_add_line_qa():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    if not str(d.get('keywords') or '').strip() or not str(d.get('reply') or '').strip():
        return jsonify({'error': '請填寫關鍵字與回覆內容'}), 400
    item = LineQA(keywords=d['keywords'], reply=d['reply'],
                  sort_order=d.get('sort_order', 10))
    db.session.add(item); db.session.commit()
    return jsonify(item.to_dict()), 201

@app.route('/admin/api/line-qa/<int:qid>', methods=['PUT'])
def admin_update_line_qa(qid):
    err = check_admin()
    if err: return err
    item = LineQA.query.get_or_404(qid)
    d = request.get_json()
    for f in ['keywords', 'reply', 'sort_order', 'is_active']:
        if f in d: setattr(item, f, d[f])
    db.session.commit()
    return jsonify(item.to_dict())

@app.route('/admin/api/line-qa/<int:qid>', methods=['DELETE'])
def admin_delete_line_qa(qid):
    err = check_admin()
    if err: return err
    item = LineQA.query.get_or_404(qid)
    db.session.delete(item); db.session.commit()
    return jsonify({'success': True})


# ─────────────────────────────────────────────
# Chat API (Public)
# ─────────────────────────────────────────────

@app.route('/api/chat/session', methods=['POST'])
def chat_create_session():
    import re as _re
    if not _chat_widget_on():
        return jsonify({'error': '線上客服目前未開放'}), 403
    d = request.get_json() or {}
    key = d.get('session_key', '')
    if not key or len(key) < 20 or not _re.match(r'^[a-zA-Z0-9_\-]+$', key):
        return jsonify({'error': 'invalid session_key'}), 400
    s = ChatSession.query.filter_by(session_key=key).first()
    if not s:
        s = ChatSession(session_key=key, visitor_name=d.get('visitor_name','訪客'))
        db.session.add(s)
        db.session.commit()
    return jsonify({'session_id': s.id, 'is_human_mode': s.is_human_mode})


@app.route('/api/chat/message', methods=['POST'])
def chat_save_message():
    import re as _re
    if not _chat_widget_on():
        return jsonify({'error': '線上客服目前未開放'}), 403
    d = request.get_json() or {}
    key  = d.get('session_key', '')
    role = d.get('role', 'user')
    content = (d.get('content') or '').strip()
    if not key or len(key) < 20 or not _re.match(r'^[a-zA-Z0-9_\-]+$', key):
        return jsonify({'error': 'invalid session_key'}), 400
    if not content or len(content) > 2000:
        return jsonify({'error': 'invalid content'}), 400
    # 前台 AI 回覆送 'bot'：記為 assistant（以前被誤記成客人訊息，後台會看成客人自己說的）
    role = 'assistant' if role in ('assistant', 'bot', 'ai') else 'user'
    s = ChatSession.query.filter_by(session_key=key).first()
    if not s:
        return jsonify({'error': 'session not found'}), 404
    msg = ChatMessage(session_id=s.id, role=role, content=content)
    s.updated_at = tw_now()
    db.session.add(msg)
    db.session.commit()
    return jsonify({'success': True, 'is_human_mode': s.is_human_mode})


@app.route('/api/chat/poll')
def chat_poll():
    """前端輪詢：取得最新訊息和模式狀態"""
    key      = request.args.get('session_key', '')
    after_id = int(request.args.get('after_id', 0))
    s = ChatSession.query.filter_by(session_key=key).first()
    if not s:
        return jsonify({'is_human_mode': False, 'messages': []})
    msgs = ChatMessage.query.filter(
        ChatMessage.session_id == s.id,
        ChatMessage.id > after_id
    ).order_by(ChatMessage.created_at).all()
    return jsonify({
        'is_human_mode': s.is_human_mode,
        'messages': [m.to_dict() for m in msgs]
    })


# ─────────────────────────────────────────────
# Chat API (Admin)
# ─────────────────────────────────────────────

@app.route('/admin/api/chat/sessions')
def admin_chat_sessions():
    err = check_admin()
    if err: return err
    show = request.args.get('show', 'active')  # active | resolved | all
    q = ChatSession.query
    if show == 'active':
        q = q.filter_by(is_resolved=False)
    elif show == 'resolved':
        q = q.filter_by(is_resolved=True)
    sessions = q.order_by(ChatSession.updated_at.desc()).limit(100).all()
    return jsonify([s.to_dict() for s in sessions])


@app.route('/admin/api/chat/sessions/<int:sid>/messages')
def admin_chat_messages(sid):
    err = check_admin()
    if err: return err
    msgs = ChatMessage.query.filter_by(session_id=sid).order_by(ChatMessage.created_at).all()
    s = ChatSession.query.get_or_404(sid)
    return jsonify({'session': s.to_dict(), 'messages': [m.to_dict() for m in msgs]})


@app.route('/admin/api/chat/sessions/<int:sid>/reply', methods=['POST'])
def admin_chat_reply(sid):
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    content = d.get('content', '').strip()
    if not content:
        return jsonify({'error': '回覆不能為空'}), 400
    s = ChatSession.query.get_or_404(sid)
    msg = ChatMessage(session_id=sid, role='human', content=content)
    s.updated_at = tw_now()
    db.session.add(msg)
    db.session.commit()
    return jsonify({'success': True, 'message': msg.to_dict()})


@app.route('/admin/api/chat/sessions/<int:sid>/mode', methods=['POST'])
def admin_chat_toggle_mode(sid):
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    s = ChatSession.query.get_or_404(sid)
    s.is_human_mode = d.get('is_human_mode', not s.is_human_mode)
    db.session.commit()
    return jsonify({'success': True, 'is_human_mode': s.is_human_mode})


@app.route('/admin/api/points/transactions/<int:tid>', methods=['DELETE'])
def admin_delete_point_transaction(tid):
    """刪除點數明細（僅超級管理員）。預設同時沖回會員點數餘額。"""
    err = require_superadmin()
    if err: return err
    t = PointTransaction.query.get_or_404(tid)
    reverse = request.args.get('reverse', '1') != '0'
    m = Member.query.get(t.member_id)
    if reverse and m:
        m.points = max(0, (m.points or 0) - (t.points or 0))
    db.session.delete(t)
    db.session.commit()
    return jsonify({'success': True, 'balance': (m.points if m else None)})


@app.route('/admin/api/login-logs/<int:lid>', methods=['DELETE'])
def admin_delete_login_log(lid):
    err = require_superadmin()
    if err: return err
    AdminLoginLog.query.filter_by(id=lid).delete()
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/login-logs/bulk-delete', methods=['POST'])
def admin_bulk_delete_login_logs():
    """批次刪除登入紀錄（僅超級管理員）：ids 陣列，或 before 日期（刪除該日之前）"""
    err = require_superadmin()
    if err: return err
    d = request.get_json() or {}
    q = AdminLoginLog.query
    if d.get('ids'):
        q = q.filter(AdminLoginLog.id.in_([int(x) for x in d['ids']]))
    elif d.get('before'):
        q = q.filter(AdminLoginLog.login_at < datetime.strptime(d['before'], '%Y-%m-%d'))
    else:
        return jsonify({'error': '請指定要刪除的紀錄'}), 400
    n = q.delete(synchronize_session=False)
    db.session.commit()
    return jsonify({'success': True, 'deleted': n})


@app.route('/admin/api/chat/sessions/<int:sid>', methods=['DELETE'])
def admin_delete_chat_session(sid):
    """刪除客服對話（含所有訊息）"""
    err = check_admin()
    if err: return err
    cs = ChatSession.query.get_or_404(sid)
    ChatMessage.query.filter_by(session_id=cs.id).delete()
    db.session.delete(cs)
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/chat/sessions/<int:sid>/resolve', methods=['POST'])
def admin_chat_resolve(sid):
    err = check_admin()
    if err: return err
    s = ChatSession.query.get_or_404(sid)
    s.is_resolved = True
    db.session.commit()
    return jsonify({'success': True})
# ─────────────────────────────────────────────
# Member Auth API
# ─────────────────────────────────────────────

def _member_session_check():
    mid = session.get('member_id')
    if not mid:
        return None
    m = Member.query.get(mid)
    if not m or m.is_blocked:
        session.pop('member_id', None)
        return None
    return m


# ── LINE 登入（LIFF access token → 驗證 → 登入或自動建立會員）──
LIFF_ID_V2 = os.environ.get('LIFF_ID_V2', '')   # 新版前台網域專用的 LIFF（Endpoint 設為新網域）
LINE_LOGIN_CHANNEL_IDS = {c for c in (
    [x.strip() for x in os.environ.get('LINE_LOGIN_CHANNEL_ID', '').split(',')] +
    [l.split('-')[0] for l in (LIFF_ID, LIFF_ID_V2) if l]) if c}


@app.route('/api/members/line-login', methods=['POST'])
def member_line_login():
    token = ((request.get_json() or {}).get('access_token') or '').strip()
    if not token:
        return jsonify({'error': '缺少 LINE 登入資訊'}), 400
    try:
        v = http_requests.get('https://api.line.me/oauth2/v2.1/verify',
                              params={'access_token': token}, timeout=8)
        vd = v.json() if v.ok else {}
        if not v.ok or str(vd.get('client_id')) not in LINE_LOGIN_CHANNEL_IDS or int(vd.get('expires_in', 0)) <= 0:
            return jsonify({'error': 'LINE 登入驗證失敗，請重新登入'}), 401
        pr = http_requests.get('https://api.line.me/v2/profile',
                               headers={'Authorization': f'Bearer {token}'}, timeout=8)
        if not pr.ok:
            return jsonify({'error': '無法取得 LINE 個人資料'}), 401
        prof = pr.json()
    except Exception as e:
        print(f'[line-login] {type(e).__name__}: {e}')
        return jsonify({'error': 'LINE 服務暫時無法連線，請稍後再試'}), 503

    uid = prof.get('userId')
    name = (prof.get('displayName') or 'LINE 會員').strip()[:50]
    if not uid:
        return jsonify({'error': '無法取得 LINE 帳號'}), 401

    # 找既有會員：已綁定此 LINE → 曾以 LINE 綁定手機的 LineUser → 新建
    m = Member.query.filter_by(line_user_id=uid).first()
    lu = LineUser.query.filter_by(line_user_id=uid).first()
    if not m and lu and lu.phone:
        m = Member.query.filter_by(phone=lu.phone).first()
        if m and not m.line_user_id:
            m.line_user_id = uid
    created = False
    if not m:
        m = Member(name=name, line_user_id=uid, is_verified_email=False, is_verified_phone=False,
                   privacy_agreed_at=tw_now())   # 登入畫面已告知：使用 LINE 登入即表示同意隱私權政策
        db.session.add(m)
        created = True
    if m.is_blocked:
        db.session.rollback()
        return jsonify({'error': member_block_msg(m)}), 403
    if not lu:
        db.session.add(LineUser(line_user_id=uid, display_name=name))
    elif not lu.display_name:
        lu.display_name = name
    m.last_login = tw_now()
    db.session.commit()
    session['member_id'] = m.id
    d = m.to_dict()
    d['created'] = created
    d['needs_contact'] = not (m.phone and m.email)
    return jsonify({'success': True, 'member': d})


@app.route('/api/members/register', methods=['POST'])
def member_register():
    import re as _re
    d = request.get_json() or {}
    name  = (d.get('name') or '').strip()[:50]
    email = (d.get('email') or '').strip().lower()[:100]
    phone = (d.get('phone') or '').strip().replace('-', '').replace(' ', '')[:20]
    pw    = (d.get('password') or '').strip()

    if not name:
        return jsonify({'error': '請填寫姓名'}), 400
    if not pw or len(pw) < 6:
        return jsonify({'error': '密碼至少 6 碼'}), 400
    if not d.get('privacy_agree'):
        return jsonify({'error': '請先閱讀並同意隱私權政策'}), 400
    # 依後台「會員註冊欄位顯示設定」決定必填；兩個都關閉時仍需 Email（否則無法登入）
    _show_email = (SiteContent.get('reg_show_email') or '1') != '0'
    _show_phone = (SiteContent.get('reg_show_phone') or '1') != '0'
    if not _show_email and not _show_phone:
        _show_email = True
    if _show_email and not email:
        return jsonify({'error': '請填寫 Email'}), 400
    if email and not _re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', email):
        return jsonify({'error': 'Email 格式不正確'}), 400
    if _show_phone and not phone:
        return jsonify({'error': '請填寫手機號碼'}), 400
    if phone and not _re.match(r'^09\d{8}$', phone):
        return jsonify({'error': '手機號碼格式不正確'}), 400

    # 唯一性檢查
    try:
        if email:
            _existing_email = Member.query.filter_by(email=email).first()
            if _existing_email:
                if _existing_email.is_verified_email is False:
                    return jsonify({'error': '您已經註冊過，但尚未完成 Email 驗證，請至信箱點擊驗證連結後登入。'}), 400
                return jsonify({'error': '您已經註冊過，請直接登入。'}), 400
        if phone:
            _existing_phone = Member.query.filter_by(phone=phone).first()
            if _existing_phone:
                if _existing_phone.is_verified_email is False and _existing_phone.email:
                    return jsonify({'error': '您已經註冊過，但尚未完成 Email 驗證，請至信箱點擊驗證連結後登入。'}), 400
                return jsonify({'error': '您已經註冊過，請直接登入。'}), 400
    except Exception as e:
        print(f'[register] uniqueness check error: {e}')
        return jsonify({'error': '系統暫時無法連線，請稍後再試。'}), 503

    m = Member(name=name, email=email or None, phone=phone or None, privacy_agreed_at=tw_now())
    m.set_password(pw)

    # Email 驗證 token（24 小時有效）
    if email:
        m.email_verify_token  = secrets.token_urlsafe(32)
        m.email_token_expires = tw_now() + timedelta(hours=24)

    # 手機驗證碼
    if phone:
        code = str(random.randint(100000, 999999))
        m.phone_verify_code    = code
        m.phone_code_expires   = tw_now() + timedelta(minutes=10)

    try:
        db.session.add(m)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        err_str = str(e).lower()
        if 'unique' in err_str or 'duplicate' in err_str:
            if email and 'email' in err_str:
                return jsonify({'error': '此 Email 已被使用，請直接登入或使用其他 Email。'}), 400
            if phone and 'phone' in err_str:
                return jsonify({'error': '此手機號碼已被使用，請直接登入或使用其他號碼。'}), 400
            return jsonify({'error': '此帳號資訊已被使用，請直接登入。'}), 400
        return jsonify({'error': '註冊失敗，請稍後再試。'}), 500

    # ── 自動發放入會禮優惠券（WELCOME100）──
    try:
        _join_coupon = Coupon.query.filter_by(code='WELCOME100', is_active=True).first()
        if _join_coupon:
            db.session.add(MemberCoupon(member_id=m.id, coupon_id=_join_coupon.id))
            db.session.commit()
    except Exception as _jce:
        print(f'[register] 入會禮發放失敗：{_jce}')

    # 寄送驗證信
    if email and m.email_verify_token:
        verify_url = f"{SITE_URL}/api/members/verify-email?token={m.email_verify_token}"
        send_email(email, '【會員註冊】請驗證您的 Email',
            f'''<p>您好 {name}，</p>
            <p>請點擊以下連結驗證您的 Email：</p>
            <p><a href="{verify_url}" style="background:#2A6B6B;color:#fff;padding:12px 24px;border-radius:6px;text-decoration:none;">驗證 Email</a></p>
            <p>連結 24 小時內有效。</p>''')

    # 發送手機驗證碼
    if phone and m.phone_verify_code:
        send_sms(phone, f'【會員驗證】您的驗證碼為 {m.phone_verify_code}，10 分鐘內有效。')

    return jsonify({
        'success': True,
        'member_id': m.id,
        'needs_email_verify': bool(email),
        'needs_phone_verify': bool(phone),
        'message': '註冊成功！' + ('請查收驗證信。' if email else '') + ('請輸入手機驗證碼。' if phone else ''),
    }), 201


@app.route('/api/members/verify-email')
def member_verify_email():
    token = request.args.get('token', '')
    m = Member.query.filter_by(email_verify_token=token).first()
    if not m:
        return '驗證連結無效或已過期', 400
    if m.email_token_expires and tw_now() > m.email_token_expires:
        return '驗證連結已過期（24 小時），請重新註冊或要求重新發送驗證信', 400
    m.is_verified_email   = True
    m.email_verify_token  = None
    m.email_token_expires = None
    db.session.commit()
    return '''<html><body style="font-family:sans-serif;text-align:center;padding:60px;">
        <h2 style="color:#2A6B6B;">✓ Email 驗證成功！</h2>
        <p>您的帳號已完成驗證，請關閉此頁面並返回網站登入。</p>
        <script>setTimeout(()=>window.close(),3000)</script>
    </body></html>'''


@app.route('/api/members/verify-phone', methods=['POST'])
def member_verify_phone():
    d   = request.get_json() or {}
    mid = d.get('member_id') or session.get('member_id')
    code = d.get('code', '').strip()
    m = Member.query.get(mid)
    if not m:
        return jsonify({'error': '找不到會員'}), 404
    if m.phone_code_expires and tw_now() > m.phone_code_expires:
        m.phone_verify_code  = None
        m.phone_verify_attempts = 0
        db.session.commit()
        return jsonify({'error': '驗證碼已過期，請重新發送'}), 400
    attempts = m.phone_verify_attempts or 0
    if attempts >= 5:
        return jsonify({'error': '驗證碼錯誤次數過多，請重新發送驗證碼'}), 429
    if not m.phone_verify_code or m.phone_verify_code != code:
        m.phone_verify_attempts = attempts + 1
        db.session.commit()
        remaining = 5 - (attempts + 1)
        msg = f'驗證碼錯誤，還剩 {remaining} 次機會' if remaining > 0 else '驗證碼錯誤次數過多，請重新發送驗證碼'
        return jsonify({'error': msg}), 400
    m.is_verified_phone     = True
    m.phone_verify_code     = None
    m.phone_code_expires    = None
    m.phone_verify_attempts = 0
    db.session.commit()
    return jsonify({'success': True, 'message': '手機驗證成功！'})


@app.route('/api/members/resend-code', methods=['POST'])
def member_resend_code():
    d = request.get_json() or {}
    mid = d.get('member_id') or session.get('member_id')
    m = Member.query.get(mid)
    if not m or not m.phone:
        return jsonify({'error': '找不到會員'}), 404
    code = str(random.randint(100000, 999999))
    m.phone_verify_code     = code
    m.phone_code_expires    = tw_now() + timedelta(minutes=10)
    m.phone_verify_attempts = 0
    db.session.commit()
    send_sms(m.phone, f'【會員驗證】您的驗證碼為 {code}，10 分鐘內有效。')
    return jsonify({'success': True})


@app.route('/api/members/login', methods=['POST'])
def member_login():
    d       = request.get_json() or {}
    account = d.get('account', '').strip().lower()
    pw      = d.get('password', '').strip()

    # 防暴力破解：同 IP＋帳號 15 分鐘內失敗 5 次即暫時鎖定（各程序各自計算）
    _fk = f'mlogin_fail:{get_client_ip()}:{account}'
    _now = datetime.now(timezone.utc).timestamp()
    with _rate_lock:
        _rate_store[_fk] = [t for t in _rate_store[_fk] if _now - t < 900]
        _too_many = len(_rate_store[_fk]) >= 5
    if _too_many:
        return jsonify({'error': '登入失敗次數過多，請 15 分鐘後再試'}), 429

    m = (Member.query.filter_by(email=account).first() or
         Member.query.filter_by(phone=account).first())

    # ① 先確認帳號存在 + 密碼正確
    if not m or not m.check_password(pw):
        with _rate_lock:
            _rate_store[_fk].append(_now)
        return jsonify({'error': '帳號或密碼錯誤'}), 401

    # ② 再檢查是否停用
    if m.is_blocked:
        return jsonify({'error': member_block_msg(m)}), 403

    # ③ 最後檢查 Email 是否已驗證（NULL 表示舊帳號，視為已驗證）
    if m.is_verified_email is False and m.email:
        return jsonify({'error': '請先至信箱點擊驗證連結，完成 Email 驗證後才能登入'}), 403

    session['member_id'] = m.id
    m.last_login = tw_now()
    db.session.commit()
    return jsonify({'success': True, 'member': m.to_dict()})


@app.route('/api/members/logout', methods=['POST'])
def member_logout():
    session.pop('member_id', None)
    return jsonify({'success': True})


@app.route('/api/members/me')
def member_me():
    m = _member_session_check()
    if not m:
        return jsonify({'error': '未登入'}), 401
    d = m.to_dict()
    try:
        d['tier'] = _calc_member_tier(m)
    except Exception:
        d['tier'] = 'white'
    return jsonify(d)


@app.route('/api/members/profile', methods=['PATCH'])
def member_update_profile():
    m = _member_session_check()
    if not m:
        return jsonify({'error': '請先登入'}), 401
    d = request.get_json() or {}
    allowed = ['name', 'birthday', 'gender', 'id_number', 'home_phone', 'residence', 'address', 'invite_code']
    for field in allowed:
        if field in d:
            val = str(d[field]).strip() if d[field] is not None else ''
            if field == 'name' and not val:
                return jsonify({'error': '姓名不可為空'}), 400
            setattr(m, field, val)
    db.session.commit()
    return jsonify({'success': True, 'member': m.to_dict()})


def _purge_member(m):
    """刪除會員前先清掉關聯資料（點數明細、會員優惠券、兌換紀錄），避免外鍵錯誤。"""
    PointTransaction.query.filter_by(member_id=m.id).delete(synchronize_session=False)
    MemberCoupon.query.filter_by(member_id=m.id).delete(synchronize_session=False)
    RedemptionRecord.query.filter_by(member_id=m.id).delete(synchronize_session=False)
    db.session.delete(m)


@app.route('/api/members/me', methods=['DELETE'])
def member_delete_account():
    m = _member_session_check()
    if not m:
        return jsonify({'error': '請先登入'}), 401
    # 不開放會員自行刪除帳號（避免被停用者刪號後重新註冊）；需刪除請洽客服由後台處理
    return jsonify({'error': '如需刪除帳號，請聯繫客服協助處理'}), 403
    d = request.get_json() or {}
    pw = d.get('password', '')
    if m.password_hash and not m.check_password(pw):
        return jsonify({'error': '密碼錯誤，無法刪除帳號'}), 400
    session.pop('member_id', None)
    _purge_member(m)
    db.session.commit()
    return jsonify({'success': True})


@app.route('/api/members/forgot-password', methods=['POST'])
def member_forgot_password():
    d     = request.get_json() or {}
    account = d.get('account', '').strip().lower()
    m = (Member.query.filter_by(email=account).first() or
         Member.query.filter_by(phone=account).first())
    # 不論是否找到都回相同訊息（防止帳號探測）
    if m and m.email:
        token = secrets.token_urlsafe(32)
        m.reset_token         = token
        m.reset_token_expires = tw_now() + timedelta(hours=1)
        db.session.commit()
        reset_url = f"{SITE_URL}/reset-password?token={token}"
        ok = send_email(m.email, '【會員】重設密碼',
            f'''<p>您好，</p>
            <p>請點擊以下連結重設密碼（1 小時內有效）：</p>
            <p><a href="{reset_url}" style="background:#2A6B6B;color:#fff;padding:12px 24px;border-radius:6px;text-decoration:none;">重設密碼</a></p>
            <p>如非本人操作請忽略此信。</p>''')
        if ok:
            print(f'[forgot-password] 重設信已寄出 → {m.email}')
        else:
            print(f'[forgot-password] ★ 重設信寄送失敗！帳號={m.email}，請確認 Email 服務環境變數是否設定正確')
    elif m and m.phone and not m.email:
        # 無 email → 用簡訊發驗證碼
        code = str(random.randint(100000, 999999))
        m.phone_verify_code  = code
        m.phone_code_expires = tw_now() + timedelta(minutes=10)
        db.session.commit()
        send_sms(m.phone, f'【重設密碼】驗證碼 {code}，10 分鐘內有效。')
    elif not m:
        print(f'[forgot-password] 查無帳號：{account}')
    return jsonify({'success': True, 'message': '若帳號存在，已發送重設連結。'})


@app.route('/api/members/change-password', methods=['POST'])
def member_change_password():
    """登入會員自行修改密碼（需要舊密碼驗證）"""
    member = _member_session_check()
    if not member:
        return jsonify({'error': '請先登入'}), 401
    d       = request.get_json() or {}
    old_pw  = d.get('old_password', '').strip()
    new_pw  = d.get('new_password', '').strip()
    if not old_pw or not new_pw:
        return jsonify({'error': '請填寫舊密碼與新密碼'}), 400
    if not member.check_password(old_pw):
        return jsonify({'error': '舊密碼不正確'}), 400
    if len(new_pw) < 6:
        return jsonify({'error': '新密碼至少 6 碼'}), 400
    if old_pw == new_pw:
        return jsonify({'error': '新密碼不能與舊密碼相同'}), 400
    member.set_password(new_pw)
    db.session.commit()
    return jsonify({'success': True})


@app.route('/api/members/reset-password', methods=['POST'])
def member_reset_password():
    d     = request.get_json() or {}
    token = d.get('token', '').strip()
    pw    = d.get('password', '').strip()
    if not pw or len(pw) < 6:
        return jsonify({'error': '密碼至少 6 碼'}), 400
    m = Member.query.filter_by(reset_token=token).first()
    if not m:
        return jsonify({'error': '連結無效或已過期'}), 400
    if m.reset_token_expires and tw_now() > m.reset_token_expires:
        return jsonify({'error': '連結已過期，請重新申請'}), 400
    m.set_password(pw)
    m.reset_token         = None
    m.reset_token_expires = None
    db.session.commit()
    return jsonify({'success': True, 'message': '密碼已重設，請重新登入。'})


# ─────────────────────────────────────────────
# Admin — Members
# ─────────────────────────────────────────────

@app.route('/admin/api/members', methods=['GET'])
def admin_get_members():
    err = require_perm('members', 'points')
    if err: return err
    q = Member.query
    if kw := request.args.get('q'):
        q = q.filter(
            Member.name.ilike(f'%{kw}%') |
            Member.email.ilike(f'%{kw}%') |
            Member.phone.ilike(f'%{kw}%')
        )
    if v := request.args.get('status'):
        if v == 'blocked':
            q = q.filter(Member.is_blocked == True)
        elif v == 'active':
            q = q.filter(Member.is_blocked == False)
    members = q.order_by(Member.created_at.desc()).all()
    return jsonify([member_admin_dict(m) for m in members])


@app.route('/admin/api/members/<int:mid>/block', methods=['POST'])
def admin_block_member(mid):
    err = require_perm('members.block')
    if err: return err
    m = Member.query.get_or_404(mid)
    d = request.get_json() or {}
    m.is_blocked   = True
    m.block_reason = (d.get('reason') or '')[:200]
    m.block_until  = member_block_until(d.get('days'))
    db.session.commit()
    if m.email:
        send_email(m.email, '【會員通知】帳號已被停用',
            f'<p>您好 {m.name}，</p><p>您的帳號已被停用' +
            (f'（至 {m.block_until} 止，之後自動恢復）' if m.block_until else '') + '。' +
            (f'原因：{m.block_reason}' if m.block_reason else '') +
            '</p><p>如有疑問請聯繫管理員。</p>')
    return jsonify({'success': True})


@app.route('/admin/api/members/<int:mid>/unblock', methods=['POST'])
def admin_unblock_member(mid):
    err = require_perm('members.block')
    if err: return err
    m = Member.query.get_or_404(mid)
    m.is_blocked   = False
    m.block_reason = ''
    m.block_until  = ''
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/members/<int:mid>', methods=['PATCH'])
def admin_update_member(mid):
    err = require_perm('members.edit', 'members.area')
    if err: return err
    m = Member.query.get_or_404(mid)
    d = request.get_json() or {}
    # 「編輯資料」與「開放會員專區」共用這支 API，依實際送出的欄位分別檢查
    if 'show_member_area' in d and (err := require_perm('members.area')): return err
    if any(k != 'show_member_area' for k in d) and (err := require_perm('members.edit')): return err

    new_email = (d.get('email') or '').strip().lower() or None
    new_phone = (d.get('phone') or '').strip() or None

    # 唯一性檢查（排除自己）
    if new_email and new_email != m.email:
        if Member.query.filter(Member.email == new_email, Member.id != mid).first():
            return jsonify({'error': '此 Email 已被其他會員使用'}), 400
    if new_phone and new_phone != m.phone:
        if Member.query.filter(Member.phone == new_phone, Member.id != mid).first():
            return jsonify({'error': '此手機號碼已被其他會員使用'}), 400

    if 'name'  in d: m.name  = (d['name'] or '').strip()
    if 'email' in d: m.email = new_email
    if 'phone' in d: m.phone = new_phone
    if 'show_member_area' in d: m.show_member_area = bool(d['show_member_area'])
    if d.get('password'):
        m.set_password(d['password'].strip())
    db.session.commit()
    return jsonify({'success': True, 'member': member_admin_dict(m)})


@app.route('/admin/api/members', methods=['POST'])
def admin_create_member():
    """後台新增會員（後台建立者視為已驗證）"""
    err = require_perm('members.create')
    if err: return err
    d = request.get_json() or {}
    name  = (d.get('name') or '').strip()[:50]
    email = (d.get('email') or '').strip().lower()[:100] or None
    phone = (d.get('phone') or '').strip().replace('-', '').replace(' ', '')[:20] or None
    pw    = (d.get('password') or '').strip()
    if not name:
        return jsonify({'error': '請填寫姓名'}), 400
    if not email and not phone:
        return jsonify({'error': 'Email 與手機至少填一項'}), 400
    if email and Member.query.filter_by(email=email).first():
        return jsonify({'error': '此 Email 已被其他會員使用'}), 400
    if phone and Member.query.filter_by(phone=phone).first():
        return jsonify({'error': '此手機號碼已被其他會員使用'}), 400
    if pw and len(pw) < 6:
        return jsonify({'error': '密碼至少 6 碼'}), 400
    m = Member(name=name, email=email, phone=phone,
               is_verified_email=True if email else None, is_verified_phone=bool(phone))
    if pw:
        m.set_password(pw)
    db.session.add(m)
    db.session.commit()
    return jsonify({'success': True, 'member': member_admin_dict(m)}), 201


@app.route('/admin/api/members/<int:mid>', methods=['DELETE'])
def admin_delete_member(mid):
    err = require_perm('members.delete')
    if err: return err
    m = Member.query.get_or_404(mid)
    _conds = [c for c in [Booking.customer_phone == m.phone if m.phone else None,
                          Booking.customer_email == m.email if m.email else None,
                          Booking.line_user_id == m.line_user_id if m.line_user_id else None] if c is not None]
    if _conds and request.args.get('force') != '1':
        _today = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime('%Y-%m-%d')
        _n = Booking.query.filter(db.or_(*_conds), Booking.date >= _today,
                                  Booking.status.in_(['pending', 'confirmed'])).count()
        if _n:
            return jsonify({'error': f'此會員還有 {_n} 筆尚未使用的預約，請先取消或完成這些預約再刪除', 'future_bookings': _n}), 400
    _purge_member(m)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/admin/api/members/<int:mid>/bookings', methods=['GET'])
def admin_member_bookings(mid):
    err = require_perm('members.bookings')
    if err: return err
    m = Member.query.get_or_404(mid)
    conditions = []
    if m.phone: conditions.append(Booking.customer_phone == m.phone)
    if m.email: conditions.append(Booking.customer_email == m.email)
    if not conditions:
        return jsonify([])
    bookings = Booking.query.filter(db.or_(*conditions))\
        .order_by(Booking.date.desc(), Booking.start_time.desc()).all()
    out = [b.to_dict() for b in bookings]
    if not _can_see_member_contact():
        for x in out:
            x['customer_email'], x['customer_phone'] = _mask_email(x['customer_email']), _mask_phone(x['customer_phone'])
    return jsonify(out)

# ─────────────────────────────────────────────
# Admin — Blocked Slots
# ─────────────────────────────────────────────

@app.route('/admin/api/blocked-slots', methods=['GET'])
def admin_get_blocked_slots():
    err = check_admin()
    if err: return err
    from datetime import datetime as _dt
    date_from = request.args.get('from', _dt.now().strftime('%Y-%m-%d'))
    date_to   = request.args.get('to', '')
    room_id   = request.args.get('room_id')
    q = BlockedSlot.query.filter(BlockedSlot.date >= date_from)
    if date_to:
        q = q.filter(BlockedSlot.date <= date_to)
    if room_id:
        q = q.filter((BlockedSlot.room_id == int(room_id)) | (BlockedSlot.room_id.is_(None)))
    slots = q.order_by(BlockedSlot.date, BlockedSlot.start_time).all()
    return jsonify([s.to_dict() for s in slots])

@app.route('/admin/api/blocked-slots', methods=['POST'])
def admin_add_blocked_slot():
    err = check_admin()
    if err: return err
    d = request.get_json()
    slots_data = d.get('slots', [])
    if not slots_data:
        slots_data = [d]
    for _s in slots_data:
        if not _valid_date(_s.get('date')):
            return jsonify({'error': '請選擇正確的日期'}), 400
        if not _TIME_RE.match(str(_s.get('start_time', ''))) or not _TIME_RE.match(str(_s.get('end_time', ''))):
            return jsonify({'error': '時間格式錯誤'}), 400
        if _s['end_time'] <= _s['start_time']:
            return jsonify({'error': '結束時間必須晚於開始時間'}), 400
    created = []
    for s in slots_data:
        bs = BlockedSlot(
            room_id    = s.get('room_id') or None,
            date       = s['date'],
            start_time = s['start_time'],
            end_time   = s['end_time'],
            reason     = s.get('reason', ''),
        )
        db.session.add(bs)
        created.append(bs)
    db.session.commit()
    return jsonify({'success': True, 'count': len(created)}), 201

@app.route('/admin/api/blocked-slots/<int:bid>', methods=['PUT'])
def admin_update_blocked_slot(bid):
    """編輯封鎖時段（日期、時間、空間、原因）"""
    err = check_admin()
    if err: return err
    bs = BlockedSlot.query.get_or_404(bid)
    d = request.get_json() or {}
    import re as _re
    date_s = (d.get('date') or bs.date).strip()
    st = (d.get('start_time') or bs.start_time).strip()
    et = (d.get('end_time') or bs.end_time).strip()
    if not _re.match(r'^\d{4}-\d{2}-\d{2}$', date_s) or not _re.match(r'^\d{2}:\d{2}$', st) or not _re.match(r'^\d{2}:\d{2}$', et):
        return jsonify({'error': '日期或時間格式錯誤'}), 400
    if et <= st:
        return jsonify({'error': '結束時間必須晚於開始時間'}), 400
    bs.date, bs.start_time, bs.end_time = date_s, st, et
    if 'room_id' in d:
        bs.room_id = int(d['room_id']) if d.get('room_id') else None
    if 'reason' in d:
        bs.reason = (d.get('reason') or '').strip()[:200]
    db.session.commit()
    return jsonify({'success': True, 'slot': bs.to_dict()})


@app.route('/admin/api/blocked-slots/<int:bid>', methods=['DELETE'])
def admin_delete_blocked_slot(bid):
    err = check_admin()
    if err: return err
    bs = BlockedSlot.query.get_or_404(bid)
    db.session.delete(bs)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/admin/api/blocked-slots/bulk-delete', methods=['POST'])
def admin_bulk_delete_blocked_slots():
    err = check_admin()
    if err: return err
    ids = request.get_json().get('ids', [])
    BlockedSlot.query.filter(BlockedSlot.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({'success': True})


# ─────────────────────────────────────────────
# Health Check（供 UptimeRobot / Render ping 用）
# ─────────────────────────────────────────────
def _chat_widget_on():
    """網站客服視窗是否開放（後台「顯示前台聊天助理視窗」）。關閉時所有客服入口與 API 都停用。"""
    return (SiteContent.get('show_chat_widget') or '0') == '1'


def _ai_reply_on():
    """AI 自動回覆是否開啟（後台「AI 自動回覆」，網站與 LINE 共用）。關閉時只回覆 Q&A 固定內容。"""
    return (SiteContent.get('ai_auto_reply') or '1') != '0'


_AI_OFF_REPLY = '已收到您的訊息，客服人員將盡快回覆您，謝謝！'


@app.route('/api/ai-chat', methods=['POST'])
def ai_chat():
    """AI 預約助理 - 使用 OpenAI API"""
    if not _chat_widget_on():
        return jsonify({'error': '線上客服目前未開放'}), 403

    data = request.get_json() or {}
    messages = [m for m in (data.get('messages') or []) if isinstance(m, dict)][-12:]
    for m in messages:
        m['content'] = str(m.get('content', ''))[:1000]
    # 前台送來的 system 只取前 2000 字，避免被拿來當免費的 AI 服務
    system_prompt = str(data.get('system', '') or '')[:2000]

    # 將後台 Q&A 規則注入 system prompt，確保與 LINE bot 回覆一致
    qa_rules = _get_qa_rules_text()
    if qa_rules:
        system_prompt = system_prompt + '\n\n' + qa_rules if system_prompt else qa_rules

    # 限制 messages 長度，避免 token 過多
    messages = messages[-10:]  # 最多保留最近 10 則

    # 驗證格式
    for m in messages:
        if m.get('role') not in ('user', 'assistant'):
            return jsonify({'error': '訊息格式錯誤'}), 400
        if len(str(m.get('content', ''))) > 500:
            return jsonify({'error': '訊息過長'}), 400

    # ── 優先比對後台 Q&A 關鍵字（與 LINE bot 共用同一份設定）──
    last_user_text = ''
    for m in reversed(messages):
        if m.get('role') == 'user':
            last_user_text = str(m.get('content', ''))
            break
    if last_user_text:
        try:
            qa_items = LineQA.query.filter_by(is_active=True).order_by(
                LineQA.sort_order, LineQA.id).all()
            for qa in qa_items:
                for kw in qa.keywords.split(','):
                    kw = kw.strip()
                    if kw and kw in last_user_text:
                        return jsonify({'reply': qa.reply})
        except Exception as e:
            print(f'[web ai-chat Q&A match error] {e}')

    # AI 自動回覆關閉（或未設定 AI）：不讓 AI 產生內容
    if not _ai_reply_on() or not OPENAI_API_KEY:
        return jsonify({'reply': _AI_OFF_REPLY})
 
    payload = {
        'model': 'gpt-4o-mini',
        'max_tokens': 400,
        'temperature': 0.7,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            *messages
        ]
    }
 
    try:
        resp = http_requests.post(
            'https://api.openai.com/v1/chat/completions',
            headers={
                'Authorization': f'Bearer {OPENAI_API_KEY}',
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=20
        )
        if resp.status_code != 200:
            err = resp.json().get('error', {}).get('message', '服務暫時無法使用')
            return jsonify({'error': err}), 502
 
        reply = resp.json()['choices'][0]['message']['content'].strip()
        return jsonify({'reply': reply})
 
    except Exception as e:
        print(f'[AI chat error] {e}')
        return jsonify({'error': '連線逾時，請稍後再試'}), 503
 
 
@app.route('/health')
def health_check():
    
    return jsonify({'status': 'ok', 'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}), 200


# ─────────────────────────────────────────────
# Member — 優惠券 / 點數 / 消費紀錄
# ─────────────────────────────────────────────

def _get_current_member():
    mid = session.get('member_id')
    if not mid: return None
    return Member.query.get(mid)

@app.route('/api/member/coupons', methods=['GET'])
def member_get_coupons():
    m = _get_current_member()
    if not m: return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(m, 'coupons'): return jsonify({'error': '此功能尚未開放'}), 403
    mcs = MemberCoupon.query.filter_by(member_id=m.id).order_by(MemberCoupon.created_at.desc()).all()
    result = []
    for mc in mcs:
        c = Coupon.query.get(mc.coupon_id)
        if not c: continue
        result.append({**c.to_dict(), 'is_used': mc.is_used,
                       'used_at': mc.used_at.strftime('%Y-%m-%d') if mc.used_at else '',
                       'claimed_at': mc.created_at.strftime('%Y-%m-%d') if mc.created_at else ''})
    return jsonify(result)

@app.route('/api/coupon/validate', methods=['GET'])
def coupon_validate():
    """驗證優惠碼是否可用，回傳折扣資訊（不需登入，但登入後會驗證是否已領取）"""
    code = request.args.get('code', '').strip().upper()
    amount = float(request.args.get('amount', 0) or 0)
    if not code:
        return jsonify({'valid': False, 'error': '請輸入優惠碼'}), 400
    c = Coupon.query.filter_by(code=code, is_active=True).first()
    if not c:
        return jsonify({'valid': False, 'error': '優惠碼不存在或已停用'}), 404
    today = tw_now().strftime('%Y-%m-%d')
    if c.start_date and today < c.start_date:
        return jsonify({'valid': False, 'error': f'優惠券 {c.start_date} 才開始'}), 400
    if c.end_date and today > c.end_date:
        return jsonify({'valid': False, 'error': '優惠券已過期'}), 400
    if c.max_uses and c.used_count >= c.max_uses:
        return jsonify({'valid': False, 'error': '優惠券已達使用上限'}), 400
    # 登入會員：確認是否已領取、是否已用過
    mid = session.get('member_id')
    member = Member.query.get(mid) if mid else None
    if mid:
        mc = MemberCoupon.query.filter_by(member_id=mid, coupon_id=c.id).first()
        if mc and mc.is_used:
            return jsonify({'valid': False, 'error': '您已使用過此優惠券'}), 400
    # 會員等級限制（與訂單建立時的檢查一致）
    if c.min_tier:
        _tier = _calc_member_tier(member) if member else 'white'
        _need = norm_tier(c.min_tier)
        if TIER_ORDER.get(_tier, 0) < TIER_ORDER.get(_need, 0):
            _label = TIER_LABELS.get(_need, _need)
            return jsonify({'valid': False, 'error': f'此優惠券限{_label}以上會員使用'}), 400
    # 首次預約限定
    if c.first_booking_only and member:
        _conds = []
        if member.phone: _conds.append(Booking.customer_phone == member.phone)
        if member.email: _conds.append(Booking.customer_email == member.email)
        if _conds:
            from sqlalchemy import or_ as _or
            _existing = Booking.query.filter(_or(*_conds)).filter(
                Booking.status != 'cancelled').count()
            if _existing > 0:
                return jsonify({'valid': False, 'error': '此優惠券僅限首次預約使用'}), 400
    # 限定會議室
    _room_id = request.args.get('room_id', '').strip()
    if c.room_ids and _room_id:
        _allowed = [r.strip() for r in c.room_ids.split(',') if r.strip()]
        if _room_id not in _allowed:
            return jsonify({'valid': False, 'error': '此優惠券不適用於所選會議室'}), 400
    # 限定使用時段
    _start_t = request.args.get('start_time', '').strip()
    if c.valid_time_from and c.valid_time_to and _start_t:
        if not (c.valid_time_from <= _start_t <= c.valid_time_to):
            return jsonify({'valid': False,
                            'error': f'此優惠券僅限 {c.valid_time_from}–{c.valid_time_to} 時段使用'}), 400
    # 最低消費驗證
    if c.min_spend and amount > 0 and amount < c.min_spend:
        return jsonify({'valid': False,
                        'error': f'此優惠券需單筆消費滿 NT${int(c.min_spend)} 才可使用',
                        'min_spend': c.min_spend}), 400
    # 計算折扣
    if c.discount_type == 'percent':
        discount = round(amount * (c.discount_value / 100)) if amount > 0 else 0
        discount_str = f'{c.discount_value}% 折扣'
    else:
        discount = int(c.discount_value)
        discount_str = f'折抵 NT${discount}'
    final = max(0, int(amount) - discount) if amount > 0 else None
    return jsonify({
        'valid': True,
        'coupon': c.to_dict(),
        'discount': discount,
        'discount_str': discount_str,
        'final_price': final,
    })


@app.route('/api/member/coupons/claim', methods=['POST'])
def member_claim_coupon():
    m = _get_current_member()
    if not m: return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(m, 'coupons'): return jsonify({'error': '此功能尚未開放'}), 403
    code = (request.get_json() or {}).get('code', '').strip().upper()
    c = Coupon.query.filter_by(code=code, is_active=True).first()
    if not c: return jsonify({'error': '優惠碼不存在或已停用'}), 404
    today = tw_now().strftime('%Y-%m-%d')
    if c.start_date and today < c.start_date: return jsonify({'error': '優惠券尚未開始'}), 400
    if c.end_date and today > c.end_date: return jsonify({'error': '優惠券已過期'}), 400
    if MemberCoupon.query.filter_by(member_id=m.id, coupon_id=c.id).first():
        return jsonify({'error': '您已領取此優惠券'}), 400
    if c.max_uses and c.used_count >= c.max_uses: return jsonify({'error': '優惠券已達使用上限'}), 400
    db.session.add(MemberCoupon(member_id=m.id, coupon_id=c.id))
    db.session.commit()
    return jsonify({'success': True, 'coupon': c.to_dict()})

@app.route('/api/member/points', methods=['GET'])
def member_get_points():
    m = _get_current_member()
    if not m: return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(m, 'points'): return jsonify({'error': '此功能尚未開放'}), 403
    txs = PointTransaction.query.filter_by(member_id=m.id).order_by(PointTransaction.created_at.desc()).limit(100).all()
    return jsonify({
        'balance': m.points or 0,
        'transactions': [{'id': t.id, 'type': t.type, 'points': t.points,
                          'amount': t.amount or 0,
                          'booking_id': t.booking_id,
                          'description': t.description,
                          'created_at': t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else ''} for t in txs]
    })

@app.route('/api/member/consumption', methods=['GET'])
def member_get_consumption():
    m = _get_current_member()
    if not m: return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(m, 'consumption'): return jsonify({'error': '此功能尚未開放'}), 403
    cond = []
    if m.phone: cond.append(Booking.customer_phone == m.phone)
    if m.email: cond.append(Booking.customer_email == m.email)
    if not cond: return jsonify([])
    from sqlalchemy import or_
    bookings = Booking.query.filter(or_(*cond)).order_by(Booking.created_at.desc()).limit(50).all()
    result = []
    for b in bookings:
        result.append({'id': b.id, 'booking_number': b.booking_number,
                       'room': b.room.name if b.room else '', 'date': b.date,
                       'start_time': b.start_time, 'end_time': b.end_time,
                       'total_price': b.total_price, 'status': b.status,
                       'created_at': b.created_at.strftime('%Y-%m-%d %H:%M') if b.created_at else ''})
    return jsonify(result)

# ─────────────────────────────────────────────
# Admin — 優惠券管理
# ─────────────────────────────────────────────

@app.route('/admin/api/coupons', methods=['GET'])
def admin_get_coupons():
    err = check_admin()
    if err: return err
    coupons = Coupon.query.order_by(Coupon.created_at.desc()).all()
    result = []
    for c in coupons:
        d = c.to_dict()
        d['claimed_count'] = MemberCoupon.query.filter_by(coupon_id=c.id).count()
        result.append(d)
    return jsonify(result)

@app.route('/admin/api/coupons', methods=['POST'])
def admin_create_coupon():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    code = d.get('code', '').strip().upper()
    if not code or not d.get('name'):
        return jsonify({'error': '請填寫優惠碼與名稱'}), 400
    _c0 = None
    _cd = {**({} if _c0 is None else {k: getattr(_c0, k) for k in ('discount_type', 'discount_value', 'start_date', 'end_date')}), **d}
    for _a in [('discount_value', 0, None, '折扣'), ('min_spend', 0, None, '最低消費'), ('max_uses', 0, None, '使用次數上限')]:
        _e = _num(_cd, *_a)
        if _e: return jsonify({'error': _e}), 400
    if 'discount_value' in d and float(d.get('discount_value') or 0) <= 0:
        return jsonify({'error': '折扣必須大於 0'}), 400
    if _cd.get('discount_type') == 'percent' and float(_cd.get('discount_value') or 0) > 100:
        return jsonify({'error': '百分比折扣不可超過 100'}), 400
    for _k in ('start_date', 'end_date'):
        if _cd.get(_k) and not _valid_date(_cd[_k]):
            return jsonify({'error': '日期格式錯誤'}), 400
    if _cd.get('start_date') and _cd.get('end_date') and _cd['end_date'] < _cd['start_date']:
        return jsonify({'error': '結束日期不可早於開始日期'}), 400

    if Coupon.query.filter_by(code=code).first():
        return jsonify({'error': '優惠碼已存在'}), 400
    c = Coupon(
        code=code, name=d['name'],
        description=d.get('description', ''),
        discount_type=d.get('discount_type', 'fixed'),
        discount_value=float(d.get('discount_value', 0)),
        min_spend=float(d.get('min_spend', 0)),
        max_uses=int(d.get('max_uses', 0)),
        start_date=d.get('start_date') or None,
        end_date=d.get('end_date') or None,
        is_active=bool(d.get('is_active', True)),
        min_tier=d.get('min_tier', ''),
        first_booking_only=bool(d.get('first_booking_only', False)),
        room_ids=d.get('room_ids', ''),
        valid_time_from=d.get('valid_time_from', ''),
        valid_time_to=d.get('valid_time_to', ''),
    )
    db.session.add(c)
    db.session.commit()
    return jsonify({'success': True, 'coupon': c.to_dict()})

@app.route('/admin/api/coupons/<int:cid>', methods=['PATCH'])
def admin_update_coupon(cid):
    err = check_admin()
    if err: return err
    c = Coupon.query.get_or_404(cid)
    d = request.get_json() or {}
    _c0 = c
    _cd = {**({} if _c0 is None else {k: getattr(_c0, k) for k in ('discount_type', 'discount_value', 'start_date', 'end_date')}), **d}
    for _a in [('discount_value', 0, None, '折扣'), ('min_spend', 0, None, '最低消費'), ('max_uses', 0, None, '使用次數上限')]:
        _e = _num(_cd, *_a)
        if _e: return jsonify({'error': _e}), 400
    if 'discount_value' in d and float(d.get('discount_value') or 0) <= 0:
        return jsonify({'error': '折扣必須大於 0'}), 400
    if _cd.get('discount_type') == 'percent' and float(_cd.get('discount_value') or 0) > 100:
        return jsonify({'error': '百分比折扣不可超過 100'}), 400
    for _k in ('start_date', 'end_date'):
        if _cd.get(_k) and not _valid_date(_cd[_k]):
            return jsonify({'error': '日期格式錯誤'}), 400
    if _cd.get('start_date') and _cd.get('end_date') and _cd['end_date'] < _cd['start_date']:
        return jsonify({'error': '結束日期不可早於開始日期'}), 400
    for f in ['name','description','discount_type','discount_value','min_spend','max_uses','start_date','end_date','is_active','min_tier','first_booking_only','room_ids','valid_time_from','valid_time_to']:
        if f in d: setattr(c, f, d[f])
    db.session.commit()
    return jsonify({'success': True, 'coupon': c.to_dict()})

@app.route('/admin/api/coupons/<int:cid>', methods=['DELETE'])
def admin_delete_coupon(cid):
    err = check_admin()
    if err: return err
    c = Coupon.query.get_or_404(cid)
    MemberCoupon.query.filter_by(coupon_id=c.id).delete()
    db.session.delete(c)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/admin/api/coupons/<int:cid>/issue', methods=['POST'])
def admin_issue_coupon(cid):
    err = check_admin()
    if err: return err
    c = Coupon.query.get_or_404(cid)
    d = request.get_json() or {}
    member_ids = d.get('member_ids', [])
    members = Member.query.filter(Member.id.in_(member_ids)).all() if member_ids else Member.query.all()
    issued = 0
    for m in members:
        if not MemberCoupon.query.filter_by(member_id=m.id, coupon_id=c.id).first():
            db.session.add(MemberCoupon(member_id=m.id, coupon_id=c.id))
            issued += 1
    db.session.commit()
    return jsonify({'success': True, 'issued': issued})

@app.route('/admin/api/members/<int:mid>/points', methods=['POST'])
def admin_adjust_points(mid):
    err = check_admin()
    if err: return err
    m = Member.query.get_or_404(mid)
    d = request.get_json() or {}
    _e = _num(d, 'points', -1000000, 1000000, '點數', integer=True)
    if _e: return jsonify({'error': _e}), 400
    pts = int(d.get('points', 0))
    if pts == 0:
        return jsonify({'error': '點數不可為 0'}), 400
    if pts < 0 and (m.points or 0) + pts < 0:
        return jsonify({'error': f'此會員目前只有 {m.points or 0} 點，無法扣除 {-pts} 點'}), 400
    desc = d.get('description', '後台調整')
    if pts == 0: return jsonify({'error': '點數不可為 0'}), 400
    m.points = max(0, (m.points or 0) + pts)
    db.session.add(PointTransaction(member_id=m.id, type='adjust', points=pts, description=desc))
    db.session.commit()
    return jsonify({'success': True, 'balance': m.points})


@app.route('/admin/api/members/<int:mid>/vip', methods=['PATCH'])
def admin_set_vip_card(mid):
    err = require_perm('members.vip')
    if err: return err
    m = Member.query.get_or_404(mid)
    d = request.get_json() or {}
    disc = int(d.get('vip_discount', 0))
    if disc < 0 or disc > 99:
        return jsonify({'error': '折扣需在 0~99 之間'}), 400
    m.vip_discount  = disc
    m.vip_card_note = (d.get('vip_card_note') or '').strip()[:200]
    db.session.commit()
    return jsonify({'success': True, 'member': member_admin_dict(m)})


@app.route('/admin/api/points/transactions', methods=['GET'])
def admin_points_transactions():
    err = check_admin()
    if err: return err
    mid = request.args.get('member_id')
    q = PointTransaction.query
    if mid:
        q = q.filter_by(member_id=int(mid))
    txs = q.order_by(PointTransaction.created_at.desc()).limit(200).all()
    result = []
    for t in txs:
        m = Member.query.get(t.member_id)
        result.append({
            'id': t.id,
            'member_id': t.member_id,
            'member_name': m.name if m else '—',
            'member_number': str(m.id).zfill(10) if m else '—',
            'type': t.type,
            'points': t.points,
            'description': t.description or '',
            'created_at': t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else '—',
        })
    return jsonify(result)


@app.route('/admin/api/consumption', methods=['GET'])
def admin_consumption():
    err = check_admin()
    if err: return err
    date_from = request.args.get('date_from', '')
    date_to   = request.args.get('date_to', '')
    status    = request.args.get('status', '')
    q = Booking.query.filter(Booking.status.notin_(['cancelled', 'no_show']))
    if date_from: q = q.filter(Booking.date >= date_from)
    if date_to:   q = q.filter(Booking.date <= date_to)
    if status:    q = q.filter_by(status=status)
    bookings = q.order_by(Booking.date.desc(), Booking.start_time.desc()).all()
    total_revenue = sum(b.total_price or 0 for b in bookings)
    return jsonify({
        'total_revenue': total_revenue,
        'count': len(bookings),
        'records': [b.to_dict() for b in bookings],
    })


# ─────────────────────────────────────────────
# 會員制度 / 分級設定 API
# ─────────────────────────────────────────────

# 會員等級：與後台「會員等級設定」、前台會員卡一致（白卡／綠卡／黑卡）
TIER_ORDER  = {'white': 0, 'green': 1, 'black': 2}
TIER_LABELS = {'white': '白卡', 'green': '綠卡', 'black': '黑卡'}
_LEGACY_TIERS = {'normal': 'white', 'silver': 'green', 'gold': 'black', 'platinum': 'black'}   # 舊資料的等級代碼


def norm_tier(t):
    return _LEGACY_TIERS.get(t or '', t or '')


# 數值設定（後台可改；留空＝用預設值）
_TIER_NUMBERS = {
    'tier_green_threshold':        '6000',
    'tier_black_threshold':        '20000',
    'tier_pts_rate_white':         '1',
    'tier_pts_rate_green':         '1.5',
    'tier_pts_rate_black':         '2',
    'tier_join_coupon_amount':     '50',
    'tier_join_coupon_min':        '500',
    'tier_bday_white_amount':      '50',
    'tier_bday_white_min':         '499',
    'tier_bday_green_amount':      '100',
    'tier_bday_green_min':         '1000',
    'tier_bday_black_amount':      '150',
    'tier_bday_black_min':         '1500',
    'tier_green_booking_discount': '95',
    'tier_black_booking_discount': '90',
    'tier_green_validity_years':   '2',
    'tier_black_validity_years':   '2',
    'tier_white_inactive_years':   '5',
    'tier_store_discount':         '85',
    'tier_weekly_discount_min':    '777',
    'tier_movie_ticket_price':     '250',
    'tier_movie_ticket_limit':     '4',
    'tier_points_expiry_months':   '24',
    'tier_points_redeem_rate':     '100',
}
_OLD_JOIN_DESC = '即日起於本平台完成會員註冊，立即成為一般會員，享有各通路會員權益、消費累點等服務。依照累計消費金額自動升等為銀卡、金卡或白金會員，享有更多專屬權益。'
_TIER_DEFAULTS = {
    **_TIER_NUMBERS,
    'tier_join_desc':              '即日起於本平台完成會員註冊，立即成為白卡會員，享有各通路會員權益、消費累點等服務。依照累計消費金額自動升等為綠卡或黑卡會員，享有更多專屬權益。',
    'tier_terms_management':       '本平台保留修改、終止會員資格之權利，如有重大違規行為（惡意刷單、盜用帳號等），本平台得立即終止會籍並沒收點數及優惠券。',
    'tier_terms_points':           '點數不可轉讓、不可兌換現金。點數有效期限依本平台規定，逾期點數自動歸零。每筆消費之點數將於發票開立後 2 個工作日內歸戶。',
    'tier_terms_coupons':          '優惠券限會員本人使用，不得轉售或轉讓。各優惠券使用限制以券面標示為準，逾期不補發。',
    'tier_terms_upgrade':          '升等以實際消費金額（不含點數折抵、優惠券折抵部分）為計算基準。跨等級時，舊等級剩餘點數及優惠券保留至有效期限為止。',
    'tier_terms_modification':     '本平台得依業務需要修改本服務條款，修改後將公告於官網及 APP，修改後繼續使用本服務，視為同意修改後之條款。',
    # 條款頁的標題與說明文字：預設留空，由前台顯示內建文字
    **{f'tier_{k}': '' for k in (
        'tbl_sec_join_gift', 'tbl_sec_bday_gift', 'tbl_sec_channel', 'tbl_sec_pts',
        'tbl_row_upgrade', 'tbl_row_bday_lottery', 'tbl_row_space_disc', 'tbl_row_pts_rate', 'tbl_row_vip_svc',
        'sec_white_overview', 'sec_white_channel', 'sec_upgrade_qual', 'sec_channel', 'sec_bday', 'sec_pts',
        'desc_white_register', 'desc_bday_lottery', 'desc_vip_service', 'hint_white', 'hint_green', 'hint_black')},
}


def _get_all_tier_settings():
    out = {k.replace('tier_', '', 1): SiteContent.get(k) or v for k, v in _TIER_DEFAULTS.items()}
    if out['join_desc'] == _OLD_JOIN_DESC:   # 舊版預設文字提到已不存在的銀卡／金卡／白金
        out['join_desc'] = _TIER_DEFAULTS['tier_join_desc']
    return out


def _validate_tier_settings(d):
    for key in _TIER_NUMBERS:
        k = key.replace('tier_', '', 1)
        if (_e := _num(d, k, 0, 1e9, k)): return _e
    cur = _get_all_tier_settings()
    green, black = (float(d.get(k) or (_TIER_DEFAULTS[f'tier_{k}'] if k in d else cur[k])) for k in ('green_threshold', 'black_threshold'))
    if green <= 0 or black <= green:
        return '黑卡門檻必須大於綠卡門檻，且兩者都要大於 0'
    return ''


def _calc_member_tier(member, ts=None):
    """依累計消費金額計算會員等級（white/green/black），與前台會員卡的算法一致。
    來源：①已確認／已完成的預約金額 ②掃碼累點的 amount 欄位。
    """
    ts = ts or _get_all_tier_settings()

    from sqlalchemy import or_
    booking_total = 0
    cond = []
    if member.phone: cond.append(Booking.customer_phone == member.phone)
    if member.email: cond.append(Booking.customer_email == member.email)
    if cond:
        booking_total = db.session.query(func.sum(Booking.total_price)).filter(
            or_(*cond), Booking.status.in_(['confirmed', 'completed'])
        ).scalar() or 0

    # ② 掃碼累點消費（amount > 0 表示有記錄消費金額）
    scan_total = db.session.query(func.sum(PointTransaction.amount)).filter(
        PointTransaction.member_id == member.id,
        PointTransaction.type == 'earn',
        PointTransaction.amount > 0,
        PointTransaction.booking_id == None  # noqa: E711 只取掃碼，排除預約
    ).scalar() or 0

    total = booking_total + scan_total
    if total >= float(ts['black_threshold']): return 'black'
    if total >= float(ts['green_threshold']): return 'green'
    return 'white'

def _get_tier_pts_rate(tier):
    """取得該等級的點數倍率。"""
    ts = _get_all_tier_settings()
    return float(ts.get(f'pts_rate_{tier}') or 1)

@app.route('/api/tier-settings', methods=['GET'])
def public_tier_settings():
    return jsonify(_get_all_tier_settings())


@app.route('/admin/api/tier-settings', methods=['GET', 'POST'])
def admin_tier_settings():
    err = check_admin()
    if err: return err
    if request.method == 'GET':
        return jsonify(_get_all_tier_settings())
    d = request.get_json() or {}
    if (_e := _validate_tier_settings(d)): return jsonify({'error': _e}), 400
    for bare_key, default in _TIER_DEFAULTS.items():
        full_key = bare_key
        val = d.get(bare_key.replace('tier_', '', 1))
        if val is None:
            val = d.get(bare_key)
        if val is not None:
            obj = SiteContent.query.filter_by(key=full_key).first()
            if obj:
                obj.value = str(val)
            else:
                db.session.add(SiteContent(key=full_key, value=str(val)))
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/membership/stats', methods=['GET'])
def admin_membership_stats():
    err = check_admin()
    if err: return err
    ts = _get_all_tier_settings()
    out = {t: 0 for t in TIER_ORDER}
    members = Member.query.filter_by(is_blocked=False).all()
    for m in members:
        out[_calc_member_tier(m, ts)] += 1
    return jsonify({**out, 'total': len(members)})


# ─────────────────────────────────────────────
# 掃碼累點 API
# ─────────────────────────────────────────────

@app.route('/api/member/carrier', methods=['GET', 'POST'])
def member_carrier():
    m = _get_current_member()
    if not m:
        return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(m, 'carrier'):
        return jsonify({'error': '此功能尚未開放'}), 403
    if request.method == 'GET':
        return jsonify({'carrier_code': m.carrier_code or ''})
    d = request.get_json() or {}
    code = d.get('carrier_code', '').strip().upper()
    if code and not __import__('re').match(r'^/[0-9A-Z\.\-\+]{7}$', code):
        return jsonify({'error': '格式錯誤，請輸入 / 開頭的 8 碼（例：/ABC1234）'}), 400
    m.carrier_code = code
    db.session.commit()
    return jsonify({'success': True, 'carrier_code': m.carrier_code or ''})


@app.route('/admin/api/scan/config', methods=['GET'])
def scan_get_config():
    err = check_admin()
    if err: return err
    per = float(SiteContent.get('points_per_amount') or '10') or 10
    instructions = SiteContent.get('barcode_instructions') or ''
    return jsonify({'points_per_amount': per, 'barcode_instructions': instructions})


@app.route('/admin/api/scan/member', methods=['GET'])
def scan_lookup_member():
    err = check_admin()
    if err: return err
    code = request.args.get('code', '').strip()
    if not code:
        return jsonify({'error': '請輸入或掃描條碼'}), 400
    try:
        mid = int(code)
    except ValueError:
        return jsonify({'error': '無效條碼格式'}), 400
    m = Member.query.get(mid)
    if not m:
        return jsonify({'error': '查無此會員，請確認條碼是否正確'}), 404
    if m.is_blocked:
        return jsonify({'error': f'此會員已停用（{m.block_reason or ""}）'}), 403
    return jsonify({
        'id': m.id,
        'name': m.name,
        'phone': m.phone or '',
        'email': m.email or '',
        'points': m.points or 0,
        'member_number': str(m.id).zfill(10),
        'created_at': m.created_at.strftime('%Y-%m-%d') if m.created_at else '',
    })


@app.route('/admin/api/scan/earn-points', methods=['POST'])
def scan_earn_points():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    mid = d.get('member_id')
    amount = float(d.get('amount', 0))
    note = d.get('note', '').strip()
    if not mid:
        return jsonify({'error': '缺少會員 ID'}), 400
    if amount <= 0:
        return jsonify({'error': '消費金額必須大於 0'}), 400
    m = Member.query.get(mid)
    if not m:
        return jsonify({'error': '查無此會員'}), 404
    per = float(SiteContent.get('points_per_amount') or '10') or 10
    base_pts = int(amount // per)
    if base_pts <= 0:
        return jsonify({'error': f'消費金額 NT${amount:.0f} 不足以獲得點數（每 NT${per:.0f} = 1 點）'}), 400
    tier = _calc_member_tier(m)
    rate = _get_tier_pts_rate(tier)
    pts  = max(0, int(base_pts * rate))
    tier_label = TIER_LABELS.get(tier, '')
    admin_name = session.get('admin_username', '管理員')
    desc = f'掃碼累點 NT${amount:.0f}（{tier_label} x{rate}，操作：{admin_name}）' + (f'【{note}】' if note else '')
    m.points = (m.points or 0) + pts
    db.session.add(PointTransaction(
        member_id=m.id, type='earn', points=pts,
        amount=int(amount), description=desc
    ))
    db.session.commit()
    return jsonify({
        'success': True,
        'member_name': m.name,
        'earned': pts,
        'new_balance': m.points,
        'description': desc,
        'points_rate': per,
        'tier': tier,
        'tier_rate': rate,
    })


@app.route('/admin/api/scan/history', methods=['GET'])
def scan_history():
    err = check_admin()
    if err: return err
    q         = request.args.get('q', '').strip()
    date_from = request.args.get('date_from', '').strip()
    date_to   = request.args.get('date_to', '').strip()
    query = PointTransaction.query.filter(PointTransaction.description.like('掃碼累點%'))
    if date_from:
        try:
            query = query.filter(PointTransaction.created_at >= __import__('datetime').datetime.strptime(date_from, '%Y-%m-%d'))
        except ValueError:
            pass
    if date_to:
        try:
            import datetime as _dt
            query = query.filter(PointTransaction.created_at < _dt.datetime.strptime(date_to, '%Y-%m-%d') + _dt.timedelta(days=1))
        except ValueError:
            pass
    has_filter = bool(q or date_from or date_to)
    query = query.order_by(PointTransaction.created_at.desc())
    if not has_filter:
        query = query.limit(50)
    txs = query.all()
    if q:
        ql = q.lower()
        member_cache = {}
        def _get_member(mid):
            if mid not in member_cache:
                member_cache[mid] = Member.query.get(mid)
            return member_cache[mid]
        txs = [t for t in txs if ql in (_get_member(t.member_id).name or '').lower()
               or ql in (_get_member(t.member_id).phone or '').lower()
               or ql in (t.description or '').lower()]
    result = []
    mid_cache = {}
    for t in txs:
        if t.member_id not in mid_cache:
            mid_cache[t.member_id] = Member.query.get(t.member_id)
        m = mid_cache[t.member_id]
        result.append({
            'id': t.id,
            'member_id': t.member_id,
            'member_name': m.name if m else '—',
            'member_phone': m.phone if m else '',
            'points': t.points,
            'description': t.description,
            'created_at': t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else '',
        })
    return jsonify(result)


# ─────────────────────────────────────────────
# 點數兌換 API（前台）
# ─────────────────────────────────────────────

@app.route('/api/redemption/items', methods=['GET'])
def get_redemption_items():
    category = request.args.get('category', '')
    q = RedemptionItem.query.filter_by(is_active=True)
    if category:
        q = q.filter_by(category=category)
    items = q.order_by(RedemptionItem.sort_order, RedemptionItem.id).all()
    categories = db.session.query(RedemptionItem.category).filter_by(is_active=True).distinct().all()
    return jsonify({
        'items': [i.to_dict() for i in items],
        'categories': ['全部'] + [c[0] for c in categories if c[0]],
    })


@app.route('/api/redemption/redeem', methods=['POST'])
def redeem_item():
    mid = session.get('member_id')
    if not mid:
        return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(Member.query.get(mid), 'redemption'):
        return jsonify({'error': '此功能尚未開放'}), 403
    d = request.get_json() or {}
    item_id = d.get('item_id')
    if not item_id:
        return jsonify({'error': '缺少商品 ID'}), 400
    item = RedemptionItem.query.get(item_id)
    if not item or not item.is_active:
        return jsonify({'error': '商品不存在或已下架'}), 404
    if item.stock == 0:
        return jsonify({'error': '商品已售完'}), 400
    m = Member.query.get(mid)
    if not m:
        return jsonify({'error': '會員不存在'}), 404
    if (m.points or 0) < item.points_cost:
        return jsonify({'error': f'點數不足，需要 {item.points_cost} 點，目前餘額 {m.points or 0} 點'}), 400
    # 扣點
    m.points = (m.points or 0) - item.points_cost
    if item.stock > 0:
        item.stock -= 1
    record = RedemptionRecord(
        member_id=m.id, item_id=item.id,
        item_name=item.name, points_cost=item.points_cost,
        status='pending'
    )
    db.session.add(record)
    db.session.add(PointTransaction(
        member_id=m.id, type='spend', points=-item.points_cost,
        description=f'兌換：{item.name}'
    ))
    db.session.commit()
    return jsonify({'success': True, 'new_balance': m.points, 'record_id': record.id})


@app.route('/api/redemption/history', methods=['GET'])
def get_redemption_history():
    mid = session.get('member_id')
    if not mid:
        return jsonify({'error': '請先登入'}), 401
    if not member_module_enabled(Member.query.get(mid), 'redemption'):
        return jsonify({'error': '此功能尚未開放'}), 403
    records = (RedemptionRecord.query
               .filter_by(member_id=mid)
               .order_by(RedemptionRecord.created_at.desc())
               .limit(50).all())
    return jsonify([r.to_dict() for r in records])


# ─────────────────────────────────────────────
# 點數兌換 API（後台管理）
# ─────────────────────────────────────────────

@app.route('/admin/api/redemption/items', methods=['GET'])
def admin_get_redemption_items():
    err = check_admin()
    if err: return err
    items = RedemptionItem.query.order_by(RedemptionItem.sort_order, RedemptionItem.id).all()
    return jsonify([i.to_dict() for i in items])


@app.route('/admin/api/redemption/items', methods=['POST'])
def admin_create_redemption_item():
    err = check_admin()
    if err: return err
    d = request.get_json() or {}
    if not d.get('name', '').strip():
        return jsonify({'error': '請填寫商品名稱'}), 400
    if not d.get('points_cost') or int(d['points_cost']) <= 0:
        return jsonify({'error': '請填寫正確的點數'}), 400
    item = RedemptionItem(
        name=d['name'].strip(),
        category=d.get('category', '其他').strip(),
        description=d.get('description', '').strip(),
        points_cost=int(d['points_cost']),
        stock=int(d.get('stock', -1)),
        image_url=d.get('image_url', '').strip(),
        sort_order=int(d.get('sort_order', 0)),
        is_active=d.get('is_active', True),
    )
    db.session.add(item)
    db.session.commit()
    return jsonify(item.to_dict()), 201


@app.route('/admin/api/redemption/items/<int:item_id>', methods=['PUT'])
def admin_update_redemption_item(item_id):
    err = check_admin()
    if err: return err
    item = RedemptionItem.query.get(item_id)
    if not item:
        return jsonify({'error': '商品不存在'}), 404
    d = request.get_json() or {}
    for field in ('name', 'category', 'description', 'image_url'):
        if field in d:
            setattr(item, field, str(d[field]).strip())
    for field in ('points_cost', 'stock', 'sort_order'):
        if field in d:
            setattr(item, field, int(d[field]))
    if 'is_active' in d:
        item.is_active = bool(d['is_active'])
    db.session.commit()
    return jsonify(item.to_dict())


@app.route('/admin/api/redemption/items/<int:item_id>', methods=['DELETE'])
def admin_delete_redemption_item(item_id):
    err = check_admin()
    if err: return err
    item = RedemptionItem.query.get(item_id)
    if not item:
        return jsonify({'error': '商品不存在'}), 404
    if RedemptionRecord.query.filter_by(item_id=item.id).first():
        # 已有會員兌換過：保留紀錄，改為停用（前台不再顯示）
        item.is_active = False
        db.session.commit()
        return jsonify({'success': True, 'deactivated': True,
                        'message': '此商品已有兌換紀錄，已改為「停用」以保留會員的兌換紀錄'})
    db.session.delete(item)
    db.session.commit()
    return jsonify({'success': True})


@app.route('/admin/api/redemption/records', methods=['GET'])
def admin_get_redemption_records():
    err = check_admin()
    if err: return err
    records = (RedemptionRecord.query
               .order_by(RedemptionRecord.created_at.desc())
               .limit(200).all())
    result = []
    for r in records:
        d = r.to_dict()
        if r.member:
            d['member_name'] = r.member.name
            d['member_phone'] = r.member.phone or ''
        result.append(d)
    return jsonify(result)


@app.route('/admin/api/redemption/records/<int:record_id>', methods=['PATCH'])
def admin_update_redemption_record(record_id):
    err = check_admin()
    if err: return err
    rec = RedemptionRecord.query.get(record_id)
    if not rec:
        return jsonify({'error': '紀錄不存在'}), 404
    d = request.get_json() or {}
    if 'status' in d:
        rec.status = d['status']
    if 'note' in d:
        rec.note = str(d['note']).strip()
    db.session.commit()
    return jsonify(rec.to_dict())


# ─────────────────────────────────────────────
# 兌換商品圖片上傳
# ─────────────────────────────────────────────

@app.route('/admin/api/redemption/upload-image', methods=['POST'])
def admin_upload_redemption_image():
    err = check_admin()
    if err: return err
    url, uerr = store_upload(request.files.get('image'), 'redemption_')
    if not url:
        return jsonify({'error': uerr}), 400
    return jsonify({'url': url})


# gunicorn --preload：遷移在主程序跑一次，fork 前釋放連線池，避免 worker 共用連線
with app.app_context():
    db.engine.dispose()


if __name__ == '__main__':
    print('\n會議室預約系統啟動中...')
    print('   前台預約：http://localhost:5000')
    print('   管理後台：http://localhost:5000/admin')
    print('   LINE Webhook：http://localhost:5000/webhook/line')
    print(f'  管理密碼：{ADMIN_PASSWORD}\n')
    app.run(debug=True, port=5000)