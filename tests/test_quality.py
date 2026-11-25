import json
import random
from collections import Counter

import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Options, convert, digest, Line
from pale_pdf_md.encoding import candidate, suspect, SHIFT, PUNCT, CONTROL
from pale_pdf_md.quality import classify, quality_audit
from pale_pdf_md.repair import repair_library


def row(text, flags=(), ocr=None):
    return {'lines':[{'text':t} for t in text.split('\n')], 'flags':list(flags), 'ocr_text':ocr}


@pytest.mark.parametrize('r,group',[
    (row('正常中文，θ θ θ'),'marker_only'),
    (row('文字\x14含控制字符'),'control'),
    (row('文字\ue001含私用字符'),'private_use'),
    (row('文字\ufffd替换字符'),'replacement'),
    (row('正常中文',['suspect_encoding']),'historical_flag_only'),
    (row('!@#$%^&*()_+1234567890',['suspect_encoding']),'ascii_symbol_line'),
    (row('Latin text \x85'),'c1_control'),
    (row('',['ocr_empty']),'ocr_failed_or_empty'),
    (row('Русский язык, 日本語, English, 中文'),None),
])
def test_classification_matches_legacy(r,group):
    state,reasons,*_=classify(r)
    old='shift_candidate' if suspect(r['lines']) and candidate(r['lines']) else 'other_suspect' if suspect(r['lines']) or 'suspect_encoding' in r['flags'] else 'not_legacy_suspect'
    assert state==old
    assert (reasons[0] if reasons else None)==group


def test_fuzz_legacy():
    rng=random.Random(7)
    chars='中文 ABC θȾȽćĈ\t\x14\x85\ue003\U000f0000\ufffd123'
    for i in range(100):
        r=row(''.join(rng.choices(chars,k=i)),['suspect_encoding'] if i%2 else [])
        state,*_=classify(r)
        assert state==('shift_candidate' if suspect(r['lines']) and candidate(r['lines']) else 'other_suspect' if suspect(r['lines']) or 'suspect_encoding' in r['flags'] else 'not_legacy_suspect')


def test_quality_repaired_library(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs'; pdfs.mkdir(); pdf=pdfs/'a.pdf'
    base=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。','在这个例子中，我们需要确认公司的数据是否可靠。','研究人员认为，原始材料的内容和数字2014年都应当保留。']
    rev={v:k for k,v in (PUNCT|CONTROL).items()}
    encoded=[''.join(rev.get(c,chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else c) for c in t) for t in base]
    texts=[encoded,['θ θ θ normal'],['abc\x14'],['normal'],['']]
    with fitz.open() as d:
        for i in range(len(texts)):
            p=d.new_page(); p.insert_text((72,100),'Synthetic fixture')
        d.save(pdf)
    def page_lines(page):
        return [Line(t,72,90+i*22,500,100+i*22,10,i) for i,t in enumerate(texts[page.number]) if t]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',page_lines)
    root=tmp_path/'original'; convert(pdf,root/'a.pdf',Options()); repaired=tmp_path/'repaired'
    assert repair_library(root,pdfs,repaired,1,apply=True)['applied']==1
    before={p.relative_to(repaired):digest(p) for p in repaired.rglob('*') if p.is_file()}; ph=digest(pdf)
    report=quality_audit(repaired,pdfs,tmp_path/'review',1,2,10,42)
    assert report['pages']==5 and report['other_suspect']==2 and report['applied_shift']==1
    assert report['legacy_primary_counts']=={'marker_only':1,'control':1}
    assert report['additional_primary_counts']=={'no_native_text':1}
    assert report['sampled']==3
    assert {s['page'] for s in report['samples']}=={2,3,5}
    assert all((tmp_path/'review'/s['image']).is_file() for s in report['samples'])
    assert before=={p.relative_to(repaired):digest(p) for p in repaired.rglob('*') if p.is_file()} and ph==digest(pdf)
    report2=quality_audit(repaired,pdfs,tmp_path/'review2',1,2,10,42)
    assert report==report2
    with pytest.raises(ValueError,match='new directory'): quality_audit(repaired,pdfs,tmp_path/'review')
    with pytest.raises(ValueError,match='disjoint'): quality_audit(repaired,pdfs,repaired/'review')
