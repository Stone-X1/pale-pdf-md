import json
import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Line, Options, convert, digest, dump
from pale_pdf_md.glyph_recovery import export_library, raw_evidence
from pale_pdf_md.glyph_atlas import atlas, occurrences, unknown_char
from test_glyph_recovery import evidence


def test_unknown_char_and_real_crop(tmp_path):
    assert unknown_char('z') and unknown_char('ɋ')
    assert not unknown_char('θ') and not unknown_char(' ',True) and not unknown_char('\x1c')
    with fitz.open() as d:
        p=d.new_page(); p.insert_text((72,100),'z')
        o=list(occurrences(p,'Helvetica'))
        assert len(o)==1 and o[0][0]=='U+007A'
        from pale_pdf_md.glyph_atlas import crop
        crop(p,o[0][1]['bbox'],1.5,400,tmp_path/'crop.png')
        assert fitz.Pixmap(str(tmp_path/'crop.png')).width>10


def test_atlas_reproduces_unresolved_and_keeps_sources(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(4): d.new_page().insert_text((72,100),'z')
        d.save(pdf)
    root=tmp_path/'baseline'; doc=root/'a.pdf'
    def fake(page):
        lines=evidence(font='Helvetica')
        if page.number in (1,2): lines[0]['text']+='zz'
        if page.number==3: lines=lines[:1]; lines[0]['text']+='\x15'
        return lines
    def old(page):
        return [Line(l['text'].strip(),0,i*20,300,i*20+10,10,i) for i,l in enumerate(fake(page)) if l['text'].strip()]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',old)
    convert(pdf,doc,Options())
    probe=tmp_path/'probe';probe.mkdir();resource=[12,'ttf','Type0','ABC+Helvetica','TT3','Identity-H',0]
    dump(probe/'report.json',{'schema':'pale-glyph-probe-1','samples':[{'source':'a.pdf','page':1,'data':'0001.json'}]})
    dump(probe/'0001.json',{'source':'a.pdf','page':1,'fonts':[resource],'rawdict_lines':[{'spans':[{'font':'Helvetica'}]}]})
    monkeypatch.setattr(fitz.Page,'get_fonts',lambda self,full=True:[tuple(resource)])
    monkeypatch.setattr('pale_pdf_md.glyph_recovery.raw_evidence',fake)
    monkeypatch.setattr('pale_pdf_md.glyph_atlas.raw_evidence',fake)
    new=tmp_path/'new'; r=export_library(root,pdfs,probe,new,1,True)
    assert r['recovered']==1 and r['unresolved_suspect']==3
    before={p.relative_to(new):digest(p) for p in new.rglob('*') if p.is_file()}
    out=tmp_path/'atlas'; a=atlas(new,pdfs,probe,out)
    assert a['reason_counts']=={'unknown':2,'short_page':1}
    g=a['groups'][0]; assert g['codepoint']=='U+007A' and g['affected_pages']==2
    assert [s['page'] for s in g['samples']]==[2,3]
    assert all((out/s['image']).is_file() and (out/s['context']).is_file() for s in g['samples'])
    assert len(a['other_samples'])==1 and (out/'INDEX.html').is_file()
    assert before=={p.relative_to(new):digest(p) for p in new.rglob('*') if p.is_file()}
    with pytest.raises(ValueError,match='Output must be new'): atlas(new,pdfs,probe,out)
    report=new/'glyph-recovery-report.json'; x=json.loads(report.read_text());x['results'][0]['reasons']['unknown:U+007A']=99;dump(report,x)
    with pytest.raises(ValueError,match='Unresolved reason counts differ'): atlas(new,pdfs,probe,tmp_path/'bad')
    assert not (tmp_path/'bad').exists()
