import gzip
import json

import pymupdf as fitz
import pytest

from pale_pdf_md.cli import Options, convert, digest, dump
from pale_pdf_md.remaining_quality import run, recognize_page, unusual


def test_uniform_and_text_render():
    with fitz.open() as d:
        p=d.new_page(width=200,height=200)
        assert recognize_page(p,150)==(None,'uniform_render')
        p.insert_text((10,50),'Visible')
        png,reason=recognize_page(p,150)
        assert png.startswith(b'\x89PNG') and reason is None
        d.new_page(width=12000,height=12000)
        assert recognize_page(d[1],250)==(None,'render_too_large')


def test_unusual():
    assert all(unusual(c) for c in '\ue003\uf0b7\x14\x85\ufffd')
    assert not any(unusual(c) for c in '中文 θ A\t\n')


def test_remaining_quality_scope_and_candidates(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();root=tmp_path/'root'
    for name in ('target.pdf','other.pdf'):
        path=pdfs/name
        with fitz.open() as d:
            for i in range(6):
                p=d.new_page(width=300,height=200)
                if i!=0:p.insert_text((20,60),'Visible text')
            d.save(path)
        dest=root/name;convert(path,dest,Options())
        if name=='other.pdf':
            raw=dest/'pages.jsonl.gz'
            with gzip.open(raw,'rt') as f:rows=[json.loads(x) for x in f]
            rows[1]['lines']=[];rows[1]['ocr_text']='already recognized'
            rows[2]['flags']=['ocr_empty'];rows[2]['lines']=[]
            for j in (3,4):rows[j]['lines'][0]['text']+='\ue003'
            rows[5]['lines'][0]['text']+='\x14'
            with gzip.open(raw,'wt') as f:
                for row in rows:f.write(json.dumps(row)+'\n')
            m=json.loads((dest/'manifest.json').read_text());m['artifacts'][raw.name]=digest(raw);dump(dest/'manifest.json',m)
    dump(root/'fusion-report.json',{'method':'residual-fusion-v1','pages':12,'documents':2})
    dump(root/'identity-parent-report.json',{'results':[{'source':'target.pdf','targeted':True},{'source':'other.pdf','targeted':False}]})
    monkeypatch.setattr('pale_pdf_md.remaining_quality.engine_info',lambda lang:('fake','test'))
    monkeypatch.setattr('pale_pdf_md.remaining_quality.recognize',lambda *a:{'status':'candidate','text':'new candidate'})
    def glyphs(page):
        if page.number in (3,4):
            for _ in range(2):yield ('Test',((1,'ttf','Type0','Test','F1','Identity-H',0),),'U+E003'),(20,49,30,61),(20,49,100,61)
    monkeypatch.setattr('pale_pdf_md.remaining_quality.glyphs',glyphs)
    before={p:digest(p) for base in (root,pdfs) for p in base.rglob('*') if p.is_file()}
    out=tmp_path/'out';r=run(root,pdfs,out,2,sample_limit=2)
    assert r['excluded_target_documents']==1 and r['pages']==12
    assert r['no_native_existing_ocr']==1 and r['ocr_requested']==2
    assert r['ocr_status']=={'uniform_render':1,'candidate':1}
    assert r['glyph_pages_requested']==3 and len(r['glyph_groups'])==1
    g=r['glyph_groups'][0];assert g['affected_pages']==2 and g['occurrences']==4 and len(g['samples'])==2
    assert len(r['glyph_pages_without_raw_match'])==1
    assert all((out/s['image']).is_file() and (out/s['context']).is_file() for s in g['samples'])
    assert len((out/'glyph-pages.jsonl').read_text().splitlines())==3
    assert all(json.loads(l)['source']=='other.pdf' for l in (out/'ocr-candidates.jsonl').read_text().splitlines())
    assert before=={p:digest(p) for p in before}
    with pytest.raises(ValueError,match='Output must be new'):run(root,pdfs,out,2)
