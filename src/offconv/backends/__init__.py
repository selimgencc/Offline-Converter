"""Thin engine wrappers (Office COM, ffmpeg, PyMuPDF, Pillow, bsdtar, LibreOffice).

The core imports these modules lazily; a missing module simply means the
backend is reported as unavailable.
"""
