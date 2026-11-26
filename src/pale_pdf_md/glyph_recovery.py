"""Source-backed, conservative candidate export for audited shifted fonts.
Retain original page records, store untrimmed character evidence for changed pages.
No OCR, no inferred missing glyphs, no in-place edits.
"""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import shutil
import sys
import tempfile

import pymupdf as fitz
from .cli import Line, check_space, digest, dump, escape_md, reflow, discover
from .encoding import SHIFT, CJK, ANCHORS, candidate, suspect
from .extended_encoding import MAPPING
from .library import documents, metadata, records, safe_path, check_hash, require, read_json, verify_one
from .repair import sections, text_hash

METHOD='source-rawdict-shift-v1'
ATLAS_METHOD='source-rawdict-shift-atlas-v2'
IDENTITY_METHOD='source-rawdict-font-identity-v3'
# Visually observed equivalents. Fullwidth and ellipsis choices are normalization,
# not a claim that the original Unicode code point can be inferred from pixels.
MAP=MAPPING | {'έ':'！','Њ':'～','g':'·','Ċ':'…','α':'％','ʌ':'の'}


# Visual equivalents, not claims about the exact Unicode of an original author.
# These are deliberately restricted to atlas groups for the audited font resource.
# Ambiguous horizontal rules (U+018C and U+0103) are not accepted.
ATLAS_MAP = {
    '\u024b':'【', '\u024c':'】', '\u0105':'‘', '\u0106':'’',
    '\u03ba':'．', '\u03b9':'－', '\u03bb':'／', '\u03b7':'＋',
    '\u03c9':'＝', '\u03bc':'０', '\u03bd':'１', '\u03be':'２',
    '\u03bf':'３', '\u03c0':'４', '\u03c1':'５', '\u03c2':'６',
    '\u03c3':'７', '\u03c4':'８', '\u03c5':'９',
    '\u0216':'○', '\u0247':'「', '\u0248':'」', '\u0068':'×',
    '\u0218':'●', '\u0212':'▼', '\u03d0':'Ｄ', '\u0250':'〕',
    '\u03dc':'Ｐ', '\u010b':'‰', '\u024f':'〔', '\u0147':'∶',
    '\u03e7':'［', '\u03e9':'］', '\u012f':'↓', '\u0345':'㎡',
    '\u015a':'①', '\u03d2':'Ｆ', '\u020f':'□', '\u03df':'Ｓ',
    '\u0111':'℃', '\u012e':'→', '\u03e4':'Ｘ', '\u03d5':'Ｉ',
    '\u03cf':'Ｃ', '\u0065':'°', '\u024a':'』',
}


def atlas_maps(atlas,targets):
    report=read_json(atlas/'report.json')
    require(report['schema']=='pale-glyph-atlas-1','Wrong atlas schema')
    maps={rel:set() for rel in targets}
    for group in report['groups']:
        rel=group['source']
        require(rel in targets and group['font']==targets[rel],'Atlas font or source mismatch')
        cp=group['codepoint']
        require(cp.startswith('U+') and 4<=len(cp[2:])<=6,'Invalid code point')
        char=chr(int(cp[2:],16))
        if char in ATLAS_MAP and group['samples']:
            require(all(sample['char']==char and sample['font']==targets[rel]['name'] for sample in group['samples']),'Atlas sample mismatch')
            maps[rel].add(char)
    return maps


def policy_map(method,chars=()):
    require(method in (METHOD,ATLAS_METHOD,IDENTITY_METHOD),'Unknown glyph policy')
    require(isinstance(chars,(list,tuple,set)) and all(isinstance(c,str) and len(c)==1 and c in ATLAS_MAP for c in chars),'Invalid atlas characters')
    require(method in (ATLAS_METHOD,IDENTITY_METHOD) or not chars,'Unexpected atlas characters in legacy policy')
    return MAP | {c:ATLAS_MAP[c] for c in chars}


def raw_evidence(page):
    # Same flags as the original engine, but retain even all-space lines and controls.
    result=[]
    for block in page.get_text('rawdict',flags=fitz.TEXTFLAGS_TEXT)['blocks']:
        for line in block.get('lines',[]):
            chars=[c for s in line['spans'] for c in s['chars']]
            if not chars: continue
            result.append({'text':''.join(c['c'] for c in chars),
                           'synthetic':[i for i,c in enumerate(chars) if c.get('synthetic') is True],
                           'unknown_space':[i for i,c in enumerate(chars) if c['c']==' ' and c.get('synthetic') is None],
                           'bbox':list(line['bbox']),'dir':list(line['dir']),
                           'size':max(s['size'] for s in line['spans']),
                           'fonts':sorted(set(s['font'] for s in line['spans']))})
    result.sort(key=lambda l:(l['bbox'][1],l['bbox'][0]))
    return result


def decode_evidence(lines,font,method=METHOD,chars=(),proof=None):
    """Reject whole pages if any character or span is uncertain."""
    mapping=policy_map(method,chars)
    if proof is not None:
        from .font_identity import identity_matches
        if method!=IDENTITY_METHOD or not identity_matches(lines,proof,font): return None,'identity_unconfirmed'
    if not lines or (len(lines)<3 and proof is None): return None,'short_page'
    output=[]; shifted=unusual=markers=0
    unknown=Counter()
    for l in lines:
        if l['fonts']!=[font] or abs(l['dir'][1])>.1: return None,'mixed_or_rotated_font'
        if l['unknown_space']: return None,'unknown_space_origin'
        synthetic=set(l['synthetic']); buf=[]
        for i,c in enumerate(l['text']):
            n=ord(c)
            if i in synthetic:
                if c!=' ': return None,'unexpected_synthetic_character'
                buf.append(' ')
            elif c in mapping:
                buf.append(mapping[c]); markers+=n>127
            elif 0x4e00<=n+SHIFT<=0x9fff:
                buf.append(chr(n+SHIFT)); shifted+=1; unusual+=not bool(CJK.fullmatch(c))
            elif 4<=n<=97:
                # Includes explicit U+0020 -> '=' as established by source image.
                buf.append(chr(n+29))
            else:
                unknown[f'U+{n:04X}']+=1
        output.append(''.join(buf))
    if unknown: return None,'unknown:'+','.join(sorted(unknown))
    if proof is not None: return output,None
    if shifted<60 or unusual<shifted*.70 or markers<3: return None,'weak_signature'
    text='\n'.join(output)
    if sum(text.count(a) for a in ANCHORS)<max(8,shifted*.035) or sum(a in text for a in ANCHORS)<5:
        return None,'weak_context'
    return output,None


def section(record,evidence,decoded,method=METHOD):
    # Literal lines avoid accidental joining/deletion of meaningful symbols. No margin stripping.
    p=record['page']; result=f'## PDF page {p:06d}\n\n<!-- Source glyph recovery candidate: {method}; not visually certified; original record preserved. -->\n\n'
    if record.get('images') or record.get('drawings'): result+=f'<!-- Source page {p} visuals omitted; see original PDF. -->\n\n'
    return result+'\n\n'.join(escape_md(t)+'  ' for t in decoded)+'\n\n'


def probe_targets(probe):
    r=read_json(probe/'report.json'); require(r['schema']=='pale-glyph-probe-1','Wrong probe schema')
    targets={}
    for sample in r['samples']:
        d=read_json(safe_path(probe,sample['data']))
        require(d['source']==sample['source'] and d['page']==sample['page'],'Probe sample mismatch')
        fonts=d['fonts']; require(len(fonts)==1 and fonts[0][2]=='Type0' and fonts[0][5]=='Identity-H','Unsupported font resource')
        names={s['font'] for l in d['rawdict_lines'] for s in l['spans']}
        require(len(names)==1,'Mixed sampled fonts')
        spec={'resource':fonts[0],'name':next(iter(names))}
        require(d['source'] not in targets or targets[d['source']]==spec,'Inconsistent sampled font resource')
        targets[d['source']]=spec
    require(0<len(targets)<=20,'Invalid target count')
    return targets


def evidence_entries(doc):
    with gzip.open(doc/'glyph-evidence.jsonl.gz','rt',encoding='utf-8') as f:
        for line in f: yield json.loads(line)


def verify_glyph(doc,m):
    info=m['glyph_recovery']; method=info['method']; chars=info.get('atlas_chars',[])
    policy_map(method,chars)
    parent=read_json(doc/'glyph-parent.json')
    if info['parent_format']=='compact':
        require(parent['format']=='pale-text-export-1','Invalid compact parent')
        check_hash(doc/'source-manifest.json',parent['source_manifest_sha256'])
        original=read_json(doc/'source-manifest.json')
        import hashlib
        with gzip.open(doc/'pages.jsonl.gz','rb') as f:
            require(hashlib.file_digest(f,'sha256').hexdigest()==original['artifacts']['pages.jsonl'],'Original records differ')
    else:
        require(info['parent_format']=='native','Unknown glyph parent'); original=parent
    require(all(m[k]==original[k] for k in ('source_sha256','source_name','pages','markdown')),'Glyph ancestry mismatch')
    require(parent['artifacts']['pages.jsonl.gz']==m['artifacts']['pages.jsonl.gz'],'Original compressed records changed')
    it=iter(evidence_entries(doc)); e=next(it,None); count=0
    md=sections(doc/m['markdown']); require(next(md)[0]==0,'Missing preamble')
    for r in records(doc,'pages.jsonl.gz'):
        p,body=next(md,(None,None)); require(p==r['page'],'Glyph page sequence mismatch')
        if e is not None and e['page']==p:
            proof=e.get('identity_proof')
            require(proof is None or method==IDENTITY_METHOD and info.get('font_identity'),'Missing identity policy')
            decoded,reason=decode_evidence(e['lines'],info['font']['name'],method,chars,proof)
            require(decoded is not None and reason is None,'Evidence no longer decodes')
            require(body==section(r,e['lines'],decoded,ATLAS_METHOD if method==IDENTITY_METHOD and proof is None else method) and text_hash(body)==e['new_section_sha256'],'Recovered section differs from evidence')
            count+=1; e=next(it,None)
    require(e is None and next(md,None) is None and count==info['pages'] and count>0,'Glyph evidence count differs')


def export_library(root,pdfs,probe,out,expected,apply=False,atlas=None,font_audit=None):
    require(apply,'Explicit --apply-candidates required')
    require(not out.exists() and not out.is_symlink(),'Output must be new')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs,probe)),'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose local output')
    if atlas is not None: require(not out.is_relative_to(atlas) and not atlas.is_relative_to(out),'Output must be disjoint from atlas')
    docs=documents(root); targets=probe_targets(probe)
    method=ATLAS_METHOD if atlas is not None else METHOD
    maps=atlas_maps(atlas,targets) if atlas is not None else {}
    audits={}
    if font_audit is not None:
        from .font_identity import audit_specs
        require(atlas is not None,'Font identity requires atlas mappings')
        require(not out.is_relative_to(font_audit) and not font_audit.is_relative_to(out),'Output must be disjoint from font audit')
        audits=audit_specs(font_audit,targets); method=IDENTITY_METHOD
    names={d.relative_to(root).as_posix() for d in docs}
    require(expected is None or len(docs)==expected,'Unexpected document count')
    require(set(targets)<=names,'Unknown probed document')
    require(names=={p.as_posix() for _,p in discover(pdfs,root)},'PDF inventory mismatch')
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,5)
    results=[]
    with tempfile.TemporaryDirectory(prefix='.glyph-recovery-',dir=out.parent) as tmp:
        stage=Path(tmp)/'library';stage.mkdir()
        for i,doc in enumerate(docs,1):
            check_space(stage,5)
            m,outer,artifacts,raw,rel=metadata(root,doc)
            require(not m.get('encoding_repair') and not m.get('glyph_recovery'),'Use original compact library, not a derived repair')
            require(raw=='pages.jsonl.gz' and not any(n.startswith('assets/') for n in artifacts),'Text-first library required')
            verify_one(root,doc,pdfs)
            dest=safe_path(stage,rel); dest.mkdir(parents=True)
            parent='export-manifest.json' if outer else 'manifest.json'
            counts=Counter(); reasons=Counter(); spec=targets.get(rel); chars=sorted(maps.get(rel,()))
            font_identity=None
            if spec:
                name=m['markdown']
                with fitz.open(safe_path(pdfs,rel)) as pdf, (dest/name).open('w',encoding='utf-8',newline='') as f, gzip.open(dest/'glyph-evidence.jsonl.gz','wt',encoding='utf-8') as ev:
                    if font_audit is not None:
                        from .font_identity import validate_font
                        font_identity=validate_font(pdf,spec,audits[rel],chars)
                    md=sections(doc/name); p,header=next(md); require(p==0,'Missing preamble'); f.write(header)
                    for r in records(doc,raw):
                        p,body=next(md,(None,None)); require(p==r['page'],'Page order differs'); counts['pages']+=1
                        old=candidate(r['lines']) is not None
                        suspicious=old or suspect(r['lines']) or 'suspect_encoding' in r['flags']
                        if old: counts['legacy_candidates']+=1
                        pg=pdf[p-1]; decoded=None; proof=None; reason='font_resource_mismatch'
                        if [list(x) for x in pg.get_fonts(full=True)]==[spec['resource']]:
                            evidence=raw_evidence(pg); decoded,reason=decode_evidence(evidence,spec['name'],method,chars)
                            if font_identity and suspicious and reason in ('weak_signature','weak_context','short_page'):
                                from .glyph_probe import collect
                                raw_lines,trace=collect(pg); trial={'raw':raw_lines,'trace':trace}
                                decoded,reason=decode_evidence(evidence,spec['name'],method,chars,trial)
                                if decoded is not None: proof=trial; counts['identity_recovered']+=1
                        if decoded is not None:
                            new=section(r,evidence,decoded,ATLAS_METHOD if method==IDENTITY_METHOD and proof is None else method)
                            ev.write(json.dumps({'page':p,'lines':evidence,'old_section_sha256':text_hash(body),'new_section_sha256':text_hash(new),**({'identity_proof':proof} if proof is not None else {})},ensure_ascii=False)+'\n')
                            body=new; counts['recovered']+=1
                            if old: counts['legacy_recovered']+=1
                            if not suspicious: counts['newly_detected']+=1
                        elif suspicious:
                            counts['unresolved_suspect']+=1; reasons[reason]+=1
                            if old: counts['legacy_unresolved']+=1
                        f.write(body)
                        if p%1000==0: print(f'  {rel}: {p}/{m["pages"]} recovered={counts["recovered"]}',flush=True)
                    require(next(md,None) is None and counts['pages']==m['pages'],'Page count differs')
                check_hash(doc/name,artifacts[name]); check_hash(safe_path(pdfs,rel),m['source_sha256'])
                if counts['recovered']:
                    shutil.copyfile(doc/raw,dest/raw)
                    shutil.copyfile(doc/parent,dest/'glyph-parent.json')
                    if outer: shutil.copyfile(doc/'source-manifest.json',dest/'source-manifest.json')
                    new={**m,'format':'pale-native-2','glyph_recovery':{'method':method,'font':spec,'pages':counts['recovered'],'parent_format':'compact' if outer else 'native','status':'candidate_unverified'}}
                    if atlas is not None: new['glyph_recovery']['atlas_chars']=chars
                    if font_identity is not None: new['glyph_recovery']['font_identity']=font_identity
                    new['artifacts']={p.name:digest(p) for p in dest.iterdir()}
                    dump(dest/'manifest.json',new)
                else:
                    (dest/name).unlink();(dest/'glyph-evidence.jsonl.gz').unlink()
            if not counts['recovered']:
                for n in artifacts: shutil.copyfile(doc/n,dest/n)
                shutil.copyfile(doc/parent,dest/parent)
            verify_one(stage,dest,pdfs)
            results.append({'source':rel,'pages':m['pages'],'targeted':bool(spec),**{k:counts[k] for k in ('recovered','legacy_candidates','legacy_recovered','legacy_unresolved','newly_detected','unresolved_suspect','identity_recovered')},'reasons':dict(reasons)})
            print(f'[{i}/{len(docs)}] recovered={counts["recovered"]} unresolved={counts["unresolved_suspect"]}: {rel}',flush=True)
        keys=('pages','recovered','legacy_candidates','legacy_recovered','legacy_unresolved','newly_detected','unresolved_suspect','identity_recovered')
        report={'method':method,'documents':len(docs),'target_documents':len(targets),**{k:sum(r[k] for r in results) for k in keys},'results':results,'note':'Candidate export. Unresolved pages retain baseline text, including any baseline corruption. Counts of unresolved suspects refer only to targeted PDFs. Original compact and earlier repair libraries are unchanged.'}
        dump(stage/'glyph-recovery-report.json',report); require(not out.exists(),'Output appeared during export');stage.rename(out)
    return report


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md glyph-recover');p.add_argument('path',type=Path);p.add_argument('--pdf-root',type=Path,required=True);p.add_argument('--probe',type=Path,required=True);p.add_argument('-o','--output',type=Path,required=True);p.add_argument('--expected',type=int);p.add_argument('--apply-candidates',action='store_true');p.add_argument('--atlas',type=Path,help='Enable audited atlas mapping policy')
    p.add_argument('--font-audit',type=Path,help='Enable source-verified glyph identity fallback for threshold-rejected pages')
    a=p.parse_args(argv)
    try:
        r=export_library(*(x.expanduser().resolve() for x in (a.path,a.pdf_root,a.probe,a.output)),a.expected,a.apply_candidates,a.atlas.expanduser().resolve() if a.atlas else None,a.font_audit.expanduser().resolve() if a.font_audit else None)
        print(json.dumps({k:v for k,v in r.items() if k!='results'},ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError,StopIteration) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
