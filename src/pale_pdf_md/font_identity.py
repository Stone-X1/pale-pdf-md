"""Resource-scoped glyph identity evidence; not a general Unicode inference engine."""
from collections import Counter
from .library import require, read_json


def identity_matches(lines, proof, font):
    """Require full two-way visible glyph correspondence and exact raw line replay."""
    raw, trace = proof['raw'], proof['trace']
    rebuilt=[]; positions=set(); explicit=Counter(); visible=Counter()
    for line in raw:
        chars=[]
        for span in line['spans']:
            if span['font']!=font: return False
            for c, syn, origin, _ in span['chars']:
                if syn is True:
                    if c!=' ': return False
                elif syn is False:
                    pos=tuple(round(x,2) for x in origin)
                    if pos in positions or ord(c)==0: return False
                    positions.add(pos); explicit[pos+(ord(c),)]+=1
                else: return False
                chars.append((c,syn))
        if chars:
            rebuilt.append({'text':''.join(c for c,_ in chars), 'synthetic':[i for i,(_,s) in enumerate(chars) if s is True], 'unknown_space':[], 'bbox':list(line['bbox']), 'dir':list(line['dir']), 'size':max(s['size'] for s in line['spans']), 'fonts':[font]})
    for span in trace:
        if span['font']!=font or span.get('type',0) not in (0,1) or span.get('opacity',1)<=0: return False
        for _, gid, origin, _ in span['chars']:
            if gid<=0: return False
            visible[tuple(round(x,2) for x in origin)+(gid,)]+=1
    return bool(explicit) and explicit==visible and rebuilt==lines


def audit_specs(folder, targets):
    report=read_json(folder/'report.json')
    require(report['schema']=='pale-font-map-audit-1','Wrong font audit schema')
    specs={d['source']:d for d in report['results']}
    require(len(specs)==len(report['results']) and set(specs)==set(targets),'Font audit inventory mismatch')
    return specs


def validate_font(pdf, spec, audited, chars):
    from .font_audit import font_index
    from .glyph_probe import collect
    from .glyph_recovery import raw_evidence, decode_evidence, ATLAS_METHOD
    idx, info=font_index(pdf,spec)
    require(info['status']=='no_unicode_cmap' and not idx and info['pdf_to_unicode']==['null','null'] and info['pdf_encoding']==['name','/Identity-H'],'Unsupported font identity policy')
    require(info['font_sha256']==audited['font']['font_sha256'] and info['xref']==audited['font']['xref'] and info['basefont']==audited['font']['basefont'],'Font audit resource changed')
    anchors=audited['anchor_pages']
    require(len(set(anchors))>=3 and len(anchors)<=8,'Insufficient independent anchor pages')
    for p in anchors:
        require(isinstance(p,int) and 1<=p<=len(pdf),'Invalid anchor page')
        page=pdf[p-1]
        require([list(x) for x in page.get_fonts(full=True)]==[spec['resource']],'Anchor font mismatch')
        lines=raw_evidence(page); raw,trace=collect(page)
        require(decode_evidence(lines,spec['name'],ATLAS_METHOD,chars)[0] is not None and identity_matches(lines,{'raw':raw,'trace':trace},spec['name']),'Anchor identity not confirmed')
    return {'sha256':info['font_sha256'],'anchors':anchors,'policy':'no-cmap-identity-h-v1'}
