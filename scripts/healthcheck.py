#!/usr/bin/env python3
"""網站健康檢查（由 crontab 每 5 分鐘呼叫）。
檢查：系統服務是否運作、網址是否回應 200、最近 10 分鐘是否有程式錯誤。
有問題時以 LINE 通知「後台 → LINE 用戶」中設為管理員的人；恢復時再通知一次。
同一問題 1 小時內只通知一次。

用法：healthcheck.py --name menyuyu --service menyuyu.service --db menyuyu_db --url https://... [--url ...]
"""
import argparse, json, os, re, subprocess, time, urllib.request

p = argparse.ArgumentParser()
p.add_argument('--name', required=True); p.add_argument('--service', required=True)
p.add_argument('--db', required=True); p.add_argument('--url', action='append', default=[])
a = p.parse_args()
STATE = f'/var/tmp/healthcheck_{a.name}.json'
LOG = f'/var/tmp/healthcheck_{a.name}.log'


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


problems = []
if sh(['systemctl', 'is-active', a.service]) != 'active':
    problems.append(f'服務 {a.service} 沒有在運作')
for u in a.url:
    try:
        code = urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'healthcheck'}), timeout=15).status
    except Exception as e:
        code = getattr(e, 'code', None) or str(e)[:60]
    if code != 200:
        problems.append(f'{u} 回應 {code}')
tb = sh(['journalctl', '-u', a.service, '--since', '-10min', '--no-pager'])
n_err = len(re.findall(r'Traceback', tb))
if n_err:
    problems.append(f'最近 10 分鐘有 {n_err} 次程式錯誤')

state = {}
try:
    state = json.load(open(STATE))
except Exception:
    pass
now = time.time()
key = '|'.join(sorted(problems))
msg = None
if problems and (key != state.get('key') or now - state.get('at', 0) > 3600):
    msg = f'⚠️【{a.name} 系統警示】\n' + '\n'.join('・' + x for x in problems) + '\n請盡快確認。'
elif not problems and state.get('key'):
    msg = f'✅【{a.name}】系統已恢復正常。'
if msg:
    svc = open(f'/etc/systemd/system/{a.service}', encoding='utf-8').read()
    m = re.search(r'LINE_CHANNEL_ACCESS_TOKEN=([^"\n]+)', svc)
    admins = sh(['sudo', '-n', '-u', 'postgres', 'psql', '-d', a.db, '-Atc',
                 'select line_user_id from line_users where is_admin']).split()
    sent = 0
    for uid in admins if m else []:
        try:
            req = urllib.request.Request('https://api.line.me/v2/bot/message/push', method='POST',
                                         data=json.dumps({'to': uid, 'messages': [{'type': 'text', 'text': msg}]}).encode(),
                                         headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {m.group(1)}'})
            urllib.request.urlopen(req, timeout=15); sent += 1
        except Exception as e:
            problems.append(f'LINE 通知失敗：{e}')
    with open(LOG, 'a') as f:
        f.write(time.strftime('[%F %T] ') + msg.replace('\n', ' ') + f'（LINE 通知 {sent} 人）\n')
    state = {'key': key, 'at': now} if problems else {}
    json.dump(state, open(STATE, 'w'))
elif not problems:
    json.dump({}, open(STATE, 'w'))
