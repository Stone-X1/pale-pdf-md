"""Obsidian-friendly volumes derived from verified continuous notes, without OCR."""
from __future__ import annotations
import argparse
from bisect import bisect_right
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote

from .cli import digest, dump, escape_md
from .continuous import verify as verify_continuous
from .library import require, read_json, safe_path, check_hash
from .repair import text_hash

SCHEMA = 'pale-reading-publication-1'
CATALOG = 'Notes/00-阅读目录.md'


def split_note(text):
    header, sep, body = text.partition('\n\n')
    require(header.startswith('# ') and sep and body.endswith('\n'), 'Unexpected continuous note format')
    content = body[:-1]
    return header, content.split('\n\n') if content else []


def ranges(paragraphs, limit, preferred=()):
    """1-based inclusive ranges; a single oversized paragraph stays intact."""
    if not paragraphs:
        return [(1, 0)]
    preferred = set(preferred)
    result = []; start = 0
    while start < len(paragraphs):
        end = start; size = 0; best = None
        while end < len(paragraphs):
            extra = len(paragraphs[end]) + (2 if end > start else 0)
            if end > start and size + extra > limit:
                break
            size += extra; end += 1
            if end + 1 in preferred and size >= limit * .65:
                best = end
        if end < len(paragraphs) and best is not None:
            end = best
        result.append((start + 1, end)); start = end
    return result


def link(label, target, current):
    rel = os.path.relpath(target, Path(current).parent).replace(os.sep, '/')
    return '[' + escape_md(str(label).replace('\n', ' ')) + '](' + quote(rel, safe='/') + ')'


def validate_pages(pages, count):
    for p in pages:
        a,b = p['paragraph_start'], p['paragraph_end']
        require((a is None and b is None) or (isinstance(a,int) and isinstance(b,int) and 1 <= a <= b <= count), 'Invalid paragraph index')


def page_ranges(pages, spans):
    """Map each volume to physical page range, including overlapping pages."""
    starts = [a for a,b in spans]
    result = [[None,None] for _ in spans]
    for p in pages:
        a,b = p['paragraph_start'],p['paragraph_end']
        if a is None:
            continue
        for j in range(bisect_right(starts,a)-1, bisect_right(starts,b)):
            r=result[j]; r[0]=p['page'] if r[0] is None else r[0]; r[1]=p['page']
    return result


def bookmark_rows(index):
    pages=index['pages']; result=[]
    for row in index.get('pdf_outline', []):
        if len(row)<3: continue
        level,title,page=row[:3]
        if not isinstance(page,int) or not 1<=page<=len(pages): continue
        p=pages[page-1]; a=p['paragraph_start']
        # A bookmark into an empty/image-only page is retained but has no text target.
        result.append({'level':level,'title':title,'page':page,'paragraph':a,
                       'preferred_break':a is not None and not p.get('cross_page_join',False)})
    return result


def write_new(root, relative, text):
    path=safe_path(root,relative)
    require(not path.exists(), f'Output path collision: {relative}')
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(text,encoding='utf-8')
    return digest(path)


def export(root, out, expected=None, max_chars=120000):
    require(max_chars>=1000, 'max-chars must be at least 1000')
    verify_continuous(root); old=read_json(root/'continuous-report.json')
    require(expected is None or old['documents']==expected, 'Document count differs')
    require(not out.exists() and not out.is_relative_to(root) and not root.is_relative_to(out), 'Output must be new and separate')
    out.parent.mkdir(parents=True,exist_ok=True)
    results=[]; catalog=['# 阅读目录','',f'{old["documents"]} 份原始文档。分卷仅为阅读便利，不代表原文的章节。','']
    with tempfile.TemporaryDirectory(prefix='.publication-',dir=out.parent) as tmp:
        stage=Path(tmp)/'publication'; stage.mkdir()
        for i,item in enumerate(old['results'],1):
            original=safe_path(root,item['note']).read_text(encoding='utf-8')
            header,paras=split_note(original)
            idx=read_json(safe_path(root,item['index'])); pages=idx['pages']; validate_pages(pages,len(paras))
            bookmarks=bookmark_rows(idx); spans=ranges(paras,max_chars,(b['paragraph'] for b in bookmarks if b['preferred_break']))
            pr=page_ranges(pages,spans); entry=item['note']; volumes=[]; split=len(spans)>1
            paths=[str(Path(entry).with_suffix(''))+'.volumes/'+f'{j:03d}.md' for j in range(1,len(spans)+1)] if split else [entry]
            for j,((a,b),path) in enumerate(zip(spans,paths)):
                payload='\n\n'.join(paras[a-1:b]); prefix=header+'\n\n'; suffix='\n'
                if split:
                    prefix=header+f' · 第 {j+1:03d} 卷\n\n'
                    nav=[link('返回文档目录',entry,path)]
                    if j: nav.append(link('上一卷',paths[j-1],path))
                    if j+1<len(paths): nav.append(link('下一卷',paths[j+1],path))
                    suffix='\n\n---\n\n'+' · '.join(nav)+'\n'
                sha=write_new(stage,path,prefix+payload+suffix)
                volumes.append({'note':path,'sha256':sha,'paragraph_start':a,'paragraph_end':b,'pages':pr[j], 'prefix_chars':len(prefix),'body_chars':len(payload),'suffix_chars':len(suffix)})
            entry_sha=volumes[0]['sha256']
            if split:
                lines=[header,'','按原文段落分卷；以下 PDF 页码为有文字对应的物理页码范围，可能重叠。','']
                for j,v in enumerate(volumes,1):
                    a,b=v['pages']; span=f'（PDF {a}–{b} 页）' if a is not None else ''
                    lines.append('- '+link(f'第 {j:03d} 卷',v['note'],entry)+' '+span)
                if bookmarks:
                    lines += ['','## PDF 原有书签','', '书签链接指向所在卷，不保证定位到书签所在段落。','']
                    starts=[a for a,b in spans]
                    for bm in bookmarks:
                        title=str(bm['title']).replace('\n',' '); p=bm['paragraph']
                        label=f'{title}（PDF {bm["page"]} 页）'
                        lines.append('- '+(link(label,paths[bisect_right(starts,p)-1],entry) if p is not None else escape_md(label)))
                entry_sha=write_new(stage,entry,'\n'.join(lines)+'\n')
            catalog.append('- '+link(Path(item['source']).stem,entry,CATALOG)+(f' · {len(volumes)} 卷' if split else '')+f' · {item["pages"]} 页')
            index_path=item['index']; index_sha=write_new(stage,index_path,(safe_path(root,index_path)).read_text(encoding='utf-8'))
            results.append({'source':item['source'],'source_note_sha256':item['sha256'],'header':header,'entry':entry,'entry_sha256':entry_sha,'pages':item['pages'],'index':index_path,'index_sha256':index_sha,'paragraphs':len(paras),'volumes':volumes})
            if i%25==0 or i==len(old['results']): print(f'Publication {i}/{len(old["results"])}',flush=True)
        catalog_sha=write_new(stage,CATALOG,'\n'.join(catalog)+'\n')
        report={'schema':SCHEMA,'documents':len(results),'pages':sum(r['pages'] for r in results),'max_chars':max_chars,'split_documents':sum(len(r['volumes'])>1 for r in results),'reading_files':sum(len(r['volumes']) for r in results),'catalog':CATALOG,'catalog_sha256':catalog_sha,'results':results}
        dump(stage/'publication-report.json',report); verify(stage); stage.rename(out)
    return {k:v for k,v in report.items() if k!='results'}


def verify(root):
    r=read_json(root/'publication-report.json'); require(r['schema']==SCHEMA,'Wrong publication schema')
    check_hash(safe_path(root,r['catalog']),r['catalog_sha256']); pages=0; files=0
    for item in r['results']:
        check_hash(safe_path(root,item['entry']),item['entry_sha256']); idx=safe_path(root,item['index']); check_hash(idx,item['index_sha256'])
        index=read_json(idx)['pages']; require([p['page'] for p in index]==list(range(1,item['pages']+1)),'Page sequence differs')
        validate_pages(index,item['paragraphs']); spans=[]; bodies=[]; next_para=1
        for v in item['volumes']:
            a,b=v['paragraph_start'],v['paragraph_end']; require(a==next_para and b>=a-1,'Volume range differs'); next_para=b+1; spans.append((a,b))
            path=safe_path(root,v['note']);check_hash(path,v['sha256']);text=path.read_text(encoding='utf-8');start=v['prefix_chars'];end=start+v['body_chars']
            require(start>=0 and end>=start and end+v['suffix_chars']==len(text),'Volume body bounds differ')
            body=text[start:end]; require((len(body.split('\n\n')) if body else 0)==b-a+1,'Volume paragraph count differs'); bodies.append(body); files+=1
        require(next_para-1==item['paragraphs'] and page_ranges(index,spans)==[v['pages'] for v in item['volumes']],'Volume index differs')
        require(text_hash(item['header']+'\n\n'+'\n\n'.join(bodies)+'\n')==item['source_note_sha256'],'Continuous note reconstruction differs')
        pages+=len(index)
    require(pages==r['pages'] and files==r['reading_files'] and len(r['results'])==r['documents'],'Publication inventory differs')
    return {'verified':r['documents'],'pages':pages,'reading_files':files,'failed':0}


def dispatch(argv,check=False):
    p=argparse.ArgumentParser(prog='pale-pdf-md '+('publication-verify' if check else 'publish-reading'))
    p.add_argument('path',type=Path)
    if not check:
        p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int);p.add_argument('--max-chars',type=int,default=120000)
    a=p.parse_args(argv)
    try:
        r=verify(a.path.expanduser().resolve()) if check else export(a.path.expanduser().resolve(),a.output.expanduser().resolve(),a.expected,a.max_chars)
        print(json.dumps(r,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,RuntimeError,TypeError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
