"""HTTP acceptance against the actual release. Never prints passwords, cookies or source bodies."""
from __future__ import annotations
import argparse
import base64
import concurrent.futures
import datetime
import hashlib
import io
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
DEFAULT_ALLOWED_HOSTS = {'localhost', '127.0.0.1', '::1'}
_TOKEN_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.='
_DOWNLOAD_TOKEN_CHARS = _TOKEN_CHARS
_IMPORT_ID_CHARS = 'A3a-0123456789abcdef'
_SNAPSHOT_ID_CHARS = 'LAYOUT-0123456789abcdef'

def _clean_token(value, allowed_chars, max_len):
    if not isinstance(value, str) or not value or len(value) > max_len:
        raise ValueError('response token is invalid')
    rebuilt = []
    for ch in value:
        for allowed in allowed_chars:
            if ch == allowed:
                rebuilt.append(allowed)
                break
        else:
            raise ValueError('response token contains an invalid character')
    return ''.join(rebuilt)

def validate_base_url(base_url, extra_hosts=None):
    """Validate the operator-selected endpoint before any request is built (SSRF guard)."""
    parsed = urllib.parse.urlsplit(str(base_url).strip())
    if parsed.scheme not in {'http', 'https'}:
        raise ValueError('base URL scheme must be http or https')
    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('base URL must contain a host and no credentials')
    if parsed.path not in {'', '/'} or parsed.query or parsed.fragment:
        raise ValueError('base URL must not contain a path, query, or fragment')
    hosts = set(DEFAULT_ALLOWED_HOSTS)
    hosts.update(h.strip().lower().rstrip('.') for h in (extra_hosts or []) if h.strip())
    hostname = parsed.hostname.lower().rstrip('.')
    if hostname not in hosts:
        raise ValueError(f'base URL host is not allowlisted: {hostname}')
    return parsed.geturl().rstrip('/')

def fixture(event, source_time):
    towns = ['臺東市','成功鎮','關山鎮','卑南鄉','大武鄉','太麻里鄉','東河鄉','長濱鄉',
             '鹿野鄉','池上鄉','綠島鄉','延平鄉','海端鄉','達仁鄉','金峰鄉','蘭嶼鄉']
    from html import escape
    html = '<html><meta charset="utf-8"><table>'
    for value in ['A3a 出動救災人員及裝備通報表', f'專案名稱：{event}', '報別：第 1 報', f'填報時間：{source_time}']:
        html += '<tr><td>' + escape(value) + '</td></tr>'
    html += '<tr>' + ''.join('<td rowspan="3">'+v+'</td>' for v in ['鄉鎮市區別','受困人數(人)','搶救災民人數(人)','支援送水勤務(次)'])
    html += '<td colspan="16">出動救災人員裝備</td></tr><tr>'
    html += ''.join('<td colspan="2">'+v+'</td>' for v in ['消防','義消','民間救難團體','警察','義警','民防','國軍','海巡署'])
    html += '</tr><tr>' + '<td>人員</td><td>車輛</td>' * 8 + '</tr>'
    for index,town in enumerate(towns):
        html += '<tr><td>'+town+'</td>'+f'<td>{index}</td>'*19+'</tr>'
    html += '<tr><td>合計</td>'+'<td>120</td>'*19+'</tr></table></html>'
    return base64.b64encode(html.encode()).decode()

class Client:
    def __init__(self, base, context, extra_hosts=None):
        self.base = validate_base_url(base, extra_hosts)
        self.context, self.cookie = context, ''
    def call(self, route, body=None, method=None, headers=None):
        request_headers = {'Origin': self.base, **(headers or {})}
        if self.cookie: request_headers['Cookie'] = self.cookie
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        if raw: request_headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(self.base+route, data=raw, method=method, headers=request_headers)
        try: response = urllib.request.urlopen(request, context=self.context, timeout=150)
        except urllib.error.HTTPError as exc: response = exc
        data = response.read()
        if response.headers.get('Set-Cookie'): self.cookie = _clean_token(response.headers['Set-Cookie'].split(';')[0], 'token='+_TOKEN_CHARS, 8192)
        payload = json.loads(data) if 'application/json' in response.headers.get('Content-Type','') else None
        return response.status, payload, data, response.headers

def main(args):
    extra_hosts = list(args.allowed_host or [])
    extra_hosts.extend(os.environ.get('ACCEPTANCE_ALLOWED_HOSTS', '').split(','))
    base_url = validate_base_url(args.base_url, extra_hosts)
    context = ssl.create_default_context(cafile=args.ca) if args.ca else ssl.create_default_context()
    started = datetime.datetime.now(TAIPEI)
    evidence = {'started_at':started.isoformat(), 'base_url':base_url, 'checks':[],
                'limits':['HTTP acceptance only; browser upload/download and human visual review are separate.',
                          'Source availability is recorded for this run only; no complete source-mapping acceptance.']}
    def check(name, passed, **detail):
        evidence['checks'].append({'name':name, 'passed':bool(passed), **detail})
    try:
        anonymous=Client(base_url,context,extra_hosts)
        status,payload,_,_=anonymous.call('/api/health')
        check('health',status==200 and payload.get('status')=='ok',status=status)
        status,_,_,_=anonymous.call('/api/report-layout-preview',{})
        check('anonymous_report_denied',status==401,status=status)
        for path in ['/api/run-pipeline','/api/report-docx','/api/users','/admin','/history','/api/data']:
            status,_,_,_=anonymous.call(path)
            check('unavailable_route_'+path,status==404,status=status)
        credentials=json.loads(Path(args.credentials).read_text())
        clients=[]
        for account in credentials[:3]:
            client=Client(base_url,context,extra_hosts)
            status,payload,_,headers=client.call('/api/auth/login',account)
            check('login_'+account['username'],status==200 and payload.get('success'),status=status,
                  secure_cookie='Secure' in headers.get('Set-Cookie',''))
            if status!=200: raise RuntimeError('Login failed; see status checks')
            clients.append(client)
        assert len(clients)==3, 'Three independent accounts required'
        status,_,_,_=clients[0].call('/api/emic-a3a-import',{'operation':'list','targetEvent':'驗收'},headers={'Origin':'https://invalid.example'})
        check('cross_origin_write_denied',status==403,status=status)
        synthetic='系統部署驗收_合成資料_'+started.strftime('%Y%m%d%H%M%S')
        stamp=(started-datetime.timedelta(minutes=1)).strftime('%Y/%m/%d %H:%M')
        upload={'fileName':'部署驗收_合成_A3a.xls','fileBase64':fixture(synthetic,stamp),
                'targetEvent':synthetic,'reviewConfirmed':True,
                'metadata':{'source_event':synthetic,'report_no':'第 1 報','source_time':stamp}}
        status,payload,_,_=clients[0].call('/api/emic-a3a-import',{'operation':'preview',**upload})
        check('a3a_preview',status==200 and payload.get('preview',{}).get('coverage',{}).get('town_count')==16,status=status)
        status,payload,_,_=clients[0].call('/api/emic-a3a-import',{'operation':'save',**upload})
        check('a3a_save',status==200 and payload.get('ok'),status=status)
        import_id=_clean_token(payload.get('record',{}).get('import_id'),_IMPORT_ID_CHARS,68)
        evidence['synthetic_import_id']=import_id
        evidence['synthetic_target_event']=synthetic
        status,payload,_,_=clients[0].call('/api/emic-a3a-import',{'operation':'list','targetEvent':synthetic})
        check('a3a_readback',status==200 and any(r['import_id']==import_id for r in payload.get('records',[])))
        status,payload,_,_=clients[0].call('/api/report-layout-preview',{'event':synthetic,'seq':1,'a3aImportId':import_id})
        check('quick_report_with_a3a',status==200 and payload.get('dispatchImport',{}).get('import_id')==import_id
              and payload.get('publicationAllowed') is False,status=status)
        if status!=200: raise RuntimeError('Quick report failed; no source body stored in evidence')
        evidence['synthetic_snapshot_id']=_clean_token(payload['snapshotId'],_SNAPSHOT_ID_CHARS,39)
        status,_,raw,_=clients[0].call('/api/board/download?token='+urllib.parse.quote(_clean_token(payload['downloadToken'],_DOWNLOAD_TOKEN_CHARS,8192)))
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            doc=z.read('word/document.xml').decode()
        check('generated_word_download',status==200 and '未核可' in doc and '120' in doc,
              bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        def render(index):
            marker=f'部署驗收帳號{index}_'+started.strftime('%H%M%S')
            begin=time.monotonic()
            status,result,_,_=clients[index].call('/api/report-draft-docx',{'md':'# '+marker+'\n\n## 災情簡要\n僅供部署驗收的合成文字。',
                'event':synthetic,'seq':index+1,'draftType':'layout','sources':[]})
            if status!=200: return {'passed':False,'status':status}
            code,_,raw,_=clients[index].call('/api/board/download?token='+urllib.parse.quote(_clean_token(result['downloadToken'],_DOWNLOAD_TOKEN_CHARS,8192)))
            with zipfile.ZipFile(io.BytesIO(raw)) as z: xml=z.read('word/document.xml').decode()
            return {'passed':code==200 and marker in xml, 'bytes':len(raw), 'sha256':hashlib.sha256(raw).hexdigest(),
                    'seconds':round(time.monotonic()-begin,2)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool: rendered=list(pool.map(render,range(3)))
        check('three_account_concurrent_word',all(r['passed'] for r in rendered)
              and len({r.get('sha256') for r in rendered})==3,results=rendered)
        status,events,_,_=clients[0].call('/api/board/events')
        check('live_board_events',status==200 and bool(events.get('events')),status=status,
              count=len(events.get('events',[])),source_used=events.get('source_used'))
        if status==200 and events.get('events'):
            event=events['events'][0]['title']
            status,preview,_,_=clients[0].call('/api/report-layout-preview',{'event':event})
            check('live_quick_report',status==200 and preview.get('boardAvailable') is True,status=status,
                  refresh_status=[{k:v for k,v in item.items() if k in {'label','status','source_time'}} for item in preview.get('refreshStatus',[])])
            if status==200:
                status,_,raw,_=clients[0].call('/api/report-open-cases',{'snapshotId':_clean_token(preview['snapshotId'],_SNAPSHOT_ID_CHARS,39)})
                xlsx=False
                if status==200:
                    with zipfile.ZipFile(io.BytesIO(raw)) as z: xlsx='xl/workbook.xml' in z.namelist()
                check('live_excel_download',xlsx,status=status,bytes=len(raw),
                      sha256=hashlib.sha256(raw).hexdigest() if xlsx else None)
        status,_,_,_=clients[0].call('/api/board/download?token=invalid')
        check('invalid_download_token_denied',status==400,status=status)
        status,_,_,_=clients[0].call('/api/report-open-cases',{'snapshotId':'../outside'})
        check('invalid_snapshot_path_denied',status==400,status=status)
        status,_,_,_=clients[0].call('/api/auth/logout',{})
        status,me,_,_=clients[0].call('/api/auth/me')
        check('logout',status==200 and me.get('user') is None)
    except Exception as exc:
        evidence['error_type']=type(exc).__name__
        # Avoid exception URLs (which may carry credentials or download tokens).
        check('run_completed',False)
    evidence['finished_at']=datetime.datetime.now(TAIPEI).isoformat()
    evidence['passed']=bool(evidence['checks']) and all(c['passed'] for c in evidence['checks'])
    Path(args.output).parent.mkdir(parents=True,exist_ok=True)
    Path(args.output).write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':evidence['passed'],'checks':len(evidence['checks']),
                      'failed':[c['name'] for c in evidence['checks'] if not c['passed']], 'output':args.output},ensure_ascii=False))
    return 0 if evidence['passed'] else 1

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--base-url',required=True)
    parser.add_argument('--allowed-host',action='append',default=[],help='額外允許的 host；亦可用 ACCEPTANCE_ALLOWED_HOSTS（逗號分隔）')
    parser.add_argument('--ca')
    parser.add_argument('--credentials',required=True)
    parser.add_argument('--output',required=True)
    raise SystemExit(main(parser.parse_args()))
