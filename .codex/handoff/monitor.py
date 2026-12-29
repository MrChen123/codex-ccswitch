import json, os, sys, sqlite3, uuid, hashlib, math, re, shlex, time
from pathlib import Path
ROOT = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
STATE = ROOT / "handoff" / "claims"
DB = Path.home()/'.cc-switch/cc-switch.db'

HANDOFF, STRICT, URGENT = 78, 85, 90

def stage(n, req, used, window, switched=False):
    n=max(n,req or 0)
    limit=min(180000, math.ceil(window*.72)) if window else 180000
    if switched or n>=HANDOFF or used>=limit: return 'handoff'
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

def handoff_file(path):
    parts=path.replace('\\','/').split('/')
    return parts[-1]=='HANDOFF.md' and '..' not in parts

def handoff_patch(patch):
    lines=patch.strip().splitlines()
    if not lines or lines[0]!='*** Begin Patch' or lines[-1]!='*** End Patch':
        return False
    files=[]
    for line in lines[1:-1]:
        if not line.lstrip().startswith('*** ') or line=='*** End of File':
            continue
        header=re.fullmatch(r'\*\*\* (?:Add|Update) File: (.+)',line)
        if not header or not handoff_file(header[1]):
            return False
        files.append(header[1])
    return len(files)==1

def command_allowed(command,strict,claimed):
    # Single commands only. Don't let a batch through just because it mentions the monitor.
    cmd=command.strip()
    if re.search(r'[\r\n;&|<>\x60()]|\$(?!HOME[/\\])',cmd):
        return False
    try:
        words=[s.strip('\'"').replace('\\','/') for s in shlex.split(cmd,posix=False)]
    except ValueError:
        return False
    if not words: return False
    exe=words[0].split('/')[-1].lower()
    args=words[1:]
    if exe in ('python','python3','python.exe','python3.exe'):
        if args[:1]==['-I']: args=args[1:]
        if len(args)<2 or not re.search(r'(?:^|/)\.codex/handoff/monitor\.py$',args[0]):
            return False
        action,tail=args[1],args[2:]
        if action=='check': return tail in ([],['--wait'])
        if action=='status': return not tail
        if claimed: return False
        if action=='claim': return len(tail)==1 and handoff_file(tail[0])
        return (action=='accept' and len(tail)==2 and
                bool(re.fullmatch('[0-9a-f]{24}',tail[0])) and handoff_file(tail[1]))
    if claimed: return False
    if exe in ('cat','get-content','type'):
        if args and args[0].lower() in ('-literalpath','-path'): args=args[1:]
        if [a.lower() for a in args[-2:]]==['-encoding','utf8']: args=args[:-2]
        return len(args)==1 and (handoff_file(args[0]) or args[0].split('/')[-1]=='AGENTS.md')
    if cmd.lower() in ('pwd','get-location'): return True
    return not strict and cmd in ('git status --short','git status --short --branch',
                                  'git diff --check','git diff --stat','git rev-parse HEAD')

def allowed(event,n,claimed,acked):
    tool=event.get('tool_name','').replace('mcp__codex-app__','mcp__codex_app__')
    args=event.get('tool_input') or {}
    if not isinstance(args,dict): return False
    if tool in ('Bash','exec_command','shell_command'):
        return command_allowed(args.get('command',args.get('cmd','')),n>=STRICT,claimed)
    if tool=='apply_patch':
        return not claimed and handoff_patch(args.get('command',args.get('patch','')))
    if tool=='write_stdin': return not args.get('chars')
    if tool=='mcp__codex_app__create_thread':
        if not claimed or acked: return False
        # Keep a single attempt even if the client times out before the ACK.
        marker=STATE/(key_for(str(uuid.UUID(event['session_id'])))+'.started')
        call_id=event.get('tool_use_id')
        try:
            with marker.open('x',encoding='utf8') as f: json.dump(call_id,f)
            return True
        except FileExistsError:
            try: return bool(call_id) and marker.read_text('utf8')==json.dumps(call_id)
            except OSError: return False
        except OSError:
            return False
    return tool in ('mcp__codex_app__list_projects','mcp__codex_app__list_threads',
                    'mcp__codex_app__read_thread','tool_search','request_user_input_async',
                    'send_message_to_user_async')

def instructions(n,claimed,acked):
    if acked: return '已收到 ACK，旧会话停止执行，只报告交接结果。'
    if claimed:
        return ('已申请交接，冻结写入。仅在刚取得交接码且尚未尝试创建时调用一次 create_thread。'
                '已尝试或结果不明不得重建。单独运行 monitor.py check --wait 核对 ACK 后结束。')
    urgency='紧急，禁止重试被拒工具。' if n>=URGENT else ''
    return (f'{urgency}会话累计 {n} 轮，已达交接阈值。上一任务结项不重置轮数。'
            '新开发请求和未完成任务立即按 AGENTS.md 第 7.3 节交接，禁止先实现或重试业务工具。'
            '单独读取 HANDOFF.md，用 apply_patch 只新增或更新该文件，保留其他记录，写明新请求、五节及「待接手」，复读。'
            'list_projects 匹配目录，单独运行 monitor.py claim "交接文件绝对路径"。'
            '仅获授权且取得新码后调用一次 create_thread，再单独运行 monitor.py check --wait。'
            '无法交接按第 7.5 节报告并停止。仅完成收尾、简单问答、只读检查本规则及模拟测试不新建。')

def hook(event):
    if event.get('agent_type') or event.get('agent_id'): return {}
    sid=str(uuid.UUID(event['session_id']))
    name=event['hook_event_name']
    key=STATE/key_for(sid)
    claimed=key.exists()
    if claimed and name=='PostToolUse': return {}
    report=inspect(sid,event.get('transcript_path'))
    n=max(report['rounds_estimate'] or 0, report['proxy_requests'] or 0)
    acked=claimed and key.with_suffix('.ack').exists()
    # A provider change alone still needs verification (AGENTS 7.2).
    warning=f'当前会话已累计 {n} 轮。请核对接续状态，避免在旧会话反复重试。'
    if name=='PreToolUse':
        if (n<HANDOFF and not claimed) or allowed(event,n,claimed,acked): return {}
        result={'hookSpecificOutput':{'hookEventName':name,'permissionDecision':'deny',
                                      'permissionDecisionReason':instructions(n,claimed,acked)}}
        if n>=URGENT and not claimed: result['systemMessage']=warning
        return result
    if claimed or n>=HANDOFF:
        msg=instructions(n,claimed,acked)
    elif report['stage']=='continue': return {}
    elif report['stage']=='handoff':
        msg='按 AGENTS.md 第 7.2 节核实上下文或供应商变化，符合条件的未完成长任务立即交接。'
    else:
        msg='按 AGENTS.md 第 7 章处理未完成长任务。save 保存进度，prepare 补全五节。'
    result={'hookSpecificOutput':{'hookEventName':name,'additionalContext':msg+json.dumps(report)}}
    if n>=URGENT and not claimed and name=='UserPromptSubmit':
        result['systemMessage']=warning
    return result

def check(sid,wait=False):
    receipt=STATE/(key_for(sid)+'.ack')
    end=time.monotonic()+(45 if wait else 0)
    while not receipt.exists():
        if time.monotonic()>=end: return 'UNCONFIRMED'
        time.sleep(.5)
    return 'ACK'

if __name__=='__main__':
    op=sys.argv[1] if len(sys.argv)>1 else 'status'
    if op=='hook':
        try: print(json.dumps(hook(json.loads(sys.stdin.buffer.read()))))
        except Exception as exc:
            print(json.dumps({'systemMessage':'交接监控异常，请运行 monitor.py status 核实。'+type(exc).__name__}))
    else:
        sid=str(uuid.UUID(os.environ['CODEX_THREAD_ID']))
        if op=='claim': print(claim(sid,sys.argv[2]))
        elif op=='accept': print(accept(sid,sys.argv[2],sys.argv[3]))
        elif op=='check': print(check(sid,'--wait' in sys.argv[2:]))
        elif op=='status': print(json.dumps(inspect(sid)))
        else: raise SystemExit('unknown action')
