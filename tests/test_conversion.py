import json
import gzip
from pathlib import Path
import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Options, convert, main, join_text, escape_md, reflow, Line


def make_pdf(path, pages=2):
    with fitz.open() as d:
        for i in range(pages):
            p=d.new_page(); p.insert_text((72,72),f'Page {i+1}: synthetic text'); p.insert_text((72,90),'A second line.')
        d.save(path)


def test_roundtrip(tmp_path):
    source=tmp_path/'test.pdf'; make_pdf(source); dest=tmp_path/'out'
    r=convert(source,dest,Options()); assert r['pages']==2
    assert 'PDF page 000002' in (dest/'test.md').read_text()
    assert len(gzip.open(dest/'pages.jsonl.gz','rt').read().splitlines())==2
    m=json.loads((dest/'manifest.json').read_text()); assert m['pages']==2
    assert convert(source,dest,Options())['status']=='skipped'
    with pytest.raises(RuntimeError): convert(source,dest,Options(profile='literal'))
    (dest/'test.md').write_text('edited')
    with pytest.raises(RuntimeError): convert(source,dest,Options())
    assert (dest/'test.md').read_text()=='edited'


def test_batch_nested_and_failure(tmp_path):
    root=tmp_path/'input'; (root/'nested').mkdir(parents=True)
    make_pdf(root/'nested'/'中文.PDF',1); (root/'broken.pdf').write_text('not pdf')
    out=tmp_path/'output'; assert main([str(root),'-o',str(out),'--workers','1'])==1
    assert (out/'nested'/'中文.PDF'/'中文.md').exists()
    assert not (out/'broken.pdf').exists()


def test_visual_page(tmp_path):
    s=tmp_path/'vector.pdf'
    with fitz.open() as d:
        p=d.new_page(); p.draw_rect(fitz.Rect(10,10,80,80)); d.save(s)
    o=tmp_path/'out'; r=convert(s,o,Options(assets='full')); assert r['review_pages']==1
    assert (o/'assets'/'page-000001.png').is_file()


def test_blank(tmp_path):
    s=tmp_path/'blank.pdf'
    with fitz.open() as d: d.new_page(); d.save(s)
    o=tmp_path/'out'; assert convert(s,o,Options())['review_pages']==1


def test_escape_and_join():
    assert join_text('中文','段落')=='中文段落'
    assert join_text('hello','world')=='hello world'
    assert '&lt;' in escape_md('<script>') and r'\[' in escape_md('[text]')


def test_output_inside_input(tmp_path):
    make_pdf(tmp_path/'a.pdf')
    with pytest.raises(SystemExit): main([str(tmp_path),'-o',str(tmp_path/'nested')])


def test_repeated_margins(tmp_path):
    s=tmp_path/'test.pdf'
    with fitz.open() as d:
        for i in range(4):
            p=d.new_page(); p.insert_text((72,100),'Body text'); p.insert_text((72,810),'Repeated footer')
        d.save(s)
    o=tmp_path/'out'; convert(s,o,Options(margins=True))
    assert 'Repeated footer' not in (o/'test.md').read_text()
    assert 'Repeated footer' in gzip.open(o/'pages.jsonl.gz','rt').read()


def test_source_unchanged_and_filename(tmp_path):
    source=tmp_path/'Title with spaces.pdf'; make_pdf(source)
    before=source.read_bytes(); dest=tmp_path/'out'
    convert(source,dest,Options())
    assert source.read_bytes()==before
    assert (dest/'Title with spaces.md').is_file()
    assert json.loads((dest/'manifest.json').read_text())['markdown']=='Title with spaces.md'


def test_numbered_paragraph_reflows():
    lines=[Line('1、这是第一行',72,10,200,20,10,0),Line('第二行',72,25,110,35,10,0)]
    assert reflow(lines)==['1、这是第一行第二行']


def test_ocr_candidate_keeps_native_layer(tmp_path,monkeypatch):
    s=tmp_path/'vector.pdf'
    with fitz.open() as d:
        p=d.new_page(); p.draw_rect(fitz.Rect(10,10,80,80)); d.save(s)
    monkeypatch.setattr('pale_pdf_md.cli.ocr_page',lambda image,lang:'synthetic OCR candidate')
    o=tmp_path/'out'; convert(s,o,Options(ocr='auto'))
    md=(o/'vector.md').read_text()
    assert 'Unverified OCR candidate' in md and 'Original text layer' in md
    assert 'ocr_unverified' in md
