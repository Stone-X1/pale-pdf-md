from collections import Counter
import json
import pytest
import pymupdf as fitz
from pale_pdf_md.cli import Options, convert, dump, digest
from pale_pdf_md.reading import normalize, export, verify


def test_normalize_provenance():
    k=('Symbol',((1,),),'U+F0B7');other=('Other',((2,),),'U+F0B7')
    body='a\uf0b7 b\uf0b7'
    assert normalize(body,Counter({k:2}),{k:'•'},lambda *a:False)[0]=='a• b•'
    assert normalize(body,Counter({k:1,other:1}),{k:'•'},lambda *a:False)[0]==body
    assert normalize(body,Counter({k:1}),{k:'•'},lambda *a:False)[0]==body
    assert normalize('### Unverified OCR candidate\n'+body,Counter({k:2}),{k:'•'},lambda *a:False)[1]=={}
    assert normalize(body,Counter({k:2}),{k:' '},lambda *a:False)[0]==body
    assert normalize(body,Counter({k:2}),{k:' '},lambda *a:True)[0]=='a  b '


def test_export_reading_tree(tmp_path):
    root=tmp_path/'lib';pdfs=tmp_path/'pdfs';pdfs.mkdir();review=tmp_path/'review';review.mkdir()
    path=pdfs/'test.pdf'
    with fitz.open() as d:
        d.new_page().insert_text((20,60),'Hello');d.save(path)
    convert(path,root/'test.pdf',Options())
    dump(root/'fusion-report.json',{'method':'residual-fusion-v1','documents':1,'pages':1})
    dump(root/'identity-parent-report.json',{'results':[]})
    dump(review/'report.json',{'schema':'pale-remaining-quality-1','documents':1,'pages':1,'glyph_groups':[],'glyph_pages_requested':0,'ocr_status':{}})
    (review/'glyph-pages.jsonl').write_text('')
    before={p:digest(p) for p in root.rglob('*') if p.is_file()}
    out=tmp_path/'read';r=export(root,pdfs,review,out,1)
    assert r['documents']==1 and r['changed_pages']==0
    assert (out/'Notes/test.md').read_bytes()==(root/'test.pdf/test.md').read_bytes()
    assert verify(out)=={'verified':1,'pages':1,'failed':0}
    assert before=={p:digest(p) for p in before}
    (out/'Notes/test.md').write_text('changed')
    with pytest.raises(ValueError):verify(out)


def test_blank_outline_requires_real_empty_glyph():
    from io import BytesIO
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from pale_pdf_md.reading import BlankGlyphs
    fb=FontBuilder(1000,isTTF=True)
    fb.setupGlyphOrder(['.notdef','space','ink'])
    fb.setupCharacterMap({32:'space',65:'ink'})
    pen=TTGlyphPen(None);empty=pen.glyph()
    pen=TTGlyphPen(None);pen.moveTo((0,0));pen.lineTo((100,0));pen.lineTo((100,100));pen.closePath();ink=pen.glyph()
    fb.setupGlyf({'.notdef':empty,'space':empty,'ink':ink})
    fb.setupHorizontalMetrics({'.notdef':(0,0),'space':(250,0),'ink':(500,0)})
    fb.setupHorizontalHeader(ascent=800,descent=-200);fb.setupNameTable({'familyName':'Test','styleName':'Regular'});fb.setupOS2();fb.setupPost()
    buf=BytesIO();fb.save(buf)
    class PDF:
        def extract_font(self,xref):return ('Test','ttf','TrueType',buf.getvalue() if xref==1 else b'')
    b=BlankGlyphs(PDF());assert b.empty(1,1) and not b.empty(1,2) and not b.empty(1,0) and not b.empty(2,1)
    class Page:
        def get_texttrace(self):return [{'font':'Test','chars':[(0xe003,1)]}]
    assert b.confirmed(Page(),('Test',((1,),),'U+E003'),1)
    assert not b.confirmed(Page(),('Test',((1,),(2,)),'U+E003'),1)
    assert not b.confirmed(Page(),('Test',((1,),),'U+E003'),2)
    b.close()
