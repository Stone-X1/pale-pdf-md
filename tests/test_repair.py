import gzip
import json
import hashlib
from pathlib import Path
import shutil

import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Line, Options, convert, digest, dump, issues
from pale_pdf_md.encoding import SHIFT,PUNCT,CONTROL
from pale_pdf_md.library import verify_library, render_document
from pale_pdf_md.repair import repair_library, review_candidates, sections

TEXT=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。', '在这个例子中，我们需要确认公司的数据是否可靠。', '研究人员认为，原始材料的内容和数字2014年都应当保留。']


def encode(text):
    reverse={v:k for k,v in (PUNCT|CONTROL).items()}
    return ''.join(reverse.get(c, chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else c) for c in text)


@pytest.fixture
def library(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        p=d.new_page()
        for i,t in enumerate(TEXT): p.insert_text((72,100+i*22),t,fontname='china-s',fontsize=10)
        p=d.new_page(); p.insert_text((72,100),'Unchanged page 2.'); d.save(pdf)
    from pale_pdf_md.cli import page_lines
    def corrupted(page):
        if page.number==0: return [Line(encode(t),72,90+i*22,500,100+i*22,10,i) for i,t in enumerate(TEXT)]
        return page_lines(page)
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',corrupted)
    root=tmp_path/'original'; doc=root/'a.pdf'; convert(pdf,doc,Options())
    return root,pdfs,doc


def test_detector():
    lines=[Line(encode(t),0,0,100,10,10,i) for i,t in enumerate(TEXT)]
    assert 'shift_encoding_candidate' in issues(lines,0,0,500)
    assert 'suspect_encoding' in issues([Line('abc\x14',0,0,100,10,10,0)],0,0,500)
    assert 'suspect_encoding' not in issues([Line('正常中文，2014年。',0,0,100,10,10,0)],0,0,500)


@pytest.mark.parametrize('compact',[False,True])
def test_repair_and_verify(library,tmp_path,compact):
    root,pdfs,doc=library
    if compact:
        # Simulate a prior compact export: preserve source manifest and raw hash.
        m=json.loads((doc/'manifest.json').read_text()); m['config']['version']='0.1.0'
        with gzip.open(doc/'pages.jsonl.gz','rb') as f: m['artifacts']['pages.jsonl']=hashlib.file_digest(f,'sha256').hexdigest()
        dump(doc/'source-manifest.json',m); (doc/'manifest.json').unlink()
        dump(doc/'export-manifest.json',{'format':'pale-text-export-1','source_relative_path':'a.pdf','source_pdf_sha256':m['source_sha256'],'source_manifest_sha256':digest(doc/'source-manifest.json'),'pages':2,'artifacts':{p.name:digest(p) for p in doc.iterdir()}})
    before={p.name:digest(p) for p in doc.iterdir()}; old=dict(sections(doc/'a.md'))
    out=tmp_path/'repaired'; r=repair_library(root,pdfs,out,1,apply=True)
    new=out/'a.pdf'; changed=dict(sections(new/'a.md'))
    assert r['applied']==1 and r['pages']==2
    assert TEXT[0] in changed[1] and encode(TEXT[0]) not in changed[1]
    assert changed[2]==old[2] and changed[0]==old[0]
    assert before=={p.name:digest(p) for p in doc.iterdir()}
    assert digest(doc/'pages.jsonl.gz')==digest(new/'pages.jsonl.gz')
    assert verify_library(out,pdfs,1)['verified']==1
    rendered=tmp_path/'rendered.md'; render_document(new,rendered,'prose'); assert TEXT[0] in rendered.read_text()
    with pytest.raises(ValueError,match='new directory'): repair_library(root,pdfs,out,1,apply=True)
    # Even rehashing tampered output cannot make a modified repaired section valid.
    p=new/'a.md'; p.write_text(p.read_text().replace(TEXT[0],'tampered'))
    m=json.loads((new/'manifest.json').read_text()); m['artifacts']['a.md']=digest(p); dump(new/'manifest.json',m)
    assert verify_library(out,pdfs,1)['failed']==1


def test_review_and_explicit_consent(library,tmp_path):
    root,pdfs,doc=library; out=tmp_path/'review'
    r=review_candidates(root,pdfs,out,10,42)
    assert r['candidates']==r['sampled']==1
    assert (out/'0001.png').is_file() and TEXT[0] in (out/'0001.md').read_text()
    with pytest.raises(ValueError,match='Explicitly select'): repair_library(root,pdfs,tmp_path/'output',1)
    with pytest.raises(ValueError,match='Unknown approved'): repair_library(root,pdfs,tmp_path/'output',1,approved=['unknown.pdf'])
    assert repair_library(root,pdfs,tmp_path/'approved',1,approved=['a.pdf'])['applied']==1


def test_missing_source_refuses(library,tmp_path):
    root,pdfs,doc=library; (pdfs/'a.pdf').write_bytes(b'changed')
    out=tmp_path/'output'
    with pytest.raises(ValueError,match='Missing or changed'): repair_library(root,pdfs,out,1,apply=True)
    assert not out.exists()
