"""The page-text size gate: count a page's characters before its text is built (issue #1026).

MuPDF builds a page's structured text in C, and PyMuPDF then expands every character into Python
objects. The expansion is the expensive part (about 650 bytes a character at the peak, all under
the engine lock), so the count is taken from MuPDF's own text page before the expansion starts.
The cost that remains is the C text page itself, which is built in full before the count. Bounding
that needs a custom MuPDF device, which PyMuPDF does not expose (issue-1026 2.4), so a refused page
has still been built once in C. Measured on a 2,000 by 2,000 pt page of 200,000 characters: the
count (``extractText``) takes 0.04 s, the full rawdict build 0.52 s and
``text_page(with_chars=True)`` 1.55 s. The limit is read at call time so tests can lower it.
"""

from __future__ import annotations

import pymupdf

from pdfeditor.engine import base


def checked_textpage(fz: pymupdf.Page, flags: int) -> pymupdf.TextPage:
    """MuPDF's text page for ``fz``, or :class:`TextTooLarge` when its text is over the limit.

    The count is the length of the plain text MuPDF would extract, so it measures the same thing
    as the characters the caller would keep. The returned text page is meant to be passed on as
    ``get_text(..., textpage=tp)``, so MuPDF does not lay out the page a second time.
    """
    tp = fz.get_textpage(flags=flags)
    chars = len(tp.extractText())
    limit = base.MAX_PAGE_TEXT_CHARS
    if chars > limit:
        raise base.TextTooLarge(fz.number, chars, limit)
    return tp
