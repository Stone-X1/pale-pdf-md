"""Evidence-first residual OCR: page candidates only, never replace a library."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile

import pymupdf as fitz
from .cli import check_space, dump, escape_md
from .encoding import candidate, suspect
from .font_audit import known
from .glyph_recovery import IDENTITY_METHOD, evidence_entries, policy_map, raw_evidence
from .library import documents, metadata, records, safe_path, check_hash, require, read_json, verify_one
from .quality import classify
from .repair import sections


def is_encoding_suspect(record):
    return suspect(record['lines']) or 'suspect_encoding' in record['flags']


def plan(root, expected=None):
    """Reconcile residual page IDs against the current report, not merely its count."""
    report=read_json(root/'glyph-recovery-report.json')
    require(report['method']==IDENTITY_METHOD,'Use the font-identity recovery library')
    docs=documents(root)
    results=report['results']; summary={d['source']:d for d in results}
    require(len(summary)==len(results)==len(docs)==report['documents'],'Inventory mismatch')
    require(expected is None or len(docs)==expected,'Unexpected document count')
    totals=Counter(); outside=Counter(); affected=[]; targets=[]
    for i,doc in enumerate(docs,1):
        m,_,artifacts,raw,rel=metadata(root,doc)
        require(rel in summary and summary[rel]['pages']==m['pages'],'Report/document mismatch')
        check_hash(safe_path(doc,raw),artifacts[raw]);check_hash(safe_path(doc,m['markdown']),artifacts[m['markdown']])
        info=m.get('glyph_recovery'); recovered=set()
        if info:
            require(info['method']==IDENTITY_METHOD and summary[rel]['targeted'],'Unexpected glyph policy')
            check_hash(doc/'glyph-evidence.jsonl.gz',artifacts['glyph-evidence.jsonl.gz'])
            recovered={e['page'] for e in evidence_entries(doc)}
        require(len(recovered)==summary[rel]['recovered'],'Recovery count mismatch')
        require(all(1<=p<=m['pages'] for p in recovered),'Invalid recovery page')
        todo=[]; local=Counter(); p=0
        for p,r in enumerate(records(doc,raw),1):
            require(r['page']==p,'Page sequence mismatch')
            if p in recovered: continue
            if summary[rel]['targeted'] and is_encoding_suspect(r):
                todo.append(p)
            elif not summary[rel]['targeted']:
                state,reasons,_,_=classify(r)
                if state=='shift_candidate':local['unapplied_shift_candidate']+=1
                elif state=='other_suspect':local[reasons[0]]+=1
                # Count OCR/no-text/layout signals separately, not as confirmed errors.
                if reasons and state=='not_legacy_suspect':local['additional:'+reasons[0]]+=1
        require(p==m['pages'],'Page count mismatch')
        require(len(todo)==summary[rel]['unresolved_suspect'],'Residual inventory does not match recovery report')
        if todo: targets.append((doc,rel,m,todo))
        if local:
            outside.update(local); affected.append({'source':rel,'counts':dict(local)})
        totals.update({'pages':p,'recovered':len(recovered),'residual':len(todo)})
        if (i%25==0 or i==len(docs)):print(f'Inventory {i}/{len(docs)}; target residual={totals["residual"]}',flush=True)
    require(totals['pages']==report['pages'] and totals['recovered']==report['recovered'] and totals['residual']==report['unresolved_suspect'],'Totals mismatch')
    require(sum(bool(r['targeted']) for r in results)==report['target_documents'],'Target count mismatch')
    return targets,{'documents':len(docs),**dict(totals),'outside_target_signals':dict(outside),'outside_target_documents':affected}


def partial_text(page,info):
    """Only a diagnostic comparison; unknown glyphs remain explicit markers."""
    if not info or [list(x) for x in page.get_fonts(full=True)]!=[info['font']['resource']]:return None
    mapping=policy_map(info['method'],info.get('atlas_chars',[])); result=[]
    for l in raw_evidence(page):
        if l['fonts']!=[info['font']['name']] or l['unknown_space']:return None
        synthetic=set(l['synthetic']); buf=[]
        for j,c in enumerate(l['text']):
            v=' ' if j in synthetic and c==' ' else known(c,mapping) if j not in synthetic else None
            buf.append(v if v is not None else f'⟦U+{ord(c):04X}⟧')
        result.append(''.join(buf))
    return '\n'.join(result)


def engine_info(lang):
    exe=shutil.which('tesseract');require(exe,'Tesseract not installed')
    version=subprocess.run([exe,'--version'],capture_output=True,text=True,check=True,timeout=15).stdout.splitlines()[0]
    langs=subprocess.run([exe,'--list-langs'],capture_output=True,text=True,check=True,timeout=15).stdout.splitlines()[1:]
    require(all(x in langs for x in lang.split('+')),'Requested Tesseract language data not installed')
    return exe,version


def recognize(exe,png,lang):
    try:
        # Each process uses a single OpenMP thread. Parallelize across pages instead.
        p=subprocess.run([exe,'stdin','stdout','-l',lang,'--psm','3'],input=png,capture_output=True,timeout=180,
                         env={**os.environ,'OMP_THREAD_LIMIT':'1'})
        if p.returncode:return {'status':'failed','error':p.stderr.decode('utf-8','replace')[-500:]}
        text=p.stdout.decode('utf-8','replace').strip()
        if not text:return {'status':'empty','text':''}
        return {'status':'candidate','text':text}
    except (OSError,subprocess.TimeoutExpired) as e:return {'status':'failed','error':str(e)[:500]}


def run(root,pdfs,out,expected=None,workers=4,dpi=250,lang='chi_sim+eng',sample_limit=20,seed=2026,inventory_only=False):
    require(1<=workers<=16 and 150<=dpi<=350 and 0<=sample_limit<=40,'Invalid worker, DPI or sample limit')
    require(pdfs.is_dir(),'PDF root does not exist')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)),'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output')
    exe,version=(None,None) if inventory_only else engine_info(lang)
    targets,report=plan(root,expected)
    out.parent.mkdir(parents=True,exist_ok=True);check_space(out.parent,5)
    with tempfile.TemporaryDirectory(prefix='.residual-',dir=out.parent) as tmp:
        stage=Path(tmp)/'result';stage.mkdir(); rows=[]; counts=Counter(); samples=[]
        # Select image comparison samples across documents, without replacing any OCR candidate.
        rng=random.Random(seed); buckets=[]
        for _,rel,_,pages in targets:
            a=pages.copy();rng.shuffle(a);buckets.append([(rel,p) for p in a])
        selected=set()
        for j in range(max((len(b) for b in buckets),default=0)):
            for b in buckets:
                if len(selected)<sample_limit and j<len(b):selected.add(b[j])
            if len(selected)>=sample_limit:break
        for doc,rel,m,pages in targets:
            verify_one(root,doc,pdfs)
            pdfpath=safe_path(pdfs,rel); wanted=set(pages); local={}
            old={p:b for p,b in sections(doc/m['markdown']) if p in wanted}
            require(set(old)==wanted,'Missing baseline sections')
            if inventory_only:
                rows.extend({'source':rel,'page':p,'status':'not_run'} for p in pages);continue
            with fitz.open(pdfpath) as pdf, ThreadPoolExecutor(max_workers=workers) as pool:
                pending={}
                def drain():
                    done,_=wait(pending,return_when=FIRST_COMPLETED)
                    for fut in done:
                        item=pending.pop(fut); item.update(fut.result()); local[item['page']]=item
                        counts[item['status']]+=1
                        print(f'OCR {sum(counts.values())}/{report["residual"]} {item["status"]}: {rel} p.{item["page"]}',flush=True)
                for p in pages:
                    while len(pending)>=workers*2:drain()
                    check_space(stage,5);page=pdf[p-1]
                    item={'source':rel,'page':p,'source_sha256':m['source_sha256'],
                          'baseline_section_sha256':hashlib.sha256(old[p].encode()).hexdigest(),
                          'partial_glyph_text':partial_text(page,m.get('glyph_recovery'))}
                    # Bound pixel dimensions before rendering oversized pages.
                    if page.rect.width*dpi/72*page.rect.height*dpi/72>32_000_000:
                        item.update(status='failed',error='Page exceeds 32 megapixel render cap'); local[p]=item;counts['failed']+=1;continue
                    png=page.get_pixmap(dpi=dpi,alpha=False).tobytes('png')
                    if (rel,p) in selected:
                        label=f'{len(samples)+1:04d}'; (stage/(label+'.png')).write_bytes(png)
                        (stage/(label+'.baseline.md')).write_text(old[p],encoding='utf-8')
                        samples.append({'source':rel,'page':p,'label':label,'image':label+'.png'})
                    pending[pool.submit(recognize,exe,png,lang)]=item
                while pending:drain()
            check_hash(pdfpath,m['source_sha256']);require(set(local)==wanted,'Missing OCR results')
            rows.extend(local[p] for p in pages)
        indexed={(r['source'],r['page']):r for r in rows}
        for sample in samples:
            r=indexed[sample['source'],sample['page']]; label=sample['label']
            (stage/(label+'.ocr.txt')).write_text(r.get('text',r.get('error','')),encoding='utf-8')
            (stage/(label+'.glyph.txt')).write_text(r.get('partial_glyph_text') or '[not available]',encoding='utf-8')
        with (stage/'candidates.jsonl').open('w',encoding='utf-8') as f:
            for r in rows:f.write(json.dumps(r,ensure_ascii=False)+'\n')
        require(len(rows)==report['residual'],'Candidate count mismatch')
        report.update(schema='pale-residual-ocr-1',engine=version,lang=lang,dpi=dpi,workers=workers,inventory_only=inventory_only,
                      ocr_status=dict(counts),samples=samples,note='Candidates only, not applied. Outside-target signals are diagnostic and not confirmed errors. No source or library files modified.')
        dump(stage/'report.json',report)
        index=['# Residual OCR review','',report['note'],'',f'Pages: {report["pages"]}; recovered: {report["recovered"]}; target residual: {report["residual"]}.','']
        for s in samples:
            l=s['label'];index += [f'## {escape_md(s["source"])} — p. {s["page"]}',f'[Source]({l}.png) · [Baseline]({l}.baseline.md) · [OCR]({l}.ocr.txt) · [Partial glyph]({l}.glyph.txt)','']
        (stage/'INDEX.md').write_text('\n'.join(index),encoding='utf-8')
        require(not out.exists(),'Output appeared');stage.rename(out)
    return report


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md residual-ocr');p.add_argument('path',type=Path);p.add_argument('--pdf-root',required=True,type=Path);p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int);p.add_argument('--workers',type=int,default=4);p.add_argument('--dpi',type=int,default=250);p.add_argument('--lang',default='chi_sim+eng');p.add_argument('--sample-limit',type=int,default=20);p.add_argument('--seed',type=int,default=2026);p.add_argument('--inventory-only',action='store_true')
    a=p.parse_args(argv)
    try:
        report=run(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.output)),a.expected,a.workers,a.dpi,a.lang,a.sample_limit,a.seed,a.inventory_only)
        print(json.dumps({k:v for k,v in report.items() if k not in ('outside_target_documents','samples')},ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,subprocess.SubprocessError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
