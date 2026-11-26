"""Finish triage outside a source-backed recovery cohort; never apply OCR guesses."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import argparse
import json
from pathlib import Path
import random
import sys
import tempfile
import html

import pymupdf as fitz
from .cli import check_space, dump
from .encoding import BAD_CONTROL
from .glyph_atlas import crop
from .library import documents, metadata, records, require, read_json, safe_path, check_hash
from .quality import PRIVATE, C1, classify
from .residual import engine_info, recognize


def unusual(c):
    return bool(PRIVATE.fullmatch(c) or BAD_CONTROL.fullmatch(c) or C1.fullmatch(c) or c=='\ufffd')


def glyphs(page):
    """Keep resource identity in the grouping key; span font names alone are ambiguous."""
    fonts=page.get_fonts(full=True)
    for block in page.get_text('rawdict',flags=fitz.TEXTFLAGS_TEXT)['blocks']:
        for line in block.get('lines',[]):
            for span in line['spans']:
                resources=tuple(sorted(tuple(x) for x in fonts if x[3].split('+')[-1]==span['font'].split('+')[-1]))
                for c in span['chars']:
                    if not c.get('synthetic') and unusual(c['c']):
                        yield (span['font'],resources,f'U+{ord(c["c"]):04X}'),c['bbox'],line['bbox']


def recognize_page(page,dpi):
    if page.rect.width*dpi/72*page.rect.height*dpi/72>32_000_000:
        return None, 'render_too_large'
    pix=page.get_pixmap(dpi=dpi,colorspace=fitz.csRGB,alpha=False)
    data=pix.samples
    if data == data[:3]*(len(data)//3):
        return None,'uniform_render'
    return pix.tobytes('png'),None


def run(root,pdfs,out,expected=None,workers=8,dpi=250,lang='chi_sim+eng',per_glyph=2,sample_limit=24,seed=2026):
    require(1<=workers<=16 and 150<=dpi<=350 and 1<=per_glyph<=3 and 0<=sample_limit<=60,'Invalid limits')
    require(pdfs.is_dir(),'PDF root does not exist')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output')
    previous=read_json(root/'fusion-report.json'); parent=read_json(root/'identity-parent-report.json')
    require(previous['method']=='residual-fusion-v1','Use the Fusion library')
    cohort={r['source'] for r in parent['results'] if r['targeted']}
    docs=documents(root);require(len(docs)==previous['documents'] and (expected is None or expected==len(docs)),'Document count mismatch')
    require(cohort <= {d.relative_to(root).as_posix() for d in docs},'Missing target document')
    exe,version=engine_info(lang); out.parent.mkdir(parents=True,exist_ok=True);check_space(out.parent,5)
    totals=Counter(); signals=Counter(); groups=[]; affected=[]; jobs=[]; unmatched=[]; samples=[]; rng=random.Random(seed)
    with tempfile.TemporaryDirectory(prefix='.remaining-',dir=out.parent) as tmp:
        stage=Path(tmp)/'review';stage.mkdir()
        # Inventory before any render. Existing OCR and previously recovered cohort are not reprocessed.
        for i,doc in enumerate(docs,1):
            m,_,artifacts,raw,rel=metadata(root,doc);totals['pages']+=m['pages']
            if rel in cohort:continue
            check_hash(safe_path(doc,raw),artifacts[raw]);check_hash(safe_path(doc,m['markdown']),artifacts[m['markdown']])
            local=Counter(); todo={};count=0
            for count,r in enumerate(records(doc,raw),1):
                require(r['page']==count,'Page sequence mismatch')
                _,rs,hits,text=classify(r);local.update(rs)
                glyph_needed=any(hits[k] for k in ('private_use','control','c1_control','replacement'))
                retry=bool(set(r['flags'])&{'ocr_failed','ocr_empty'}) or (not text.strip() and not r.get('ocr_text'))
                if not text.strip() and r.get('ocr_text'): totals['no_native_existing_ocr']+=1
                if glyph_needed or retry:
                    todo[count]={'glyph':glyph_needed,'ocr':retry,'flags':r['flags'],'existing_ocr':bool(r.get('ocr_text')),'native_chars':len(text)}
            require(count==m['pages'],'Page count mismatch')
            signals.update(local)
            if local: affected.append({'source':rel,'signals':dict(local)})
            if todo:jobs.append((rel,m['source_sha256'],m['pages'],todo))
            if i%25==0 or i==len(docs):print(f'Inventory {i}/{len(docs)}',flush=True)
        require(totals['pages']==previous['pages'],'Page total mismatch')
        # Select source-diverse OCR evidence before running tasks; bound saved full-page images.
        buckets=[]
        for rel,_,_,todo in jobs:
            pages=[p for p,v in todo.items() if v['ocr']];rng.shuffle(pages);buckets.append([(rel,p) for p in pages])
        selected=set()
        for j in range(max(map(len,buckets),default=0)):
            for b in buckets:
                if len(selected)<sample_limit and j<len(b):selected.add(b[j])
            if len(selected)>=sample_limit:break
        totals['ocr_requested']=sum(v['ocr'] for _,_,_,todo in jobs for v in todo.values())
        totals['glyph_pages_requested']=sum(v['glyph'] for _,_,_,todo in jobs for v in todo.values())
        status=Counter();done=0;total_jobs=sum(len(x[3]) for x in jobs)
        with (stage/'ocr-candidates.jsonl').open('w',encoding='utf-8') as f, (stage/'glyph-pages.jsonl').open('w',encoding='utf-8') as gf, ThreadPoolExecutor(max_workers=workers) as pool:
            for rel,sha,n,todo in jobs:
                path=safe_path(pdfs,rel);check_hash(path,sha);bykey={};pending=[]
                def drain():
                    for item,fut in pending:
                        if fut is not None:item.update(fut.result())
                        status[item['status']]+=1
                        f.write(json.dumps(item,ensure_ascii=False)+'\n')
                        if item.get('sample'):
                            (stage/(item['sample']+'.txt')).write_text(item.get('text',item.get('error','')),encoding='utf-8')
                    pending.clear()
                with fitz.open(path) as pdf:
                    require(len(pdf)==n,'PDF page count mismatch')
                    for p,info in todo.items():
                        page=pdf[p-1]
                        if info['glyph']:
                            seen=set()
                            for key,bbox,line in glyphs(page):
                                if key not in bykey:
                                    bykey[key]={'source':rel,'source_sha256':sha,'font':key[0],'resources':key[1],'codepoint':key[2],'occurrences':0,'affected_pages':0,'samples':[],'label':f'g{len(groups)+len(bykey)+1:05d}'}
                                g=bykey[key];g['occurrences']+=1
                                if key in seen:continue
                                seen.add(key);g['affected_pages']+=1
                                if len(g['samples'])<per_glyph:
                                    label=g['label']+f'-p{p}'
                                    try:
                                        crop(page,bbox,3,300,stage/(label+'.png'));crop(page,line,3,150,stage/(label+'-line.png'))
                                        g['samples'].append({'page':p,'image':label+'.png','context':label+'-line.png'})
                                    except (ValueError,RuntimeError):g['samples'].append({'page':p,'error':'invalid crop'})
                            if not seen:unmatched.append({'source':rel,'page':p})
                            gf.write(json.dumps({'source':rel,'page':p,'groups':sorted(bykey[k]['label'] for k in seen)},ensure_ascii=False)+'\n')
                        if info['ocr']:
                            png,reason=recognize_page(page,dpi)
                            item={'source':rel,'source_sha256':sha,'page':p,**info}
                            if reason:item['status']=reason;pending.append((item,None))
                            else:
                                if (rel,p) in selected:
                                    label=f'o{len(samples)+1:04d}';(stage/(label+'.png')).write_bytes(png);item['sample']=label;samples.append({'source':rel,'page':p,'label':label})
                                pending.append((item,pool.submit(recognize,exe,png,lang)))
                            if len(pending)>=workers*2:drain()
                    drain()
                groups.extend(bykey.values());done+=len(todo)
                print(f'Review {done}/{total_jobs} pages; OCR results={sum(status.values())}',flush=True)
        require(sum(status.values())==totals['ocr_requested'],'OCR inventory mismatch')
        report={'schema':'pale-remaining-quality-1','documents':len(docs),'excluded_target_documents':len(cohort),**dict(totals),'signals_including_overlaps':dict(signals),'ocr_status':dict(status),'engine':version,'lang':lang,'dpi':dpi,'workers':workers,'glyph_groups':groups,'glyph_pages_without_raw_match':unmatched,'samples':samples,'affected_documents':affected,'note':'Diagnostic candidates only. Uniform rendered pixels are not proof of blank source. Existing OCR is not re-run except failed/empty flags. Font-resource groups are not approved mappings. Original library unchanged.'}
        dump(stage/'report.json',report)
        with (stage/'INDEX.html').open('w',encoding='utf-8') as f:
            f.write('<!doctype html><meta charset="utf-8"><title>Remaining quality</title><style>body{font:15px system-ui;max-width:1000px;margin:auto}article{border-bottom:1px solid #ccc;padding:12px}img{max-width:100%;vertical-align:middle}</style><h1>Remaining quality — candidate evidence</h1>')
            for g in sorted(groups,key=lambda x:-x['affected_pages']):
                f.write(f'<article>{html.escape(g["source"])} · {html.escape(g["font"])} · {g["codepoint"]} · {g["affected_pages"]} pages<br>')
                for s in g['samples']:
                    if 'image' in s:f.write(f'P{s["page"]} <img src="{s["image"]}"> <img src="{s["context"]}"><br>')
                f.write('</article>')
            f.write('<h2>OCR samples</h2>')
            for s in samples:f.write(f'<article>{html.escape(s["source"])} p.{s["page"]} · <a href="{s["label"]}.png">Original</a> · <a href="{s["label"]}.txt">OCR</a></article>')
        require(not out.exists(),'Output appeared');stage.rename(out)
    return report


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md remaining-quality');p.add_argument('path',type=Path);p.add_argument('--pdf-root',required=True,type=Path);p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int);p.add_argument('--workers',type=int,default=8);p.add_argument('--dpi',type=int,default=250);p.add_argument('--lang',default='chi_sim+eng');p.add_argument('--per-glyph',type=int,default=2);p.add_argument('--sample-limit',type=int,default=24)
    a=p.parse_args(argv)
    try:
        r=run(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.output)),a.expected,a.workers,a.dpi,a.lang,a.per_glyph,a.sample_limit)
        print(json.dumps({k:v for k,v in r.items() if k not in ('glyph_groups','samples','affected_documents','glyph_pages_without_raw_match')}|{'glyph_groups':len(r['glyph_groups']),'glyph_pages_without_raw_match':len(r['glyph_pages_without_raw_match']),'sampled':len(r['samples'])},ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:print(f'Error: {e}',file=sys.stderr);return 1
