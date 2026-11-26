"""Inspect font cmap evidence and all residual rejection reasons. Never repairs text."""
import argparse
from collections import Counter, defaultdict
from io import BytesIO
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unicodedata

import pymupdf as fitz
from .cli import check_space, dump
from .encoding import SHIFT, candidate, suspect
from .glyph_recovery import (ATLAS_METHOD, decode_evidence, evidence_entries,
                             policy_map, probe_targets, raw_evidence)
from .glyph_probe import collect
from .library import documents, metadata, records, safe_path, check_hash, require, read_json


def cmap_index(blob):
    """Reverse all Unicode cmap subtables; keep aliases and disagreements."""
    from fontTools.ttLib import TTFont
    with TTFont(BytesIO(blob)) as font:
        index=defaultdict(set)
        sub=[]
        if 'cmap' in font:
            for table in font['cmap'].tables:
                if not table.isUnicode() or table.format==14: continue
                mapping=table.cmap
                sub.append({'platform':table.platformID,'encoding':table.platEncID,'format':table.format,'entries':len(mapping)})
                for cp,name in mapping.items():
                    if 0<=cp<=0x10ffff and not 0xd800<=cp<=0xdfff:
                        gid=font.getGlyphID(name)
                        if gid>0: index[gid].add(cp)
        return dict(index),{'tables':list(font.keys()),'glyphs':len(font.getGlyphOrder()),'unicode_subtables':sub,'mapped_glyphs':len(index)}


def font_index(pdf, spec):
    xref=spec['resource'][0]
    info={'xref':xref,'basefont':spec['resource'][3]}
    info['pdf_to_unicode']=list(pdf.xref_get_key(xref,'ToUnicode'))
    info['pdf_encoding']=list(pdf.xref_get_key(xref,'Encoding'))
    try:
        name, ext, typ, blob=pdf.extract_font(xref)
        info.update({'embedded_bytes':len(blob),'extension':ext,'type':typ})
        if not blob: return {},{**info,'status':'no_embedded_font'}
        info['font_sha256']=hashlib.sha256(blob).hexdigest()
        idx, details=cmap_index(blob)
        return idx,{**info,**details,'status':'ok' if idx else 'no_unicode_cmap'}
    except Exception as e:
        return {},{**info,'status':'font_parse_failed','error':str(e)[:300]}


def known(c, mapping):
    n=ord(c)
    if c in mapping: return mapping[c]
    if 0x4e00<=n+SHIFT<=0x9fff: return chr(n+SHIFT)
    if 4<=n<=97: return chr(n+29)
    return None


def position(font, origin):
    return (font,round(origin[0],2),round(origin[1],2))


def aligned(raw,trace,font):
    """Match by source position and font, never guess ambiguous glyph ids."""
    at=defaultdict(set)
    for span in trace:
        if span['font']!=font or span.get('type',0) not in (0,1) or span.get('opacity',1)<=0: continue
        for cp,gid,origin,bbox in span['chars']:
            at[position(font,origin)].add(gid)
    for line in raw:
        for span in line['spans']:
            for c,synthetic,origin,bbox in span['chars']:
                gids=at.get(position(span['font'],origin),set())
                gid=next(iter(gids)) if len(gids)==1 else None
                yield c,synthetic,gid if gid is not None and gid>0 else None,span['font']


def compare(raw,trace,font,mapping,index):
    counts=Counter(); pairs=defaultdict(set)
    for c,synthetic,gid,name in aligned(raw,trace,font):
        if synthetic is True: continue
        counts['explicit_chars']+=1
        if synthetic is None or gid is None or name!=font:
            counts['unaligned']+=1;continue
        counts['aligned']+=1
        counts['raw_equals_gid']+=ord(c)==gid
        expected=known(c,mapping)
        codes=index.get(gid,set())
        if expected is None:
            counts['unknown']+=1
            if len(codes)==1:
                counts['unknown_cmap_unique']+=1
                pairs[ord(c)].update(codes)
            elif codes: counts['unknown_cmap_ambiguous']+=1
            else: counts['unknown_cmap_missing']+=1
        else:
            counts['known']+=1
            if not codes: counts['known_cmap_missing']+=1
            elif ord(expected) in codes:
                counts['known_cmap_exact']+=1
                if len(codes)>1: counts['known_cmap_exact_with_aliases']+=1
            elif any(unicodedata.normalize('NFKC',chr(cp))==unicodedata.normalize('NFKC',expected) for cp in codes): counts['known_cmap_normalized_only']+=1
            else: counts['known_cmap_conflict']+=1
    return counts,pairs


def preview(raw,trace,font,mapping,index):
    """Diagnostic only: show uncertain characters literally as explicit markers."""
    output=[]
    it=iter(aligned(raw,trace,font))
    for line in raw:
        buf=[]
        for span in line['spans']:
            for _ in span['chars']:
                c,syn,gid,name=next(it)
                if syn is True and c==' ': buf.append(' ');continue
                if syn is not False or name!=font or gid is None:
                    buf.append(f'⟦unaligned U+{ord(c):04X}⟧');continue
                k=known(c,mapping)
                if k is not None: buf.append(k);continue
                codes=index.get(gid,set())
                if len(codes)==1:
                    cp=next(iter(codes));buf.append(f'⟦cmap candidate U+{cp:04X}: {chr(cp)}⟧')
                else: buf.append(f'⟦U+{ord(c):04X} gid={gid}⟧')
        output.append(''.join(buf))
    return '\n'.join(output)+'\n'


def audit(root,pdfs,probe,out,per_reason=2):
    require(0<=per_reason<=4,'Invalid sample limit')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,probe)),'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose local output')
    from fontTools import __version__ as fonttools_version
    targets=probe_targets(probe); report=read_json(root/'glyph-recovery-report.json')
    require(report['method']==ATLAS_METHOD,'Use Atlas recovery library')
    summary={d['source']:d for d in report['results'] if d['targeted']}
    docs={d.relative_to(root).as_posix():d for d in documents(root)}
    require(len(docs)==report['documents'] and set(summary)==set(targets) and set(targets)<=set(docs),'Inventory mismatch')
    out.parent.mkdir(parents=True,exist_ok=True);check_space(out.parent,5)
    totals=Counter(); results=[]; samples=[]
    with tempfile.TemporaryDirectory(prefix='.font-audit-',dir=out.parent) as tmp:
        stage=Path(tmp)/'audit';stage.mkdir()
        for rel,spec in sorted(targets.items()):
            doc=docs[rel]; m,_,artifacts,rawfile,_=metadata(root,doc); info=m['glyph_recovery']
            require(info['font']==spec and info['method']==ATLAS_METHOD,'Font or method mismatch')
            mapping=policy_map(info['method'],info.get('atlas_chars',[]))
            check_hash(doc/rawfile,artifacts[rawfile]);check_hash(doc/'glyph-evidence.jsonl.gz',artifacts['glyph-evidence.jsonl.gz'])
            recovered={e['page'] for e in evidence_entries(doc)}
            require(len(recovered)==summary[rel]['recovered'],'Recovered count mismatch')
            pdfpath=safe_path(pdfs,rel);check_hash(pdfpath,m['source_sha256'])
            reasons=Counter(); counts=Counter(); anchor_counts=Counter(); pairs=defaultdict(set); page_status=Counter(); sampled=Counter()
            with fitz.open(pdfpath) as pdf:
                require(len(pdf)==m['pages'],'PDF page count mismatch')
                index,font_info=font_index(pdf,spec)
                # Spread anchors across the accepted pages to test actual font agreement.
                accepted=sorted(recovered)
                anchors=sorted({accepted[i*(len(accepted)-1)//7] for i in range(8)}) if accepted else []
                for p in anchors:
                    page=pdf[p-1]
                    require([list(x) for x in page.get_fonts(full=True)]==[spec['resource']],'Anchor font differs')
                    a,b=collect(page); c,_=compare(a,b,spec['name'],mapping,index);anchor_counts.update(c)
                for r in records(doc,rawfile):
                    p=r['page']
                    if p in recovered or not (candidate(r['lines']) or suspect(r['lines']) or 'suspect_encoding' in r['flags']):continue
                    page=pdf[p-1];reason='font_resource_mismatch'
                    match=[list(x) for x in page.get_fonts(full=True)]==[spec['resource']]
                    if match:
                        decoded,reason=decode_evidence(raw_evidence(page),spec['name'],info['method'],info.get('atlas_chars',[]))
                        require(decoded is None and reason is not None,'Recovery differs from saved rules')
                    reasons[reason]+=1; group=reason.split(':')[0]
                    if match:
                        a,b=collect(page);c,pp=compare(a,b,spec['name'],mapping,index);counts.update(c)
                        for k,v in pp.items():pairs[k].update(v)
                        if c['unaligned'] or c['aligned']!=c['raw_equals_gid']: status='alignment_or_identity_unconfirmed'
                        elif c['unknown_cmap_missing'] or c['unknown_cmap_ambiguous']: status='unknowns_not_unique_in_cmap'
                        elif c['unknown']: status='all_unknowns_have_unique_cmap_candidate'
                        else: status='all_chars_have_existing_mapping'
                        page_status[status]+=1
                    else:page_status['font_resource_mismatch']+=1
                    if sampled[group]<per_reason:
                        label=f'{len(samples)+1:03d}';page.get_pixmap(dpi=130,alpha=False).save(str(stage/(label+'.png')))
                        if match: (stage/(label+'.txt')).write_text(preview(a,b,spec['name'],mapping,index),encoding='utf-8')
                        samples.append({'source':rel,'page':p,'reason':reason,'image':label+'.png','preview':label+'.txt' if match else None});sampled[group]+=1
                require(dict(reasons)==summary[rel]['reasons'],f'Unresolved reasons differ: {rel}')
            totals.update(page_status)
            results.append({'source':rel,'font':font_info,'anchor_pages':anchors,'anchor_counts':dict(anchor_counts),'unresolved':sum(reasons.values()),'reason_counts':dict(reasons),'page_status':dict(page_status),'char_counts':dict(counts),'unknown_cmap_candidates':{f'U+{k:04X}':[f'U+{cp:04X}' for cp in sorted(v)] for k,v in sorted(pairs.items())}})
            print(f'{rel}: {sum(reasons.values())} residual pages, cmap={font_info["status"]}',flush=True)
        result={'schema':'pale-font-map-audit-1','fonttools':fonttools_version,'pymupdf':fitz.VersionBind,'unresolved':sum(totals.values()),'page_status':dict(totals),'results':results,'samples':samples,'note':'Read-only evidence. Cmap candidates and threshold-rejected previews are not approved text. No fonts exported.'}
        require(result['unresolved']==report['unresolved_suspect'],'Residual page count differs')
        dump(stage/'report.json',result);require(not out.exists(),'Output appeared during audit');stage.rename(out)
    return result


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md font-map-audit');p.add_argument('path',type=Path);p.add_argument('--pdf-root',type=Path,required=True);p.add_argument('--probe',type=Path,required=True);p.add_argument('-o','--output',type=Path,required=True);p.add_argument('--per-reason',type=int,default=2)
    a=p.parse_args(argv)
    try:
        r=audit(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.probe,a.output)),a.per_reason)
        print(json.dumps({k:v for k,v in r.items() if k not in ('results','samples')},ensure_ascii=False,indent=2));return 0
    except ImportError:
        print('Install optional font dependency: python -m pip install -e ".[font]"',file=sys.stderr);return 1
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,StopIteration) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
