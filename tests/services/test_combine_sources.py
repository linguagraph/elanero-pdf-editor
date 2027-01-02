from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.jobs import Cancelled, CancelToken
from pdfeditor.engine.registry import get_engine
from pdfeditor.services.assembly import MergeSource, describe_source, merge
from pdfeditor.services.pages import move_order
from tests.hostcheck import record

ENGINE = get_engine()


def describe(path: Path, password: str | None = None):
    with ENGINE_LOCK:
        return describe_source(ENGINE, path, 100, 150, password)


def test_describe_pdf_counts_pages_and_previews(fixture_pdf) -> None:
    info = describe(fixture_pdf("outline"))
    assert info.page_count == 6 and not info.locked and info.error == ""
    assert info.preview is not None
    assert info.preview.width <= 100 and info.preview.height <= 150
    assert max(info.preview.width, info.preview.height * 100 / 150) >= 99


def test_describe_encrypted_needs_the_password(fixture_pdf) -> None:
    path = fixture_pdf("encrypted")
    for password in (None, "nope"):
        info = describe(path, password)
        assert info.locked and info.page_count == 0 and info.error == ""
    info = describe(path, "user")
    assert not info.locked and info.page_count == 1 and info.preview is not None


def test_describe_reports_unreadable_files(tmp_path: Path) -> None:
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf at all")
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    for path in (junk, empty, tmp_path / "missing.pdf"):
        info = describe(path)
        assert info.error and info.page_count == 0 and not info.locked, path.name
    assert describe(tmp_path / "missing.pdf").error == "file not found"


def test_describe_image_is_one_page(tmp_path: Path) -> None:
    good = tmp_path / "cover.png"
    Image.new("RGB", (120, 160), (0, 0, 200)).save(good)
    info = describe(good)
    assert info.page_count == 1 and info.error == "" and info.preview is not None
    bad = tmp_path / "garbage.png"
    bad.write_bytes(b"this is not an image")
    info = describe(bad)
    assert info.error == "this file is named .png but holds neither a PDF nor an image"
    assert info.page_count == 0
    torn = tmp_path / "torn.png"
    torn.write_bytes(b"\x89PNG\r\n\x1a\n" + b"junk" * 8)  # an image signature, no image
    info = describe(torn)
    assert info.error == "this image can't be read" and info.page_count == 0


def test_preview_and_merge_refuse_the_same_content(tmp_path: Path, fixture_pdf) -> None:
    from pdfeditor.services.assembly import SourceKindError

    svg = tmp_path / "x.png"
    svg.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    text = tmp_path / "y.pdf"
    text.write_text("just some words, no PDF in them")
    empty = tmp_path / "z.pdf"
    empty.write_bytes(b"")
    for path in (svg, text, empty):
        info = describe(path)
        assert info.error.startswith("this file is named ") and info.preview is None, path.name
        with ENGINE_LOCK, pytest.raises(SourceKindError) as caught:
            merge(ENGINE, [MergeSource(path)])
        assert info.error == f"this file is {caught.value.detail}", path.name


def test_merge_progress_and_cancel(fixture_pdf) -> None:
    sources = [MergeSource(fixture_pdf("outline")), MergeSource(fixture_pdf("report"))]
    seen: list[tuple[int, int]] = []
    with ENGINE_LOCK:
        doc = merge(ENGINE, sources, True, None, lambda d, t: seen.append((d, t)))
        doc.close()
    assert seen == [(1, 2), (2, 2)]
    token = CancelToken()
    token.cancel()
    with ENGINE_LOCK, pytest.raises(Cancelled):
        merge(ENGINE, sources, True, token)


def _image_bytes(fmt: str, pnginfo=None) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(buf, format=fmt, pnginfo=pnginfo)
    return buf.getvalue()


def _png_with_pdf_text() -> bytes:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("note", "see %PDF-1.7 spec")  # a PDF header inside the image's metadata
    return _image_bytes("PNG", info)


_IMAGE_CASES = [
    pytest.param("cover.png", _image_bytes("PNG"), id="png"),
    pytest.param("cover.jpg", _image_bytes("JPEG"), id="jpg"),
    pytest.param("cover.gif", _image_bytes("GIF"), id="gif"),
    pytest.param("cover.bmp", _image_bytes("BMP"), id="bmp"),
    pytest.param("cover.tif", _image_bytes("TIFF"), id="tif"),
    # WEBP is not here: MuPDF 1.28.7 opens it under the "png" hint but cannot convert it, so it
    # stays refused as it was on main (issue #1096, open question Q2).
    pytest.param("cover.png", _png_with_pdf_text(), id="png-with-pdf-text"),
]


@pytest.mark.parametrize(("name", "data"), _IMAGE_CASES)
def test_merged_file_round_trips(fixture_pdf, tmp_path: Path, name: str, data: bytes) -> None:
    image = tmp_path / name
    image.write_bytes(data)
    sources = [MergeSource(image), MergeSource(fixture_pdf("outline"), [0, 2])]
    out = tmp_path / "merged.pdf"
    with ENGINE_LOCK:
        doc = merge(ENGINE, sources, True)
        try:
            doc.save(out)
        finally:
            doc.close()
    with ENGINE_LOCK:
        again = ENGINE.open(out)
        try:
            assert again.page_count == 3
        finally:
            again.close()
    record("page_count_pikepdf", out, pages=3)
    record("first_page_not_blank_pdfium", out)


def test_move_order() -> None:
    assert move_order(5, [0], 3) == ([1, 2, 0, 3, 4], [2])
    assert move_order(5, [3, 4], 0) == ([3, 4, 0, 1, 2], [0, 1])
    assert move_order(3, [1], 1) == ([0, 1, 2], [1])
    assert move_order(3, [0], 3) == ([1, 2, 0], [2])


def _header_png(path: Path, width: int, height: int) -> Path:
    """A PNG that declares ``width`` by ``height`` and carries no picture data (issue #1054)."""
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr))
    return path


def test_sniff_kind_reads_content_not_name() -> None:
    from pdfeditor.services.assembly import SourceKind, sniff_kind

    assert sniff_kind(b"%PDF-1.7\n") is SourceKind.PDF
    assert sniff_kind(b"leading junk\n%PDF-1.4") is SourceKind.PDF  # a reader accepts junk first
    assert sniff_kind(b"\x89PNG\r\n\x1a\n....") is SourceKind.IMAGE
    assert sniff_kind(b"\xff\xd8\xff\xe0....") is SourceKind.IMAGE
    assert sniff_kind(b"GIF89a....") is SourceKind.IMAGE
    assert sniff_kind(b"BM....") is SourceKind.IMAGE
    assert sniff_kind(b"II*\x00....") is SourceKind.IMAGE
    assert sniff_kind(b"MM\x00*....") is SourceKind.IMAGE
    assert sniff_kind(b"RIFF\x00\x00\x00\x00WEBPVP8 ") is SourceKind.IMAGE
    assert sniff_kind(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None
    assert sniff_kind(b"") is None
    assert sniff_kind(b"\x89PN") is None  # short input is not a magic
    assert sniff_kind(b"x" * 2000 + b"%PDF-1.7") is None  # past the 1 KiB the check reads
    # An image that carries "%PDF-" in its metadata is an image: the signature is checked first.
    assert sniff_kind(b"\x89PNG\r\n\x1a\n" + b"tEXt see %PDF-1.7 spec") is SourceKind.IMAGE
    assert sniff_kind(b"\xff\xd8\xff\xe0 COM %PDF-1.4") is SourceKind.IMAGE
    assert sniff_kind(b"BM%PDF-1.7") is SourceKind.IMAGE
    assert sniff_kind(b"%PDF-1.7 spec") is SourceKind.PDF


def test_merge_refuses_an_image_named_pdf_before_any_engine_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfeditor.services.assembly import SourceKindError

    _header_png(tmp_path / "x.pdf", 8000, 6000)  # 48 MP, header only
    opened: list[Path] = []
    monkeypatch.setattr(ENGINE, "open", lambda p, *a, **k: opened.append(Path(p)))
    with ENGINE_LOCK, pytest.raises(SourceKindError) as caught:
        merge(ENGINE, [MergeSource(tmp_path / "x.pdf")])
    assert caught.value.index == 0
    assert "named .pdf but holds an image" in str(caught.value)
    assert opened == []


def test_merge_refuses_pdfs_named_as_images(fixture_pdf, tmp_path: Path) -> None:
    from pdfeditor.services.assembly import SourceKindError

    plain = tmp_path / "y.png"
    plain.write_bytes(fixture_pdf("outline").read_bytes())  # three-plus pages, named .png
    locked = tmp_path / "z.png"
    locked.write_bytes(fixture_pdf("encrypted").read_bytes())  # owner password only (AES-256)
    for path in (plain, locked):
        with ENGINE_LOCK, pytest.raises(SourceKindError) as caught:
            merge(ENGINE, [MergeSource(path)])
        assert "named .png but holds a PDF" in str(caught.value), path.name


def test_describe_reports_a_content_mismatch(tmp_path: Path) -> None:
    info = describe(_header_png(tmp_path / "x.pdf", 8000, 6000))
    assert info.error == "this file is named .pdf but holds an image" and info.page_count == 0
