import pymupdf as fitz
from pale_pdf_md.glyph_probe import analyze, collect, diagnostic_char, probe
from pale_pdf_md.cli import Options, convert, digest, Line
from pale_pdf_md.extended_encoding import extended_review, MAPPING
from pale_pdf_md.encoding import SHIFT


def test_controls_not_silently_trimmed():
    text='\x15\x13\x14\x14\x10\x13\x14\x10\x15\x1c'
    raw=[{'spans':[{'chars':[[c,False,[0,0],[0,0,1,1]] for c in text]}]}]
    a=analyze(raw,[])
    assert a['preview_lines']==['2011-01-29']
    assert a['edge_characters_lost_by_strip']=={'U+001C':1}
    assert diagnostic_char(' ',False)=='⟦space/=⟧'
    assert diagnostic_char(' ',True)==' '
    assert diagnostic_char('\t')=='&'


def test_actual_pdf_character_trace(tmp_path):
    p=tmp_path/'test.pdf'
    with fitz.open() as d:
        d.new_page().insert_text((72,100),'A 9=Z');d.save(p)
    with fitz.open(p) as d:
        lines,trace=collect(d[0]);a=analyze(lines,trace)
    assert a['raw_lines']==['A 9=Z']
    assert a['trace_codepoints']['U+0039']==1
    assert a['explicit_space_count']==1


def test_probe_read_only(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(2):d.new_page().insert_text((72,100),'Synthetic test')
        d.save(pdf)
    base=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。','在这个例子中，我们需要确认公司的数据是否可靠：测试率是50%。','研究人员认为，原始材料的内容和数字2014年都应当保留（ABC）。']
    rev={v:k for k,v in MAPPING.items()}
    def encode(s):return ''.join(rev[c] if c in rev else chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else chr(ord(c)-29) if '!'<=c<='~' else c for c in s)
    texts=[[encode(s) for s in base],['\x01']]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',lambda page:[Line(t,72,90+i*22,500,100+i*22,10,i) for i,t in enumerate(texts[page.number])])
    root=tmp_path/'library';convert(pdf,root/'a.pdf',Options())
    review=tmp_path/'review';extended_review(root,pdfs,review,1)
    before={p.relative_to(root):digest(p) for p in root.rglob('*') if p.is_file()};ph=digest(pdf)
    out=tmp_path/'probe';r=probe(root,pdfs,review,out)
    assert r['counts']['extended']==1 and r['counts']['unresolved']==1
    assert len(list(out.glob('*.png')))==1
    assert before=={p.relative_to(root):digest(p) for p in root.rglob('*') if p.is_file()} and ph==digest(pdf)
