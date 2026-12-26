"""新功能模組：與 app.py 分開維護（後台操作紀錄、自動化、線上付款、SEO／隱私權）。

app.py 在建立資料表之前 `import features`。
"""
import app as A

from . import common, audit, automation, payments, seo_privacy, email_log, limits, suspend, noshow, permissions, sync  # noqa: F401

# 提供給 app.py 呼叫的函式
A.after_booking_created = automation.after_booking_created
A.render_v2_index = seo_privacy.render_v2_index
A.v2_enabled = seo_privacy.v2_enabled
A.check_booking_limits = limits.check
A.member_block_msg = suspend.block_msg
A.member_block_until = suspend.until_date

# 舊資料庫補欄位
with A.app.app_context():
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
