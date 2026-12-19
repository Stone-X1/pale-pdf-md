"""Generate and verify a two-page PDF conversion using entirely synthetic text."""

from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp

import pymupdf


def main() -> None:
    root = Path(mkdtemp(prefix="pale-pdf-md-demo-"))
    source = root / "A field guide.pdf"
    publication = root / "Reading"
    samples = (
        "The observatory opens just before dawn.",
        "Bring a pencil and record the sky conditions.",
    )

    with pymupdf.open() as document:
        for heading, sentence in zip(("Before dawn", "Field notes"), samples):
            page = document.new_page()
            page.insert_text((72, 72), heading, fontsize=20)
            page.insert_text((72, 108), sentence, fontsize=12)
        document.save(source)

    input_digest = sha256(source.read_bytes()).digest()
    cli = [sys.executable, "-m", "pale_pdf_md.cli"]
    subprocess.run(
        cli + ["convert-reading", str(source), "-o", str(publication),
               "--ocr", "off", "--expected", "1"],
        check=True,
    )
    subprocess.run(cli + ["verify-reading", str(publication)], check=True)

    index = publication / "Notes" / "00-阅读目录.md"
    note = publication / "Notes" / "A field guide.md"
    if not index.is_file():
        raise SystemExit(f"Missing generated index: {index}")
    markdown = note.read_text(encoding="utf-8")
    for sentence in samples:
        if sentence not in markdown:
            raise SystemExit(f"Missing converted sentence: {sentence}")
    if sha256(source.read_bytes()).digest() != input_digest:
        raise SystemExit("Source PDF unexpectedly changed.")

    print(f"Open this Markdown export: {note}")
    print(f"Open this index in Obsidian: {index}")


if __name__ == "__main__":
    main()
