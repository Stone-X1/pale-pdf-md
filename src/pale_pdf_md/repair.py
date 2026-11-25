"""Non-destructive, opt-in shifted-CJK reading export. Raw records are immutable."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from .cli import Line, digest, dump, reflow, escape_md, check_space, discover
from .encoding import candidate, suspect
from .library import PAGE, require, documents, metadata, records, verify_one, safe_path, check_hash, read_json

METHOD = 'shifted-cjk-49ca-v1'


def sections(path):
    """Yield preamble (0), then each physical page, preserving text byte for byte."""
    page=0; buf=[]
    with path.open(encoding='utf-8', newline='') as f:
        for line in f:
            if hit:=PAGE.fullmatch(line):
                yield page,''.join(buf)
                page=int(hit[1]); buf=[]
            buf.append(line)
    yield page,''.join(buf)


def text_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def repaired_section(r, decoded, profile='prose'):
    removed=Counter(json.dumps(l,sort_keys=True) for l in r['removed_margins']); kept=[]
    for line,text in zip(r['lines'],decoded,strict=True):
        key=json.dumps(line,sort_keys=True)
        if removed[key]: removed[key]-=1
        else: kept.append(Line(**{**line,'text':text}))
    require(not any(removed.values()),'Removed lines do not match original records')
    flags=set(r['flags'])
    result=f'## PDF page {r["page"]:06d}\n\n<!-- Encoding recovery candidate: {METHOD}; original text and OCR retained in page records; not visually verified. -->\n\n'
    if flags: result+='<!-- Original review flags: '+', '.join(r['flags'])+' -->\n\n'
    if r.get('images') or r.get('drawings'):
        result+=f'<!-- Source page {r["page"]} visuals omitted; see original PDF. -->\n\n'
    return result+'\n\n'.join(reflow(kept,profile=='literal' or bool(flags & {'possible_columns_or_table','rotated_text','overlapping_text'})))+'\n\n'


def repair_info(doc,m):
    """Validate ancestry and collect logged replacements for native repair export."""
    info=m.get('encoding_repair')
    if not info: return None,{}
    require(info['method']==METHOD and info['profile'] in ('prose','literal'),'Unknown repair policy')
    parent=read_json(doc/'repair-parent.json')
    if info['parent_format']=='compact':
        require('source-manifest.json' in m['artifacts'] and parent['format']=='pale-text-export-1','Missing compact ancestry')
        origin=read_json(doc/'source-manifest.json')
        check_hash(doc/'source-manifest.json',parent['source_manifest_sha256'])
        require(parent['source_pdf_sha256']==origin['source_sha256'],'Parent PDF hash mismatch')
    else:
        require(info['parent_format']=='native','Unknown repair parent format'); origin=parent
    require(all(m[k]==origin[k] for k in ('source_sha256','source_name','pages','markdown')),'Repair origin mismatch')
    require(parent['artifacts']['pages.jsonl.gz']==m['artifacts']['pages.jsonl.gz'],'Original compressed records changed')
    if info['parent_format']=='compact':
        import gzip
        with gzip.open(doc/'pages.jsonl.gz','rb') as f:
            require(hashlib.file_digest(f,'sha256').hexdigest()==origin['artifacts']['pages.jsonl'],'Original uncompressed records changed')
    log={}
    with (doc/'repair-log.jsonl').open(encoding='utf-8') as f:
        for line in f:
            entry=json.loads(line); p=entry['page']
            require(isinstance(p,int) and 1<=p<=m['pages'] and p not in log,'Invalid repair log page')
            require(entry['method']==METHOD and entry['status']=='candidate_unverified','Invalid repair log status')
            log[p]=entry
    require(len(log)==info['pages'] and bool(log),'Repair count mismatch')
    return info,log


def verify_repair(doc,m):
    info,log=repair_info(doc,m)
    if not info: return
    it=sections(doc/m['markdown']); require(next(it)[0]==0,'Missing preamble')
    for r in records(doc,'pages.jsonl.gz'):
        page,body=next(it,(None,None)); require(page==r['page'],'Repair Markdown sequence mismatch')
        if page in log:
            decoded=candidate(r['lines']); require(decoded is not None,'Logged candidate no longer matches')
            expected=repaired_section(r,decoded,info['profile'])
            require(body==expected and text_hash(body)==log[page]['new_section_sha256'],'Repaired text differs from reproducible candidate')
    require(next(it,None) is None,'Unexpected trailing section')


def export_one(root,doc,pdfs,out,apply,approved):
    m,outer,artifacts,raw,rel=metadata(root,doc)
    require(not m.get('encoding_repair'),'Repair an original library, not a derived repair export')
    require(raw=='pages.jsonl.gz' and not any(n.startswith('assets/') for n in artifacts),'Repair supports text-first libraries only')
    verify_one(root,doc,pdfs)
    dest=safe_path(out,rel); dest.mkdir(parents=True,exist_ok=False)
    name=m['markdown']; counts=Counter(); logs=[]
    profile=m['config']['options'].get('profile','prose')
    selected=apply or rel in approved
    with (dest/name).open('w',encoding='utf-8',newline='') as f:
        it=sections(doc/name); page,header=next(it); require(page==0,'Invalid preamble')
        f.write(header)
        for r in records(doc,raw):
            check= r['page']; page,body=next(it,(None,None)); require(page==check,'Markdown page mismatch')
            counts['pages']+=1
            suspicious=suspect(r['lines'])
            decoded=candidate(r['lines']) if suspicious else None
            if decoded:
                counts['candidates']+=1
                if selected:
                    new=repaired_section(r,decoded,profile)
                    logs.append({'page':page,'method':METHOD,'status':'candidate_unverified','old_section_sha256':text_hash(body),'new_section_sha256':text_hash(new)})
                    body=new; counts['applied']+=1
            elif suspicious or 'suspect_encoding' in r['flags']: counts['other_suspect']+=1
            f.write(body)
        require(next(it,None) is None,'Unexpected Markdown pages')
    # Ensure the input Markdown did not change while being read.
    check_hash(doc/name,artifacts[name])
    # No permanent images, no OCR; copy compressed evidence without recompressing.
    shutil.copyfile(doc/raw,dest/raw)
    if logs:
        parent_name='export-manifest.json' if outer else 'manifest.json'
        shutil.copyfile(doc/parent_name,dest/'repair-parent.json')
        if outer: shutil.copyfile(doc/'source-manifest.json',dest/'source-manifest.json')
        with (dest/'repair-log.jsonl').open('w',encoding='utf-8') as f:
            for entry in logs: f.write(json.dumps(entry,ensure_ascii=False)+'\n')
        new={**m,'format':'pale-native-2','encoding_repair':{'method':METHOD,'pages':len(logs),'profile':profile,'parent_format':'compact' if outer else 'native','status':'candidate_unverified'}}
        new['artifacts']={p.name:digest(p) for p in dest.iterdir()}
        dump(dest/'manifest.json',new)
    else:
        # Exactly preserve original artifacts for documents without selected changes.
        for n in artifacts:
            if n not in (name,raw): shutil.copyfile(doc/n,dest/n)
        shutil.copyfile(doc/('export-manifest.json' if outer else 'manifest.json'),dest/('export-manifest.json' if outer else 'manifest.json'))
    verify_one(out,dest,pdfs)
    return {'source':rel,**{k:counts[k] for k in ('pages','candidates','applied','other_suspect')}}


def repair_library(root,pdfs,out,expected,apply=False,approved=()):
    require(apply or approved,'Explicitly select --apply-candidates or --approve-document after reviewing candidates')
    require(not out.exists() and not out.is_symlink(),'Output must be a new directory')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output outside potentially synced folders')
    docs=documents(root); require(expected is None or len(docs)==expected,'Unexpected document count')
    inventory={r.as_posix() for _,r in discover(pdfs,root)}
    names={d.relative_to(root).as_posix() for d in docs}
    require(inventory==names,'PDF inventory mismatch')
    require(set(approved)<=names,'Unknown approved document')
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,5)
    results=[]
    with tempfile.TemporaryDirectory(prefix='.repair-',dir=out.parent) as tmp:
        stage=Path(tmp)/'library'; stage.mkdir()
        for i,doc in enumerate(docs,1):
            check_space(stage,5)
            r=export_one(root,doc,pdfs,stage,apply,set(approved)); results.append(r)
            print(f'[{i}/{len(docs)}] candidates={r["candidates"]} applied={r["applied"]} other={r["other_suspect"]}: {r["source"]}',flush=True)
        report={'documents':len(docs),**{k:sum(r[k] for r in results) for k in ('pages','candidates','applied','other_suspect')},'results':results,'note':'Candidate recovery, not visual certification. Original PDFs and input library unchanged.'}
        dump(stage/'encoding-repair-report.json',report)
        require(not out.exists(),'Output appeared during repair'); stage.rename(out)
    return report


def review_candidates(root,pdfs,out,limit=40,seed=2026):
    """Stratified-by-document diagnostic previews, no OCR or modifications."""
    import random
    import pymupdf as fitz
    require(1<=limit<=300,'limit must be 1–300')
    require(not out.exists() and not out.is_symlink(),'Output must be a new directory')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output outside potentially synced folders')
    rng=random.Random(seed); docs=documents(root); candidates={}; counts={}
    for i,doc in enumerate(docs,1):
        m,_,artifacts,raw,rel=metadata(root,doc)
        check_hash(safe_path(doc,raw),artifacts[raw]); n=0; bucket=[]
        for r in records(doc,raw):
            if not suspect(r['lines']) or candidate(r['lines']) is None: continue
            n+=1
            # One uniform random page per document, plus up to two more.
            if len(bucket)<3: bucket.append(r['page'])
            elif (j:=rng.randrange(n))<3: bucket[j]=r['page']
        if n: candidates[doc]=bucket; counts[rel]=n
        print(f'[{i}/{len(docs)}] candidates={n}: {rel}',flush=True)
    keys=list(candidates); rng.shuffle(keys); selected={}
    # Give different source documents priority; then sample additional pages.
    for k in range(3):
        for doc in keys:
            if k<len(candidates[doc]) and sum(map(len,selected.values()))<limit:
                selected.setdefault(doc,set()).add(candidates[doc][k])
    out.parent.mkdir(parents=True,exist_ok=True); entries=[]
    with tempfile.TemporaryDirectory(prefix='.encoding-review-',dir=out.parent) as tmp:
        stage=Path(tmp)/'review'; stage.mkdir()
        for doc,wanted in sorted(selected.items()):
            m,_,_,raw,rel=metadata(root,doc); verify_one(root,doc,pdfs)
            with fitz.open(safe_path(pdfs,rel)) as pdf:
                for r in records(doc,raw):
                    page=r['page']
                    if page not in wanted: continue
                    decoded=candidate(r['lines']); require(decoded is not None,'Candidate changed')
                    label=f'{len(entries)+1:04d}'
                    pdf[page-1].get_pixmap(dpi=150,alpha=False).save(str(stage/(label+'.png')))
                    (stage/(label+'.md')).write_text(repaired_section(r,decoded,m['config']['options'].get('profile','prose')),encoding='utf-8')
                    dump(stage/(label+'.json'),r)
                    entries.append({'source':rel,'page':page,'image':label+'.png','candidate':label+'.md','raw':label+'.json'})
        report={'candidates':sum(counts.values()),'affected_documents':counts,'sampled':len(entries),'seed':seed,'samples':entries,'note':'Diagnostic sample only; no visual verification or library changes.'}
        dump(stage/'review.json',report)
        lines=['# Shift encoding candidate review','',f'{len(entries)} sampled pages; {sum(counts.values())} matching candidates. Compare images with candidates. No corrections applied.','']
        for e in entries:
            lines.extend([f'## {escape_md(e["source"])} — p. {e["page"]}',f'- [PDF image]({e["image"]}) · [Recovered candidate]({e["candidate"]}) · [Raw record]({e["raw"]})','- Verdict: pending',''])
        (stage/'INDEX.md').write_text('\n'.join(lines),encoding='utf-8')
        require(not out.exists(),'Review output appeared'); stage.rename(out)
    return report
