from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, asdict
import gzip
import hashlib
import sys
import json
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile
import time
import unicodedata

import pymupdf as fitz
from . import __version__

CJK = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
POST = re.compile(r'^\[\s*\d+\s*楼\s*\]\s*\[.+\]\s*\[\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?\s*\]$')
AUTHOR = re.compile(r'^作者\s*[:：].+?\s*日期\s*[:：]\s*\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}')
NUMBERED = re.compile(r'^(?:\d{1,3}[、.．]\s*|[一二三四五六七八九十]+、)')
SPECIAL = re.compile(r'^(?:[-=＝—_]{5,}\s*$|@|https?://|作者\s*[:：]|\[\s*\d+\s*楼|[•●]|\d{1,3}[、.．]\s*|[一二三四五六七八九十]+、)')
GARBLED = re.compile(r'^[\s!"#$%&\'()*+,\-./0-9:;<=>?@\[\]\\^_`{|}~]{18,}$')

@dataclass(frozen=True)
class Options:
    profile: str = 'prose'
    ocr: str = 'off'
    lang: str = 'chi_sim+eng'
    dpi: int = 180
    margins: bool = False
    assets: str = "text"
    min_free_gib: float = 5.0
    progress: bool = False

@dataclass
class Line:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    block: int
    rotated: bool = False


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def dump(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def page_lines(page) -> list[Line]:
    blocks = page.get_text('dict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
    result = []
    for i, block in enumerate(blocks):
        for line in block.get('lines', []):
            spans = line['spans']
            text = ''.join(s['text'] for s in spans).strip()
            if not text:
                continue
            x0,y0,x1,y1 = line['bbox']
            result.append(Line(text,x0,y0,x1,y1,max(s['size'] for s in spans),i, abs(line['dir'][1]) > .1))
    # Group baseline fragments before x-sort; preserve unusual/overlapping lines separately.
    result.sort(key=lambda l:(l.y0,l.x0))
    rows: list[list[Line]] = []
    for l in result:
        if rows and abs(l.y0 - rows[-1][0].y0) <= 2.5:
            rows[-1].append(l)
        else:
            rows.append([l])
    return [l for row in rows for l in sorted(row,key=lambda l:l.x0)]


def same_row_merge(lines: list[Line]) -> list[Line]:
    out: list[Line] = []
    for l in lines:
        if out:
            p = out[-1]
            gap = l.x0 - p.x1
            if abs(l.y0-p.y0) <= 2.5 and -1 <= gap <= max(5,p.size*2.5) and not (p.rotated or l.rotated):
                out[-1] = Line(p.text + (' ' if gap > 3 else '') + l.text,p.x0,min(p.y0,l.y0),l.x1,max(p.y1,l.y1),max(p.size,l.size),p.block)
                continue
        out.append(l)
    return out


def margin_key(l: Line, height: float):
    if l.y0 < height*.075:
        return ('top',l.text)
    if l.y1 > height*.90:
        return ('bottom',l.text)
    return None


def issues(lines: list[Line], images: int, drawings: int, width: float) -> list[str]:
    result = []
    if not lines:
        result.append('image_or_vector_only' if images or drawings else 'blank_or_unextractable')
    from .encoding import BAD_CONTROL, candidate
    if any(BAD_CONTROL.search(l.text) or '\ufffd' in l.text or any(unicodedata.category(c)=='Co' for c in l.text) or GARBLED.fullmatch(l.text) and len(set(l.text)) > 12 for l in lines):
        result.append('suspect_encoding')
    if candidate([{'text':l.text} for l in lines]) is not None:
        if 'suspect_encoding' not in result: result.append('suspect_encoding')
        result.append('shift_encoding_candidate')
    if any(l.rotated for l in lines): result.append('rotated_text')
    if any(a.y0 < b.y1-4 and b.y0 < a.y1-4 and a.x0 < b.x1-4 and b.x0 < a.x1-4 for a,b in zip(lines,lines[1:])):
        result.append('overlapping_text')
    if any(abs(a.y0-b.y0) < 3 and b.x0-a.x1 > width*.10 and a.x1 < width*.55 and b.x0 > width*.45 for a,b in zip(lines,lines[1:])):
        result.append('possible_columns_or_table')
    return result


def join_text(a: str,b: str) -> str:
    # Preserve hyphens: never guess whether they were discretionary.
    if CJK.search(a[-1:]) and CJK.search(b[:1]): return a+b
    if CJK.search(a[-1:]) and b[:1] in '，。！？；：、）》】”’': return a+b
    if a[-1:] in '（《【“‘' and CJK.search(b[:1]): return a+b
    return a+' '+b


def escape_md(s: str) -> str:
    # Literal source characters; avoid interpreting source as HTML, math or links.
    s=s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
    s=re.sub(r'([\\`*_$\[\]~!|])',r'\\\1',s)
    s=re.sub(r'^(\s*)([#>+-])(?=\s|$)',r'\1\\\2',s)
    s=re.sub(r'^(\s*\d+)\.(?=\s)',r'\1\\.',s)
    return s


def reflow(lines: list[Line], conservative: bool=False) -> list[str]:
    if not lines: return []
    lines=same_row_merge(lines)
    if conservative: return [escape_md(l.text)+'  ' for l in lines]
    size=statistics.median(l.size for l in lines)
    left=min(l.x0 for l in lines)
    right=max(l.x1 for l in lines)
    gaps=[b.y0-a.y0 for a,b in zip(lines,lines[1:]) if b.y0-a.y0>size*.65]
    step=statistics.median(gaps) if gaps else size*1.5
    out=[]; current=''; prev=None
    for l in lines:
        special=bool(SPECIAL.match(l.text) or POST.fullmatch(l.text) or AUTHOR.match(l.text))
        heading=bool(POST.fullmatch(l.text) or AUTHOR.match(l.text) or l.size>size*1.32)
        if prev is not None:
            indent=l.x0>left+size*.9 and l.x0>prev.x0+size*.5
            gap=l.y0-prev.y0>step*1.55
            short=prev.x1<right-size*2.2
            prev_special=bool((SPECIAL.match(prev.text) and not NUMBERED.match(prev.text)) or POST.fullmatch(prev.text) or AUTHOR.match(prev.text) or prev.size>size*1.32)
            # On ambiguity break rather than invent a paragraph merge.
            if special or prev_special or heading or indent or gap or short or abs(l.size-prev.size)>size*.22:
                if current: out.append(escape_md(current)); current=''
        if heading:
            if current: out.append(escape_md(current)); current=''
            out.append('### '+escape_md(l.text)); prev=l; continue
        current=join_text(current,l.text) if current else l.text
        prev=l
    if current: out.append(escape_md(current))
    return out


def ocr_page(image: Path, lang: str) -> str:
    p=subprocess.run(['tesseract',str(image),'stdout','-l',lang,'--psm','3'],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
    if p.returncode: raise RuntimeError('Tesseract failed: '+p.stderr[-500:])
    return p.stdout.strip()


def artifacts_valid(dest: Path, manifest: dict) -> bool:
    try:
        files=manifest['artifacts']
        return bool(files) and all((dest/p).is_file() and not (dest/p).is_symlink() and digest(dest/p)==h for p,h in files.items() if not Path(p).is_absolute() and '..' not in Path(p).parts) and all(not Path(p).is_absolute() and '..' not in Path(p).parts for p in files) and manifest['markdown'] in files and ('pages.jsonl' in files or 'pages.jsonl.gz' in files)
    except (OSError,KeyError,TypeError): return False


def convert(source: Path, dest: Path, opts: Options) -> dict:
    start=time.monotonic(); source_hash=digest(source)
    config={'version':__version__,'pymupdf':fitz.VersionBind,'encoding_detector':'shifted-cjk-49ca-v1','options':{k:v for k,v in asdict(opts).items() if k not in ('progress','min_free_gib')}}
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink(): raise RuntimeError('output symlink refused')
        try: old=json.loads((dest/'manifest.json').read_text())
        except (OSError,ValueError): raise RuntimeError('existing output is not a valid conversion; choose a new output directory')
        if old.get('source_sha256')==source_hash and old.get('config')==config and artifacts_valid(dest,old):
            return {'status':'skipped','pages':old['pages'],'review_pages':len(old['review']), 'seconds':round(time.monotonic()-start,2),**old['statistics']}
        raise RuntimeError('existing output differs or is damaged; choose a new output directory')
    dest.parent.mkdir(parents=True,exist_ok=True)
    check_space(dest.parent, opts.min_free_gib)
    stage=Path(tempfile.mkdtemp(prefix='.pale-stage-',dir=dest.parent))
    try:
        with fitz.open(source) as doc:
            if doc.needs_pass: raise RuntimeError('encrypted PDF; decrypt separately with permission')
            if not doc.is_pdf: raise RuntimeError('not a PDF')
            repeats=Counter()
            if opts.margins:
                for pg in doc:
                    repeats.update(set(k for l in page_lines(pg) if (k:=margin_key(l,pg.rect.height))))
            review=[]; stats=Counter(); toc=doc.get_toc(); assets=stage/'assets'
            if opts.assets=='full': assets.mkdir()
            last_progress=time.monotonic()
            markdown_name=source.stem+'.md'
            with (stage/markdown_name).open('w',encoding='utf-8') as md, gzip.open(stage/'pages.jsonl.gz','wt',encoding='utf-8',compresslevel=6) as raw:
                md.write('# '+escape_md(source.stem)+'\n\n')
                md.write('<!-- Converted source; physical PDF pages are 1-based. See manifest.json and pages.jsonl.gz. -->\n\n')
                if toc:
                    md.write('## PDF outline\n\n')
                    for level,title,p in toc:
                        if 1<=p<=len(doc): md.write('  '*(max(0,level-1))+'- '+escape_md(title)+f' ([p. {p}](#pdf-page-{p:06d}))\n')
                    md.write('\n')
                for idx,pg in enumerate(doc,1):
                    if idx==1 or idx%32==0: check_space(stage, opts.min_free_gib)
                    if opts.progress and (idx==1 or time.monotonic()-last_progress>=10):
                        print(f'Page {idx}/{len(doc)}: {source.name}',file=sys.stderr,flush=True)
                        last_progress=time.monotonic()
                    lines=page_lines(pg); images=len(pg.get_image_info()); drawings=len(pg.get_drawings())
                    flags=issues(lines,images,drawings,pg.rect.width)
                    removed=[]; kept=[]
                    for l in lines:
                        key=margin_key(l,pg.rect.height)
                        # Conservative: only identical repeated marginal text or exact physical page number.
                        if opts.margins and key and (repeats[key]>=max(3,len(doc)*.4) or key[0]=='bottom' and l.text==str(idx)):
                            removed.append(asdict(l))
                        else: kept.append(l)
                    if removed: stats['margin_lines_removed']+=len(removed)
                    # Preserve source visuals by page snapshot; vector linework may be diagrams.
                    visual=bool(images or drawings or flags and flags!=['blank_or_unextractable'])
                    image=None
                    needs_ocr=opts.ocr=='auto' and ('suspect_encoding' in flags or 'image_or_vector_only' in flags)
                    if (visual and opts.assets=='full') or needs_ocr:
                        check_space(stage, opts.min_free_gib)
                        image=(assets/f'page-{idx:06d}.png') if opts.assets=='full' else stage/'.ocr-temp.png'
                        pg.get_pixmap(dpi=opts.dpi,alpha=False).save(str(image))
                        if opts.assets=='full': stats['snapshots']+=1
                    recognized=None
                    if needs_ocr:
                        try:
                            recognized=ocr_page(image,opts.lang)
                            if recognized: flags.append('ocr_unverified'); stats['ocr_pages']+=1; stats['ocr_characters']+=len(recognized)
                            else: flags.append('ocr_empty'); stats['ocr_empty_pages']+=1
                        except (RuntimeError,OSError,subprocess.TimeoutExpired):
                            flags.append('ocr_failed'); stats['ocr_failed_pages']+=1
                        finally:
                            if opts.assets=='text': image.unlink(missing_ok=True); image=None
                    if images or drawings: stats['visual_pages']+=1
                    if flags: review.append({'page':idx,'flags':flags})
                    raw.write(json.dumps({'page':idx,'lines':[asdict(l) for l in lines],'removed_margins':removed,'flags':flags,'images':images,'drawings':drawings,'ocr_text':recognized},ensure_ascii=False)+'\n')
                    md.write(f'## PDF page {idx:06d}\n\n')
                    if flags: md.write('<!-- REVIEW: '+', '.join(flags)+' -->\n\n')
                    if image: md.write(f'![Source page {idx}](assets/{image.name})\n\n')
                    elif visual: md.write(f'<!-- Source page {idx} image omitted in text-first export; see original PDF. -->\n\n'); stats['omitted_snapshots']+=1
                    if recognized:
                        md.write('### Unverified OCR candidate\n\n'+ '\n\n'.join(escape_md(t) for t in recognized.splitlines() if t.strip())+'\n\n### Original text layer\n\n')
                    content=reflow(kept,opts.profile=='literal' or any(x in flags for x in ('possible_columns_or_table','overlapping_text','rotated_text','suspect_encoding')))
                    md.write('\n\n'.join(content)+'\n\n')
                    stats['text_lines']+=len(lines); stats['characters']+=sum(len(l.text) for l in lines)
            n=len(doc)
        if digest(source)!=source_hash: raise RuntimeError('source changed during conversion')
        check_space(stage, opts.min_free_gib)
        manifest={'format':'pale-native-2','source_name':source.name,'markdown':markdown_name,'source_sha256':source_hash,'config':config,'pages':n,'statistics':dict(stats),'review':review,'outline':toc,'artifacts':{str(p.relative_to(stage)):digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}}
        dump(stage/'manifest.json',manifest)
        # Same-directory staging, no replacement of completed nonempty directories.
        if dest.exists() or dest.is_symlink(): raise RuntimeError('output appeared during conversion')
        stage.rename(dest)
        return {'status':'converted','pages':n,'review_pages':len(review),'seconds':round(time.monotonic()-start,2),**dict(stats)}
    finally:
        if stage.exists(): shutil.rmtree(stage)


def job(args):
    source,dest,opts,label=args
    try: return {'source':label,**convert(source,dest,opts)}
    except Exception as e: return {'source':label,'status':'failed','error':str(e)}


def discover(source: Path, output: Path):
    if source.is_file():
        if source.suffix.lower()!='.pdf': raise ValueError('input must be PDF or directory')
        return [(source,Path(source.name))]
    if not source.is_dir(): raise ValueError('input does not exist')
    if output==source or source in output.parents: raise ValueError('output must be outside input directory')
    return [(p,p.relative_to(source)) for p in sorted(source.rglob('*')) if p.is_file() and not p.is_symlink() and p.suffix.lower()=='.pdf']


def check_space(path, minimum):
    if shutil.disk_usage(path).free < minimum*1024**3:
        raise RuntimeError(f'Free disk space below {minimum:g} GiB; stop and free space before retrying')


def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ('doctor','verify-reading'):
        from .release import dispatch
        return dispatch(argv)
    if argv and argv[0] in ('illustrate','illustration-verify'):
        from .illustrated import dispatch
        return dispatch(argv[1:],argv[0]=='illustration-verify')
    if argv and argv[0]=='convert-reading':
        from .pipeline import dispatch
        return dispatch(argv[1:])
    if argv and argv[0] in ('publish-reading','publication-verify'):
        from .publication import dispatch
        return dispatch(argv[1:],argv[0]=='publication-verify')
    if argv and argv[0] in ('continuous-export','continuous-verify'):
        from .continuous import dispatch
        return dispatch(argv[1:],argv[0]=='continuous-verify')
    if argv and argv[0] in ('reading-export','reading-verify'):
        from .reading import dispatch
        return dispatch(argv[1:],argv[0]=='reading-verify')
    if argv and argv[0]=='remaining-quality':
        from .remaining_quality import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='residual-fuse':
        from .fusion import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='residual-ocr':
        from .residual import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='font-map-audit':
        from .font_audit import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='glyph-atlas':
        from .glyph_atlas import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='glyph-recover':
        from .glyph_recovery import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='glyph-probe':
        from .glyph_probe import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='extended-encoding-review':
        from .extended_encoding import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='quality-audit':
        from .quality import dispatch
        return dispatch(argv[1:])
    if argv and argv[0]=='encoding-review':
        from .repair import review_candidates
        p=argparse.ArgumentParser(prog='pale-pdf-md encoding-review')
        p.add_argument('path',type=Path); p.add_argument('--pdf-root',type=Path,required=True); p.add_argument('-o','--output',type=Path,required=True); p.add_argument('--limit',type=int,default=40); p.add_argument('--seed',type=int,default=2026)
        a=p.parse_args(argv[1:])
        try:
            r=review_candidates(a.path.expanduser().resolve(),a.pdf_root.expanduser().resolve(),a.output.expanduser().resolve(),a.limit,a.seed)
            print(json.dumps({k:v for k,v in r.items() if k not in ('samples','affected_documents')},ensure_ascii=False,indent=2)); return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
            print(f'Error: {e}',file=sys.stderr); return 1
    if argv and argv[0]=='encoding-repair':
        from .repair import repair_library
        p=argparse.ArgumentParser(prog='pale-pdf-md encoding-repair')
        p.add_argument('path',type=Path); p.add_argument('--pdf-root',type=Path,required=True); p.add_argument('-o','--output',type=Path,required=True); p.add_argument('--expected',type=int)
        group=p.add_mutually_exclusive_group(required=True); group.add_argument('--apply-candidates',action='store_true'); group.add_argument('--approve-document',action='append',default=[])
        a=p.parse_args(argv[1:])
        try:
            r=repair_library(a.path.expanduser().resolve(),a.pdf_root.expanduser().resolve(),a.output.expanduser().resolve(),a.expected,a.apply_candidates,a.approve_document)
            print(json.dumps({k:v for k,v in r.items() if k!='results'},ensure_ascii=False,indent=2)); return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,StopIteration) as e:
            print(f'Error: {e}',file=sys.stderr); return 1
    if argv and argv[0]=='encoding-scan':
        from .encoding import scan
        p=argparse.ArgumentParser(prog='pale-pdf-md encoding-scan')
        p.add_argument('path',type=Path); p.add_argument('-o','--output',type=Path,required=True); p.add_argument('--expected',type=int)
        a=p.parse_args(argv[1:])
        try:
            r=scan(a.path.expanduser().resolve(),a.output.expanduser().resolve(),a.expected)
            print(json.dumps({k:v for k,v in r.items() if k!='affected_documents'},ensure_ascii=False,indent=2)); return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
            print(f'Error: {e}',file=sys.stderr); return 1
    if argv and argv[0] in ('verify','audit','scan','render','report','inspect'):
        from .library import dispatch
        return dispatch(argv)
    if argv and argv[0]=='convert': argv=argv[1:]
    parser=argparse.ArgumentParser(description=__doc__ or 'Local PDF to Markdown batch conversion')
    parser.add_argument('source',type=Path); parser.add_argument('-o','--output',type=Path)
    parser.epilog='Recommended: convert-reading (reading library), verify-reading, doctor. Advanced: convert, verify, audit, quality-audit, scan, render, report, inspect, continuous-export, publish-reading, publication-verify, illustrate, convert-reading (use COMMAND --help). Legacy positional conversion syntax remains supported.'
    parser.add_argument('--assets',choices=['text','full'],default='text')
    parser.add_argument('--min-free-gib',type=float,default=5)
    parser.add_argument('--allow-cloud-output',action='store_true')
    parser.add_argument('--quiet',action='store_true')
    parser.add_argument('--profile',choices=['prose','literal'],default='prose')
    parser.add_argument('--ocr',choices=['off','auto'],default='off'); parser.add_argument('--lang',default='chi_sim+eng')
    parser.add_argument('--dpi',type=int,default=180); parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('--strip-repeated-margins',action='store_true'); parser.add_argument('--version',action='version',version=__version__)
    args=parser.parse_args(argv)
    if not 72<=args.dpi<=300 or not 1<=args.workers<=16: parser.error('dpi 72–300; workers 1–16')
    if args.ocr=='auto' and not shutil.which('tesseract'): parser.error('install Tesseract first (brew install tesseract tesseract-lang)')
    source=args.source.expanduser().resolve(); output=(args.output or (Path.home()/'LocalLibrary'/'pale-pdf-md'/source.name)).expanduser().resolve()
    if not 0<=args.min_free_gib<=100000: parser.error('invalid disk reserve')
    if not args.allow_cloud_output and any(output.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')): parser.error('potential iCloud output; choose ~/LocalLibrary or explicitly pass --allow-cloud-output')
    if source.is_dir() and source.is_relative_to(output): parser.error('output must be disjoint from input')
    try: files=discover(source,output)
    except ValueError as e: parser.error(str(e))
    if not files: parser.error('no PDF files found')
    output.mkdir(parents=True,exist_ok=True)
    opts=Options(args.profile,args.ocr,args.lang,args.dpi,args.strip_repeated_margins,args.assets,args.min_free_gib,not args.quiet)
    jobs=[]; names=set()
    for p,rel in files:
        # Preserve original name including .pdf to prevent stem collisions.
        dest=output/rel
        key=unicodedata.normalize('NFC',str(rel)).casefold()
        if key in names: parser.error('case/Unicode output collision: '+str(rel))
        names.add(key)
        if any(x.is_symlink() for x in [dest,*dest.parents] if x!=output.parent): parser.error('output symlink refused')
        jobs.append((p,dest,opts,str(rel)))
    results=[]; start=time.monotonic()
    def completed(r):
        results.append(r); print(f'[{len(results)}/{len(jobs)}] '+json.dumps(r,ensure_ascii=False),flush=True)
    if args.workers==1:
        for j in jobs:
            completed(job(j))
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for future in as_completed([pool.submit(job,j) for j in jobs]): completed(future.result())
    summary={'results':results,'total_files':len(results),'pages':sum(r.get('pages',0) for r in results),'failed':sum(r['status']=='failed' for r in results),'review_pages':sum(r.get('review_pages',0) for r in results),'seconds':round(time.monotonic()-start,2)}
    # Keep per-run reports, never overwrite a previous report.
    report=output/f'batch-report-{time.time_ns()}.json'; dump(report,summary)
    print(f'Report: {report}',flush=True)
    return 1 if summary['failed'] else 0

if __name__=='__main__':
    raise SystemExit(main())
