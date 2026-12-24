"""Extract text from a PDF (all pages)."""
import logging
import sys

from pypdf import PdfReader

logging.getLogger("pypdf").setLevel(logging.CRITICAL)


def pdf_text(path):
    try:
        return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
    except Exception as e:  # unreadable/encrypted
        return ""


if __name__ == "__main__":
    print(pdf_text(sys.argv[1]))
