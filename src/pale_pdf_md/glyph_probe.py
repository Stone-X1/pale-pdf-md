"""Read original glyph evidence for selected pages without changing the library."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import sys
import tempfile

import pymupdf as fitz
from .cli import check_space, dump
from .encoding import SHIFT, candidate, suspect
from .extended_encoding import MAPPING, extended_candidate
from .library import documents, metadata, records, safe_path, check_hash, require, read_json


def diagnostic_char(c, synthetic=False):
    if synthetic:
        return c if c == ' ' else f'⟦synthetic U+{ord(c):04X}⟧'
    if c in MAPPING:
        return MAPPING[c]
    n = ord(c)
    if 0x4e00 <= n + SHIFT <= 0x9fff:
        return chr(n + SHIFT)
    if c == ' ':
        return '⟦space/=⟧'  # explicit encoded space may be '='; do not guess
    if 4 <= n <= 97:
        return chr(n + 29)
    return f'⟦U+{n:04X}⟧'


def collect(page):
    """Do not strip, normalize or infer text; preserve PDF-engine character data."""
    raw = page.get_text('rawdict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
    lines = []
    for block in raw:
        for line in block.get('lines', []):
            spans = []
            for span in line['spans']:
                chars = [[ch['c'], ch.get('synthetic'), ch['origin'], ch['bbox']] for ch in span['chars']]
                spans.append({'font':span['font'], 'size':span['size'], 'chars':chars})
            lines.append({'bbox':line['bbox'], 'dir':line['dir'], 'spans':spans})
    # Match baseline reading order used by existing extractor, without dropping characters.
    lines.sort(key=lambda l:(l['bbox'][1],l['bbox'][0]))
    trace = []
    for span in page.get_texttrace():
        trace.append({k:span[k] for k in ('font','size','dir','type','opacity','seqno','chars') if k in span})
    return lines,trace


def analyze(lines, trace):
    raw_text=[]; preview=[]; trimmed=Counter(); explicit=Counter(); unknown=Counter()
    for line in lines:
        chars=[ch for s in line['spans'] for ch in s['chars']]
        text=''.join(ch[0] for ch in chars)
        raw_text.append(text)
        preview.append(''.join(diagnostic_char(ch[0], ch[1] is True) for ch in chars))
        # str.strip() drops leading/trailing control codes including 0x1c -> '9'.
        trimmed.update(c for c in (text[:len(text)-len(text.lstrip())] + text[len(text.rstrip()):]) if c != ' ' and len(text.strip())>0)
        explicit.update(ch[0] for ch in chars if ch[1] is False)
        unknown.update(ch[0] for ch in chars if diagnostic_char(ch[0],ch[1] is True).startswith('⟦U+'))
    def counts(c): return {f'U+{ord(k):04X}':v for k,v in c.most_common()}
    trace_chars=Counter(ch[0] for span in trace for ch in span['chars'])
    return {'raw_lines':raw_text,'preview_lines':preview,'edge_characters_lost_by_strip':counts(trimmed),
            'explicit_space_count':explicit[' '], 'explicit_tab_count':explicit['\t'],
            'unknown_characters':counts(unknown),'trace_codepoints':{f'U+{k:04X}':v for k,v in trace_chars.most_common()}}


def probe(root,pdfs,review,out,per_document=3,seed=2026):
    require(0<=per_document<=10,'Invalid unresolved sample limit')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,review)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')), 'Choose a local output outside potentially synced folders')
    report=read_json(review/'report.json'); require(report['schema']=='pale-extended-shift-review-1','Wrong review format')
    docs={d.relative_to(root).as_posix():d for d in documents(root)}
    require(len(docs)==report['documents'],'Document count mismatch')
    targets=defaultdict(dict)
    for s in report['samples']:
        require(s['source'] in docs,'Unknown review source')
        targets[s['source']][s['page']]=('extended',s['candidate'])
    require(0<len(targets)<=20 and sum(map(len,targets.values()))<=150,'Unexpected sample size')
    rng=random.Random(seed); result=[]; totals=Counter()
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,5)
    with tempfile.TemporaryDirectory(prefix='.glyph-probe-',dir=out.parent) as tmp:
        stage=Path(tmp)/'probe';stage.mkdir()
        for rel,wanted in sorted(targets.items()):
            doc=docs[rel]; m,_,artifacts,raw,_=metadata(root,doc)
            check_hash(doc/raw,artifacts[raw]); pdfpath=safe_path(pdfs,rel);check_hash(pdfpath,m['source_sha256'])
            unresolved=[]; old=[]; n=old_n=0; saved={}
            for r in records(doc,raw):
                p=r['page']; lines=r['lines']
                if p in wanted:
                    require(extended_candidate(lines) is not None and candidate(lines) is None,'Review sample no longer matches'); saved[p]=r
                    continue
                if not suspect(lines) and 'suspect_encoding' not in r['flags']: continue
                if candidate(lines):
                    old_n+=1
                    if not old or rng.randrange(old_n)==0: old=[r]
                elif extended_candidate(lines) is None:
                    n+=1
                    if len(unresolved)<per_document: unresolved.append(r)
                    elif (j:=rng.randrange(n))<per_document: unresolved[j]=r
            for r in old+unresolved:
                p=r['page']; saved[p]=r; wanted[p]=('legacy' if r in old else 'unresolved',None)
            with fitz.open(pdfpath) as pdf:
                require(len(pdf)==m['pages'],'PDF page count mismatch')
                for p,(kind,prior) in sorted(wanted.items()):
                    require(p in saved and 1<=p<=len(pdf),'Review page missing')
                    page=pdf[p-1]; raw_lines,trace=collect(page); info=analyze(raw_lines,trace)
                    label=f'{len(result)+1:04d}'
                    dump(stage/(label+'.json'),{'source':rel,'page':p,'kind':kind,'prior_sample':prior,'saved_record':saved[p], 'rawdict_lines':raw_lines,'texttrace':trace,'fonts':page.get_fonts(full=True),'analysis':info})
                    (stage/(label+'.txt')).write_text('\n'.join(info['preview_lines'])+'\n',encoding='utf-8')
                    # Existing images are already in the earlier audit; only render new pages.
                    if prior is None: page.get_pixmap(dpi=150,alpha=False).save(str(stage/(label+'.png')))
                    totals[kind]+=1
                    if info['edge_characters_lost_by_strip']: totals['pages_with_edge_controls']+=1
                    result.append({'source':rel,'page':p,'kind':kind,'prior_sample':prior,'data':label+'.json','preview':label+'.txt','image':label+'.png' if prior is None else None,'edge_characters_lost_by_strip':info['edge_characters_lost_by_strip'],'explicit_space_count':info['explicit_space_count'],'unknown_characters':info['unknown_characters']})
            print(f'{rel}: {len(wanted)} probed pages',flush=True)
        summary={'schema':'pale-glyph-probe-1','pymupdf':fitz.VersionBind,'seed':seed,'counts':dict(totals),'samples':result,'note':'Diagnostic only. Candidate previews are not approved transcriptions; explicit spaces are ambiguous. No OCR or library changes.'}
        dump(stage/'report.json',summary);require(not out.exists(),'Output appeared during probe');stage.rename(out)
    return summary


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md glyph-probe');p.add_argument('path',type=Path);p.add_argument('--pdf-root',type=Path,required=True);p.add_argument('--review',type=Path,required=True);p.add_argument('-o','--output',type=Path,required=True);p.add_argument('--per-document',type=int,default=3);p.add_argument('--seed',type=int,default=2026)
    a=p.parse_args(argv)
    try:
        r=probe(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.review,a.output)),a.per_document,a.seed)
        print(json.dumps(r['counts'],ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
