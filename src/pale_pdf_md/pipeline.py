"""One-command standard pipeline; reviewed source-specific repairs stay opt-in."""
from __future__ import annotations
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile

from .cli import main, digest, dump, discover, check_space
from .release import ocr_status, verify_reading_library
from .library import documents, metadata, verify_one, require, safe_path
from .reading import METHOD
from .continuous import export as continuous
from .publication import export as publish
from .illustrated import export as illustrate


def prepare_reading(evidence,pdfs,reading,wanted):
    docs=documents(evidence); names={d.relative_to(evidence).as_posix() for d in docs}
    require(names==wanted,'Evidence inventory differs from requested PDFs')
    reading.mkdir(); log=reading/'changes.jsonl';log.touch(); results=[]
    for doc in docs:
        m,_,artifacts,_,rel=metadata(evidence,doc)
        require(not any(n.startswith('assets/') for n in artifacts),'Text-first evidence required')
        verify_one(evidence,doc,pdfs)
        note='Notes/'+(Path(rel).parent/m['markdown']).as_posix(); dst=safe_path(reading,note)
        require(not dst.exists(),'Duplicate note name');dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(doc/m['markdown'],dst)
        results.append({'source':rel,'source_sha256':m['source_sha256'],'note':note,'sha256':digest(dst),'pages':m['pages']})
    dump(reading/'reading-report.json',{'schema':METHOD,'documents':len(results),'pages':sum(r['pages'] for r in results),'changes_sha256':digest(log),'results':results})


def run(source,out,evidence,expected=None,workers=2,ocr='off',lang='chi_sim+eng',max_chars=120000,visuals=False,dpi=160,max_gib=4,min_free_gib=5,allow_cloud=False):
    require(1<=workers<=16 and max_chars>=1000 and ocr in ('off','auto'), 'Invalid reading settings (workers 1–16, max-chars >=1000)')
    require(math.isfinite(min_free_gib) and 0<=min_free_gib<=100000, 'Invalid disk reserve')
    require(not visuals or (72<=dpi<=300 and 0<max_gib<=1000), 'Invalid visual settings')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(not out.is_relative_to(evidence) and not evidence.is_relative_to(out),'Evidence and publication must be separate')
    if source.is_dir():
        require(all(not p.is_relative_to(source) and not source.is_relative_to(p) for p in (out,evidence)),'Outputs must be separate from PDFs')
    else: require(all(p!=source and not source.is_relative_to(p) for p in (out,evidence)),'Outputs must be separate from PDF')
    if not allow_cloud:
        require(not any(p.is_relative_to(q.resolve()) for p in (out,evidence) for q in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Potential cloud output; choose ~/LocalLibrary or --allow-cloud-output')
    wanted={rel.as_posix() for _,rel in discover(source,evidence)};require(bool(wanted),'No PDFs found')
    require(expected is None or len(wanted)==expected,'Document count differs')
    pdfs=source if source.is_dir() else source.parent
    out.parent.mkdir(parents=True,exist_ok=True)
    check_space(out.parent,min_free_gib)
    if not evidence.exists():
        if ocr=='auto':
            status=ocr_status(lang)
            require(status['ready'], status['message'])
        print('Stage 1/4: PDF extraction',flush=True)
        args=['convert',str(source),'-o',str(evidence),'--assets','text','--workers',str(workers),'--ocr',ocr,'--lang',lang,'--min-free-gib',str(min_free_gib)]
        if allow_cloud:args.append('--allow-cloud-output')
        require(main(args)==0,'Extraction failed; evidence retained for diagnosis. Resume using convert before retrying.')
    else: print('Using existing evidence; OCR and extraction are not repeated.',flush=True)
    with tempfile.TemporaryDirectory(prefix='.reading-pipeline-',dir=out.parent) as tmp:
        temp=Path(tmp);reading=temp/'reading'; cont=temp/'continuous'; pub=temp/'published' if visuals else out
        if source.is_file():
            pdfs=temp/'pdfs';pdfs.mkdir()
            try: os.link(source,pdfs/source.name)
            except OSError: shutil.copyfile(source,pdfs/source.name)
        print('Stage 2/4: Continuous reading',flush=True)
        prepare_reading(evidence,pdfs,reading,wanted)
        continuous(reading,pdfs,cont,len(wanted))
        check_space(temp,min_free_gib)
        print('Stage 3/4: Reading publication',flush=True)
        result=publish(cont,pub,len(wanted),max_chars)
        if visuals:
            print('Stage 4/4: Visual supplements',flush=True)
            result=illustrate(pub,pdfs,out,len(wanted),dpi,max_gib,min_free_gib)
        else: print('Stage 4/4: Visual supplements skipped',flush=True)
        verify_reading_library(out)
    return {**result,'evidence':str(evidence),'output':str(out),'source_specific_repairs':'Only previously reviewed repairs in input evidence are retained; no new mapping approvals inferred.'}


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md convert-reading');p.add_argument('source',type=Path);p.add_argument('-o','--output',type=Path,required=True);p.add_argument('--evidence',type=Path);p.add_argument('--expected',type=int);p.add_argument('--workers',type=int,default=2);p.add_argument('--ocr',choices=['off','auto'],default='off');p.add_argument('--lang',default='chi_sim+eng');p.add_argument('--max-chars',type=int,default=120000);p.add_argument('--visuals',action='store_true');p.add_argument('--dpi',type=int,default=160);p.add_argument('--max-gib',type=float,default=4);p.add_argument('--min-free-gib',type=float,default=5);p.add_argument('--allow-cloud-output',action='store_true')
    a=p.parse_args(argv);out=a.output.expanduser().resolve();evidence=(a.evidence or out.with_name(out.name+'-evidence')).expanduser().resolve()
    try:
        r=run(a.source.expanduser().resolve(),out,evidence,a.expected,a.workers,a.ocr,a.lang,a.max_chars,a.visuals,a.dpi,a.max_gib,a.min_free_gib,a.allow_cloud_output);print(json.dumps(r,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,RuntimeError,TypeError) as e:print(f'Error: {e}',file=sys.stderr);return 1
