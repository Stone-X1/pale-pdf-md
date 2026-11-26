from io import BytesIO
from pathlib import Path
import json

import pymupdf as fitz
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from pale_pdf_md.font_audit import cmap_index, font_index, compare, preview, audit
from pale_pdf_md.glyph_probe import collect
from pale_pdf_md.glyph_recovery import export_library
from pale_pdf_md.cli import Line, Options, convert, dump, digest
from test_glyph_recovery import evidence


def font_blob():
    b=FontBuilder(1000,isTTF=True); names=['.notdef','A','B','Z'];b.setupGlyphOrder(names)
    b.setupCharacterMap({65:'A',66:'B',90:'Z',0xff21:'A'})
    glyphs={}
    for name in names:
        p=TTGlyphPen(None);p.moveTo((100,0));p.lineTo((400,0));p.lineTo((250,600));p.closePath();glyphs[name]=p.glyph()
    b.setupGlyf(glyphs);b.setupHorizontalMetrics({n:(500,100) for n in names});b.setupHorizontalHeader(ascent=800,descent=-200)
    b.setupNameTable({'familyName':'PaleSynthetic','styleName':'Regular','uniqueFontIdentifier':'PaleSynthetic','fullName':'PaleSynthetic','psName':'PaleSynthetic'})
    b.setupOS2(sTypoAscender=800,sTypoDescender=-200,usWinAscent=800,usWinDescent=200);b.setupPost();b.setupMaxp()
    f=BytesIO();b.save(f);return f.getvalue()


def test_reverse_cmap_and_missing_table():
    blob=font_blob(); idx,details=cmap_index(blob)
    assert idx=={1:{65,0xff21},2:{66},3:{90}}
    assert details['mapped_glyphs']==3
    with TTFont(BytesIO(blob)) as f:
        del f['cmap']; out=BytesIO();f.save(out)
    assert cmap_index(out.getvalue())[0]=={}


def test_actual_embedded_font_and_trace():
    with fitz.open() as pdf:
        page=pdf.new_page(); page.insert_font(fontname='pale',fontbuffer=font_blob());page.insert_text((72,100),'ABZ',fontname='pale')
        resource=list(page.get_fonts(full=True)[0]);idx,info=font_index(pdf,{'resource':resource,'name':'PaleSynthetic'})
        assert info['status']=='ok' and idx[2]=={66}
        raw,trace=collect(page);name=raw[0]['spans'][0]['font']
        c,_=compare(raw,trace,name,{'Ａ':'A','A':'A','B':'B','Z':'Z'},idx)
        assert c['known_cmap_exact']==3 and c['known_cmap_exact_with_aliases']==1 and not c['unaligned']


def test_ambiguous_trace_and_candidate_marked():
    raw=[{'spans':[{'font':'F','chars':[['z',False,[1,2],[]],['z',False,[2,2],[]],[' ',True,[3,2],[]]]}]}]
    trace=[{'font':'F','chars':[[65533,122,[1,2],[]],[65533,122,[2,2],[]],[65533,123,[2,2],[]]]}]
    c,p=compare(raw,trace,'F',{}, {122:{90}})
    assert c['unknown_cmap_unique']==1 and c['unaligned']==1 and p=={122:{90}}
    assert '⟦cmap candidate U+005A: Z⟧' in preview(raw,trace,'F',{}, {122:{90}})
    assert '⟦unaligned' in preview(raw,trace,'F',{}, {122:{90}})


def test_residual_audit_end_to_end(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(3):d.new_page().insert_text((72,100),'z')
        d.save(pdf)
    root=tmp_path/'base';doc=root/'a.pdf'
    def fake(page):
        lines=evidence(font='Helvetica')
        if page.number==1: lines[0]['text']+='z'
        if page.number==2: lines=lines[:1];lines[0]['text']+='\x15'
        return lines
    def old(page):return [Line(l['text'].strip(),0,i*20,300,i*20+10,10,i) for i,l in enumerate(fake(page)) if l['text'].strip()]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',old);convert(pdf,doc,Options())
    probe=tmp_path/'probe';probe.mkdir();resource=[12,'ttf','Type0','ABC+Helvetica','TT3','Identity-H',0]
    spec={'resource':resource,'name':'Helvetica'}
    dump(probe/'report.json',{'schema':'pale-glyph-probe-1','samples':[{'source':'a.pdf','page':1,'data':'0001.json'}]})
    dump(probe/'0001.json',{'source':'a.pdf','page':1,'fonts':[resource],'rawdict_lines':[{'spans':[{'font':'Helvetica'}]}]})
    atlas=tmp_path/'atlas';atlas.mkdir();dump(atlas/'report.json',{'schema':'pale-glyph-atlas-1','groups':[]})
    monkeypatch.setattr(fitz.Page,'get_fonts',lambda self,full=True:[tuple(resource)])
    monkeypatch.setattr('pale_pdf_md.glyph_recovery.raw_evidence',fake);monkeypatch.setattr('pale_pdf_md.font_audit.raw_evidence',fake)
    new=tmp_path/'new';r=export_library(root,pdfs,probe,new,1,True,atlas)
    assert r['recovered']==1 and r['unresolved_suspect']==2
    monkeypatch.setattr('pale_pdf_md.font_audit.font_index',lambda pdf,spec: ({},{'status':'no_unicode_cmap'}))
    def collected(page):
        raw=[];trace=[];i=0
        for l in fake(page):
            chars=[]
            for c in l['text']:
                i+=1;chars.append([c,False,[i,1],[]]);trace.append([65533,ord(c),[i,1],[]])
            raw.append({'spans':[{'font':'Helvetica','chars':chars}]})
        return raw,[{'font':'Helvetica','chars':trace}]
    monkeypatch.setattr('pale_pdf_md.font_audit.collect',collected)
    before={p.relative_to(new):digest(p) for p in new.rglob('*') if p.is_file()}
    out=tmp_path/'report';r=audit(new,pdfs,probe,out)
    assert r['unresolved']==2 and r['page_status']=={'unknowns_not_unique_in_cmap':1,'all_chars_have_existing_mapping':1}
    assert len(r['samples'])==2 and all((out/s['image']).is_file() for s in r['samples'])
    assert before=={p.relative_to(new):digest(p) for p in new.rglob('*') if p.is_file()}
    with pytest.raises(ValueError,match='Output must be new'):audit(new,pdfs,probe,out)
