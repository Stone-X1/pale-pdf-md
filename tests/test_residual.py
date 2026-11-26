import json
from pathlib import Path

import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Line, Options, convert, dump, digest
from pale_pdf_md.glyph_recovery import export_library
from pale_pdf_md.residual import plan, run, recognize
from test_glyph_recovery import evidence
from test_font_identity import proof_for


@pytest.fixture
def library(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(4): d.new_page().insert_text((72,100),'Test 2019',fontsize=16)
        d.save(pdf)
    root=tmp_path/'base';doc=root/'a.pdf'
    def raw(page):
        if page.number<3:return evidence(font='Synthetic')
        lines=evidence(['2019','这是测试。','1234'],font='Synthetic')
        lines[0]['text']+='\u018c'
        return lines
    def old(page):return [Line(l['text'].strip(),0,i*20,300,i*20+10,10,i) for i,l in enumerate(raw(page)) if l['text'].strip()]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',old);convert(pdf,doc,Options())
    resource=[12,'ttf','Type0','ABC+Synthetic','TT3','Identity-H',0];spec={'resource':resource,'name':'Synthetic'}
    monkeypatch.setattr(fitz.Page,'get_fonts',lambda self,full=True:[tuple(resource)])
    monkeypatch.setattr('pale_pdf_md.glyph_recovery.raw_evidence',raw)
    monkeypatch.setattr('pale_pdf_md.residual.raw_evidence',raw)
    def collect(page):
        p=proof_for(raw(page));return p['raw'],p['trace']
    monkeypatch.setattr('pale_pdf_md.glyph_probe.collect',collect)
    info={'status':'no_unicode_cmap','font_sha256':'a'*64,'xref':12,'basefont':resource[3],'pdf_to_unicode':['null','null'],'pdf_encoding':['name','/Identity-H']}
    monkeypatch.setattr('pale_pdf_md.font_audit.font_index',lambda *a: ({},info))
    probe=tmp_path/'probe';probe.mkdir();dump(probe/'report.json',{'schema':'pale-glyph-probe-1','samples':[{'source':'a.pdf','page':1,'data':'0001.json'}]})
    dump(probe/'0001.json',{'source':'a.pdf','page':1,'fonts':[resource],'rawdict_lines':[{'spans':[{'font':'Synthetic'}]}]})
    atlas=tmp_path/'atlas';atlas.mkdir();dump(atlas/'report.json',{'schema':'pale-glyph-atlas-1','groups':[]})
    audit=tmp_path/'audit';audit.mkdir();dump(audit/'report.json',{'schema':'pale-font-map-audit-1','results':[{'source':'a.pdf','font':info,'anchor_pages':[1,2,3]}]})
    out=tmp_path/'identity';r=export_library(root,pdfs,probe,out,1,True,atlas,audit)
    assert r['recovered']==3 and r['unresolved_suspect']==1
    return out,pdfs


def test_residual_inventory(library,tmp_path,monkeypatch):
    root,pdfs=library;out=tmp_path/'inventory'
    monkeypatch.setattr('pale_pdf_md.residual.engine_info',lambda *a:pytest.fail('Must not call OCR engine'))
    report=run(root,pdfs,out,1,inventory_only=True)
    assert report['pages']==4 and report['recovered']==3 and report['residual']==1
    assert json.loads((out/'candidates.jsonl').read_text())['page']==4
    assert not list(out.glob('*.png'))


def test_ocr_candidate_non_destructive(library,tmp_path,monkeypatch):
    root,pdfs=library;out=tmp_path/'review'
    before={str(p):digest(p) for base in (root,pdfs) for p in base.rglob('*') if p.is_file()}
    monkeypatch.setattr('pale_pdf_md.residual.engine_info',lambda *a:('fake','test engine'))
    def ocr(exe,png,lang):
        assert png.startswith(b'\x89PNG')
        return {'status':'candidate','text':'Test 2019'}
    monkeypatch.setattr('pale_pdf_md.residual.recognize',ocr)
    report=run(root,pdfs,out,1,workers=2,sample_limit=1)
    assert report['ocr_status']=={'candidate':1}
    r=json.loads((out/'candidates.jsonl').read_text());assert r['page']==4 and r['text']=='Test 2019'
    assert '⟦U+018C⟧' in r['partial_glyph_text']
    assert len(list(out.glob('*.png')))==1
    assert (out/'0001.ocr.txt').read_text()=='Test 2019'
    assert before=={str(p):digest(p) for base in (root,pdfs) for p in base.rglob('*') if p.is_file()}
    with pytest.raises(ValueError,match='Output must be new'):run(root,pdfs,out,1)


def test_wrong_residual_count_rejected(library):
    root,pdfs=library;p=root/'glyph-recovery-report.json';r=json.loads(p.read_text());r['results'][0]['unresolved_suspect']=0;dump(p,r)
    with pytest.raises(ValueError,match='Residual inventory'):plan(root,1)


def test_ocr_failures(monkeypatch):
    import subprocess
    def fail(*a,**kw):raise subprocess.TimeoutExpired('test',1)
    monkeypatch.setattr('pale_pdf_md.residual.subprocess.run',fail)
    assert recognize('fake',b'', 'eng')['status']=='failed'
    monkeypatch.setattr('pale_pdf_md.residual.subprocess.run',lambda *a,**kw:subprocess.CompletedProcess(a,0,b'\n',b''))
    assert recognize('fake',b'','eng')['status']=='empty'
