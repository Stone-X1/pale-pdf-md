"""Read-only diagnostic for an expanded observed shifted-font encoding.

Whitespace is ambiguous (encoded '=' can be a space). Never use this module
as an automatic correction or alter the existing v1 repair reproducibility.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import sys
import tempfile

import pymupdf as fitz
from .encoding import SHIFT, PUNCT, CONTROL, CJK, ANCHORS, candidate, suspect
from .cli import check_space, dump, escape_md
from .library import documents, metadata, records, safe_path, check_hash, require, verify_one
from .repair import sections

# Observed in visual comparisons. Other punctuation is deliberately rejected.
EXTRA = dict(zip('φδεχϋɅɆȎĂ', '：（）；？《》■—'))
MAPPING = PUNCT | CONTROL | EXTRA


def extended_candidate(lines):
    """Whole-page hypothesis only; reject mixed/unknown input conservatively."""
    if len(lines) < 3:
        return None
    out = []
    shifted = unusual = markers = 0
    for line in lines:
        buf = []
        for c in line['text']:
            n = ord(c)
            if c in MAPPING:
                buf.append(MAPPING[c]); markers += c in PUNCT or c in EXTRA
            elif c in ' \t':
                buf.append(c)  # never infer missing '=' or whitespace
            elif 0x4e00 <= n + SHIFT <= 0x9fff:
                buf.append(chr(n + SHIFT)); shifted += 1
                unusual += not bool(CJK.fullmatch(c))
            elif 4 <= n <= 97:
                # ASCII offset is a hypothesis outside visually checked chars.
                buf.append(chr(n + 29))
            else:
                return None
        out.append(''.join(buf))
    if shifted < 60 or unusual < shifted * .70 or markers < 3:
        return None
    text = '\n'.join(out)
    if sum(text.count(a) for a in ANCHORS) < max(8, shifted * .035):
        return None
    if sum(a in text for a in ANCHORS) < 5:
        return None
    return out


def extended_review(root, pdfs, out, expected=None, per_document=8, limit=48, seed=2026):
    require(1 <= per_document <= 30 and 1 <= limit <= 150, 'Invalid sample limits')
    require(pdfs.is_dir(), 'PDF root does not exist')
    require(not out.exists() and not out.is_symlink(), 'Output must be a new directory')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')), 'Choose a local output outside potentially synced folders')
    docs=documents(root); require(expected is None or len(docs)==expected,'Unexpected document count')
    rng=random.Random(seed); totals=Counter(); counts=[]; buckets=defaultdict(list)
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,5)
    with tempfile.TemporaryDirectory(prefix='.extended-review-',dir=out.parent) as tmp:
        stage=Path(tmp)/'review'; stage.mkdir(); entries=[]
        with (stage/'findings.jsonl').open('w',encoding='utf-8') as f:
            for i,doc in enumerate(docs,1):
                m,_,artifacts,raw,rel=metadata(root,doc)
                check_hash(safe_path(doc,raw),artifacts[raw]); check_hash(safe_path(doc,m['markdown']),artifacts[m['markdown']])
                local=Counter(); count=0
                for count,r in enumerate(records(doc,raw),1):
                    require(r['page']==count,'Page sequence mismatch'); local['pages']+=1
                    lines=r['lines']; suspicious=suspect(lines)
                    if suspicious and candidate(lines): local['old_candidate']+=1; continue
                    if not suspicious and 'suspect_encoding' not in r['flags']: continue
                    local['other_suspect']+=1
                    decoded=extended_candidate(lines)
                    if decoded is None: continue
                    local['new_candidates']+=1
                    item={'source':rel,'page':count,'status':'diagnostic_unverified'}
                    f.write(json.dumps(item,ensure_ascii=False)+'\n')
                    bucket=buckets[doc]
                    if len(bucket)<per_document: bucket.append(count)
                    elif (j:=rng.randrange(local['new_candidates']))<per_document: bucket[j]=count
                require(count==m['pages'],'Page count mismatch'); totals.update(local)
                if local['other_suspect']: counts.append({'source':rel,**dict(local)})
                print(f'[{i}/{len(docs)}] new_candidates={local["new_candidates"]} other={local["other_suspect"]}: {rel}',flush=True)
        chosen=defaultdict(set)
        for doc,page in [(d,b[j]) for j in range(per_document) for d,b in sorted(buckets.items()) if j<len(b)][:limit]:
            chosen[doc].add(page)
        for doc,wanted in sorted(chosen.items()):
            check_space(stage,5)
            m,_,_,raw,rel=metadata(root,doc); verify_one(root,doc,pdfs)
            bodies={p:b for p,b in sections(doc/m['markdown']) if p in wanted}
            with fitz.open(safe_path(pdfs,rel)) as pdf:
                for r in records(doc,raw):
                    page=r['page']
                    if page not in wanted: continue
                    decoded=extended_candidate(r['lines']); require(decoded is not None,'Candidate changed')
                    label=f'{len(entries)+1:04d}'
                    pdf[page-1].get_pixmap(dpi=150,alpha=False).save(str(stage/(label+'.png')))
                    (stage/(label+'.md')).write_text('\n'.join(decoded)+'\n',encoding='utf-8')
                    (stage/(label+'-before.md')).write_text(bodies[page],encoding='utf-8')
                    dump(stage/(label+'.json'),r)
                    entries.append({'source':rel,'page':page,'image':label+'.png','candidate':label+'.md','before':label+'-before.md','raw':label+'.json'})
        report={'schema':'pale-extended-shift-review-1','documents':len(docs),**{k:totals[k] for k in ('pages','old_candidate','other_suspect','new_candidates')},'sampled':len(entries),'seed':seed,'affected_documents':counts,'samples':entries,'note':'Diagnostic hypothesis only. Whitespace and missing glyphs may not be reversible; ASCII mapping is not universally verified. No OCR or library changes.'}
        dump(stage/'report.json',report)
        index=['# Extended shift review','',report['note'],'']
        for e in entries:
            index += [f'## {escape_md(e["source"])} — PDF page {e["page"]}',f'- [Image]({e["image"]}) · [Candidate]({e["candidate"]}) · [Before]({e["before"]}) · [Record]({e["raw"]})','']
        (stage/'INDEX.md').write_text('\n'.join(index),encoding='utf-8')
        require(not out.exists(),'Output appeared during audit'); stage.rename(out)
    return report


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md extended-encoding-review')
    p.add_argument('path',type=Path); p.add_argument('--pdf-root',type=Path,required=True); p.add_argument('-o','--output',type=Path,required=True)
    p.add_argument('--expected',type=int); p.add_argument('--per-document',type=int,default=8); p.add_argument('--limit',type=int,default=48); p.add_argument('--seed',type=int,default=2026)
    a=p.parse_args(argv)
    try:
        r=extended_review(a.path.expanduser().resolve(),a.pdf_root.expanduser().resolve(),a.output.expanduser().resolve(),a.expected,a.per_document,a.limit,a.seed)
        print(json.dumps({k:v for k,v in r.items() if k not in ('samples','affected_documents')},ensure_ascii=False,indent=2)); return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
        print(f'Error: {e}',file=sys.stderr); return 1
