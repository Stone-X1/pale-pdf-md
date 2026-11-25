import gzip
import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('compact_export', Path(__file__).parents[1]/'tools/compact_export.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)


def fixture(tmp_path):
    root=tmp_path/'old'; old=root/'中文.pdf'; old.mkdir(parents=True)
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); pdf=pdfs/'中文.pdf'; pdf.write_bytes(b'synthetic PDF bytes')
    (old/'assets').mkdir(); (old/'assets/page-000001.png').write_bytes(b'synthetic image')
    (old/'中文.md').write_text('# 中文\n\n## PDF page 000001\n\n![Source page 1](assets/page-000001.png)\n\n### Unverified OCR candidate\n\nOCR 正文\n',encoding='utf-8')
    (old/'pages.jsonl').write_text('{"page":1,"ocr_text":"OCR 正文"}\n',encoding='utf-8')
    manifest=old/'manifest.json'
    mod.write_json(manifest,{'source_name':pdf.name,'markdown':'中文.md','config':{'version':'0.1.0'},'source_sha256':mod.digest(pdf),'pages':1,'artifacts':{p.relative_to(old).as_posix():mod.digest(p) for p in old.rglob('*') if p.is_file()}})
    return manifest,root,pdfs,tmp_path/'new'


def test_export_and_skip(tmp_path):
    args=fixture(tmp_path); m,root,pdfs,out=args
    assert mod.export_one(*args)=='exported'
    d=out/'中文.pdf'; old=m.parent
    assert 'OCR 正文' in (d/'中文.md').read_text()
    assert '![Source page' not in (d/'中文.md').read_text()
    assert gzip.open(d/'pages.jsonl.gz','rb').read()==(old/'pages.jsonl').read_bytes()
    assert (d/'source-manifest.json').read_bytes()==m.read_bytes()
    assert not (d/'assets').exists()
    assert (old/'assets/page-000001.png').exists()
    assert mod.export_one(*args)=='skipped'
    (d/'中文.md').write_text('modified')
    with pytest.raises(ValueError): mod.export_one(*args)


def test_changed_original_refused(tmp_path):
    args=fixture(tmp_path); (args[2]/'中文.pdf').write_bytes(b'changed')
    with pytest.raises(ValueError): mod.export_one(*args)
    assert not args[3].exists()


def test_changed_markdown_refused(tmp_path):
    args=fixture(tmp_path); (args[0].parent/'中文.md').write_text('changed')
    with pytest.raises(ValueError): mod.export_one(*args)
    assert not args[3].exists()
