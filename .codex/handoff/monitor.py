import json, os, sys, sqlite3, uuid, hashlib, math
from pathlib import Path
ROOT = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
STATE = ROOT / "handoff" / "claims"
DB = Path.home()/'.cc-switch/cc-switch.db'

def stage(n, req, used, window, switched=False):
    n=max(n,req or 0)
    limit=min(180000, math.ceil(window*.72)) if window else 180000
    if switched or n>=78 or used>=limit: return 'handoff'
    if n>=75: return 'prepare'
    if n>=70: return 'save'
    return 'continue'

def proxy(sid):
    if not DB.is_file(): return None,False
    try:
        db=sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True,timeout=.2)
        try:
            rows=db.execute("SELECT provider_id,status_code FROM proxy_request_logs WHERE app_type='codex' AND data_source='proxy' AND session_id=? ORDER BY created_at,rowid",('codex_'+sid,)).fetchall()
        finally: db.close()
        providers=[p for p,s in rows if p and 200<=int(s or 0)<300]
        return len(rows) or None,len(providers)>1 and providers[-1]!=providers[-2]
    except (sqlite3.Error,ValueError): return None,False

def inspect(sid,path=None):
    f=Path(path) if path else None
    if not f or not f.is_file() or not f.name.endswith(sid+'.jsonl'):
        f=next((ROOT/'sessions').rglob('*'+sid+'.jsonl'),None)
    rounds=counts=used=window=0
    if f:
        with f.open('rb') as stream:
            for line in stream:
                if b'token_usage_record' not in line and b'token_count' not in line: continue
                try: item=json.loads(line)
                except ValueError: continue
                body=item.get('payload') or {}
                if item.get('type')=='token_usage_record' and body.get('thread_id',sid)==sid: rounds+=1
                if item.get('type')=='event_msg' and body.get('type')=='token_count' and body.get('info'):
                    counts+=1
                    info=body['info']
                    used=(info.get('last_token_usage') or {}).get('total_tokens') or 0
                    window=info.get('model_context_window') or 0
    req,sw=proxy(sid)
    n=rounds or counts
    return dict(stage=stage(n,req,used,window,sw),rounds_estimate=n or None,proxy_requests=req,last_tokens=used or None,window=window or None,recent_switch=sw)

def key_for(sid): return hashlib.sha256(sid.encode()).hexdigest()[:24]

def snapshot(file):
    f=Path(file).resolve(strict=True)
    if f.name!='HANDOFF.md': raise ValueError('expected HANDOFF.md')
    data=f.read_bytes()
    if '待接手' not in data.decode('utf-8-sig'): raise ValueError('expected pending handoff')
    return [str(f),hashlib.sha256(data).hexdigest()]

def claim(sid,file):
    value=snapshot(file)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    key=key_for(sid)
    try:
        with (STATE/key).open('x',encoding='utf8') as out: json.dump(value,out)
    except FileExistsError: return 'DUPLICATE'
    return key

def accept(sid,key,file):
    if len(key)!=24 or any(c not in '0123456789abcdef' for c in key): raise ValueError('bad key')
    if key==key_for(sid): return 'SAME_THREAD'
    if json.loads((STATE/key).read_text())!=snapshot(file): return 'MISMATCH'
    try:
        with (STATE/(key+'.ack')).open('x') as out: out.write(key_for(sid))
    except FileExistsError: return 'DUPLICATE'
    return 'ACCEPTED'

def hook(event):
    if event.get('agent_type') or event.get('agent_id'): return {}
    sid=str(uuid.UUID(event['session_id']))
    if (STATE/key_for(sid)).exists(): return {}
    report=inspect(sid,event.get('transcript_path'))
    if report['stage']=='continue': return {}
    msg='仅对未完成的长任务按全局 AGENTS.md 第7章处理。save 保存进度，prepare 补全五节，handoff 立即收尾交接。已处理的阶段不重复。'+json.dumps(report)
    return {'hookSpecificOutput':{'hookEventName':event['hook_event_name'],'additionalContext':msg}}

if __name__=='__main__':
    op=sys.argv[1] if len(sys.argv)>1 else 'status'
    if op=='hook':
        try: print(json.dumps(hook(json.loads(sys.stdin.buffer.read()))))
        except Exception: print('{}')
    else:
        sid=str(uuid.UUID(os.environ['CODEX_THREAD_ID']))
        if op=='claim': print(claim(sid,sys.argv[2]))
        elif op=='accept': print(accept(sid,sys.argv[2],sys.argv[3]))
        elif op=='check': print('ACK' if (STATE/(key_for(sid)+'.ack')).exists() else 'UNCONFIRMED')
        elif op=='status': print(json.dumps(inspect(sid)))
        else: raise SystemExit('unknown action')
