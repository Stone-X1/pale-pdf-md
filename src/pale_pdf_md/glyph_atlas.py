"""Targeted visual evidence for unresolved source-backed glyph recovery.

Group unknown code points by source/font, not by guessed Unicode meaning.
Never changes a library or proposes a mapping automatically.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import tempfile

import pymupdf as fitz
from .cli import check_space, dump
from .encoding import candidate, suspect, SHIFT
from .glyph_recovery import MAP, decode_evidence, evidence_entries, probe_targets, raw_evidence
from .library import documents, metadata, records, safe_path, check_hash, require, read_json


def unknown_char(c, synthetic=False):
    n = ord(c)
    return not synthetic and c not in MAP and not (0x4e00 <= n + SHIFT <= 0x9fff or 4 <= n <= 97)


def occurrences(page, font):
    """Yield exact original coordinates for unknown characters in the audited font."""
    for block in page.get_text('rawdict', flags=fitz.TEXTFLAGS_TEXT)['blocks']:
        for line in block.get('lines', []):
            for span in line['spans']:
                if span['font'] != font:
                    continue
                for char in span['chars']:
                    if unknown_char(char['c'], char.get('synthetic') is True):
                        yield f'U+{ord(char["c"]):04X}', {'bbox': list(char['bbox']), 'line_bbox': list(line['bbox']), 'font': font, 'char':char['c']}


def crop(page, bbox, padding, dpi, path):
    rect = fitz.Rect(bbox)
    # Text boxes are in unrotated page coordinates; rendering uses rotated coordinates.
    rect = rect * page.rotation_matrix
    rect = (rect + (-padding, -padding, padding, padding)) & page.rect
    require(not rect.is_empty and not rect.is_infinite, 'Invalid glyph crop rectangle')
    page.get_pixmap(clip=rect, dpi=dpi, alpha=False).save(str(path))


def atlas(root, pdfs, probe, out, per_char=2, per_reason=2):
    require(1 <= per_char <= 5 and 0 <= per_reason <= 5, 'Invalid sampling limits')
    require(not out.exists() and not out.is_symlink(), 'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,probe)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents', Path.home()/'Desktop', Path.home()/'Library'/'Mobile Documents')), 'Choose local output')
    report = read_json(root/'glyph-recovery-report.json')
    targets = probe_targets(probe)
    docs = {d.relative_to(root).as_posix():d for d in documents(root)}
    require(len(docs)==report['documents'], 'Document count mismatch')
    summary = {d['source']:d for d in report['results'] if d['targeted']}
    require(set(summary)==set(targets) and set(targets)<=set(docs), 'Target inventory mismatch')
    totals=Counter(); groups=[]; extras=[]; results=[]
    out.parent.mkdir(parents=True, exist_ok=True); check_space(out.parent,5)
    with tempfile.TemporaryDirectory(prefix='.glyph-atlas-', dir=out.parent) as tmp:
        stage=Path(tmp)/'atlas'; stage.mkdir(); (stage/'crops').mkdir()
        for rel,spec in sorted(targets.items()):
            doc=docs[rel]; m,_,artifacts,raw,_=metadata(root,doc)
            require(m.get('glyph_recovery',{}).get('font')==spec, 'Recovered font differs from probe')
            check_hash(doc/raw,artifacts[raw]); check_hash(doc/'glyph-evidence.jsonl.gz',artifacts['glyph-evidence.jsonl.gz'])
            recovered={e['page'] for e in evidence_entries(doc)}
            require(len(recovered)==summary[rel]['recovered'], 'Recovered count mismatch')
            pdfpath=safe_path(pdfs,rel); check_hash(pdfpath,m['source_sha256'])
            reasons=Counter(); pages_by_code=Counter(); examples=defaultdict(list); other=defaultdict(list)
            with fitz.open(pdfpath) as pdf:
                require(len(pdf)==m['pages'], 'PDF page count mismatch')
                for r in records(doc,raw):
                    p=r['page']
                    if p in recovered or not (candidate(r['lines']) or suspect(r['lines']) or 'suspect_encoding' in r['flags']): continue
                    page=pdf[p-1]; reason='font_resource_mismatch'
                    if [list(x) for x in page.get_fonts(full=True)]==[spec['resource']]:
                        decoded,reason=decode_evidence(raw_evidence(page),spec['name'])
                        require(decoded is None and reason is not None, 'Recovery output differs from current rules')
                    reasons[reason]+=1
                    if reason.startswith('unknown:'):
                        codes=set(reason[8:].split(',')); pages_by_code.update(codes)
                        wanted={c for c in codes if len(examples[c])<per_char}
                        if wanted:
                            for code,occ in occurrences(page,spec['name']):
                                if code in wanted:
                                    examples[code].append({'page':p,**occ}); wanted.remove(code)
                    elif len(other[reason])<per_reason:
                        other[reason].append(p)
                require(dict(reasons)==summary[rel]['reasons'], f'Unresolved reason counts differ: {rel}')
                for code,count in pages_by_code.most_common():
                    group={'source':rel,'font':spec,'codepoint':code,'affected_pages':count,'samples':[]}
                    for occ in examples[code]:
                        label=f'g{len(groups)+1:04d}-{len(group["samples"])+1}'
                        glyph=f'crops/{label}.png'; context=f'crops/{label}-line.png'
                        page=pdf[occ['page']-1]
                        crop(page,occ['bbox'],1.5,400,stage/glyph)
                        crop(page,occ['line_bbox'],2,180,stage/context)
                        group['samples'].append({**occ,'image':glyph,'context':context})
                    groups.append(group)
                for reason,ps in sorted(other.items()):
                    for p in ps:
                        label=f'p{len(extras)+1:03d}'; page=pdf[p-1]
                        image=f'crops/{label}.png'; data=f'{label}.json'
                        page.get_pixmap(dpi=130,alpha=False).save(str(stage/image))
                        dump(stage/data,{'source':rel,'page':p,'reason':reason,'fonts':page.get_fonts(full=True),'lines':raw_evidence(page)})
                        extras.append({'source':rel,'page':p,'reason':reason,'image':image,'data':data})
            for reason,count in reasons.items(): totals[reason.split(':')[0]]+=count
            results.append({'source':rel,'unresolved':sum(reasons.values()),'unknown_groups':len(pages_by_code),'reasons':dict(reasons)})
            print(f'{rel}: {sum(reasons.values())} unresolved, {len(pages_by_code)} distinct unknown code points',flush=True)
        result={'schema':'pale-glyph-atlas-1','documents':len(docs),'target_documents':len(targets),'unresolved':sum(totals.values()),'reason_counts':dict(totals),'groups':groups,'other_samples':extras,'results':results,'note':'Counts overlap by code point. Visual evidence only; no mapping inferred or text modified.'}
        dump(stage/'report.json',result)
        # Local HTML provides a compact visual index with source and page context.
        import html
        with (stage/'INDEX.html').open('w',encoding='utf-8') as f:
            f.write('<!doctype html><meta charset="utf-8"><title>Glyph atlas</title><style>body{font:15px system-ui;max-width:1100px;margin:2rem auto;padding:0 1rem}article{border-bottom:1px solid #bbb;padding:1rem 0}img{vertical-align:middle;max-width:100%;margin:4px;border:1px solid #aaa}small{color:#666}</style><h1>Unknown glyphs — source evidence</h1><p>Counts overlap. Do not infer a mapping solely from the code point.</p>')
            for g in sorted(groups,key=lambda x:-x['affected_pages']):
                f.write(f'<article><b>{g["codepoint"]}</b> · {g["affected_pages"]} pages · {html.escape(g["source"])}<br>')
                for s in g['samples']:
                    f.write(f'<small>Page {s["page"]}</small><br><img src="{s["image"]}" alt="glyph"><img src="{s["context"]}" alt="line"><br>')
                f.write('</article>')
            f.write('<h2>Other rejection reasons</h2>')
            for e in extras:
                f.write(f'<article>{html.escape(e["source"])} — {e["page"]} — {html.escape(e["reason"])}<br><a href="{e["image"]}">Original page</a></article>')
        require(not out.exists(),'Output appeared during audit'); stage.rename(out)
    return result


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md glyph-atlas'); p.add_argument('path',type=Path); p.add_argument('--pdf-root',type=Path,required=True); p.add_argument('--probe',type=Path,required=True); p.add_argument('-o','--output',type=Path,required=True); p.add_argument('--per-char',type=int,default=2); p.add_argument('--per-reason',type=int,default=2)
    a=p.parse_args(argv)
    try:
        r=atlas(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.probe,a.output)),a.per_char,a.per_reason)
        print(json.dumps({k:v for k,v in r.items() if k not in ('groups','other_samples','results')},ensure_ascii=False,indent=2)); return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
        print(f'Error: {e}',file=sys.stderr); return 1
