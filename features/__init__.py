"""新功能模組：與 app.py 分開維護（後台操作紀錄、自動化、線上付款、SEO／隱私權）。

app.py 在建立資料表之前 `import features`。
"""
import app as A

from . import common, audit, automation, payments, seo_privacy, email_log, limits, suspend, noshow, permissions, sync, benefits  # noqa: F401

# 提供給 app.py 呼叫的函式
A.after_booking_created = automation.after_booking_created
A.render_v2_index = seo_privacy.render_v2_index
A.v2_enabled = seo_privacy.v2_enabled
A.check_booking_limits = limits.check
A.member_block_msg = suspend.block_msg
A.member_block_until = suspend.until_date

for _n in ('membership', 'membership_dict', 'auto_discount', 'coupon_off', 'check_coupon', 'coupon_end', 'consume_coupon', 'grant_join',
           'grant_birthday', 'expiring_points', 'store_coupons', 'on_member_purge'):
    setattr(A, _n, getattr(benefits, _n))

# 舊資料庫補欄位
with A.app.app_context():
    if common.ensure_columns('coupons', {'issue_only': 'BOOLEAN DEFAULT FALSE', 'store_only': 'BOOLEAN DEFAULT FALSE'}):
        # 入會禮改由系統依設定發放；舊的 WELCOME100 只保留給已領取的會員，避免新會員重複領兩份
        A.db.session.execute(A.db.text("UPDATE coupons SET issue_only = TRUE WHERE code = 'WELCOME100'"))
        A.db.session.commit()
    common.ensure_columns('member_coupons', {'expires_on': "VARCHAR(10) DEFAULT ''"})
    common.ensure_columns('bookings', {
        'reminder_sent_at': 'TIMESTAMP',
        'payment_status':   "VARCHAR(20) DEFAULT ''",
        'payment_amount':   'INTEGER DEFAULT 0',
        'paid_at':          'TIMESTAMP',
        'payment_ref':      "VARCHAR(40) DEFAULT ''",
        'payment_method':   "VARCHAR(40) DEFAULT ''",
    })
    common.ensure_columns('members', {'privacy_agreed_at': 'TIMESTAMP', 'block_until': "VARCHAR(10) DEFAULT ''"})
    common.write_cron_token_file()
