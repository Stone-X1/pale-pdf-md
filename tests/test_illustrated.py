import json
from pathlib import Path
import pymupdf as fitz
import pytest
from pale_pdf_md.illustrated import candidates, verify
from pale_pdf_md.pipeline import run
from pale_pdf_md.release import verify_reading_library
from pale_pdf_md.cli import digest


def create_pdf(path):
    with fitz.open() as d:
        p=d.new_page(width=400,height=500)
        p.insert_text((50,45),'Example text remains in reading order.')
        # A real image and a small decoration.
        pix=fitz.Pixmap(fitz.csRGB,fitz.IRect(0,0,120,100),False);pix.clear_with(210);pix.set_rect(fitz.IRect(10,10,100,80),(35,90,190))
        p.insert_image(fitz.Rect(50,80,230,220),pixmap=pix)
        p.insert_image(fitz.Rect(10,10,20,20),pixmap=pix)
        p.draw_line((40,250),(350,250))
        p=d.new_page(width=400,height=500)
        for x in (50,150,250,350):p.draw_line((x,80),(x,260))
        for y in (80,140,200,260):p.draw_line((50,y),(350,y))
        p.insert_text((65,110),'Table cell')
        p=d.new_page(width=400,height=500);p.insert_image(fitz.Rect(50,80,230,220),pixmap=pix)
        d.save(path)


def test_candidate_selection(tmp_path):
    path=tmp_path/'test.pdf';create_pdf(path)
    with fitz.open(path) as d:
        assert [k for _,k in candidates(d[0])]==['raster']
        assert any(k=='vector' for _,k in candidates(d[1]))
        assert len(candidates(d[2]))==1


def test_end_to_end_and_reuse(tmp_path):
    pdf=tmp_path/'test.pdf';create_pdf(pdf);old=digest(pdf);ev=tmp_path/'evidence';out=tmp_path/'published'
    r=run(pdf,out,ev,1,1,visuals=True,min_free_gib=0)
    assert r['documents']==1 and r['pages']==3 and r['raster_regions']==2 and r['vector_regions']>=1
    assert r['unique_assets']<r['raster_regions']+r['vector_regions']
    assert verify(out)['verified']==1 and digest(pdf)==old
    assert '原图附录' in (out/'Notes/test.md').read_text()
    assert 'Example text remains' in (out/'Notes/test.md').read_text()
    r2=run(pdf,tmp_path/'plain',ev,1,1,min_free_gib=0)
    assert r2['documents']==1
    assert verify_reading_library(out)['kind']=='illustrated'
    assert verify_reading_library(tmp_path/'plain')['kind']=='publication'
    report=json.loads((out/'visual-report.json').read_text()); asset=out/next(iter(report['assets']));asset.write_bytes(b'bad')
    with pytest.raises(ValueError):verify(out)


def test_no_figures_on_text_background(tmp_path):
    pdf=tmp_path/'text.pdf'
    with fitz.open() as d:
        p=d.new_page();pix=fitz.Pixmap(fitz.csRGB,fitz.IRect(0,0,200,300),False);pix.clear_with(240)
        p.insert_image(p.rect,pixmap=pix);p.insert_text((30,50),'A'*100,fontsize=6);d.save(pdf)
    with fitz.open(pdf) as d: assert not candidates(d[0])


def test_budget_failure_preserves_publication(tmp_path):
    from pale_pdf_md.illustrated import export
    root=tmp_path/'pdfs';root.mkdir();pdf=root/'test.pdf';create_pdf(pdf)
    base=tmp_path/'plain';run(root,base,tmp_path/'evidence',1,1,min_free_gib=0)
    before=digest(base/'publication-report.json');out=tmp_path/'illustrated'
    with pytest.raises(ValueError,match='budget'):
        export(base,root,out,1,max_gib=.00000001,min_free_gib=0)
    assert not out.exists() and digest(base/'publication-report.json')==before
