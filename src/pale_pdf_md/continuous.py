"""Batch continuous-reading derivative of the existing reading evidence export.
Keep selected text, provenance and uncertain content separate from page headers.
Never replace the input evidence or automatically deduplicate source paragraphs.
"""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import replace
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import statistics
import sys
import tempfile
import unicodedata
import pymupdf as fitz
from .cli import CJK, GARBLED, SPECIAL, page_lines, reflow, join_text, escape_md, digest, dump
from .library import require, read_json, safe_path, check_hash, PAGE
from .repair import sections, text_hash
from .reading import verify as verify_reading

SCHEMA='pale-continuous-reading-1'
OCR='### Unverified OCR candidate'
NATIVE='### Original text layer'
OCR_ONLY='**OCR 候选文本（未经校勘）**'
GLYPH='**字形恢复候选（未经校勘）**'
META=re.compile(r'^<!-- (?:REVIEW:|Source page \d+ |Source glyph recovery candidate:|Original review flags:|Encoding recovery candidate:|residual-fusion-v1:).+ -->$')
LAYOUT=('possible_columns_or_table','overlapping_text','rotated_text')
HAN=r'[\u3400-\u9fff\uf900-\ufaff]'
SPACES=re.compile(r'(?<='+HAN+r') (?='+HAN+r')')
ESC=re.compile(r'\\([\\`*_$\[\]~!|#>+.-])')
END='。！？!?；;….'


def plain(s):
    # Invert the exact escaping used by the source exporter (not arbitrary HTML).
    return ESC.sub(r'\1',s).replace('&lt;','<').replace('&gt;','>').replace('&amp;','&')


def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',plain(s)) if not c.isspace())


def garbage(s):
    s=plain(s).strip()
    return bool(GARBLED.fullmatch(s) and len(set(s))>12)


def similarity(a,b):
    a,b=norm(a),norm(b)
    return SequenceMatcher(None,a,b,autojunk=False).ratio() if a and b else 0


def extract(body):
    """Choose one layer. Preserve native text, use OCR only as marked fallback."""
    lines=body.splitlines(); counters=Counter(); literal=False; mode='native'
    layout=any(x in l for l in lines if l.startswith(('<!-- REVIEW:', '<!-- Original review flags:')) for x in LAYOUT)
    rows=[l for l in lines if l.strip() and not PAGE.fullmatch(l) and not META.fullmatch(l)]
    if OCR in rows and NATIVE in rows and rows.index(OCR)<rows.index(NATIVE):
        a,b=rows.index(OCR),rows.index(NATIVE)
        ocr,native=rows[a+1:b],rows[b+1:]
        usable=[l for l in native if not garbage(l) and plain(l).strip()]
        if usable:
            rows=native; literal=True; counters['duplicate_ocr_layers_hidden']+=1
            # An OCR suggestion is deliberately marked, never a silent correction.
            if len(native)==len(ocr):
                rows=list(native)
                for i,line in enumerate(native):
                    if not garbage(line) or not CJK.search(ocr[i]):continue
                    nearby=[j for j in range(max(0,i-3),min(len(native),i+4)) if j!=i and not garbage(native[j])]
                    if sum(similarity(native[j],ocr[j])>=.76 for j in nearby)>=2 and any(abs(j-i)==1 and similarity(native[j],ocr[j])>=.76 for j in nearby):
                        rows[i]='〔OCR待核：'+ocr[i].strip()+'〕  ';counters['local_ocr_candidates']+=1
        elif ocr:
            rows=ocr;mode='ocr';counters['ocr_only_pages']+=1
        else: rows=native
    elif OCR_ONLY in rows:
        rows.remove(OCR_ONLY);mode='ocr';counters['ocr_only_pages']+=1
    elif GLYPH in rows:
        rows.remove(GLYPH);literal=True;mode='glyph_partial'
    if any(l.startswith('<!-- Source glyph recovery candidate:') for l in lines):literal=True;mode='glyph'
    if rows and all(l.endswith('  ') for l in rows):literal=True
    if layout: counters['complex_layout_pages']+=1
    return rows,mode,literal,layout,counters


def geometry(page):
    ls=page_lines(page)
    if len(ls)<3 or any(l.rotated for l in ls):return None
    size=statistics.median(l.size for l in ls)
    if size<=0 or any(b.y0-a.y0<size*.5 for a,b in zip(ls,ls[1:])):return None
    left=min(l.x0 for l in ls);right=max(l.x1 for l in ls)
    if right-left<page.rect.width*.35:return None
    return ls,size,left,right,page.rect.height


def crosspage(prev,cur,a,b):
    if prev is None or cur is None or not a or not b:return False
    if a.startswith(('### ','# ','〔','>','![')) or b.startswith(('### ','# ','〔','>','![')):return False
    if SPECIAL.match(plain(b)) or plain(a).rstrip().endswith(tuple(END)) or re.search(r'\.{5,}',a[-100:]) or re.search(r'\.{5,}',b[:100]):return False
    la,sa,xa,ra,ha=prev;lb,sb,xb,rb,hb=cur
    last,first=la[-1],lb[0]
    return (abs(sa-sb)<=max(sa,sb)*.18 and abs(xa-xb)<sa and abs(ra-rb)<sa*2.5
            and last.x1>=ra-sa*1.1 and first.x0<=xb+sb*.6
            and last.y1>=ha*.77 and first.y0<=hb*.23)


def join(a,b):
    # Source escaped Markdown remains escaped. CJK punctuation and words join naturally.
    if (CJK.search(a[-1:]) or a[-1:] in '，。！？；：、）》】”’') and (CJK.search(b[:1]) or b[:1] in '，。！？；：、）》】”’'):return a+b
    if a[-1:] in '（《【“‘' and CJK.search(b[:1]):return a+b
    return join_text(a,b)


def build_note(path,pdf,title):
    paragraphs=[]; index=[]; totals=Counter(); prev=None; prev_page=0
    for p,body in sections(path):
        if p==0:continue
        require(p==len(index)+1,'Unexpected page sequence')
        rows,mode,literal,complex_layout,counts=extract(body);totals.update(counts)
        geo=geometry(pdf[p-1]) if mode!='ocr' and not complex_layout else None
        # Align literal lines by exact line count and, for native, content identity
        # except the explicitly labelled OCR fallback. Otherwise preserve line breaks.
        if literal and geo and len(rows)==len(geo[0]):
            ls=geo[0]
            matched=mode.startswith('glyph') or all(norm(x)==norm(escape_md(l.text)) or x.startswith('〔OCR待核：') for x,l in zip(rows,ls))
            if matched:
                # Keep markdown source text as data; escape once after reflow.
                rebuilt=reflow([replace(l,text=plain(x.rstrip())) for x,l in zip(rows,ls)])
                rows=rebuilt;totals['literal_pages_reflowed']+=1
            else:geo=None;totals['literal_pages_preserved']+=1
        elif literal:geo=None;totals['literal_pages_preserved']+=1
        if geo and mode=='native' and rows:
            ls,size,left,right,height=geo
            first,last=norm(rows[0].removeprefix('### ')),norm(rows[-1].removeprefix('### '))
            # Earlier conversion may have removed running headers/footers.
            starts=[i for i,l in enumerate(ls[:4]) if norm(l.text) and first.startswith(norm(l.text))]
            ends=[i for i in range(max(0,len(ls)-4),len(ls)) if norm(ls[i].text) and last.endswith(norm(ls[i].text))]
            if len(starts)==len(ends)==1 and ends[0]-starts[0]>=2:
                ls=ls[starts[0]:ends[0]+1];geo=(ls,size,min(l.x0 for l in ls),max(l.x1 for l in ls),height)
            else:geo=None
        if mode=='ocr':
            rows=['**OCR 候选（未经校勘）**']+rows if rows else []
        clean=[]
        for r in rows:
            text=r.rstrip()
            if not text:continue
            # Never normalize tables/rotated text or OCR output.
            if not complex_layout and mode!='ocr':
                new=SPACES.sub('',text)
                new=re.sub(r'(?<=[，。！？；：、]) (?='+HAN+r')','',new)
                new=re.sub(r'(?<='+HAN+r') (?=[，。！？；：、])','',new)
                totals['cjk_spaces_removed']+=len(text)-len(new);text=new
            if complex_layout and r.endswith('  '):text+='  '
            clean.append(text)
        start=len(paragraphs)+1; merged=False
        if clean and paragraphs and prev_page==p-1 and crosspage(prev,geo,paragraphs[-1],clean[0]):
            start=len(paragraphs);paragraphs[-1]=join(paragraphs[-1],clean.pop(0));merged=True;totals['cross_page_joins']+=1
        paragraphs.extend(clean)
        index.append({'page':p,'paragraph_start':start if clean or merged else None,'paragraph_end':len(paragraphs) if clean or merged else None,'mode':mode,'baseline_sha256':text_hash(body),'cross_page_join':merged,'flags':dict(counts)})
        prev=geo if rows and mode!='ocr' else None;prev_page=p
    require(len(index)==len(pdf),'PDF page count differs')
    return '# '+escape_md(title)+'\n\n'+'\n\n'.join(paragraphs)+'\n',index,totals


def export(root,pdfs,out,expected=None):
    verify_reading(root);r=read_json(root/'reading-report.json')
    require(expected is None or r['documents']==expected,'Document count differs')
    require(not out.exists() and all(not out.is_relative_to(x) and not x.is_relative_to(out) for x in (root,pdfs)), 'Output must be new and separate')
    out.parent.mkdir(parents=True,exist_ok=True); totals=Counter();results=[]
    with tempfile.TemporaryDirectory(prefix='.continuous-',dir=out.parent) as tmp:
        stage=Path(tmp)/'export';stage.mkdir()
        for i,item in enumerate(r['results'],1):
            src=safe_path(pdfs,item['source']);check_hash(src,item['source_sha256'])
            note=safe_path(root,item['note']);dest=safe_path(stage,item['note']);dest.parent.mkdir(parents=True,exist_ok=True)
            with fitz.open(src) as pdf:
                text,index,counts=build_note(note,pdf,src.stem);outline=pdf.get_toc()
            dest.write_text(text,encoding='utf-8');idx=safe_path(stage,'Index/'+item['note'].removeprefix('Notes/')+'.json');idx.parent.mkdir(parents=True,exist_ok=True)
            dump(idx,{'source':item['source'],'source_sha256':item['source_sha256'],'baseline_note_sha256':item['sha256'],'pages':index,'pdf_outline':outline})
            totals.update(counts);results.append({'source':item['source'],'note':item['note'],'index':idx.relative_to(stage).as_posix(),'sha256':digest(dest),'index_sha256':digest(idx),'pages':len(index)})
            if i%25==0 or i==len(r['results']):print(f'Continuous reading {i}/{len(r["results"])}; cross-page joins={totals["cross_page_joins"]}',flush=True)
        report={'schema':SCHEMA,'documents':len(results),'pages':sum(x['pages'] for x in results),'statistics':dict(totals),'results':results}
        dump(stage/'continuous-report.json',report);verify(stage);stage.rename(out)
    return {k:v for k,v in report.items() if k!='results'}


def verify(root):
    r=read_json(root/'continuous-report.json');require(r['schema']==SCHEMA,'Wrong report schema');n=0
    for item in r['results']:
        check_hash(safe_path(root,item['note']),item['sha256']);idx=safe_path(root,item['index']);check_hash(idx,item['index_sha256'])
        pages=read_json(idx)['pages'];require([x['page'] for x in pages]==list(range(1,item['pages']+1)),'Page index differs');n+=len(pages)
    require(n==r['pages'] and len(r['results'])==r['documents'],'Inventory differs')
    return {'verified':r['documents'],'pages':n,'failed':0}


def dispatch(argv,check=False):
    p=argparse.ArgumentParser();p.add_argument('path',type=Path)
    if not check:
        p.add_argument('--pdf-root',required=True,type=Path);p.add_argument('-o','--output',required=True,type=Path);p.add_argument('--expected',type=int)
    a=p.parse_args(argv)
    try:
        result=verify(a.path.expanduser().resolve()) if check else export(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.output)),a.expected)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,RuntimeError,TypeError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
