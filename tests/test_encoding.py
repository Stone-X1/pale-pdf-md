from pale_pdf_md.encoding import candidate, decode_line, suspect, SHIFT, PUNCT, CONTROL


def encode(s):
    reverse={v:k for k,v in (PUNCT|CONTROL).items()}
    return ''.join(reverse.get(c, chr(ord(c)-SHIFT) if '\u4e00'<=c<='\u9fff' else c) for c in s)


def test_shifted_page():
    lines=['这是一份用于测试的中文资料，记录了研究人员在今年的观察。', '在这个例子中，我们需要确认公司的数据是否可靠。', '研究人员认为，原始材料的内容和数字2014年都应当保留。']
    raw=[{'text':encode(l)} for l in lines]
    assert suspect(raw)
    assert candidate(raw)==lines
    assert candidate([{'text':l} for l in lines]) is None
    assert candidate(raw+[{'text':'ordinary English'}]) is None


def test_exact_mapping_and_controls():
    assert decode_line(encode('违约高峰会否来临。2014年，12.06亿元。'))[0]=='违约高峰会否来临。2014年，12.06亿元。'
    assert suspect([{'text':'abc\x14'}])
    assert candidate([{'text':'θθθ' }]*3) is None
    assert candidate([{'text':'θ is an angle.'}]*10) is None
