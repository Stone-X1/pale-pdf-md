"""Conservative residual reading export. OCR is evidence, never a silent correction."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unicodedata

import pymupdf as fitz
from .cli import check_space, digest, dump, escape_md
from .library import require, documents, metadata, read_json, records, safe_path, verify_one, check_hash
from .repair import sections, text_hash
from .residual import plan, partial_text
from .glyph_recovery import raw_evidence, evidence_entries
from .glyph_probe import collect
from .font_identity import identity_matches

METHOD = 'residual-fusion-v1'
MARKER = re.compile(r'⟦U\+([0-9A-F]{4,6})⟧')


def norm(s):
    # Normalize width for matching anchors only; never normalize the output text.
    return ''.join(unicodedata.normalize('NFKC', c) if len(unicodedata.normalize('NFKC', c))==1 else c for c in s if not c.isspace())


def proposals(row):
    partial=row.get('partial_glyph_text')
    if partial is None or row['status']!='candidate': return []
    ocr=''.join(c for c in row['text'] if not c.isspace()); normalized=norm(ocr)
    result=[]
    for m in MARKER.finditer(partial):
        # Only align within literal known segments; never cross another unknown.
        left=norm(MARKER.split(partial[:m.start()])[-1])[-8:]
        right=norm(MARKER.split(partial[m.end():])[0])[:8]
        if len(left)<6 or len(right)<6:continue
        if left not in normalized or right not in normalized or normalized.find(left)!=normalized.rfind(left) or normalized.find(right)!=normalized.rfind(right):continue
        i=normalized.index(left)+len(left);j=normalized.index(right)
        if j-i!=1:continue
        c=ocr[i:j]
        if not c.isprintable() or c.isspace() or c in '⟦⟧�':continue
        result.append({'offset':m.start(),'codepoint':m[1],'value':c})
    return result


def consensus(rows):
    votes=defaultdict(lambda:defaultdict(set))
    for r in rows:
        for p in proposals(r):votes[(r['source'],r['source_sha256'],p['codepoint'])][p['value']].add(r['page'])
    # No voting away disagreement. Two distinct pages are necessary, not proof.
    return {k:next(iter(v)) for k,v in votes.items() if len(v)==1 and len(next(iter(v.values())))>=2}


def fuse(row, approved):
    partial=row.get('partial_glyph_text')
    if row['status']!='candidate':return None,'not_applied',0
    if partial is None:
        if not row.get('text','').strip():return None,'not_applied',0
        return row['text'],'ocr_only_candidate',0
    if not partial.strip():return None,'not_applied',0
    # Only explicitly visually reviewed glyph mappings may alter a marker.
    # OCR proposals and consensus are diagnostic only.
    filled=0
    def replace(m):
        nonlocal filled
        v=approved.get((row['source'],row['source_sha256'],m[1]))
        if v is not None:
            filled+=1;return v
        return m[0]
    return MARKER.sub(replace,partial),'glyph_ocr_candidate',filled


def page_body(row,approved):
    text,mode,filled=fuse(row,approved)
    if text is None:return None,mode,filled
    p=row['page']; remaining=len(MARKER.findall(text)) if mode=='glyph_ocr_candidate' else 0
    label='OCR-only candidate; verify against source PDF' if mode=='ocr_only_candidate' else f'Partial glyph recovery; visually reviewed glyph fills: {filled}; unresolved glyphs: {remaining}; verify against source PDF'
    body=f'## PDF page {p:06d}\n\n<!-- {METHOD}: {label}. Baseline and OCR evidence retained. -->\n\n'
    if mode=='ocr_only_candidate':body+='**OCR 候选文本（未经校勘）**\n\n'
    else:body+='**字形恢复候选（未经校勘）**\n\n'
    return body+'\n\n'.join(escape_md(line)+'  ' for line in text.split('\n'))+'\n\n',mode,filled


def load_rows(folder):
    report=read_json(folder/'report.json');require(report['schema']=='pale-residual-ocr-1' and not report['inventory_only'],'Wrong residual report')
    rows=[json.loads(l) for l in (folder/'candidates.jsonl').read_text(encoding='utf-8').splitlines()]
    require(len(rows)==report['residual']==len({(r['source'],r['page']) for r in rows}),'Residual inventory mismatch')
    return rows,report


def stats(rows,approved):
    c=Counter()
    for r in rows:
        t,mode,n=fuse(r,approved);c[mode]+=1;c['visual_mapping_fills']+=n
        if mode=='glyph_ocr_candidate':
            c['original_unknown_glyphs']+=len(MARKER.findall(r['partial_glyph_text']));c['remaining_unknown_glyphs']+=len(MARKER.findall(t));c['pages_with_unknowns']+=bool(MARKER.search(t))
    return dict(c)


def visual_maps(path,rows):
    if path is None:return {}
    report=read_json(path);require(report['schema']=='pale-residual-visual-map-1','Wrong visual mapping schema')
    indexed={(r['source'],r['page']):r for r in rows};out={}
    for e in report['mappings']:
        r=indexed[e['source'],e['page']];code=e['codepoint'];v=e['value']
        require(r['source_sha256']==e['source_sha256'] and code in MARKER.findall(r['partial_glyph_text'] or ''),'Visual mapping anchor differs')
        require(isinstance(v,str) and len(v)==1 and v.isprintable() and not v.isspace() and v not in '⟦⟧�','Invalid visual mapping value')
        k=(e['source'],e['source_sha256'],code);require(k not in out or out[k]==v,'Conflicting visual mappings');out[k]=v
    return out


def export(root,pdfs,ocr,out,expected=None,apply=False,visual_map=None):
    require(apply,'Explicit --apply-candidates required')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,ocr)),'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output')
    rows,report=load_rows(ocr);targets,inventory=plan(root,expected)
    require(all(report[k]==inventory[k] for k in ('documents','pages','recovered','residual')),'Residual report differs from library')
    require({(r['source'],r['page']) for r in rows}=={(rel,p) for _,rel,_,ps in targets for p in ps},'Wrong residual pages')
    approved=visual_maps(visual_map,rows);bydoc=defaultdict(dict)
    for r in rows:bydoc[r['source']][r['page']]=r
    out.parent.mkdir(parents=True,exist_ok=True);check_space(out.parent,5)
    counts=Counter();docs=documents(root)
    with tempfile.TemporaryDirectory(prefix='.fusion-',dir=out.parent) as tmp:
        stage=Path(tmp)/'library';stage.mkdir()
        for i,doc in enumerate(docs,1):
            check_space(stage,5);m,outer,artifacts,raw,rel=metadata(root,doc);verify_one(root,doc,pdfs)
            dest=safe_path(stage,rel);dest.mkdir(parents=True);todo=bydoc.get(rel,{})
            if not todo:
                for n in artifacts:shutil.copyfile(doc/n,dest/n)
                shutil.copyfile(doc/('export-manifest.json' if outer else 'manifest.json'),dest/('export-manifest.json' if outer else 'manifest.json'))
            else:
                require(not outer and m.get('glyph_recovery') and not m.get('residual_fusion'),'Expected identity parent')
                name=m['markdown'];info=m['glyph_recovery'];log=[]
                for n in artifacts:
                    if n!=name:shutil.copyfile(doc/n,dest/n)
                with fitz.open(safe_path(pdfs,rel)) as pdf,(dest/name).open('w',encoding='utf-8',newline='') as f:
                    for p,body in sections(doc/name):
                        if p in todo:
                            row=todo[p];require(row['source_sha256']==m['source_sha256'] and row['baseline_section_sha256']==text_hash(body),'OCR candidate source or baseline mismatch')
                            pg=pdf[p-1];require(partial_text(pg,info)==row['partial_glyph_text'],'Partial glyph evidence changed')
                            if row['partial_glyph_text'] is not None:
                                raw_lines,trace=collect(pg);require(identity_matches(raw_evidence(pg),{'raw':raw_lines,'trace':trace},info['font']['name']),'Partial glyph identity not confirmed')
                            new,mode,filled=page_body(row,approved);counts[mode]+=1
                            if new is not None:
                                log.append({'page':p,'baseline':body,'row':row,'mode':mode,'ocr_proposals':proposals(row),'new_sha256':text_hash(new)});body=new;counts['applied_pages']+=1
                        f.write(body)
                check_hash(doc/name,artifacts[name]);check_hash(safe_path(pdfs,rel),m['source_sha256'])
                shutil.copyfile(doc/'manifest.json',dest/'fusion-parent.json')
                dump(dest/'fusion-log.json',{'method':METHOD,'visual_evidence': [e for e in read_json(visual_map)['mappings'] if e['source']==rel] if visual_map else [],'approved':{code:v for (source,sha,code),v in approved.items() if source==rel and sha==m['source_sha256']},'pages':log})
                new={**m,'residual_fusion':{'method':METHOD,'pages':len(log),'status':'candidate_unverified'}}
                new['artifacts']={p.name:digest(p) for p in dest.iterdir()};dump(dest/'manifest.json',new)
            verify_one(stage,dest,pdfs)
            if i%25==0 or i==len(docs):print(f'[{i}/{len(docs)}] candidate pages applied={counts["applied_pages"]}',flush=True)
        result={'method':METHOD,'documents':len(docs),'pages':inventory['pages'],'prior_recovered':inventory['recovered'],'residual':len(rows),**stats(rows,approved),'applied_pages':counts['applied_pages'],'visual_mappings':len(approved),'ocr_consensus_suggestions':len(consensus(rows)),'ocr_aligned_suggestions':sum(len(proposals(r)) for r in rows),'outside_target_signals':inventory['outside_target_signals'],'note':'Candidate reading export, not a transcription accuracy claim. Known glyph text retained; unresolved markers and baseline evidence preserved.'}
        shutil.copyfile(root/'glyph-recovery-report.json',stage/'identity-parent-report.json')
        dump(stage/'fusion-report.json',result);require(not out.exists(),'Output appeared');stage.rename(out)
    return result


def verify_fusion(doc,m,rel):
    parent=read_json(doc/'fusion-parent.json');log=read_json(doc/'fusion-log.json');name=m['markdown']
    require(log['method']==m['residual_fusion']['method']==METHOD,'Unknown fusion policy')
    require({k:v for k,v in m.items() if k not in ('artifacts','residual_fusion')}=={k:v for k,v in parent.items() if k!='artifacts'},'Fusion parent metadata differs')
    require(set(m['artifacts'])==set(parent['artifacts'])|{'fusion-parent.json','fusion-log.json'},'Fusion artifact set differs')
    require(all(m['artifacts'][n]==h for n,h in parent['artifacts'].items() if n!=name),'Fusion changed original evidence')
    entries=log['pages'];index={e['page']:e for e in entries};require(len(index)==len(entries)==m['residual_fusion']['pages'],'Fusion page count differs')
    recovered={e['page'] for e in evidence_entries(doc)};require(not recovered.intersection(index),'Fusion touches an already recovered page')
    approved={(rel,m['source_sha256'],code):v for code,v in log['approved'].items()}
    require({(e['source'],e['source_sha256'],e['codepoint']):e['value'] for e in log['visual_evidence']}==approved,'Visual decision metadata differs')
    for e in log['visual_evidence']:
        require(e['page'] in index and e['codepoint'] in MARKER.findall(index[e['page']]['row'].get('partial_glyph_text') or ''),'Visual mapping anchor missing')
    # Visual decisions are explicit external judgments, not automatic OCR votes.
    require(all(any(code in MARKER.findall(e['row'].get('partial_glyph_text') or '') for e in entries) and isinstance(v,str) and len(v)==1 and v.isprintable() and not v.isspace() and v not in '⟦⟧�' for (_,_,code),v in approved.items()),'Invalid visual decision')
    h=hashlib.sha256();seen=set()
    for p,body in sections(doc/name):
        if p in index:
            e=index[p];r=e['row'];require(r['page']==p and r['source']==rel and r['source_sha256']==m['source_sha256'] and text_hash(e['baseline'])==r['baseline_section_sha256'],'Fusion baseline differs')
            require(e['ocr_proposals']==proposals(r),'OCR proposal evidence differs');new,mode,_=page_body(r,approved);require(new==body and mode==e['mode'] and text_hash(body)==e['new_sha256'],'Fusion candidate differs');body=e['baseline'];seen.add(p)
        h.update(body.encode())
    require(seen==set(index) and h.hexdigest()==parent['artifacts'][name],'Fusion original Markdown cannot be reconstructed')


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md residual-fuse');p.add_argument('path',type=Path);p.add_argument('--pdf-root',required=True,type=Path);p.add_argument('--ocr',required=True,type=Path);p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int);p.add_argument('--apply-candidates',action='store_true');p.add_argument('--visual-map',type=Path)
    a=p.parse_args(argv)
    try:
        r=export(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.ocr,a.output)),a.expected,a.apply_candidates,a.visual_map.expanduser().resolve() if a.visual_map else None);print(json.dumps(r,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,StopIteration) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
