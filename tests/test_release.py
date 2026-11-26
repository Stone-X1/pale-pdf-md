import subprocess
from pathlib import Path
import pytest
from pale_pdf_md.release import ocr_status, verify_reading_library, dispatch
from pale_pdf_md.pipeline import run


def test_doctor_missing_engine(monkeypatch):
    monkeypatch.setattr('shutil.which', lambda _: None)
    assert not ocr_status()['ready']
    assert dispatch(['doctor']) == 0
    assert dispatch(['doctor','--require-ocr']) == 1


def test_doctor_language_check(monkeypatch):
    monkeypatch.setattr('shutil.which', lambda _: '/fake/tesseract')
    monkeypatch.setattr('subprocess.run', lambda *a, **k: subprocess.CompletedProcess(a,0,'List of available languages (2):\neng\nosd\n',''))
    assert ocr_status('eng')['ready']
    assert ocr_status('chi_sim+eng')['missing']==['chi_sim']


def test_preflight_no_artifacts(tmp_path):
    pdf=tmp_path/'test.pdf';pdf.touch()
    out=tmp_path/'out';ev=tmp_path/'evidence'
    with pytest.raises(ValueError,match='Invalid reading settings'):
        run(pdf,out,ev,max_chars=2)
    assert not out.exists() and not ev.exists()


def test_verify_missing(tmp_path):
    assert dispatch(['verify-reading',str(tmp_path)])==1
