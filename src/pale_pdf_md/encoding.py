"""Conservative candidate recovery for one observed shifted-CJK mapping.
Never mutates a library. A matching signature is not proof of textual accuracy.
"""
from collections import Counter
from pathlib import Path
import json
import re
import tempfile
import unicodedata

SHIFT = 0x49CA
PUNCT = dict(zip('θȾȽćĈ', '，。、“”'))
CONTROL = {chr(ord(c)-29): c for c in '0123456789().'}
MARKERS = re.compile('[θȾȽćĈ]')
BAD_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
CJK = re.compile(r'[\u4e00-\u9fff]')
# Multiple contextual anchors reduce accidental matches in legitimate multilingual pages.
ANCHORS = ('的','是','在','了','和','年','不','有','为','中','于','人','一','公司','认为')


def decode_line(text):
    result=[]; shifted=0; unusual=0
    for c in text:
        if c in PUNCT: result.append(PUNCT[c])
        elif c in CONTROL: result.append(CONTROL[c])
        elif c in ' \t': result.append(c)
        elif 0x4e00 <= ord(c)+SHIFT <= 0x9fff:
            result.append(chr(ord(c)+SHIFT)); shifted+=1
            if not CJK.fullmatch(c): unusual+=1
        else: return None
    return ''.join(result),shifted,unusual


def candidate(lines):
    """Require a strongly matching entire page; mixed scripts are left for review."""
    if len(lines)<3: return None
    texts=[l['text'] for l in lines]
    markers=sum(len(MARKERS.findall(t)) for t in texts)
    if markers<3: return None
    decoded=[decode_line(t) for t in texts]
    if any(d is None for d in decoded): return None
    total=sum(d[1] for d in decoded); unusual=sum(d[2] for d in decoded)
    if total<60 or unusual<total*.70: return None
    out='\n'.join(d[0] for d in decoded)
    if sum(out.count(a) for a in ANCHORS)<max(8,total*.035): return None
    if len([a for a in ANCHORS if a in out])<5: return None
    return [d[0] for d in decoded]


def suspect(lines):
    return any(BAD_CONTROL.search(l['text']) or '\ufffd' in l['text'] or any(unicodedata.category(c)=='Co' for c in l['text']) for l in lines) or sum(len(MARKERS.findall(l['text'])) for l in lines)>=3


def scan(root, out, expected=None):
    from .library import documents, metadata, records, check_hash, safe_path, require
    docs=documents(root)
    require(expected is None or len(docs)==expected,f'Expected {expected}, found {len(docs)} documents')
    require(not out.exists() and not out.is_symlink(),'Output must be a new directory')
    require(not out.is_relative_to(root) and not root.is_relative_to(out),'Output must be disjoint from library')
    out.parent.mkdir(parents=True,exist_ok=True)
    totals=Counter(); affected=[]; previews=[]
    with tempfile.TemporaryDirectory(prefix='.encoding-',dir=out.parent) as temp:
        stage=Path(temp)/'result';stage.mkdir()
        with (stage/'findings.jsonl').open('w',encoding='utf-8') as findings:
            for i,doc in enumerate(docs,1):
                m,_,artifacts,raw,rel=metadata(root,doc)
                check_hash(safe_path(doc,raw),artifacts[raw])
                counts=Counter(); count=0
                for count,r in enumerate(records(doc,raw),1):
                    require(r['page']==count,'Page sequence mismatch')
                    lines=r['lines']; counts['pages']+=1
                    if not suspect(lines) and 'suspect_encoding' not in r['flags']: continue
                    decoded=candidate(lines)
                    kind='shift_candidate' if decoded else 'other_suspect'
                    counts[kind]+=1
                    if 'suspect_encoding' not in r['flags']: counts['previously_unflagged']+=1
                    finding={'source':rel,'page':count,'kind':kind,'old_flags':r['flags']}
                    findings.write(json.dumps(finding,ensure_ascii=False)+'\n')
                    if decoded and len(previews)<30 and sum(p['source']==rel for p in previews)<2:
                        previews.append({**finding,'text':'\n'.join(decoded)})
                require(count==m['pages'],'Page count mismatch')
                totals.update(counts)
                if counts['shift_candidate'] or counts['other_suspect']: affected.append({'source':rel,**dict(counts)})
                print(f'[{i}/{len(docs)}] candidates={counts["shift_candidate"]} other={counts["other_suspect"]}: {rel}',flush=True)
        report={'documents':len(docs),**{k:totals[k] for k in ('pages','shift_candidate','other_suspect','previously_unflagged')},'affected_documents':affected,'note':'Diagnostic candidates, not confirmed corrections or a complete encoding-error detector. No source files modified.'}
        (stage/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        with (stage/'PREVIEW.md').open('w',encoding='utf-8') as f:
            f.write('# Shift recovery candidates (unverified)\n\nCompare against original PDF. Up to 30 pages, at most two per document.\n\n')
            for p in previews:
                f.write(f'## {p["source"]} — PDF page {p["page"]}\n\n{p["text"]}\n\n')
        require(not out.exists(),'Output appeared during scan');stage.rename(out)
    return report
