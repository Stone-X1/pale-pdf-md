from pathlib import Path
import pymupdf as fitz
from pale_pdf_md.continuous import extract, build_note, export, verify, join
from pale_pdf_md.cli import Options, convert, dump
from pale_pdf_md.reading import export as reading_export


def test_mixed_ocr_selects_native():
    rows,mode,literal,_,stats=extract('## PDF page 000001\n\n### Unverified OCR candidate\n\n错误\n\n### Original text layer\n\n正确  \n')
    assert rows==['正确  '] and mode=='native' and literal
    assert stats['duplicate_ocr_layers_hidden']==1


def test_empty_native_keeps_marked_ocr():
    rows,mode,*_=extract('## PDF page 000001\n\n### Unverified OCR candidate\n\n扫描文字\n\n### Original text layer\n')
    assert rows==['扫描文字'] and mode=='ocr'


def test_partial_glyph_and_complex():
    rows,mode,literal,complex_layout,_=extract('## PDF page 000001\n\n<!-- REVIEW: possible_columns_or_table -->\n\n**字形恢复候选（未经校勘）**\n\n文⟦U+018C⟧字  \n')
    assert rows==['文⟦U+018C⟧字  '] and mode=='glyph_partial' and literal and complex_layout


def test_join_chinese_punctuation():
    assert join('上文，','下文')=='上文，下文'
    assert join('一个','词')=='一个词'
    assert join('two','words')=='two words'


def test_batch_export(tmp_path):
    root=tmp_path/'lib';pdfs=tmp_path/'pdfs';pdfs.mkdir();review=tmp_path/'review';review.mkdir()
    for name in ('a','b'):
        path=pdfs/(name+'.pdf')
        with fitz.open() as pdf:
            for line in ('First page.','Second page.'):
                pdf.new_page().insert_text((20,60),line)
            pdf.save(path)
        convert(path,root/path.name,Options())
    dump(root/'fusion-report.json',{'method':'residual-fusion-v1','documents':2,'pages':4})
    dump(root/'identity-parent-report.json',{'results':[]})
    dump(review/'report.json',{'schema':'pale-remaining-quality-1','documents':2,'pages':4,'glyph_groups':[],'glyph_pages_requested':0,'ocr_status':{}})
    (review/'glyph-pages.jsonl').write_text('')
    reading=tmp_path/'read';reading_export(root,pdfs,review,reading,2)
    out=tmp_path/'continuous';r=export(reading,pdfs,out,2)
    assert r['pages']==4 and verify(out)=={'verified':2,'pages':4,'failed':0}
    assert (out/'Notes/a.md').read_text()=='# a\n\nFirst page.\n\nSecond page.\n'
    assert '## PDF page' in (reading/'Notes/a.md').read_text()


def test_crosspage_joins_prose_not_new_paragraph():
    from pale_pdf_md.continuous import crosspage
    from pale_pdf_md.cli import Line
    def g(first_x=20):
        return ([Line('甲',first_x,50,180,60,10,0),Line('乙',20,100,180,110,10,1),Line('丙',20,440,180,450,10,2)],10,20,180,500)
    assert crosspage(g(),g(),'一段尚未结束的文字','接下去')
    assert not crosspage(g(),g(40),'一段尚未结束的文字','另起一段')
    assert not crosspage(g(),g(),'已经结束。','另起一段')
    assert not crosspage(g(),g(),'目录........... 4','另起一段')
