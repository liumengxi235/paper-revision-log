#!/usr/bin/env python3
"""Local paper revision journal. Run from the manuscript project root."""
import argparse
import difflib
import hashlib
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime
from tempfile import NamedTemporaryFile
import unicodedata

ROOT = Path.cwd().resolve()
CONFIG = '规则.json'
INDEX = '修订记录.md'
TEXT = {'.tex','.bib','.bst','.cls','.sty','.md','.txt','.csv','.tsv','.json',
        '.yaml','.yml','.toml','.py','.typ','.r','.xml','.qmd','.rst','.bbl','.tikz'}

def require(ok, message):
    if not ok:
        raise ValueError(message)

def get(path):
    return json.loads(path.read_text(encoding='utf-8'))

def put(path, value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as f:
        f.write(value)
    os.replace(f.name, path)

def relative(path):
    return path.relative_to(ROOT).as_posix()

def safe(name):
    require(name and not Path(name).is_absolute() and '..' not in Path(name).parts,
            f'请使用项目内的相对路径 {name}')
    path = ROOT / name
    require(path.resolve() == path, f'请直接指定真实路径，跳过软链接 {name}')
    return path

def digest(data):
    return hashlib.sha256(data).hexdigest()

def snapshot(config, save):
    files = {relative(cfg):cfg}
    problems = []
    for pat in config['track']:
        safe(pat)
        found = False
        for path in ROOT.glob(pat):
            if log in path.parents or not path.is_file():
                continue
            safe(relative(path))
            found = True
            files[relative(path)] = path
        if not found:
            problems.append('无匹配文件 ' + pat)
    require(config['track'], '请先配置要跟踪的文件')
    result = {}
    for k, path in sorted(files.items()):
        data = path.read_bytes()
        key = digest(data)
        result[k] = key
        obj = store/key
        if save and not obj.exists():
            with NamedTemporaryFile(dir=store, delete=False) as f:
                f.write(data)
            os.replace(f.name, obj)
    for name in config.get('decisions', []):
        if name not in result:
            problems.append('现行要求文件未跟踪 ' + name)
    for r in config.get('rules', []):
        names = r['files']
        require(names, '空规则')
        require(set(r) <= {'files','same','start','end','ordered','forbid','pdf_abstract'},
                '规则字段无法识别 ' + str(r.keys()))
        if r.get('same') and len({result.get(k) for k in names}) != 1:
            problems.append('版本不一致 ' + ' / '.join(names))
        for name in names:
            if name not in result:
                problems.append('规则目标未跟踪 ' + name)
                continue
            if set(r) <= {'same','files'}:
                continue
            text = re.sub(r'\s+', ' ', safe(name).read_text(encoding='utf-8')).strip()
            if not text.startswith(r.get('start','')):
                problems.append(name + ' 开头偏离定稿')
            if not text.endswith(r.get('end','')):
                problems.append(name + ' 末尾偏离定稿')
            pos = 0
            for phrase in r.get('ordered', []):
                i = text.find(phrase, pos)
                if i < 0:
                    problems.append(name + ' 缺失或顺序错误 ' + phrase)
                    break
                pos = i+len(phrase)
            for phrase in r.get('forbid', []):
                if phrase.casefold() in text.casefold():
                    problems.append(name + ' 出现禁用内容 ' + phrase)
            if 'pdf_abstract' in r:
                pdf = r['pdf_abstract']
                if pdf not in result:
                    problems.append('缺少阅读版 ' + pdf)
                    continue
                try:
                    page = subprocess.check_output(['pdftotext','-f','1','-l','1','-layout',
                                                    str(safe(pdf)), '-']).decode()
                    excerpt = page.split('Abstract',1)[1].split('Keywords',1)[0]
                    norm = lambda s: re.sub(r'[\s-]+','',unicodedata.normalize('NFKC',s))
                    if norm(excerpt) != norm(text):
                        problems.append('PDF 摘要与源稿不一致 ' + pdf)
                except (IndexError, OSError, subprocess.CalledProcessError, UnicodeError):
                    problems.append('无法提取摘要，检查 pdftotext 和 PDF ' + pdf)
    return result, problems

def delta(old, new):
    return sorted(k for k in set(old)|set(new) if old.get(k) != new.get(k))

def render_diff(old, new, live=False):
    for k in delta(old,new):
        a,b = old.get(k),new.get(k)
        yield f'\n# {k}  {a or "新增"} -> {b or "删除"}\n'
        if Path(k).suffix.lower() not in TEXT:
            continue
        def lines(key):
            if not key:
                return []
            raw = (safe(k) if live and key==b else store/key).read_bytes()
            require(digest(raw)==key, '历史副本损坏 ' + key)
            return raw.decode('utf-8').splitlines(keepends=True)
        try:
            for line in difflib.unified_diff(lines(a),lines(b),'a/'+k,'b/'+k):
                yield line if line.endswith('\n') else line+'\n\\ No newline at end of file\n'
        except UnicodeDecodeError:
            yield '非 UTF-8 文件，见快照。\n'

def event(kind, fields, files=None, base=None):
    now = datetime.now().astimezone()
    ident = now.strftime('%Y%m%d-%H%M%S-%f')
    folder = events/ident
    folder.mkdir()
    if files is not None:
        put(folder/'files.json',files)
    if base:
        before = get(events/base/'files.json')
        changes = delta(before,files)
        put(folder/'changes.diff',''.join(render_diff(before,files)))
        fields += [('对照版本',base),('变更文件','\n'.join(changes) or '无')]
    meta = dict(id=ident,time=now.isoformat(timespec='seconds'),kind=kind,fields=fields)
    put(folder/'event.json',meta)
    title = f'## {meta["time"]}　{kind}　`{ident}`'
    body = [title]
    for label, value in fields:
        if value:
            body.append('**'+label+'**　'+str(value).replace('\n','  \n'))
    if files is not None:
        body.append(f'[快照清单](events/{ident}/files.json)' +
                    (f' · [逐行差异](events/{ident}/changes.diff)' if base else ''))
    with (log/INDEX).open('a',encoding='utf-8') as out:
        out.write('\n'+'\n\n'.join(body)+'\n')
    print(kind,ident,relative(log/INDEX))
    return ident

def run(a):
    if a.cmd=='init':
        require(not cfg.exists(), '已有记录，请运行 check')
        for pat in a.track:
            safe(pat)
        put(cfg,dict(track=a.track,decisions=[],rules=[]))
        put(log/INDEX,'# 论文修订记录\n\n[跟踪范围与定稿规则](规则.json)\n\n按时间追加。快照清单中的 SHA-256 对应 objects 下的原始文件。\n')
        print('已初始化。补齐规则后执行 baseline。')
        return
    require(cfg.exists(), '当前项目没有修订记录，请先 init')
    head = log/'HEAD'
    active = log/'进行中.json'
    base = head.read_text().strip() if head.exists() else ''
    current = get(active) if active.exists() else None
    if a.cmd=='note':
        event(a.status,[('来源',a.source),('原话或依据',a.request),('范围与处理',a.scope),
                        ('关联或取代',a.ref),('所属轮次',current and current['id'])])
        return
    if a.cmd=='begin':
        require(not current,'已有未完成的修改，运行 check 查阅')
    if a.cmd=='finish':
        require(current and current['base']==base,'无对应的进行中修改')
    if a.cmd=='baseline':
        require(not base and not current,'不能覆盖已有基线')
    else:
        require(base, '请先 baseline')
    config = get(cfg)
    before = get(events/base/'files.json') if base else {}
    files, issues = snapshot(config,a.cmd in ('baseline','finish') or getattr(a,'recover',False))
    changed = delta(before,files)
    if base:
        print('基线',base,'跟踪',len(files),'变化',len(changed))
        if changed:
            print(*changed,sep='\n')
    if base and (relative(cfg) in changed or any(k in changed for k in config.get('decisions',[]))):
        if not (getattr(a,'decision',None) or (current and current.get('decision'))):
            issues.append('规则或作者要求有改动，需要 --decision 写明作者决定及被替代的条目')
    allow = getattr(a,'allow',None) or (current or {}).get('allow',[])
    if allow:
        for name in changed:
            if not any(fnmatchcase(name,pat) for pat in allow):
                issues.append('超出本轮范围 ' + name)
    if issues:
        print(*issues,sep='\n',file=sys.stderr)
    if a.cmd=='check':
        if a.diff:
            print(''.join(render_diff(before,files,live=True)))
        print('现行要求',*config.get('decisions',[]))
        if current:
            print('未完成',json.dumps(current,ensure_ascii=False))
        if changed and not current:
            print('发现未登记修改，请先核对来源，再用 begin --recover 追记。')
        require(not issues and (current or not changed),'检查未通过')
        print('自动规则通过' + ('，本轮仍需 finish' if current else '，与登记版本一致'))
        return
    if a.cmd=='baseline':
        require(not issues,'基线未通过，核实后重试')
        ident=event('首次建档',[('依据与覆盖边界',a.request),('跟踪文件数',len(files)),
                                ('验证',a.verify)],files)
    if a.cmd=='begin':
        require(not changed or a.recover, '发现未登记变化，请核实来源后单独 begin --recover')
        require(not issues or a.recover,'开始前检查未通过')
        fields=[('来源',a.source),('原话或依据',a.request),('范围与边界',a.scope),
                ('允许变更',a.allow),('关联',a.ref),('作者新决定',a.decision),('起点',base),
                ('接手时异常','\n'.join(issues))]
        ident=event('追记外部改动' if a.recover else '开始修改',fields,
                    files if a.recover else None,base if a.recover else None)
        put(active,dict(id=ident,base=base,scope=a.scope,request=a.request,decision=a.decision,allow=a.allow))
        return
    if a.cmd=='finish':
        ok = not issues and not a.hold
        ident=event('完成' if ok else '待修正',[('所属轮次',current['id']),('本轮要求',current['request']),
                      ('实际改动和理由',a.summary),('允许变更',allow),('作者新决定',a.decision or current.get('decision')),
                      ('验证与未决项',a.verify),('自动核对','\n'.join(issues) or '通过')],files,base)
        require(ok,'已保留差异，基线未推进。处理后继续 finish')
    put(head,ident+'\n')
    if current:
        active.unlink()

def nonempty(s):
    if not s.strip():
        raise argparse.ArgumentTypeError('请填写具体内容')
    return s.strip()

def parse():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log',default='文档/论文修订记录')
    sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('init').add_argument('track',nargs='+')
    sub.add_parser('check').add_argument('--diff',action='store_true')
    for cmd in ['baseline','note','begin','finish']:
        q=sub.add_parser(cmd)
        if cmd!='finish':
            q.add_argument('--request',required=True,type=nonempty)
        if cmd in ['note','begin']:
            q.add_argument('--scope',required=True,type=nonempty)
            q.add_argument('--source',required=True,type=nonempty)
            q.add_argument('--ref')
        if cmd in ['baseline','finish']:
            q.add_argument('--verify',required=True,type=nonempty)
        if cmd in ['begin','finish']:
            q.add_argument('--decision',type=nonempty)
            q.add_argument('--allow',action='append',type=nonempty,help='限定本轮变更路径，可重复')
        if cmd=='begin':
            q.add_argument('--recover',action='store_true')
        if cmd=='finish':
            q.add_argument('--summary',required=True,type=nonempty)
            q.add_argument('--hold',action='store_true')
        if cmd=='note':
            q.add_argument('--status',required=True,choices=['待办','建议','已决定','未采纳','已取代','已落实','历史索引'])
    return p.parse_args()

if __name__=='__main__':
    try:
        args=parse()
        log=safe(args.log)
        require(log!=ROOT,'记录目录须独立')
        cfg=log/CONFIG
        store=log/'objects'
        events=log/'events'
        if args.cmd=='init':
            require(not log.exists() or not any(log.iterdir()),'记录目录已有内容，请先检查')
            events.mkdir(parents=True)
            store.mkdir()
        if args.cmd=='check' or not log.exists():
            run(args)
        else:
            lock=log/'.writing'
            with lock.open('x'):
                try:
                    run(args)
                finally:
                    lock.unlink()
    except (ValueError,KeyError,OSError,TypeError) as exc:
        sys.exit(str(exc))
