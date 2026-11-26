"""Bounded visual supplements for published notes. No changes to source prose."""
from __future__ import annotations
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

import pymupdf as fitz
from .cli import digest, dump, check_space, escape_md
from .library import require, read_json, safe_path, check_hash
from .publication import verify as verify_publication, link

SCHEMA = 'pale-illustrated-publication-1'


def candidates(page):
    """Select substantial visible regions, not every PDF drawing command.

    Coordinates are returned in rotated page space for get_pixmap. A full-page
    raster is retained only if there is little native text (e.g. scans/photos).
    Small symbols, thin rules and large text-page backgrounds are excluded.
    """
    rect = page.rect; area = rect.get_area(); result=[]
    if not area: return result
    def add(box, kind):
        r=(fitz.Rect(box)*page.rotation_matrix)&rect
        fraction=r.get_area()/area
        if min(r.width,r.height)<28 or fraction<.015: return
        if fraction>.85 and len(page.get_text().strip())>80: return
        for old,_ in result:
            if (old&r).get_area() >= .85*min(old.get_area(),r.get_area()): return
        result.append((r,kind))
    for im in page.get_image_info():
        if min(im['width'],im['height'])>=64: add(im['bbox'],'raster')
    drawings=page.get_drawings()
    if drawings:
        # Clustering ignores isolated rules. A substantial filled shape or
        # closed vector graphic can also be a valid standalone candidate.
        for r in page.cluster_drawings(drawings=drawings): add(r,'vector')
        for d in drawings:
            if d.get('fill') is not None and len(d.get('items',[]))>=3:
                add(d['rect'],'vector')
    return sorted(result,key=lambda x:(x[0].y0,x[0].x0))


def render(page, rect, dpi, kind):
    scale=min(dpi/72,math.sqrt(4_000_000/max(1,rect.get_area())))
    pix=page.get_pixmap(matrix=fitz.Matrix(scale,scale),clip=rect,colorspace=fitz.csRGB,alpha=False,annots=False)
    if not pix.width or not pix.height or pix.is_unicolor: return None
    fmt='jpg' if kind=='raster' else 'png'
    return pix.tobytes(fmt,jpg_quality=88),fmt


def target_volume(item, page):
    for v in item['volumes']:
        a,b=v['pages']
        if a is not None and a<=page<=b:return v['note']
    # Image-only pages have no text range: do not invent a paragraph anchor.
    return item['entry']


def export(root,pdfs,out,expected=None,dpi=160,max_gib=4,min_free_gib=2):
    require(72<=dpi<=300 and 0<max_gib<=1000 and min_free_gib>=0,'Invalid image settings')
    verify_publication(root); report=read_json(root/'publication-report.json')
    require(expected is None or expected==report['documents'],'Document count differs')
    require(not out.exists() and all(not out.is_relative_to(x) and not x.is_relative_to(out) for x in (root,pdfs)),'Output must be new and separate')
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,min_free_gib)
    totals=Counter(); records=[]; assets={}
    with tempfile.TemporaryDirectory(prefix='.illustrated-',dir=out.parent) as tmp:
        stage=Path(tmp)/'export'; shutil.copytree(root,stage)
        # Reserve our namespace; never overwrite a user or source note.
        folder=stage/'Notes'/'_PDF_Visuals';require(not folder.exists(),'Visual namespace already exists')
        folder.mkdir(); (folder/'assets').mkdir()
        for i,item in enumerate(report['results'],1):
            idx=read_json(safe_path(root,item['index'])); src=safe_path(pdfs,item['source']);check_hash(src,idx['source_sha256'])
            gallery=f'Notes/_PDF_Visuals/{i:05d}.md'; rows=[]
            with fitz.open(src) as pdf:
                require(len(pdf)==item['pages'],'PDF page count differs')
                for p in pdf:
                    for rect,kind in candidates(p):
                        data=render(p,rect,dpi,kind)
                        if data is None:continue
                        content,ext=data;sha=hashlib.sha256(content).hexdigest();asset=f'Notes/_PDF_Visuals/assets/{sha}.{ext}'
                        if asset not in assets:
                            require(totals['asset_bytes']+len(content)<=max_gib*1024**3,'Visual asset budget exceeded; use --max-gib to raise the limit')
                            check_space(stage,min_free_gib);safe_path(stage,asset).write_bytes(content);assets[asset]=sha;totals['asset_bytes']+=len(content)
                        page=p.number+1
                        rows.append({'page':page,'kind':kind,'bbox':list(rect),'asset':asset,'reading_note':target_volume(item,page)})
                        totals[kind]+=1
            if rows:
                lines=['# '+escape_md(Path(item['source']).stem)+' · 原图附录','','自动筛选的图像区域，未进行人工内容分类。页码为原始 PDF 物理页码。','']
                last=None
                for row in rows:
                    if row['page']!=last:
                        last=row['page'];lines.extend([f'## PDF 第 {last} 页','',link('返回阅读文本',row['reading_note'],gallery),''])
                    lines.extend(['!'+link('原始图像区域',row['asset'],gallery),''])
                f=safe_path(stage,gallery);f.write_text('\n'.join(lines),encoding='utf-8')
                # Add a link after each reading volume's body, keeping the
                # publication reconstruction contract (suffix length) intact.
                for v in item['volumes']:
                    f=safe_path(stage,v['note']); text=f.read_text(encoding='utf-8'); tail='\n'+link('原图附录',gallery,v['note'])+'\n';f.write_text(text+tail,encoding='utf-8');v['suffix_chars']+=len(tail);v['sha256']=digest(f)
                entry=safe_path(stage,item['entry'])
                if len(item['volumes'])>1:
                    with entry.open('a',encoding='utf-8') as f:f.write('\n'+link('原图附录',gallery,item['entry'])+'\n')
                item['entry_sha256']=digest(entry)
                records.append({'source':item['source'],'gallery':gallery,'sha256':digest(safe_path(stage,gallery)),'regions':rows})
            totals['pages']+=item['pages']
            if i%10==0 or i==report['documents']:print(f'Visual selection {i}/{report["documents"]}; regions={totals["raster"]+totals["vector"]}',flush=True)
        dump(stage/'publication-report.json',report)
        result={'schema':SCHEMA,'documents':report['documents'],'pages':totals['pages'],'illustrated_documents':len(records),'raster_regions':totals['raster'],'vector_regions':totals['vector'],'asset_bytes':totals['asset_bytes'],'unique_assets':len(assets),'dpi':dpi,'assets':assets,'results':records}
        dump(stage/'visual-report.json',result);verify(stage);stage.rename(out)
    return {k:v for k,v in result.items() if k not in ('assets','results')}


def verify(root):
    base=verify_publication(root);r=read_json(root/'visual-report.json');require(r['schema']==SCHEMA,'Wrong visual schema')
    require(r['documents']==base['verified'] and r['pages']==base['pages'],'Visual inventory differs')
    for path,sha in r['assets'].items():check_hash(safe_path(root,path),sha)
    for item in r['results']:
        check_hash(safe_path(root,item['gallery']),item['sha256'])
        for row in item['regions']:require(row['asset'] in r['assets'] and safe_path(root,row['reading_note']).is_file(),'Missing figure target')
    return {**base,'illustrated_documents':len(r['results']),'unique_assets':len(r['assets'])}


def dispatch(argv,check=False):
    p=argparse.ArgumentParser();p.add_argument('path',type=Path)
    if not check:
        p.add_argument('--pdf-root',type=Path,required=True);p.add_argument('-o','--output',type=Path,required=True);p.add_argument('--expected',type=int);p.add_argument('--dpi',type=int,default=160);p.add_argument('--max-gib',type=float,default=4);p.add_argument('--min-free-gib',type=float,default=2)
    a=p.parse_args(argv)
    try:
        r=verify(a.path.expanduser().resolve()) if check else export(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.output)),a.expected,a.dpi,a.max_gib,a.min_free_gib)
        print(json.dumps(r,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,RuntimeError,TypeError) as e:print(f'Error: {e}',file=sys.stderr);return 1
