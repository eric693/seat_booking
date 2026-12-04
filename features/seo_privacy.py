"""SEO（新版前台 meta／分享卡片／結構化資料、robots、sitemap）與隱私權政策頁。"""
import html
import json
import os
import re

from flask import Response, abort, request

import app as A
from .common import setting, site_url

_V2_INDEX = os.path.join(os.path.dirname(os.path.abspath(A.__file__)), 'static', 'v2', 'index.html')


def v2_enabled():
    """V2_ENABLED=0 時關閉新版前台（例：seat-booking 不使用）。"""
    return os.environ.get('V2_ENABLED', '1') != '0'


def indexing_allowed():
    """後台「允許搜尋引擎收錄」（site_content: search_indexing）。預設不收錄，需在後台開啟才會出現在搜尋結果。"""
    return setting('search_indexing', '0') == '1'


@A.app.after_request
def _robots_header(resp):
    """關閉收錄時，所有回應加上 X-Robots-Tag，讓搜尋引擎移除並不再收錄。"""
    try:
        if not indexing_allowed() or request.path.startswith(('/admin', '/dashboard', '/pay/', '/internal/')):
            resp.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    except Exception:
        pass
    return resp


def cloudinary_opt(url, width=1200):
    """Cloudinary 圖片自動格式／品質／尺寸（其他來源原樣回傳）。"""
    if url and 'res.cloudinary.com' in url and '/image/upload/' in url and '/upload/f_auto' not in url:
        return url.replace('/image/upload/', f'/image/upload/f_auto,q_auto,c_limit,w_{width}/', 1)
    return url


def _first_photo():
    try:
        for r in A.Room.query.filter_by(is_active=True).order_by(A.Room.sort_order.asc()).all():
            p = r.get_cover()
            if p:
                return p if p.startswith('http') else site_url() + p
    except Exception:
        pass
    return ''


def render_v2_index():
    """新版前台首頁：依後台設定注入 title／description／Open Graph／結構化資料。"""
    page = open(_V2_INDEX, encoding='utf-8').read()
    title = setting('site_title', '線上預約')
    desc = setting('seo_description', '') or setting('site_description', '') or setting('site_subtitle', '') or f'{title}｜線上預約空間'
    desc = re.sub(r'\s+', ' ', desc)[:160]
    img = cloudinary_opt(setting('seo_image', '') or _first_photo(), 1200)
    url = site_url() + '/'
    e = html.escape
    ld = {'@context': 'https://schema.org', '@type': 'LocalBusiness', 'name': title, 'description': desc, 'url': url}
    if setting('contact_phone'):
        ld['telephone'] = setting('contact_phone')
    if setting('contact_email'):
        ld['email'] = setting('contact_email')
    if setting('contact_address'):
        ld['address'] = setting('contact_address')
    if img:
        ld['image'] = img
    meta = (f'<meta name="description" content="{e(desc)}">\n'
            f'<link rel="canonical" href="{e(url)}">\n'
            f'<meta property="og:type" content="website">\n<meta property="og:title" content="{e(title)}">\n'
            f'<meta property="og:description" content="{e(desc)}">\n<meta property="og:url" content="{e(url)}">\n'
            + (f'<meta property="og:image" content="{e(img)}">\n<meta name="twitter:image" content="{e(img)}">\n' if img else '')
            + f'<meta name="twitter:card" content="summary_large_image">\n'
            f'<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>\n')
    if not indexing_allowed():
        meta = '<meta name="robots" content="noindex, nofollow, noarchive">\n' + meta
    page = page.replace('<title>線上預約</title>', f'<title>{e(title)}</title>\n{meta}', 1)
    return Response(page, mimetype='text/html')


@A.app.before_request
def _google_verification_file():
    """Google Search Console「HTML 檔案驗證」：後台填入檔名（例 google1234abcd.html）即可通過驗證。"""
    fname = setting('google_verification_file', '').strip().lstrip('/')
    if fname and re.fullmatch(r'google[0-9a-z]+\.html', fname) and request.path.lstrip('/') == fname:
        return Response(f'google-site-verification: {fname}', mimetype='text/html')


@A.app.route('/robots.txt')
def robots_txt():
    body = 'User-agent: *\nDisallow: /admin\nDisallow: /dashboard\nDisallow: /admin/api/\nDisallow: /internal/\nDisallow: /pay/\n'
    # 關閉收錄時不擋爬取（Google 需讀到 noindex 才會移除），也不提供 sitemap
    if indexing_allowed():
        body += f'Sitemap: {site_url()}/sitemap.xml\n'
    return Response(body, mimetype='text/plain')


@A.app.route('/sitemap.xml')
def sitemap_xml():
    urls = [site_url() + '/', site_url() + '/privacy'] if indexing_allowed() else []
    body = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + \
           ''.join(f'  <url><loc>{html.escape(u)}</loc></url>\n' for u in urls) + '</urlset>\n'
    return Response(body, mimetype='application/xml')


DEFAULT_PRIVACY = """{site} 隱私權政策

一、蒐集目的
為提供空間預約、會員服務、預約通知與客服聯繫，我們會蒐集您主動提供的個人資料。

二、蒐集的資料類別
姓名、手機號碼、Email、LINE 顯示名稱與 LINE 使用者識別碼（使用 LINE 登入或 LINE 預約時）、預約與消費紀錄、點數與優惠券使用紀錄。

三、利用期間、地區、對象及方式
於您使用本服務期間及法令規定之保存期限內，在中華民國境內，由本公司為上述目的利用。預約通知可能透過 Email、簡訊或 LINE 官方帳號傳送。除法令要求外，不會提供給第三人；使用線上付款時，付款資料由金流服務商處理，本網站不儲存信用卡資料。

四、您的權利
您可隨時查詢、閱覽、補充、更正您的個人資料，或要求停止蒐集、利用或刪除。您可於會員資料頁修改資料或刪除帳號，或透過下方聯絡方式與我們聯繫。

五、未提供資料的影響
若您不提供必要資料（姓名、聯絡方式），將無法完成預約或寄送預約通知。

六、Cookie
本網站使用必要的 Cookie 維持登入狀態，不用於廣告追蹤。

七、聯絡我們
{contact}

本政策如有修訂，將公布於本頁。"""


def privacy_text():
    site = setting('site_title', '本網站')
    contact = '　'.join(x for x in [setting('contact_phone'), setting('contact_email')] if x) or '請透過網站聯絡資訊與我們聯繫'
    t = setting('privacy_policy', '') or DEFAULT_PRIVACY
    return t.replace('{site}', site).replace('{contact}', contact)


@A.app.route('/privacy')
def privacy_page():
    site = setting('site_title', '本網站')
    body = html.escape(privacy_text()).replace('\n', '<br>')
    page = (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>隱私權政策｜{html.escape(site)}</title><meta name="robots" content="index,follow">'
            '<style>body{font-family:"Noto Sans TC","PingFang TC",sans-serif;background:#fdfbf8;color:#2d2d2d;margin:0;line-height:1.9}'
            '.w{max-width:760px;margin:0 auto;padding:48px 22px 80px}a{color:#8e6a25}h1{font-family:"Noto Serif TC",serif;font-weight:500}</style></head>'
            f'<body><div class="w"><a href="/">← 回首頁</a><h1>隱私權政策</h1><div>{body}</div></div></body></html>')
    return Response(page, mimetype='text/html')


@A.app.route('/api/privacy')
def privacy_api():
    return {'text': privacy_text()}
