"""後台 API 權限：每一支 /admin/api/ 都要在 RULES 登記需要哪個頁面權限。

在 before_request 統一檢查，與選單看不看得到無關；沒登記的 API 一律只有超級管理員能用，
所以新增後台 API 時忘了登記只會「擋太嚴」，不會漏擋（tests/test_api.py 也會檢查）。
"""
from flask import request

import app as A

ANY = 'any'          # 登入即可（多頁共用、無敏感內容，或 view 內依權限過濾內容）
IN_VIEW = 'in_view'  # view 內已用 require_perm／require_superadmin 檢查

_B, _R, _BL = '/admin/api/bookings', '/admin/api/rooms', '/admin/api/blocked-slots'
_LU, _QA, _CH = '/admin/api/line-users', '/admin/api/line-qa', '/admin/api/chat/sessions'
_CP, _RD, _M, _AC = '/admin/api/coupons', '/admin/api/redemption', '/admin/api/members', '/admin/api/accounts'

# site-content 是多個頁面共用的設定表，依「欄位」決定屬於哪一頁；其餘都屬於「文字內容」
_CONTENT_PREFIX = [('line_', 'linecontent'), ('payment_', 'payment'), ('pff_', 'members'), ('tier_', 'tier')]
_CONTENT_KEYS = {'form_fields': 'formfields', 'points_per_amount': 'scan', 'barcode_instructions': 'scan'}


def content_key_perm(key):
    return _CONTENT_KEYS.get(key) or next((p for pre, p in _CONTENT_PREFIX if str(key).startswith(pre)), 'content')


def _site_content_write():
    d = request.get_json(silent=True)
    keys = d if isinstance(d, dict) else {}
    need = {content_key_perm(k) for k in keys} or {'content'}
    return next((e for e in (A.require_perm(p) for p in sorted(need)) if e), None)


def _room_update():
    """「封鎖時段」頁只會改每間的時段設定；其餘欄位需要「會議室管理」。"""
    d = request.get_json(silent=True)
    if isinstance(d, dict) and set(d) == {'time_config'}:
        return A.require_perm('blocked', 'rooms')
    return A.require_perm('rooms')


RULES = {
    ('GET', '/admin/api/me'): ANY,
    ('GET', '/admin/api/sync'): ANY,                    # 只有資料版本雜湊，不含內容
    ('GET', '/admin/api/storage-status'): ANY,
    ('GET', _R): ANY,                                   # 空間清單：各頁篩選選單共用，前台也公開
    ('GET', '/admin/api/scan/config'): ANY,             # 累點比率：前台也公開
    ('GET', '/admin/api/site-content'): ANY,            # view 內依權限隱藏付款金鑰
    ('GET', '/admin/api/login-logs'): ANY,              # 沒有「登入紀錄」權限時只回自己的紀錄
    ('POST', '/admin/api/site-content'): _site_content_write,
    ('POST', '/admin/api/site-logo'): ('content',),
    ('POST', '/admin/api/upload-photo'): ('rooms', 'photos', 'content'),
    # 儀表板：只能看；看板上的預約／封鎖操作要有該頁權限
    ('GET', '/admin/api/stats'): ('dashboard',),
    ('GET', '/admin/api/floor-status'): ('dashboard',),
    # 預約
    ('GET', _B): ('bookings', 'dashboard'),
    ('POST', _B): ('bookings',),
    ('PATCH', f'{_B}/<int:bid>'): ('bookings',),
    ('DELETE', f'{_B}/<int:bid>'): ('bookings',),
    **{('POST', f'{_B}/<int:bid>/{a}'): ('bookings',)
       for a in ('confirm', 'complete', 'cancel', 'no_show', 'undo_no_show', 'payment')},
    # 會議室、照片
    ('POST', _R): ('rooms',),
    ('PUT', f'{_R}/<int:rid>'): _room_update,
    ('DELETE', f'{_R}/<int:rid>'): ('rooms',),
    ('GET', f'{_R}/<int:rid>/photos'): ('photos', 'rooms'),
    ('POST', f'{_R}/<int:rid>/photos'): ('photos',),
    ('DELETE', f'{_R}/<int:rid>/photos/<int:idx>'): ('photos',),
    ('PUT', f'{_R}/<int:rid>/photos/cover'): ('photos',),
    ('PUT', f'{_R}/<int:rid>/photos/reorder'): ('photos',),
    # 封鎖時段
    ('GET', _BL): ('blocked',),
    ('POST', _BL): ('blocked',),
    ('PUT', f'{_BL}/<int:bid>'): ('blocked',),
    ('DELETE', f'{_BL}/<int:bid>'): ('blocked',),
    ('POST', f'{_BL}/bulk-delete'): ('blocked',),
    # LINE
    ('GET', _LU): ('lineusers',),
    ('POST', _LU): ('lineusers',),
    ('POST', f'{_LU}/<uid>/admin'): ('lineusers',),
    ('PATCH', f'{_LU}/<uid>'): ('lineusers',),
    ('DELETE', f'{_LU}/<uid>'): ('lineusers',),
    ('POST', '/admin/api/line-broadcast'): ('lineusers',),
    ('GET', _QA): ('lineqa',),
    ('POST', _QA): ('lineqa',),
    ('PUT', f'{_QA}/<int:qid>'): ('lineqa',),
    ('DELETE', f'{_QA}/<int:qid>'): ('lineqa',),
    # 客服對話
    ('GET', _CH): ('chat',),
    ('DELETE', f'{_CH}/<int:sid>'): ('chat',),
    ('GET', f'{_CH}/<int:sid>/messages'): ('chat',),
    **{('POST', f'{_CH}/<int:sid>/{a}'): ('chat',) for a in ('reply', 'mode', 'resolve')},
    # 優惠券、點數、兌換、消費、掃碼、等級
    ('GET', _CP): ('coupons',),
    ('POST', _CP): ('coupons',),
    ('PATCH', f'{_CP}/<int:cid>'): ('coupons',),
    ('DELETE', f'{_CP}/<int:cid>'): ('coupons',),
    ('POST', f'{_CP}/<int:cid>/issue'): ('coupons',),
    ('GET', '/admin/api/points/transactions'): ('points',),
    ('DELETE', '/admin/api/points/transactions/<int:tid>'): IN_VIEW,
    ('POST', f'{_M}/<int:mid>/points'): ('points',),
    ('GET', f'{_RD}/items'): ('redemption',),
    ('POST', f'{_RD}/items'): ('redemption',),
    ('PUT', f'{_RD}/items/<int:item_id>'): ('redemption',),
    ('DELETE', f'{_RD}/items/<int:item_id>'): ('redemption',),
    ('GET', f'{_RD}/records'): ('redemption',),
    ('PATCH', f'{_RD}/records/<int:record_id>'): ('redemption',),
    ('POST', f'{_RD}/upload-image'): ('redemption',),
    ('GET', '/admin/api/consumption'): ('consumption',),
    ('GET', '/admin/api/scan/member'): ('scan',),
    ('POST', '/admin/api/scan/earn-points'): ('scan',),
    ('GET', '/admin/api/scan/history'): ('scan',),
    ('POST', '/admin/api/scan/use-coupon'): ('scan',),
    ('GET', '/admin/api/benefits'): ('tier',),
    ('GET', '/admin/api/tier-settings'): ('tier',),
    ('POST', '/admin/api/tier-settings'): ('tier',),
    ('GET', '/admin/api/membership/stats'): ('members', 'tier'),
    ('GET', '/admin/api/payment-status'): ('payment',),
    # 紀錄
    ('GET', '/admin/api/audit-logs'): ('logs',),
    ('GET', '/admin/api/email-logs'): ('logs',),
    ('DELETE', '/admin/api/login-logs/<int:lid>'): IN_VIEW,
    ('POST', '/admin/api/login-logs/bulk-delete'): IN_VIEW,
    # 會員、員工帳號（細項權限在 view 內檢查）
    ('GET', _M): IN_VIEW,
    ('POST', _M): IN_VIEW,
    ('PATCH', f'{_M}/<int:mid>'): IN_VIEW,
    ('DELETE', f'{_M}/<int:mid>'): IN_VIEW,
    ('POST', f'{_M}/<int:mid>/block'): IN_VIEW,
    ('POST', f'{_M}/<int:mid>/unblock'): IN_VIEW,
    ('PATCH', f'{_M}/<int:mid>/vip'): IN_VIEW,
    ('GET', f'{_M}/<int:mid>/bookings'): IN_VIEW,
    ('GET', _AC): IN_VIEW,
    ('POST', _AC): IN_VIEW,
    ('PUT', f'{_AC}/<int:uid>'): IN_VIEW,
    ('DELETE', f'{_AC}/<int:uid>'): IN_VIEW,
}
_PUBLIC = {'/admin/api/login', '/admin/api/logout'}


def unregistered_routes():
    """尚未登記權限的後台 API（測試用）。"""
    return sorted(f'{m} {r.rule}' for r in A.app.url_map.iter_rules()
                  if r.rule.startswith('/admin/api/') and r.rule not in _PUBLIC
                  for m in r.methods - {'HEAD', 'OPTIONS'} if (m, r.rule) not in RULES)


@A.app.before_request
def _enforce_permissions():
    rule = request.url_rule.rule if request.url_rule else ''
    if not rule.startswith('/admin/api/') or rule in _PUBLIC or request.method == 'OPTIONS':
        return None
    err = A.check_admin()
    if err:
        return err
    need = RULES.get(('GET' if request.method == 'HEAD' else request.method, rule))
    if need is None:
        return A.require_superadmin()
    if need in (ANY, IN_VIEW):
        return None
    return need() if callable(need) else A.require_perm(*need)
