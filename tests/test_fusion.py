import json
from pathlib import Path
import pytest
from pale_pdf_md.fusion import proposals, consensus, fuse, export
from pale_pdf_md.library import verify_one
from pale_pdf_md.cli import dump, digest
from pale_pdf_md.residual import run
from test_residual import library


def row(page=1, text='天地玄黄宇宙洪荒甲日月盈昃辰宿列张'):
    return {'source':'a.pdf','page':page,'source_sha256':'x','status':'candidate','partial_glyph_text':'天地玄黄宇宙洪荒⟦U+0103⟧日月盈昃辰宿列张','text':text}


def test_ocr_consensus_is_not_approval():
    r=row();assert proposals(r)[0]['value']=='甲';assert len(consensus([r,row(2)]))==1
    assert '⟦U+0103⟧' in fuse(r,{})[0]
    assert fuse(r,{('a.pdf','x','0103'):'乙'})[0]=='天地玄黄宇宙洪荒乙日月盈昃辰宿列张'
    assert not consensus([r,row(2,'天地玄黄宇宙洪荒丙日月盈昃辰宿列张')])


def test_ambiguous_or_multi_char_context():
    r=row();r['text']*=2;assert not proposals(r)
    r=row(text='天地玄黄宇宙洪荒甲乙日月盈昃辰宿列张');assert not proposals(r)


def test_fusion_export_and_reconstruct(library,tmp_path,monkeypatch):
    root,pdfs=library;ocr=tmp_path/'ocr';out=tmp_path/'fusion'
    monkeypatch.setattr('pale_pdf_md.residual.engine_info',lambda *a:('fake','test engine'))
    monkeypatch.setattr('pale_pdf_md.residual.recognize',lambda *a:{'status':'candidate','text':'Test 2019'})
    import pale_pdf_md.residual as residual
    monkeypatch.setattr('pale_pdf_md.fusion.raw_evidence',residual.raw_evidence)
    import pale_pdf_md.glyph_probe as probe
    monkeypatch.setattr('pale_pdf_md.fusion.collect',probe.collect)
    run(root,pdfs,ocr,1,sample_limit=0)
    before={str(p):digest(p) for p in root.rglob('*') if p.is_file()}
    result=export(root,pdfs,ocr,out,1,True)
    assert result['applied_pages']==1 and result['remaining_unknown_glyphs']==1
    assert verify_one(out,out/'a.pdf',pdfs)['pages']==4
    assert before=={str(p):digest(p) for p in root.rglob('*') if p.is_file()}
    doc=out/'a.pdf';m=json.loads((doc/'manifest.json').read_text());md=doc/m['markdown'];md.write_text(md.read_text().replace('U+018C','U+018D'))
    m['artifacts'][m['markdown']]=digest(md);dump(doc/'manifest.json',m)
    with pytest.raises(ValueError,match='Fusion candidate differs'):verify_one(out,doc,pdfs)


def test_visual_map_scope_and_ocr_only(tmp_path):
    from pale_pdf_md.fusion import visual_maps, page_body
    r=row();p=tmp_path/'visual.json';e={'source':'a.pdf','source_sha256':'x','page':1,'codepoint':'0103','value':'乙'}
    dump(p,{'schema':'pale-residual-visual-map-1','mappings':[e]})
    m=visual_maps(p,[r]);assert fuse(r,m)[0].count('乙')==1
    assert '⟦U+0103⟧' in fuse({**r,'source_sha256':'y'},m)[0]
    with pytest.raises(ValueError,match='anchor differs'):visual_maps(p,[{**r,'source_sha256':'y'}])
    body,mode,_=page_body({**r,'partial_glyph_text':None},m)
    assert mode=='ocr_only_candidate' and 'OCR 候选文本（未经校勘）' in body


def test_visual_map_export(library,tmp_path,monkeypatch):
    root,pdfs=library;ocr=tmp_path/'ocr';out=tmp_path/'fusion';visual=tmp_path/'visual.json'
    monkeypatch.setattr('pale_pdf_md.residual.engine_info',lambda *a:('fake','test engine'))
    monkeypatch.setattr('pale_pdf_md.residual.recognize',lambda *a:{'status':'candidate','text':'Test 2019'})
    import pale_pdf_md.residual as residual
    monkeypatch.setattr('pale_pdf_md.fusion.raw_evidence',residual.raw_evidence)
    import pale_pdf_md.glyph_probe as probe
    monkeypatch.setattr('pale_pdf_md.fusion.collect',probe.collect)
    run(root,pdfs,ocr,1,sample_limit=0)
    r=json.loads((ocr/'candidates.jsonl').read_text());dump(visual,{'schema':'pale-residual-visual-map-1','mappings':[{'source':r['source'],'source_sha256':r['source_sha256'],'page':r['page'],'codepoint':'018C','value':'—'}]})
    result=export(root,pdfs,ocr,out,1,True,visual)
    assert result['visual_mapping_fills']==1 and result['remaining_unknown_glyphs']==0
    assert verify_one(out,out/'a.pdf',pdfs)['pages']==4
