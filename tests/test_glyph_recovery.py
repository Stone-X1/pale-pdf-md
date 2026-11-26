import json
import gzip
import hashlib
import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Line, Options, convert, digest, dump
from pale_pdf_md.encoding import SHIFT
from pale_pdf_md.glyph_recovery import MAP, decode_evidence, export_library
from pale_pdf_md.library import verify_library
from pale_pdf_md.repair import sections

TEXT=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。','在这个例子中，我们需要确认公司的数据是否可靠！','研究人员认为，原始材料的内容和数字应该保留：2019','===============']

def evidence(texts=TEXT,font='Synthetic'):
    rev={v:k for k,v in MAP.items()}
    def enc(s):
        return ''.join(rev[c] if c in rev else chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else chr(ord(c)-29) for c in s)
    return [{'text':enc(t),'synthetic':[],'unknown_space':[],'dir':[1,0],'fonts':[font],'bbox':[0,i*20,300,i*20+10],'size':10} for i,t in enumerate(texts)]


def test_preserve_end_control_and_explicit_equals():
    lines=evidence()
    assert lines[2]['text'].endswith('\x1c') and lines[3]['text']==' '*15
    assert decode_evidence(lines,'Synthetic')==(TEXT,None)
    lines[3]['synthetic']=[0]
    assert decode_evidence(lines,'Synthetic')[0][-1]==' '+'='*14

@pytest.mark.parametrize('fault', ['unknown','mixed','ambiguous','normal'])
def test_refuse_uncertain_pages(fault):
    lines=evidence()
    if fault=='unknown': lines[0]['text']+='\U0001f600'
    if fault=='mixed': lines[0]['fonts']=['Other','Synthetic']
    if fault=='ambiguous': lines[3]['unknown_space']=[0]
    if fault=='normal':
        for l,t in zip(lines,TEXT):l['text']=t
    assert decode_evidence(lines,'Synthetic')[0] is None

@pytest.mark.parametrize('compact',[False,True])
def test_source_export_and_verify(tmp_path,monkeypatch,compact):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(2): d.new_page().insert_text((72,100),'Synthetic test')
        d.save(pdf)
    root=tmp_path/'baseline';doc=root/'a.pdf'
    from pale_pdf_md.cli import page_lines
    def old(page):
        if page.number==0:return [Line(l['text'].strip(),0,i*20,300,i*20+10,10,i) for i,l in enumerate(evidence()) if l['text'].strip()]
        return page_lines(page)
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',old)
    convert(pdf,doc,Options())
    if compact:
        m=json.loads((doc/'manifest.json').read_text());m['config']['version']='0.1.0'
        with gzip.open(doc/'pages.jsonl.gz','rb') as f:m['artifacts']['pages.jsonl']=hashlib.file_digest(f,'sha256').hexdigest()
        dump(doc/'source-manifest.json',m);(doc/'manifest.json').unlink()
        dump(doc/'export-manifest.json',{'format':'pale-text-export-1','source_relative_path':'a.pdf','source_pdf_sha256':m['source_sha256'],'source_manifest_sha256':digest(doc/'source-manifest.json'),'pages':2,'artifacts':{p.name:digest(p) for p in doc.iterdir()}})
    probe=tmp_path/'probe';probe.mkdir();dump(probe/'report.json',{'schema':'pale-glyph-probe-1','samples':[{'source':'a.pdf','page':1,'data':'0001.json'}]})
    resource=[12,'ttf','Type0','ABC+Synthetic','TT3','Identity-H',0]
    dump(probe/'0001.json',{'source':'a.pdf','page':1,'fonts':[resource],'rawdict_lines':[{'spans':[{'font':'Synthetic'}]}]})
    monkeypatch.setattr(fitz.Page,'get_fonts',lambda self,full=True:[tuple(resource)])
    monkeypatch.setattr('pale_pdf_md.glyph_recovery.raw_evidence',lambda p:evidence() if p.number==0 else [])
    before={p.name:digest(p) for p in doc.iterdir()}; orig=dict(sections(doc/'a.md'))
    out=tmp_path/'new'; r=export_library(root,pdfs,probe,out,1,True)
    assert r['recovered']==1 and r['pages']==2
    new=out/'a.pdf'; changed=dict(sections(new/'a.md'))
    assert '2019' in changed[1] and '='*15 in changed[1] and changed[2]==orig[2]
    assert before=={p.name:digest(p) for p in doc.iterdir()}
    assert verify_library(out,pdfs,1)['verified']==1
    assert digest(doc/'pages.jsonl.gz')==digest(new/'pages.jsonl.gz')
    p=new/'a.md';p.write_text(p.read_text().replace('2019','2018'))
    m=json.loads((new/'manifest.json').read_text());m['artifacts']['a.md']=digest(p);dump(new/'manifest.json',m)
    assert verify_library(out,pdfs,1)['failed']==1
