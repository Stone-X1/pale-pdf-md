import json
from pathlib import Path

import pytest
from pale_pdf_md.cli import digest, dump
from pale_pdf_md.publication import export, verify, ranges, split_note, page_ranges, link


def test_ranges_and_bookmark():
    assert ranges(['a'*400]*7, 1230, [3])==[(1,2),(3,5),(6,7)]
    assert ranges(['x'*2000,'y'],1000)==[(1,1),(2,2)]
    assert ranges([],1000)==[(1,0)]


def fixture(root):
    (root/'Notes').mkdir(parents=True); (root/'Index').mkdir()
    results=[]
    for name, text, pages in [
        ('长书 (1)', '# 长书 (1)\n\n'+'\n\n'.join(['甲'*700,'乙'*700,'丙'*700])+'\n',[
            {'page':1,'paragraph_start':1,'paragraph_end':2},
            {'page':2,'paragraph_start':2,'paragraph_end':3,'cross_page_join':True},
            {'page':3,'paragraph_start':None,'paragraph_end':None}]),
        ('短书','# 短书\n\n完整正文。\n',[{'page':1,'paragraph_start':1,'paragraph_end':1}]),
        ('空书','# 空书\n\n\n',[{'page':1,'paragraph_start':None,'paragraph_end':None}])]:
        note=root/'Notes'/f'{name}.md'; note.write_text(text,encoding='utf-8')
        idx=root/'Index'/f'{name}.json'; dump(idx,{'pages':pages,'pdf_outline':[[1,'章',2],[1,'插图',3]] if len(pages)>1 else []})
        results.append({'source':name+'.pdf','note':note.relative_to(root).as_posix(),'index':idx.relative_to(root).as_posix(),'sha256':digest(note),'index_sha256':digest(idx),'pages':len(pages)})
    dump(root/'continuous-report.json',{'schema':'pale-continuous-reading-1','documents':3,'pages':5,'results':results})


def test_export_preserves_all_source_text(tmp_path):
    root=tmp_path/'continuous'; fixture(root); out=tmp_path/'publication'
    result=export(root,out,3,1000)
    assert result['split_documents']==1 and result['reading_files']==5
    assert verify(out)=={'verified':3,'pages':5,'reading_files':5,'failed':0}
    report=json.loads((out/'publication-report.json').read_text())
    v=report['results'][0]['volumes']; assert [x['pages'] for x in v]==[[1,1],[1,2],[2,2]]
    assert '下一卷' in (out/v[0]['note']).read_text()
    assert '上一卷' in (out/v[-1]['note']).read_text()
    assert 'PDF 原有书签' in (out/'Notes/长书 (1).md').read_text()
    assert (out/'Notes/短书.md').read_bytes()==(root/'Notes/短书.md').read_bytes()
    assert (out/'Notes/空书.md').read_bytes()==(root/'Notes/空书.md').read_bytes()
    assert '%28' in (out/'Notes/00-阅读目录.md').read_text()
    with pytest.raises(ValueError): export(root,out,3,1000)
    (out/v[0]['note']).write_text('changed')
    with pytest.raises(ValueError): verify(out)


def test_reconstruction_detects_body_changed_even_with_updated_hash(tmp_path):
    root=tmp_path/'continuous';fixture(root);out=tmp_path/'publication';export(root,out,3,1000)
    p=out/'publication-report.json';r=json.loads(p.read_text());v=r['results'][0]['volumes'][0];f=out/v['note']
    f.write_text(f.read_text().replace('甲','丁'),encoding='utf-8');v['sha256']=digest(f);dump(p,r)
    with pytest.raises(ValueError,match='reconstruction'): verify(out)


def test_bad_index_refused(tmp_path):
    root=tmp_path/'continuous';fixture(root);out=tmp_path/'publication'
    p=root/'continuous-report.json';r=json.loads(p.read_text());i=r['results'][0];idx=root/i['index'];d=json.loads(idx.read_text());d['pages'][0]['paragraph_end']=100;dump(idx,d);i['index_sha256']=digest(idx);dump(p,r)
    with pytest.raises(ValueError,match='paragraph index'): export(root,out,3,1000)
    assert not out.exists()
