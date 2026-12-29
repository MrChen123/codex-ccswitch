import json, os, sys, sqlite3, uuid, hashlib, math, re, shlex, time, tempfile
from contextlib import contextmanager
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

@contextmanager
def locked(name):
    """Short local transactions. OS locks are released even if the writer exits."""
    locks=STATE/'locks'
    locks.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (locks/name).open('a+b') as stream:
        if os.name=='nt':
            import msvcrt
            stream.seek(0)
            deadline=time.monotonic()+3
            while True:
                try:
                    msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
                    break
                except OSError:
                    if time.monotonic()>=deadline: raise
                    time.sleep(.02)
        else:
            import fcntl
            fcntl.flock(stream,fcntl.LOCK_EX)
        yield

def atomic_write(dest,data):
    # Keep the temporary file on the destination volume.
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent,prefix='.'+dest.name+'.',
                                         suffix='.tmp',delete=False) as out:
            tmp=Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp,dest)
    finally:
        if tmp: tmp.unlink(missing_ok=True)

def task_info(sid):
    binding=STATE/(key_for(sid)+'.task')
    if not binding.exists(): return None
    info=json.loads(binding.read_text('utf8'))
    source=info.pop('source',None)
    if source:
        receipt=STATE/(source+'.ack')
        if not receipt.exists() or receipt.read_text('utf8')!=key_for(sid):
            raise ValueError('incomplete acceptance, check receipt before continuing')
    return info

def managed_file(info):
    doc=Path(info['file'])
    if (not doc.is_absolute() or not re.fullmatch('[0-9a-f]{32}',info['task_id']) or
            doc.parts[-3:]!=('.handoff',info['task_id'],'HANDOFF.md') or
            doc.resolve()!=doc or doc.is_symlink()):
        raise ValueError('invalid task path')
    return doc

def task_status(data):
    lines=data.decode('utf-8-sig').splitlines()
    match=re.search(r'状态\s*「(进行中|待接手|已完成)」\s*$',lines[1]) if len(lines)>1 else None
    if not match: raise ValueError('expected task title and status on second line')
    return match[1]

def bind(sid,doc,source=None):
    info=dict(task_id=doc.parent.name,file=str(doc),draft=str(doc.with_name('DRAFT.md')))
    atomic_write(STATE/(key_for(sid)+'.task'),json.dumps(dict(info,source=source)).encode())
    return info

def task(sid,root):
    root=Path(root).resolve(strict=True)
    key=key_for(sid)
    with locked(key):
        if (STATE/key).exists(): raise ValueError('claimed session is frozen')
        info=task_info(sid)
        if info:
            doc=managed_file(info)
            if not doc.exists() or task_status(doc.read_bytes())!='已完成':
                if doc.parents[2]!=root: raise ValueError('different task directory')
                return info
        doc=root/'.handoff'/uuid.uuid4().hex/'HANDOFF.md'
        if doc.resolve()!=doc: raise ValueError('invalid task directory')
        doc.parent.mkdir(mode=0o700,parents=True)
        return bind(sid,doc)

def index_lock(index):
    return 'index-'+key_for(os.path.normcase(str(index)))

def legacy_pending(index,data):
    text=data.decode('utf-8-sig')
    if '待接手' not in text: return False
    # Old notes may quote a status in prose. Protect actual pending headers
    # and any outstanding legacy snapshot, even if its formatting was unusual.
    if re.search(r'(?m)^(?:[ \t]*待接手|(?:更新时间[^\r\n]*|[ \t]*)状态[ ：:「]*待接手)',text):
        return True
    snapshot_data=[str(index),hashlib.sha256(data).hexdigest()]
    for marker in STATE.iterdir():
        if not re.fullmatch('[0-9a-f]{24}',marker.name) or marker.with_suffix('.ack').exists():
            continue
        if json.loads(marker.read_text('utf8'))==snapshot_data: return True
    return False

def index_task(doc):
    index=doc.parents[2]/'HANDOFF.md'
    task_id=doc.parent.name
    link=f'[{task_id}](.handoff/{task_id}/HANDOFF.md)'
    with locked(index_lock(index)):
        if index.is_symlink() or index.resolve()!=index: raise ValueError('invalid index path')
        data=index.read_bytes() if index.exists() else b''
        # Do not invalidate a pending legacy whole-file snapshot.
        if link.encode() in data: return True
        if legacy_pending(index,data): return False
        heading=b'' if data else '# 任务索引\n'.encode()
        atomic_write(index,data+heading+f'\n- 任务 {link}\n'.encode())
        return True

def save(sid,root):
    key=key_for(sid)
    with locked(key):
        if (STATE/key).exists(): raise ValueError('claimed session is frozen')
        info=task_info(sid)
        if not info: raise ValueError('run task first')
        doc=managed_file(info)
        if doc.parents[2]!=Path(root).resolve(strict=True): raise ValueError('different task directory')
        with locked(info['task_id']):
            draft=doc.with_name('DRAFT.md')
            if draft.is_symlink() or draft.resolve()!=draft: raise ValueError('invalid draft path')
            data=draft.read_bytes()
            status=task_status(data)
            if doc.exists() and task_status(doc.read_bytes())=='已完成':
                raise ValueError('completed task is read-only')
            atomic_write(doc,data)
            try:
                indexed=index_task(doc)
            except (OSError,ValueError):
                indexed=False
            return dict(info,status=status,indexed=indexed)

def snapshot(file):
    f=Path(file).resolve(strict=True)
    if f.name!='HANDOFF.md': raise ValueError('expected HANDOFF.md')
    data=f.read_bytes()
    if f.parent.parent.name=='.handoff':
        managed_file(dict(task_id=f.parent.name,file=str(f)))
        pending=task_status(data)=='待接手'
    else:
        pending='待接手' in data.decode('utf-8-sig')
    if not pending: raise ValueError('expected pending handoff')
    return [str(f),hashlib.sha256(data).hexdigest()]

def draft_matches(doc,digest):
    draft=doc.with_name('DRAFT.md')
    return (draft.resolve()==draft and draft.is_file() and
            hashlib.sha256(draft.read_bytes()).hexdigest()==digest)

def claim(sid,file,root=None):
    key=key_for(sid)
    with locked(key):
        if (STATE/key).exists(): return 'DUPLICATE'
        info=task_info(sid)
        doc=Path(file).resolve(strict=True)
        if info:
            if managed_file(info)!=doc or (root and doc.parents[2]!=Path(root).resolve()):
                return 'MISMATCH'
        elif doc.parent.parent.name=='.handoff': return 'MISMATCH'
        # Preserve pre-upgrade root notes and the existing 24-character protocol.
        with locked(info['task_id'] if info else index_lock(doc)):
            value=snapshot(doc)
            if info:
                if not draft_matches(doc,value[1]): return 'UNSAVED'
                # One immutable source marker per thread, a fresh ticket per transfer.
                ticket=uuid.uuid4().hex[:24]
                value.extend([info['task_id'],ticket])
                atomic_write(STATE/(ticket+'.source'),key.encode())
            atomic_write(STATE/key,json.dumps(value).encode())
            return ticket if info else key

def accept(sid,key,file,root=None):
    if len(key)!=24 or any(c not in '0123456789abcdef' for c in key): raise ValueError('bad key')
    ticket=key
    source=STATE/(ticket+'.source')
    if source.exists(): key=source.read_text('utf8')
    if not re.fullmatch('[0-9a-f]{24}',key): raise ValueError('bad source')
    if key==key_for(sid): return 'SAME_THREAD'
    if not (STATE/key).is_file(): return 'MISMATCH'
    value=json.loads((STATE/key).read_text('utf8'))
    doc=Path(file).resolve()
    if Path(value[0])!=doc: return 'MISMATCH'
    task_id=value[2] if len(value)==4 else None
    if task_id and (ticket!=value[3] or (root and doc.parents[2]!=Path(root).resolve())):
        return 'MISMATCH'
    if task_id: managed_file(dict(task_id=task_id,file=str(doc)))
    receipt=STATE/(key+'.ack')
    with locked(key_for(sid)), locked(task_id or index_lock(doc)):
        if receipt.exists(): return 'DUPLICATE'
        if (STATE/key_for(sid)).exists() or task_info(sid): return 'BUSY'
        try:
            if value[:2]!=snapshot(doc): return 'MISMATCH'
            if task_id and not draft_matches(doc,value[1]): return 'MISMATCH'
        except (ValueError,FileNotFoundError):
            return 'MISMATCH'
        if task_id: bind(sid,doc,key)
        atomic_write(receipt,key_for(sid).encode())
        return 'ACCEPTED'

def handoff_file(path):
    parts=path.replace('\\','/').split('/')
    return parts[-1]=='HANDOFF.md' and '..' not in parts

def handoff_patch(patch,draft=None,cwd=None):
    lines=patch.strip().splitlines()
    if not lines or lines[0]!='*** Begin Patch' or lines[-1]!='*** End Patch':
        return False
    files=[]
    for line in lines[1:-1]:
        if not line.lstrip().startswith('*** ') or line=='*** End of File':
            continue
        header=re.fullmatch(r'\*\*\* (?:Add|Update) File: (.+)',line)
        if not header: return False
        path=header[1]
        if draft:
            if '..' in path.replace('\\','/').split('/'): return False
            target=Path(cwd or '.')/path
            if target.is_symlink() or target.resolve()!=draft: return False
        elif not handoff_file(path) or '.handoff' in path.replace('\\','/').split('/'):
            return False
        files.append(header[1])
    return len(files)==1

def command_allowed(command,strict,claimed,draft=None,cwd=None):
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
        if action in ('task','save'): return not tail
        if action=='claim': return len(tail)==1 and handoff_file(tail[0])
        return (action=='accept' and len(tail)==2 and
                bool(re.fullmatch('[0-9a-f]{24}',tail[0])) and handoff_file(tail[1]))
    if claimed: return False
    if exe in ('cat','get-content','type'):
        if args and args[0].lower() in ('-literalpath','-path'): args=args[1:]
        if [a.lower() for a in args[-2:]]==['-encoding','utf8']: args=args[:-2]
        return len(args)==1 and (handoff_file(args[0]) or args[0].split('/')[-1]=='AGENTS.md'
                                 or bool(draft and (Path(cwd or '.')/args[0]).resolve()==draft))
    if cmd.lower() in ('pwd','get-location'): return True
    return not strict and cmd in ('git status --short','git status --short --branch',
                                  'git diff --check','git diff --stat','git rev-parse HEAD')

def allowed(event,n,claimed,acked):
    tool=event.get('tool_name','').replace('mcp__codex-app__','mcp__codex_app__')
    args=event.get('tool_input') or {}
    if not isinstance(args,dict): return False
    if claimed and tool=='apply_patch': return False
    info=None if claimed else task_info(str(uuid.UUID(event['session_id'])))
    draft=managed_file(info).with_name('DRAFT.md') if info else None
    cwd=event.get('cwd')
    if tool in ('Bash','exec_command','shell_command'):
        return command_allowed(args.get('command',args.get('cmd','')),n>=STRICT,claimed,draft,cwd)
    if tool=='apply_patch':
        return handoff_patch(args.get('command',args.get('patch','')),draft,cwd)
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
            '单独运行 monitor.py task，读取本任务已有记录，用 apply_patch 仅更新返回的 DRAFT.md，'
            '写明新请求、五节及第二行状态「待接手」，单独运行 monitor.py save 并复读返回的 HANDOFF.md。'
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
        if not claimed and n<HANDOFF and event.get('tool_name')=='apply_patch':
            args=event.get('tool_input') or {}
            patch=args.get('command',args.get('patch','')) if isinstance(args,dict) else ''
            paths=re.findall(r'^\*\*\* (?:\w+ File|Move to): (.+)$',patch,re.M)
            if any('.handoff' in p.replace('\\','/').lower().split('/') for p in paths):
                info=task_info(sid)
                if not info or not handoff_patch(patch,managed_file(info).with_name('DRAFT.md'),event.get('cwd')):
                    return {'hookSpecificOutput':{'hookEventName':name,'permissionDecision':'deny',
                            'permissionDecisionReason':'请先核对 monitor.py task 返回的路径，只编辑本任务 DRAFT.md，再用 save 发布。'}}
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
        msg='按 AGENTS.md 第 7 章处理未完成长任务。运行 monitor.py task 定位任务，更新草稿后运行 monitor.py save，prepare 补全五节。'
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
        if op=='claim': print(claim(sid,sys.argv[2],Path.cwd()))
        elif op=='accept': print(accept(sid,sys.argv[2],sys.argv[3],Path.cwd()))
        elif op=='check': print(check(sid,'--wait' in sys.argv[2:]))
        elif op=='status': print(json.dumps(dict(inspect(sid),task=task_info(sid))))
        elif op=='task': print(json.dumps(task(sid,Path.cwd())))
        elif op=='save': print(json.dumps(save(sid,Path.cwd())))
        else: raise SystemExit('unknown action')
