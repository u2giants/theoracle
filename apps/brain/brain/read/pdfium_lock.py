"""Serialize native PDFium calls across the process, including across documents."""

from threading import Lock

pdfium_lock = Lock()
