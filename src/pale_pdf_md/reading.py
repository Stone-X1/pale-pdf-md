"""Produce a plain Markdown reading tree from a verified library and local review.

The evidence library remains authoritative. No OCR substitutions or re-extraction
of recovered pages. Review decisions are external to the public source tree.
"""
import argparse
from collections import Counter, defaultdict
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import tempfile

import pymupdf as fitz
from .cli import digest, dump, check_space
from .library import documents, metadata, require, read_json, safe_path, check_hash, verify_one, records
from .repair import sections, text_hash
from .remaining_quality import glyphs, unusual

METHOD = 'reading-export-v1'


def group_key(g):
    return (g['font'], tuple(tuple(r) for r in g['resources']), g['codepoint'])


def load_review(review, choices, blanks):
    report = read_json(review/'report.json')
    require(report['schema']=='pale-remaining-quality-1', 'Wrong review schema')
    groups = {g['label']:g for g in report['glyph_groups']}
    require(len(groups)==len(report['glyph_groups']), 'Duplicate groups')
    selected = {}
    for s in choices:
        label, sep, value = s.partition('=')
        require(sep and label in groups and len(value)==1 and value.isprintable() and not value.isspace() and not unusual(value) and value not in '&<>\\`*_$[]~!|#>+-', 'Invalid symbol decision')
        require(label not in selected, 'Duplicate decision')
        selected[label]=value
    for label in blanks:
        require(label in groups and label not in selected, 'Invalid blank group')
        selected[label]=' '
    pages=defaultdict(dict)
    with (review/'glyph-pages.jsonl').open(encoding='utf-8') as f:
        for line in f:
            r=json.loads(line); rel,p=r['source'],r['page']
            require(p not in pages[rel], 'Duplicate review page')
            require(all(g in groups and groups[g]['source']==rel for g in r['groups']), 'Review group/source mismatch')
            pages[rel][p]=r['groups']
    require(sum(map(len,pages.values()))==report['glyph_pages_requested'], 'Review page count differs')
    return report,groups,selected,pages


class BlankGlyphs:
    """Accept only actual empty TrueType outlines with positive advance.

    For ambiguous resources, every possible font must pass. Missing outlines,
    trace mismatches, and non-TrueType fonts remain unresolved.
    """
    def __init__(self,pdf): self.pdf=pdf; self.cache={}
    def empty(self,xref,gid):
        from fontTools.ttLib import TTFont, TTLibError
        if xref not in self.cache:
            try:
                data=self.pdf.extract_font(xref)[3]
                self.cache[xref]=TTFont(BytesIO(data)) if data else None
            except Exception: self.cache[xref]=None
        font=self.cache[xref]
        try:
            name=font.getGlyphName(gid)
            return font['glyf'][name].numberOfContours==0 and font['hmtx'][name][0]>0
        except (AttributeError,KeyError,IndexError,TypeError,ValueError,TTLibError): return False
    def confirmed(self,page,key,n):
        font,resources,cp=key
        if not resources: return False
        trace=[c[1] for s in page.get_texttrace() if s['font'].split('+')[-1]==font.split('+')[-1] for c in s['chars'] if c[0]==int(cp[2:],16)]
        return len(trace)==n and all(gid>=0 and self.empty(r[0],gid) for gid in set(trace) for r in resources)
    def close(self):
        for f in self.cache.values():
            if f is not None: f.close()


def normalize(body, actual, approved, blank_check):
    """Replace only code points whose complete page-wide provenance is approved.

    Requiring equal raw/Markdown counts prevents replacing an unrelated OCR
    character or a character lost during earlier reflow/margin removal.
    """
    bycp=defaultdict(list)
    for k,n in actual.items(): bycp[k[2]].append((k,n))
    changes={}; skipped=Counter()
    if '### Unverified OCR candidate' in body: return body,{}, {'mixed_ocr_page':1}
    for cp,items in bycp.items():
        c=chr(int(cp[2:],16)); n=sum(x[1] for x in items)
        if not any(k in approved for k,_ in items): continue
        values={approved.get(k) for k,_ in items}
        if None in values or len(values)!=1:
            skipped['ambiguous_group']+=1;continue
        v=next(iter(values))
        if body.count(c)!=n:
            skipped['count_mismatch']+=1;continue
        if v==' ' and not all(blank_check(k,n) for k,n in items):
            skipped['blank_outline_unconfirmed']+=1;continue
        changes[cp]={'value':v,'count':n}
    return body.translate({int(cp[2:],16):d['value'] for cp,d in changes.items()}),changes,dict(skipped)


def export(root,pdfs,review,out,expected=None,choices=(),blanks=()):
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,review)), 'Output must be disjoint from inputs')
    report,groups,selected,pages=load_review(review,choices,blanks)
    fusion=read_json(root/'fusion-report.json');require(fusion['method']=='residual-fusion-v1','Use the Fusion library')
    docs=documents(root);require(len(docs)==report['documents']==fusion['documents'] and (expected is None or expected==len(docs)),'Document count differs')
    require(report['pages']==fusion['pages'],'Page total differs')
    names={d.relative_to(root).as_posix() for d in docs};require(set(pages)<=names,'Unknown review source')
    cohort={r['source'] for r in read_json(root/'identity-parent-report.json')['results'] if r['targeted']}
    require(not (set(pages)&cohort),'Review overlaps recovered cohort')
    out.parent.mkdir(parents=True,exist_ok=True);check_space(out.parent,2)
    result=[]; totals=Counter(); skipped=Counter()
    with tempfile.TemporaryDirectory(prefix='.reading-',dir=out.parent) as tmp:
        stage=Path(tmp)/'export';stage.mkdir();notes=stage/'Notes';notes.mkdir()
        with (stage/'changes.jsonl').open('w',encoding='utf-8') as log:
            for i,doc in enumerate(docs,1):
                m,_,artifacts,raw,rel=metadata(root,doc);verify_one(root,doc,pdfs)
                require(not any(n.startswith('assets/') for n in artifacts),'Text-first library required')
                name=m['markdown'];dest=safe_path(notes,str(Path(rel).parent / name));dest.parent.mkdir(parents=True,exist_ok=True)
                require(not dest.exists(),'Duplicate reading note')
                wanted={p:labels for p,labels in pages.get(rel,{}).items() if any(l in selected for l in labels)}
                changed=0
                if not wanted: shutil.copyfile(doc/name,dest)
                else:
                    require(all(groups[l]['source_sha256']==m['source_sha256'] for labels in wanted.values() for l in labels),'Review source hash differs')
                    with fitz.open(safe_path(pdfs,rel)) as pdf,dest.open('w',encoding='utf-8',newline='') as f:
                        blank=BlankGlyphs(pdf)
                        try:
                            for p,body in sections(doc/name):
                                if p in wanted:
                                    labels=wanted[p]; pg=pdf[p-1]
                                    actual=Counter(k for k,_,_ in glyphs(pg))
                                    require(set(actual)=={group_key(groups[l]) for l in labels},'Current PDF glyph groups differ from review')
                                    approved={group_key(groups[l]):selected[l] for l in labels if l in selected}
                                    new,changes,rejected=normalize(body,actual,approved,lambda k,n:blank.confirmed(pg,k,n));skipped.update(rejected)
                                    if changes:
                                        changed+=1;totals['changed_pages']+=1;totals['normalized_characters']+=sum(c['count'] for c in changes.values())
                                        log.write(json.dumps({'source':rel,'page':p,'groups':labels,'changes':changes,'before_sha256':text_hash(body),'after_sha256':text_hash(new)},ensure_ascii=False)+'\n');body=new
                                f.write(body)
                        finally: blank.close()
                totals['pages']+=m['pages'];totals['documents']+=1
                result.append({'source':rel,'source_sha256':m['source_sha256'],'baseline_markdown_sha256':artifacts[name],'note':dest.relative_to(stage).as_posix(),'sha256':digest(dest),'pages':m['pages'],'changed_pages':changed})
                if i%25==0 or i==len(docs):print(f'Reading export {i}/{len(docs)}; changed pages={totals["changed_pages"]}',flush=True)
        require(totals['pages']==report['pages'],'Export page total differs')
        summary={'schema':METHOD,'documents':totals['documents'],'pages':totals['pages'],'changed_pages':totals['changed_pages'],'normalized_characters':totals['normalized_characters'],'skipped':dict(skipped),'decisions':[{**groups[l],'value':v} for l,v in selected.items()],'ocr_candidates_applied':0,'ocr_review_status':report['ocr_status'],'unresolved_fusion_glyphs':fusion.get('remaining_unknown_glyphs'),'note':'Reading derivative only. Fusion is the authoritative evidence library. No new OCR applied; page headings and unresolved characters retained.','changes_sha256':digest(stage/'changes.jsonl'),'results':result}
        dump(stage/'reading-report.json',summary)
        verify(stage)
        require(not out.exists() and not out.is_symlink(),'Output appeared during export')
        stage.rename(out)
    return summary


def verify(out):
    r=read_json(out/'reading-report.json');require(r['schema']==METHOD,'Wrong reading schema')
    check_hash(out/'changes.jsonl',r['changes_sha256'])
    require(len(r['results'])==r['documents'],'Reading document count differs')
    paths=set();pages=0
    from .library import PAGE
    for item in r['results']:
        note=safe_path(out,item['note']);require(note not in paths,'Duplicate reading note');paths.add(note);check_hash(note,item['sha256'])
        n=0
        with note.open(encoding='utf-8') as f:
            for line in f:
                if hit:=PAGE.fullmatch(line):n+=1;require(n==int(hit[1]),'Reading page order differs')
        require(n==item['pages'],'Reading page count differs');pages+=n
    require(pages==r['pages'] and set((out/'Notes').rglob('*.md'))==paths,'Reading inventory differs')
    return {'verified':len(paths),'pages':pages,'failed':0}


def dispatch(argv,check=False):
    p=argparse.ArgumentParser(prog='pale-pdf-md '+('reading-verify' if check else 'reading-export'));p.add_argument('path',type=Path)
    if not check:
        p.add_argument('--pdf-root',required=True,type=Path);p.add_argument('--review',required=True,type=Path);p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int);p.add_argument('--map',action='append',default=[]);p.add_argument('--blank-group',action='append',default=[])
    a=p.parse_args(argv)
    try:
        r=verify(a.path.expanduser().resolve()) if check else export(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.review,a.output)),a.expected,a.map,a.blank_group)
        print(json.dumps({k:v for k,v in r.items() if k not in ('results','decisions')},ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,ImportError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
