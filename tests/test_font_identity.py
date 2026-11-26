import copy
import gzip
import json

import pymupdf as fitz
import pytest
from pale_pdf_md.cli import Line, Options, convert, dump, digest
from pale_pdf_md.font_identity import identity_matches, validate_font
from pale_pdf_md.glyph_recovery import (ATLAS_METHOD, IDENTITY_METHOD, decode_evidence, export_library)
from pale_pdf_md.library import verify_library
from pale_pdf_md.repair import sections
from test_glyph_recovery import evidence


def proof_for(lines):
    raw=[]; trace=[]; i=0
    for line in lines:
        chars=[]
        for j,c in enumerate(line['text']):
            i+=1; pos=[i,1]; syn=j in line['synthetic']
            chars.append([c,syn,pos,[]])
            if not syn: trace.append([65533,ord(c),pos,[]])
        raw.append({'bbox':line['bbox'],'dir':line['dir'],'spans':[{'font':line['fonts'][0],'size':line['size'],'chars':chars}]})
    return {'raw':raw,'trace':[{'font':lines[0]['fonts'][0],'type':0,'opacity':1,'chars':trace}]}


def test_short_numeric_page_with_identity():
    lines=evidence(['2019','1234','==============='])
    assert decode_evidence(lines,'Synthetic',ATLAS_METHOD)[0] is None
    p=proof_for(lines)
    assert decode_evidence(lines,'Synthetic',IDENTITY_METHOD,[],p)==(['2019','1234','==============='],None)
    assert decode_evidence(lines,'Synthetic',ATLAS_METHOD,[],p)[0] is None


@pytest.mark.parametrize('fault',['missing','extra','gid','font','hidden','raw','ambiguous'])
def test_identity_rejects_incomplete_proof(fault):
    lines=evidence(['2019']);p=proof_for(lines); trace=p['trace'][0]
    assert identity_matches(lines,p,'Synthetic')
    if fault=='missing':trace['chars'].pop()
    if fault=='extra':trace['chars'].append([65533,13,[99,1],[]])
    if fault=='gid':trace['chars'][0][1]+=1
    if fault=='font':trace['font']='Other'
    if fault=='hidden':trace['opacity']=0
    if fault=='raw':p['raw'][0]['spans'][0]['chars'][0][0]='X'
    if fault=='ambiguous':trace['chars'].append(copy.deepcopy(trace['chars'][0]))
    assert not identity_matches(lines,p,'Synthetic')


def test_unknown_not_bypassed():
    lines=evidence(['2019']);lines[0]['text']+='\u018c'
    assert decode_evidence(lines,'Synthetic',IDENTITY_METHOD,[],proof_for(lines))[1]=='unknown:U+018C'


def test_font_identity_export(tmp_path,monkeypatch):
    pdfs=tmp_path/'pdfs';pdfs.mkdir();pdf=pdfs/'a.pdf'
    with fitz.open() as d:
        for _ in range(5):d.new_page().insert_text((72,100),'Test')
        d.save(pdf)
    root=tmp_path/'base';doc=root/'a.pdf'
    def raw(page):
        if page.number<3:return evidence(font='Synthetic')
        if page.number==3:return evidence(['2019','这是测试。','1234'],font='Synthetic')
        return evidence(['2019','这是测试。','1234'],font='Synthetic')
    # Both residual pages flagged for review; one has a broken trace.
    def old(page):return [Line(l['text'].strip(),0,i*20,300,i*20+10,10,i) for i,l in enumerate(raw(page)) if l['text'].strip()]
    monkeypatch.setattr('pale_pdf_md.cli.page_lines',old);convert(pdf,doc,Options())
    resource=[12,'ttf','Type0','ABC+Synthetic','TT3','Identity-H',0];spec={'resource':resource,'name':'Synthetic'}
    monkeypatch.setattr(fitz.Page,'get_fonts',lambda self,full=True:[tuple(resource)])
    monkeypatch.setattr('pale_pdf_md.glyph_recovery.raw_evidence',raw)
    def collect(page):
        p=proof_for(raw(page))
        if page.number==4:p['trace'][0]['chars'].pop()
        return p['raw'],p['trace']
    monkeypatch.setattr('pale_pdf_md.glyph_probe.collect',collect)
    info={'status':'no_unicode_cmap','font_sha256':'a'*64,'xref':12,'basefont':resource[3],'pdf_to_unicode':['null','null'],'pdf_encoding':['name','/Identity-H']}
    monkeypatch.setattr('pale_pdf_md.font_audit.font_index',lambda *a: ({},info))
    probe=tmp_path/'probe';probe.mkdir();dump(probe/'report.json',{'schema':'pale-glyph-probe-1','samples':[{'source':'a.pdf','page':1,'data':'0001.json'}]})
    dump(probe/'0001.json',{'source':'a.pdf','page':1,'fonts':[resource],'rawdict_lines':[{'spans':[{'font':'Synthetic'}]}]})
    atlas=tmp_path/'atlas';atlas.mkdir();dump(atlas/'report.json',{'schema':'pale-glyph-atlas-1','groups':[]})
    audit=tmp_path/'audit';audit.mkdir();dump(audit/'report.json',{'schema':'pale-font-map-audit-1','results':[{'source':'a.pdf','font':info,'anchor_pages':[1,2,3]}]})
    baseline=tmp_path/'atlas-export';b=export_library(root,pdfs,probe,baseline,1,True,atlas)
    before={p.name:digest(p) for p in doc.iterdir()}
    out=tmp_path/'identity';r=export_library(root,pdfs,probe,out,1,True,atlas,audit)
    assert b['recovered']==3 and r['recovered']==4 and r['identity_recovered']==1
    assert r['unresolved_suspect']==1
    base=dict(sections(baseline/'a.pdf'/'a.md'));new=dict(sections(out/'a.pdf'/'a.md'))
    assert all(base[i]==new[i] for i in (0,1,2,3,5)) and '2019' in new[4]
    assert before=={p.name:digest(p) for p in doc.iterdir()}
    assert verify_library(out,pdfs,1)['verified']==1
    # Even a rehashed changed evidence file cannot silently lose a glyph.
    path=out/'a.pdf'/'glyph-evidence.jsonl.gz'
    with gzip.open(path,'rt') as f: entries=[json.loads(s) for s in f]
    entries[-1]['identity_proof']['trace'][0]['chars'].pop()
    with gzip.open(path,'wt') as f:
        for e in entries:f.write(json.dumps(e)+'\n')
    m=json.loads((path.parent/'manifest.json').read_text());m['artifacts'][path.name]=digest(path);dump(path.parent/'manifest.json',m)
    assert verify_library(out,pdfs,1)['failed']==1
    with fitz.open(pdf) as d:
        with pytest.raises(ValueError,match='resource changed'):validate_font(d,spec,{'font':{**info,'font_sha256':'b'*64},'anchor_pages':[1,2,3]},[])
