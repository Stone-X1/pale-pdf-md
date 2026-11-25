#!/usr/bin/env python3
"""Non-destructive text-first export of pale-pdf-md v0.1.0 results."""
import argparse
import gzip
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

IMAGE = re.compile(r'^!\[Source page (\d+)\]\(assets/page-(\d{6,})\.png\)\n$')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def check_file(path, expected):
    if not path.is_file() or path.is_symlink() or digest(path) != expected:
        raise ValueError(f'Missing or changed file: {path}')


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def export_one(manifest, root, pdf_root, out):
    old = manifest.parent
    rel = old.relative_to(root)
    dest = out / rel
    m = json.loads(manifest.read_text(encoding='utf-8'))
    if m['config']['version'] != '0.1.0' or m['source_name'] != rel.name:
        raise ValueError(f'Unexpected source schema: {manifest}')
    name = m['markdown']
    if Path(name).name != name or not name.endswith('.md'):
        raise ValueError('Invalid Markdown filename')
    pdf = pdf_root / rel
    check_file(pdf, m['source_sha256'])
    files = m['artifacts']
    for n in (name, 'pages.jsonl'):
        check_file(old / n, files[n])
    images = set(files) - {name, 'pages.jsonl'}
    if any(not re.fullmatch(r'assets/page-\d{6,}\.png', n) for n in images):
        raise ValueError('Unknown artifact type; refusing to export')
    if dest.exists():
        previous = json.loads((dest/'export-manifest.json').read_text())
        if previous['source_manifest_sha256'] != digest(manifest):
            raise ValueError(f'Existing export differs: {dest}')
        for n,h in previous['artifacts'].items():
            if Path(n).name != n: raise ValueError('Invalid export artifact path')
            check_file(dest/n,h)
        return 'skipped'
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.compact-', dir=dest.parent) as tmp:
        stage = Path(tmp)/'document'; stage.mkdir()
        seen = set()
        with (old/name).open(encoding='utf-8', newline='') as src, (stage/name).open('w', encoding='utf-8', newline='') as dst:
            for line in src:
                hit = IMAGE.fullmatch(line)
                if hit and int(hit[1]) == int(hit[2]):
                    asset = f'assets/page-{hit[2]}.png'
                    if asset not in images or asset in seen: raise ValueError('Unexpected image reference')
                    seen.add(asset)
                    dst.write(f'<!-- Source page {hit[1]} image omitted in text-first export; see original PDF. -->\n')
                elif line == '<!-- Converted source; physical PDF pages are 1-based. See manifest.json and pages.jsonl. -->\n':
                    dst.write('<!-- Text-first export; physical PDF pages are 1-based. See source-manifest.json and pages.jsonl.gz. -->\n')
                else:
                    dst.write(line)
        if seen != images: raise ValueError('Image references do not match source manifest')
        with (old/'pages.jsonl').open('rb') as src, gzip.open(stage/'pages.jsonl.gz','wb',compresslevel=6) as dst:
            shutil.copyfileobj(src,dst)
        with gzip.open(stage/'pages.jsonl.gz','rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest() != files['pages.jsonl']:
                raise ValueError('Compressed records differ')
        shutil.copyfile(manifest,stage/'source-manifest.json')
        write_json(stage/'export-manifest.json', {'format':'pale-text-export-1', 'source_relative_path':rel.as_posix(), 'source_pdf_sha256':m['source_sha256'], 'source_manifest_sha256':digest(manifest), 'pages':m['pages'], 'omitted_snapshots':len(seen), 'policy':'All generated page screenshots omitted; original PDF remains required for visuals.', 'artifacts':{p.name:digest(p) for p in stage.iterdir()}})
        if dest.exists(): raise ValueError('Destination appeared during export')
        stage.rename(dest)
    return 'exported'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('old_library', type=Path); p.add_argument('pdf_library', type=Path); p.add_argument('new_library',type=Path)
    p.add_argument('--expected',type=int,required=True)
    args=p.parse_args()
    root,pdfs,out=(v.expanduser().resolve() for v in (args.old_library,args.pdf_library,args.new_library))
    if not root.is_dir() or not pdfs.is_dir(): p.error('Both source directories must exist')
    if any(out == v or out.is_relative_to(v) or v.is_relative_to(out) for v in (root,pdfs)): p.error('Output must be disjoint from both inputs')
    manifests=sorted(root.rglob('manifest.json'))
    if len(manifests)!=args.expected or any(root.rglob('.pale-stage-*')): p.error('Unexpected manifest count or unfinished staging directories')
    results=[]
    for i,m in enumerate(manifests,1):
        status=export_one(m,root,pdfs,out)
        print(f'[{i}/{len(manifests)}] {status}: {m.parent.name}',flush=True)
        results.append({'document':m.parent.relative_to(root).as_posix(),'status':status})
    write_json(out/'compact-report.json',{'expected':args.expected,'results':results,'policy':'Text-first; no screenshots copied; original inputs unchanged.'})
    print('Export complete. Original files have NOT been deleted.')


if __name__=='__main__':
    main()
