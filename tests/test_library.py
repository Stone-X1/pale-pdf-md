import gzip
import json
import shutil
import pytest
import pymupdf as fitz
from pale_pdf_md.cli import Options, convert, main
from pale_pdf_md.library import verify_library, sample_library, render_document

@pytest.fixture
def sample(tmp_path):
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); s=pdfs/'a.pdf'
    with fitz.open() as d:
        p=d.new_page(); p.insert_text((72,100),'Example native text'); p.draw_rect(fitz.Rect(10,10,60,60)); d.save(s)
    root=tmp_path/'library'; dest=root/'a.pdf'
    return pdfs,root,s,dest

def test_text_default(sample):
    pdfs,root,s,dest=sample
    assert convert(s,dest,Options())['omitted_snapshots']==1
    assert not list(dest.rglob('*.png'))
    assert 'image omitted' in (dest/'a.md').read_text()
    assert verify_library(root,pdfs,1)['verified']==1
    assert convert(s,dest,Options(progress=True))['status']=='skipped'

def test_ocr_cleanup(sample,monkeypatch):
    pdfs,root,s,dest=sample
    with fitz.open() as d:
        p=d.new_page(); p.draw_rect(fitz.Rect(10,10,60,60)); d.save(s)
    def ocr(path,lang):
        assert path.exists(); return 'OCR example'
    monkeypatch.setattr('pale_pdf_md.cli.ocr_page',ocr)
    convert(s,dest,Options(ocr='auto'))
    assert not list(dest.rglob('*.png'))
    assert json.loads(gzip.open(dest/'pages.jsonl.gz','rt').read())['ocr_text']=='OCR example'
    assert 'OCR example' in (dest/'a.md').read_text()
    assert verify_library(root,pdfs,1)['failed']==0

def test_edited(sample):
    pdfs,root,s,dest=sample; convert(s,dest,Options())
    (dest/'a.md').write_text('modified'); assert verify_library(root,pdfs,1)['failed']==1

def test_changed_pdf(sample):
    pdfs,root,s,dest=sample; convert(s,dest,Options())
    s.write_bytes(b'changed'); assert verify_library(root,pdfs,1)['failed']==1
    assert verify_library(root,None,1)['verified']==1

def test_inventory(sample):
    pdfs,root,s,dest=sample; convert(s,dest,Options()); shutil.copy(s,pdfs/'extra.pdf')
    with pytest.raises(ValueError,match='inventory mismatch'): verify_library(root,pdfs)

def test_audit_render(sample,tmp_path):
    pdfs,root,s,dest=sample; convert(s,dest,Options())
    a=tmp_path/'audit'; assert sample_library(root,pdfs,a,2,42)['sampled']==1
    assert (a/'0001.png').exists() and 'Example native text' in (a/'0001.md').read_text()
    out=tmp_path/'rendered.md'; render_document(dest,out,'literal'); assert 'Example native text' in out.read_text()
    with pytest.raises(ValueError): render_document(dest,out,'literal')

def test_disk_reserve(sample):
    pdfs,root,s,dest=sample
    with pytest.raises(RuntimeError,match='Free disk space'): convert(s,dest,Options(min_free_gib=1e9))
    assert not dest.exists()

def test_cloud_guard(sample,tmp_path,monkeypatch):
    pdfs,root,s,dest=sample; monkeypatch.setenv('HOME',str(tmp_path))
    with pytest.raises(SystemExit): main([str(pdfs),'-o',str(tmp_path/'Documents'/'out')])
