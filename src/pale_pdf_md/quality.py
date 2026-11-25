"""Read-only, reproducible diagnostics; signals are not proof of corruption."""
from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import unicodedata

import pymupdf as fitz
from .cli import GARBLED, check_space, dump, escape_md
from .encoding import BAD_CONTROL, MARKERS, candidate, decode_line
from .library import documents, metadata, records, safe_path, check_hash, require, verify_one
from .repair import sections, repair_info

PRIVATE = re.compile(r'[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]')
C1 = re.compile(r'[\x80-\x9f]')
SCRIPTS = {
    'han': re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]'),
    'latin': re.compile(r'[A-Za-z\u00c0-\u024f]'),
    'cyrillic': re.compile(r'[\u0400-\u052f]'),
    'greek': re.compile(r'[\u0370-\u03ff]'),
    'arabic': re.compile(r'[\u0600-\u06ff]'),
    'hangul': re.compile(r'[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]'),
    'kana': re.compile(r'[\u3040-\u30ff]'),
}
# Priority is for diagnostic sampling, not a claim of severity or accuracy.
PRIORITY = ('replacement', 'private_use', 'control', 'partial_shift_signature',
            'marker_only', 'ascii_symbol_line', 'historical_flag_only',
            'c1_control', 'ocr_failed_or_empty', 'no_native_text', 'layout_flag')


def classify(record):
    texts = [l['text'] for l in record['lines']]
    text = '\n'.join(texts)
    flags = set(record['flags'])
    hits = {'control': BAD_CONTROL.findall(text), 'private_use': PRIVATE.findall(text),
            'replacement': re.findall('\ufffd', text), 'shift_marker': MARKERS.findall(text),
            'c1_control': C1.findall(text)}
    legacy = bool(hits['control'] or hits['private_use'] or hits['replacement'] or len(hits['shift_marker']) >= 3)
    decoded = candidate(record['lines']) if legacy else None
    state = 'shift_candidate' if decoded else 'other_suspect' if legacy or 'suspect_encoding' in flags else 'not_legacy_suspect'
    reasons = []
    if not decoded:
        reasons += [k for k in ('control','private_use','replacement') if hits[k]]
        if len(hits['shift_marker']) >= 3:
            # Mixed/short signatures are hints for research, never auto-decoded.
            partial = any(d and d[1]>=12 and d[2]>=.7*d[1] for t in texts if MARKERS.search(t) for d in [decode_line(t)])
            reasons.append('partial_shift_signature' if partial else 'marker_only')
        if any(GARBLED.fullmatch(t) and len(set(t))>12 for t in texts): reasons.append('ascii_symbol_line')
        if state=='other_suspect' and not reasons: reasons.append('historical_flag_only')
    if hits['c1_control']: reasons.append('c1_control')
    if flags & {'ocr_failed','ocr_empty'}: reasons.append('ocr_failed_or_empty')
    if not text.strip(): reasons.append('no_native_text')
    if flags & {'possible_columns_or_table','rotated_text','overlapping_text'}: reasons.append('layout_flag')
    reasons = [k for k in PRIORITY if k in reasons]
    # Additional signals are counted separately, so the historical 28,723 can be reconciled.
    return state, reasons, hits, text


def describe_chars(counts, limit=30):
    return [{'codepoint':f'U+{ord(c):04X}', 'name':unicodedata.name(c,'UNNAMED'), 'count':n} for c,n in counts.most_common(limit)]


def quality_audit(root, pdfs, out, expected=None, per_group=6, limit=72, seed=2026):
    require(1<=per_group<=30 and 1<=limit<=150,'Invalid sample limits')
    require(pdfs.is_dir(),'PDF root does not exist')
    require(not out.exists() and not out.is_symlink(),'Output must be a new directory')
    require(all(not out.is_relative_to(p) and not p.is_relative_to(out) for p in (root,pdfs)), 'Output must be disjoint from inputs')
    require(not any(out.is_relative_to(p.resolve()) for p in (Path.home()/'Documents',Path.home()/'Desktop',Path.home()/'Library'/'Mobile Documents')),'Choose a local output outside potentially synced folders')
    docs=documents(root); require(expected is None or len(docs)==expected,'Unexpected document count')
    rng=random.Random(seed); totals=Counter(); primary=Counter(); extra_primary=Counter(); signals=Counter(); chars=defaultdict(Counter); clusters=Counter(); affected=[]
    # One reservoir per reason+document, later sampled in round-robin order.
    buckets=defaultdict(list); seen=Counter(); entries=[]
    out.parent.mkdir(parents=True,exist_ok=True); check_space(out.parent,5)
    with tempfile.TemporaryDirectory(prefix='.quality-',dir=out.parent) as tmp:
        stage=Path(tmp)/'audit'; stage.mkdir()
        with (stage/'findings.jsonl').open('w',encoding='utf-8') as f:
            for i,doc in enumerate(docs,1):
                m,_,artifacts,raw,rel=metadata(root,doc)
                check_hash(safe_path(doc,raw),artifacts[raw]); check_hash(safe_path(doc,m['markdown']),artifacts[m['markdown']])
                _, log=repair_info(doc,m)
                local=Counter(); local_primary=Counter(); count=0
                for count,r in enumerate(records(doc,raw),1):
                    require(r['page']==count,'Page sequence mismatch')
                    state,reasons,hits,text=classify(r); local['pages']+=1; local[state]+=1
                    if count in log:
                        require(state=='shift_candidate','Repair log no longer matches detector'); local['applied_shift']+=1
                    if state=='shift_candidate': continue # already handled by encoding-repair, counted separately
                    if not reasons: continue
                    legacy=state=='other_suspect'; group=reasons[0]
                    if legacy:
                        primary[group]+=1; local_primary[group]+=1
                        clusters['+'.join(reasons)]+=1
                    else: extra_primary[group]+=1
                    signals.update(reasons)
                    for k,cs in hits.items(): chars[k].update(cs)
                    item={'source':rel,'page':count,'state':state,'primary':group,'signals':reasons,
                          'old_flags':r['flags'],'native_chars':len(text),'ocr_present':bool(r.get('ocr_text')),
                          'signal_counts':{k:len(v) for k,v in hits.items() if v},
                          'scripts':{k:len(p.findall(text)) for k,p in SCRIPTS.items()}}
                    f.write(json.dumps(item,ensure_ascii=False)+'\n')
                    # Prioritize historical other_suspect, but sample additional signals separately.
                    key=(('legacy' if legacy else 'additional')+'/'+group,doc)
                    seen[key]+=1; bucket=buckets[key]
                    if len(bucket)<per_group: bucket.append(item)
                    elif (j:=rng.randrange(seen[key]))<per_group: bucket[j]=item
                require(count==m['pages'],'Page count mismatch')
                require(local['applied_shift']==len(log),'Repair log page count mismatch')
                totals.update(local)
                if local['other_suspect'] or local['shift_candidate']: affected.append({'source':rel,**dict(local),'primary':dict(local_primary)})
                print(f'[{i}/{len(docs)}] other={local["other_suspect"]} known={local["shift_candidate"]}: {rel}',flush=True)
        # One sample per document first; groups share the global budget in round-robin order.
        by_group=defaultdict(list)
        for (group,doc),bucket in buckets.items(): by_group[group].append((doc,bucket))
        queues={}
        for group,items in sorted(by_group.items()):
            rng.shuffle(items); queues[group]=[(doc,item) for j in range(per_group) for doc,b in items if j<len(b) for item in [b[j]]][:per_group]
        groups=sorted(queues,key=lambda k:(not k.startswith('legacy/'),PRIORITY.index(k.split('/')[1])))
        selected=defaultdict(dict); chosen=0
        for j in range(per_group):
            for group in groups:
                if chosen>=limit: break
                if j<len(queues[group]):
                    doc,item=queues[group][j]; selected[doc][item['page']]=item; chosen+=1
        for doc,wanted in sorted(selected.items()):
            check_space(stage,5)
            m,_,_,raw,rel=metadata(root,doc); verify_one(root,doc,pdfs)
            bodies={p:b for p,b in sections(doc/m['markdown']) if p in wanted}
            with fitz.open(safe_path(pdfs,rel)) as pdf:
                for r in records(doc,raw):
                    page=r['page']
                    if page not in wanted: continue
                    label=f'{len(entries)+1:04d}'
                    pdf[page-1].get_pixmap(dpi=150,alpha=False).save(str(stage/(label+'.png')))
                    (stage/(label+'.md')).write_text(bodies[page],encoding='utf-8')
                    dump(stage/(label+'.json'),r)
                    entries.append({**wanted[page],'image':label+'.png','markdown':label+'.md','record':label+'.json'})
        report={'schema':'pale-quality-audit-1','documents':len(docs),**{k:totals[k] for k in ('pages','shift_candidate','applied_shift','other_suspect','not_legacy_suspect')},
                'legacy_primary_counts':dict(primary),'additional_primary_counts':dict(extra_primary),'signal_counts_including_overlaps':dict(signals),
                'legacy_signature_counts':dict(clusters.most_common()),'top_codepoints':{k:describe_chars(v) for k,v in chars.items()},
                'affected_documents':sorted(affected,key=lambda d:-d.get('other_suspect',0)), 'sampled':len(entries),'seed':seed,'samples':entries,
                'note':'Diagnostic signals only. No OCR, no corrections, no accuracy estimate. Historical candidates counted from immutable records; known shift pages excluded from other-signal sampling. PDF hashes verified for sampled documents only.'}
        require(sum(primary.values())==totals['other_suspect'],'Classification count mismatch')
        dump(stage/'report.json',report)
        lines=['# Text quality audit','',f'Documents: {len(docs)}; pages: {totals["pages"]}; other suspect: {totals["other_suspect"]}; applied known shift: {totals["applied_shift"]}.','', 'Signals are not confirmed errors. Primary groups are mutually exclusive within each population.','', '## Historical other-suspect groups','']
        lines += [f'- {k}: {v:,}' for k,v in primary.most_common()]
        lines += ['', '## Additional signals outside historical group','']+[f'- {k}: {v:,}' for k,v in extra_primary.most_common()]
        lines += ['', '## Diagnostic samples','']
        for e in entries:
            lines += [f'### {escape_md(e["source"])} — p. {e["page"]} ({e["primary"]})', f'- [Original image]({e["image"]}) · [Current Markdown]({e["markdown"]}) · [Raw record]({e["record"]})', '- Verdict: pending','']
        (stage/'INDEX.md').write_text('\n'.join(lines),encoding='utf-8')
        require(not out.exists(),'Output appeared during audit'); stage.rename(out)
    return report


def dispatch(argv):
    p=argparse.ArgumentParser(prog='pale-pdf-md quality-audit')
    p.add_argument('path',type=Path); p.add_argument('--pdf-root',type=Path,required=True); p.add_argument('-o','--output',type=Path,required=True)
    p.add_argument('--expected',type=int); p.add_argument('--per-group',type=int,default=6); p.add_argument('--limit',type=int,default=72); p.add_argument('--seed',type=int,default=2026)
    a=p.parse_args(argv)
    try:
        r=quality_audit(a.path.expanduser().resolve(),a.pdf_root.expanduser().resolve(),a.output.expanduser().resolve(),a.expected,a.per_group,a.limit,a.seed)
        print(json.dumps({k:r[k] for k in ('documents','pages','shift_candidate','applied_shift','other_suspect','legacy_primary_counts','additional_primary_counts','sampled')},ensure_ascii=False,indent=2)); return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,EOFError) as e:
        print(f'Error: {e}',file=sys.stderr); return 1
