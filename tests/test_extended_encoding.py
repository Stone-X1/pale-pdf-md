import pymupdf as fitz
from pale_pdf_md.cli import Options, convert, digest, Line
from pale_pdf_md.encoding import SHIFT, candidate
from pale_pdf_md.extended_encoding import MAPPING, extended_candidate, extended_review

BASE=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。','在这个例子中，我们需要确认公司的数据是否可靠：测试率是50%。','研究人员认为，原始材料的内容和数字2014年都应当保留（ABC）。']

def encode(s):
    rev={v:k for k,v in MAPPING.items()}
    return ''.join(rev[c] if c in rev else chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else chr(ord(c)-29) if '!'<=c<='~' else c for c in s)


def lines(text): return [{'text':t} for t in text]


def test_extended_mapping():
    raw=lines([encode(s) for s in BASE]); assert candidate(raw) is None
    assert extended_candidate(raw)==BASE


def test_normal_and_mixed_rejected():
    assert extended_candidate(lines(BASE)) is None
    assert extended_candidate(lines([encode(BASE[0]),BASE[1],encode(BASE[2])])) is None
    assert extended_candidate(lines([encode(t) for t in BASE]+['\ue003'])) is None


def test_legacy_unchanged():
    from pale_pdf_md.encoding import PUNCT,CONTROL
    t=[s.replace('：测试率是50%','，测试率是五成').replace('（ABC）','') for s in BASE]
    raw=lines([encode(s) for s in t]); assert candidate(raw)==t
    assert extended_candidate(raw)==t


def test_read_only_review(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(2): d.new_page().insert_text((72,100),'Synthetic test')
        d.save(pdf)
    texts=[[encode(s) for s in BASE],BASE]
    def page_lines(page): return [Line(t,72,90+i*22,500,100+i*22,10,i) for i,t in enumerate(texts[page.number])]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',page_lines)
    root=tmp_path/'library'; convert(pdf,root/'a.pdf',Options())
    before={p.relative_to(root):digest(p) for p in root.rglob('*') if p.is_file()}; ph=digest(pdf)
    report=extended_review(root,pdfs,tmp_path/'review',1)
    assert report['new_candidates']==1 and report['sampled']==1 and report['pages']==2
    assert (tmp_path/'review'/'0001.md').read_text()=='\n'.join(BASE)+'\n'
    assert before=={p.relative_to(root):digest(p) for p in root.rglob('*') if p.is_file()} and ph==digest(pdf)
