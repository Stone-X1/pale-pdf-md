"""Read-only verification and local audit tools for native and compact libraries."""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import random
import re
import sys
import tempfile

import pymupdf as fitz
from .cli import digest, discover, dump, escape_md, reflow, Line

PAGE = re.compile(r'^## PDF page (\d{6,})\s*$')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    require(path.is_file() and not path.is_symlink(), f'Missing or unsafe file: {path}')
    return json.loads(path.read_text(encoding='utf-8'))


def safe_path(root, relative):
    p = Path(relative)
    require(not p.is_absolute() and '..' not in p.parts and p.parts, 'Unsafe relative path')
    target = root / p
    require(not any((root / Path(*p.parts[:i])).is_symlink() for i in range(1,len(p.parts)+1)), f'Symlink refused: {target}')
    return target


def check_hash(path, expected):
    require(path.is_file() and not path.is_symlink() and digest(path)==expected, f'Missing or changed: {path}')


def documents(root):
    require(root.is_dir(), 'Library does not exist')
    require(not any(root.rglob('.pale-stage-*')) and not any(root.rglob('.compact-*')), 'Unfinished staging directories exist')
    found = sorted(set(p.parent for name in ('manifest.json','export-manifest.json') for p in root.rglob(name)))
    require(bool(found), 'No document manifests found')
    return found


def metadata(root, doc, standalone=False):
    rel=doc.relative_to(root).as_posix()
    require(safe_path(root,rel)==doc, 'Unsafe document directory')
    compact=(doc/'export-manifest.json').exists()
    if compact:
        outer=read_json(doc/'export-manifest.json')
        require(outer['format']=='pale-text-export-1' and (outer['source_relative_path']==rel or standalone and Path(outer['source_relative_path']).name==doc.name), 'Unexpected export schema or source path')
        check_hash(doc/'source-manifest.json',outer['source_manifest_sha256'])
        m=read_json(doc/'source-manifest.json')
        require(outer['pages']==m['pages'] and outer['source_pdf_sha256']==m['source_sha256'], 'Export/source manifest mismatch')
        artifacts=outer['artifacts']
        require(set(artifacts)=={m['markdown'],'pages.jsonl.gz','source-manifest.json'}, 'Unexpected export artifact set')
    else:
        m=read_json(doc/'manifest.json'); outer=None; artifacts=m['artifacts']
        require(m.get('format')=='pale-native-2' or m['config']['version']=='0.1.0','Unsupported native format')
    name=m['markdown']
    require(Path(name).name==name and name.endswith('.md') and m['source_name']==doc.name, 'Unexpected source/Markdown name')
    require(isinstance(m['pages'],int) and m['pages']>0,'Invalid page count')
    require(name in artifacts and ('pages.jsonl.gz' in artifacts or 'pages.jsonl' in artifacts),'Missing required artifact')
    raw='pages.jsonl.gz' if 'pages.jsonl.gz' in artifacts else 'pages.jsonl'
    extra={'repair-parent.json','repair-log.jsonl'} if not compact and m.get('encoding_repair') else set()
    if not compact and m.get('glyph_recovery'):
        require(not extra,'Multiple repair formats')
        extra={'glyph-parent.json','glyph-evidence.jsonl.gz'}
    if not compact and m.get('residual_fusion'):
        require(m.get('glyph_recovery'),'Fusion requires glyph parent')
        extra |= {'fusion-parent.json','fusion-log.json'}
    require(not extra or extra <= artifacts.keys(),'Missing repair evidence')
    require(all(n in (name,raw,'source-manifest.json') or n in extra or (not compact and re.fullmatch(r'assets/page-\d{6,}\.png',n)) for n in artifacts),'Unexpected artifact path')
    return m,outer,artifacts,raw,rel


def records(doc, raw):
    opener=gzip.open if raw.endswith('.gz') else open
    with opener(doc/raw,'rt',encoding='utf-8') as f:
        for line in f: yield json.loads(line)


def verify_one(root, doc, pdf_root):
    m,outer,artifacts,raw,rel=metadata(root,doc)
    for n,h in artifacts.items(): check_hash(safe_path(doc,n),h)
    if outer:
        with gzip.open(doc/raw,'rb') as f:
            require(hashlib.file_digest(f,'sha256').hexdigest()==m['artifacts']['pages.jsonl'],'Original page records differ')
    actual=0
    for actual,r in enumerate(records(doc,raw),1):
        require(r['page']==actual,f'Unexpected record page {actual}')
        require(isinstance(r['lines'],list) and isinstance(r['flags'],list) and isinstance(r['removed_margins'],list),'Invalid page record')
    require(actual==m['pages'],'Record count differs')
    headings=0
    with (doc/m['markdown']).open(encoding='utf-8') as f:
        for line in f:
            if hit:=PAGE.fullmatch(line):
                headings+=1; require(int(hit[1])==headings,'Markdown page sequence differs')
    require(headings==actual,'Markdown page count differs')
    if m.get('encoding_repair'):
        from .repair import verify_repair
        verify_repair(doc,m)
    if m.get('glyph_recovery'):
        from .glyph_recovery import verify_glyph
        verify_glyph(doc,m)
    if m.get('residual_fusion'):
        from .fusion import verify_fusion
        verify_fusion(doc,m,rel)
    if pdf_root is not None:
        pdf=safe_path(pdf_root,rel)
        check_hash(pdf,m['source_sha256'])
        with fitz.open(pdf) as d: require(len(d)==actual,'PDF page count differs')
    return {'document':rel,'pages':actual,'review_pages':len(m['review']),'statistics':m['statistics'],'format':'compact' if outer else 'native'}


def verify_library(root,pdfs=None,expected=None,quiet=False):
    docs=documents(root)
    require(expected is None or len(docs)==expected,f'Expected {expected}, found {len(docs)} documents')
    if pdfs is not None:
        require(pdfs.is_dir(),'PDF root does not exist')
        inventory={rel.as_posix() for _,rel in discover(pdfs, root)}
        actual={d.relative_to(root).as_posix() for d in docs}
        require(inventory==actual,f'PDF inventory mismatch: {len(inventory-actual)} missing conversions, {len(actual-inventory)} extra conversions')
    results=[]; failures=[]
    for i,doc in enumerate(docs,1):
        try:
            r=verify_one(root,doc,pdfs); results.append(r)
            if not quiet: print(f'[{i}/{len(docs)}] verified: {r["document"]}',flush=True)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, EOFError) as e:
            failures.append({'document':doc.relative_to(root).as_posix(),'error':str(e)})
            print(f'FAILED: {doc}: {e}',file=sys.stderr,flush=True)
    return {'verified':len(results),'failed':len(failures),'pages':sum(r['pages'] for r in results),'source_pdfs_checked':pdfs is not None,'results':results,'failures':failures}


def category(r):
    flags=set(r['flags'])
    if r.get('ocr_text') or flags & {'ocr_failed','ocr_empty','image_or_vector_only'}: return 'ocr'
    if 'suspect_encoding' in flags: return 'encoding'
    if flags & {'possible_columns_or_table','rotated_text','overlapping_text'} or r.get('images') or r.get('drawings'): return 'layout'
    if flags: return 'other_review'
    return 'native'


def sample_library(root,pdfs,out,per_group,seed):
    require(pdfs.is_dir(),'PDF root does not exist')
    require(not out.exists() and not out.is_symlink(),'Audit output must be a new directory')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Audit destination must be disjoint from inputs')
    rng=random.Random(seed); counts=Counter(); samples={}
    for doc in documents(root):
        m,_,_,raw,_=metadata(root,doc)
        for r in records(doc,raw):
            group=category(r); counts[group]+=1
            bucket=samples.setdefault(group,[])
            item=(doc,r['page'])
            if len(bucket)<per_group: bucket.append(item)
            elif (j:=rng.randrange(counts[group]))<per_group: bucket[j]=item
    selected={}
    for group,bucket in samples.items():
        for doc,page in bucket: selected.setdefault(doc,{})[page]=group
    out.parent.mkdir(parents=True,exist_ok=True)
    entries=[]
    with tempfile.TemporaryDirectory(prefix='.audit-',dir=out.parent) as tmp:
        stage=Path(tmp)/'audit'; stage.mkdir()
        for doc, wanted in sorted(selected.items()):
            m,_,_,raw,rel=metadata(root,doc)
            verify_one(root,doc,pdfs)
            sections={}; active=None
            with (doc/m['markdown']).open(encoding='utf-8') as f:
                for line in f:
                    if hit:=PAGE.fullmatch(line): active=int(hit[1])
                    if active in wanted: sections.setdefault(active,[]).append(line)
            with fitz.open(safe_path(pdfs,rel)) as pdf:
                for r in records(doc,raw):
                    page=r['page']
                    if page not in wanted: continue
                    label=f'{len(entries)+1:04d}'; png=label+'.png'; md=label+'.md'; data=label+'.json'
                    pdf[page-1].get_pixmap(dpi=150,alpha=False).save(str(stage/png))
                    (stage/md).write_text(''.join(sections[page]),encoding='utf-8')
                    dump(stage/data,r)
                    entries.append({'source':rel,'page':page,'group':wanted[page],'image':png,'markdown':md,'record':data,'flags':r['flags']})
        dump(stage/'audit.json',{'seed':seed,'population':dict(counts),'samples':entries,'note':'Stratified diagnostic sample; not an accuracy estimate.'})
        lines=['# Local PDF quality audit','',f'Seed: {seed}. Samples: {len(entries)}. Not an accuracy estimate.','', 'Compare the original image, Markdown and raw record. Record omissions, reading order, OCR errors and paragraph breaks.','']
        for e in entries:
            lines.extend([f'## {escape_md(e["source"])} — p. {e["page"]} ({e["group"]})',f'- [Original page image]({e["image"]}) · [Markdown]({e["markdown"]}) · [Record]({e["record"]})','- Verdict: pending',''])
        (stage/'INDEX.md').write_text('\n'.join(lines),encoding='utf-8')
        require(not out.exists(),'Audit output appeared'); stage.rename(out)
    return {'sampled':len(entries),'population':dict(counts),'output':str(out)}


def render_document(doc,output,profile):
    m,_,artifacts,raw,_=metadata(doc.parent,doc,standalone=True)
    for n,h in artifacts.items(): check_hash(safe_path(doc,n),h)
    require(not m.get('glyph_recovery'),'Render of source-glyph library not yet supported; use its verified Markdown')
    from .repair import repair_info, repaired_section
    from .encoding import candidate
    info, repair_log=repair_info(doc,m)
    require(not output.exists() and not output.is_symlink() and not output.is_relative_to(doc),'Render must use a new file outside source document')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.render-',dir=output.parent) as tmp:
        staged=Path(tmp)/'render.md'
        with staged.open('w',encoding='utf-8') as f:
            f.write('# '+escape_md(Path(m['markdown']).stem)+'\n\n<!-- Re-rendered from saved page records; original PDF required for visuals. -->\n\n')
            if m.get('outline'):
                f.write('## PDF outline\n\n')
                for level,title,p in m['outline']:
                    if 1<=p<=m['pages']: f.write('  '*max(0,level-1)+'- '+escape_md(title)+f' ([p. {p}](#pdf-page-{p:06d}))\n')
                f.write('\n')
            count=0
            for count,r in enumerate(records(doc,raw),1):
                require(r['page']==count,'Invalid page order')
                if count in repair_log:
                    decoded=candidate(r['lines']); require(decoded is not None,'Candidate no longer matches')
                    f.write(repaired_section(r,decoded,profile)); continue
                flags=r['flags']; removed=Counter(json.dumps(l,sort_keys=True) for l in r['removed_margins']); kept=[]
                for l in r['lines']:
                    key=json.dumps(l,sort_keys=True)
                    if removed[key]: removed[key]-=1
                    else: kept.append(Line(**l))
                require(not any(removed.values()),'Removed lines do not match original lines')
                f.write(f'## PDF page {count:06d}\n\n')
                if flags: f.write('<!-- REVIEW: '+', '.join(flags)+' -->\n\n')
                if r.get('images') or r.get('drawings') or flags and flags!=['blank_or_unextractable']:
                    f.write(f'<!-- Source page {count} image omitted; see original PDF. -->\n\n')
                if r.get('ocr_text'): f.write('### Unverified OCR candidate\n\n'+'\n\n'.join(escape_md(t) for t in r['ocr_text'].splitlines() if t.strip())+'\n\n### Original text layer\n\n')
                f.write('\n\n'.join(reflow(kept,profile=='literal' or bool(set(flags)&{'possible_columns_or_table','overlapping_text','rotated_text','suspect_encoding'})))+'\n\n')
            require(count==m['pages'],'Record count differs')
        # Exclusive installation: never overwrite a note even if it appeared during render.
        with output.open('xb') as dest, staged.open('rb') as src:
            import shutil
            shutil.copyfileobj(src,dest)
    return {'pages':count,'output':str(output)}


def dispatch(argv):
    command=argv[0]; p=argparse.ArgumentParser(prog='pale-pdf-md '+command)
    p.add_argument('path',type=Path)
    if command in ('verify','audit'):
        p.add_argument('--pdf-root',type=Path,required=command=='audit')
    if command=='verify': p.add_argument('--expected',type=int); p.add_argument('--quiet',action='store_true')
    if command in ('audit','render'): p.add_argument('-o','--output',type=Path,required=True)
    if command=='audit': p.add_argument('--per-group',type=int,default=24); p.add_argument('--seed',type=int,default=2026)
    if command=='render': p.add_argument('--profile',choices=['prose','literal'],default='prose')
    a=p.parse_args(argv[1:]); root=a.path.expanduser().resolve()
    try:
        if command=='verify':
            r=verify_library(root,a.pdf_root.expanduser().resolve() if a.pdf_root else None,a.expected,a.quiet)
            print(json.dumps({k:v for k,v in r.items() if k!='results'},ensure_ascii=False,indent=2)); return int(bool(r['failed']))
        if command=='audit':
            require(1<=a.per_group<=100,'per-group must be 1–100')
            r=sample_library(root,a.pdf_root.expanduser().resolve(),a.output.expanduser().resolve(),a.per_group,a.seed)
        elif command=='render': r=render_document(root,a.output.expanduser().resolve(),a.profile)
        elif command=='inspect':
            m,_,_,_,_=metadata(root.parent,root,standalone=True); r={k:v for k,v in m.items() if k!='artifacts'}
        elif command=='report':
            docs=documents(root); stats=Counter(); pages=review=0
            for doc in docs:
                m,_,_,_,_=metadata(root,doc); stats.update(m['statistics']); pages+=m['pages']; review+=len(m['review'])
            r={'documents':len(docs),'pages':pages,'review_pages':review,'statistics':dict(stats),'note':'Manifest summary, not integrity verification'}
        else:
            files=discover(root,root.parent/'_unused_scan_output'); pages=0; failed=[]
            for pdf,rel in files:
                try:
                    with fitz.open(pdf) as d:
                        require(not d.needs_pass,'Encrypted PDF'); pages+=len(d)
                except (OSError,ValueError,RuntimeError) as e: failed.append({'source':str(rel),'error':str(e)})
            r={'documents':len(files),'pages':pages,'source_bytes':sum(p.stat().st_size for p,_ in files),'failed':failed}
        print(json.dumps(r,ensure_ascii=False,indent=2)); return int(command=='scan' and bool(r['failed']))
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
        print(f'Error: {e}',file=sys.stderr); return 1
