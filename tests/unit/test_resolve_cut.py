"""The cut-form rule for names sent back by a host (design m1.md 2.9): ``resolve_cut`` and the
page lookup that uses it, ``current_name``."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from pdfeditor.actions.base import FIELD_LIMIT, InvalidArgs, current_name, resolve_cut
from pdfeditor.core.session import DocumentSession

CUT = "x" * FIELD_LIMIT


def test_the_field_limit_is_1024() -> None:
    assert FIELD_LIMIT == 1024


@pytest.mark.parametrize("given", ["", "short", "y" * (FIELD_LIMIT - 1), "y" * (FIELD_LIMIT + 1)])
def test_a_value_not_of_the_cut_length_is_returned_as_given(given: str) -> None:
    assert resolve_cut(given, [CUT + "more"]) == given


def test_an_exact_name_is_returned_even_when_a_longer_one_shares_its_prefix() -> None:
    assert resolve_cut(CUT, [CUT, CUT + "tail"]) == CUT


def test_one_longer_name_with_the_cut_prefix_is_the_full_value() -> None:
    full = CUT + "and the rest"
    assert resolve_cut(CUT, ["other", full]) == full


def test_two_longer_names_with_the_cut_prefix_are_ambiguous() -> None:
    with pytest.raises(InvalidArgs) as caught:
        resolve_cut(CUT, [CUT + "A", CUT + "B"])
    assert caught.value.code == "INVALID_ARGS"
    assert caught.value.reason == "ambiguous_name"


def test_the_same_full_name_twice_is_one_match() -> None:
    full = CUT + "same"
    assert resolve_cut(CUT, [full, full]) == full


def test_no_longer_name_with_the_prefix_returns_the_value_given() -> None:
    # A name that differs inside the first 1,024 characters is not the full value.
    assert resolve_cut(CUT, ["unrelated " * 200, "x" * 1023 + "y" + "tail"]) == CUT


@pytest.fixture
def names_session(fixture_pdf: Callable[[str], Path], tmp_path: Path) -> Iterator[DocumentSession]:
    path = tmp_path / "adversarial_names.pdf"
    shutil.copy2(fixture_pdf("adversarial_names"), path)
    session = DocumentSession.open(path)
    yield session
    with session.lock:
        session.document.close()


def test_current_name_resolves_a_cut_name_on_its_page(names_session: DocumentSession) -> None:
    with names_session.lock:
        document = names_session.document
        assert current_name(document, 1, "q" * FIELD_LIMIT) == "q" * 2000
        assert current_name(document, 1, "short") == "short"
        assert current_name(document, 1, "") == ""


def test_current_name_refuses_a_cut_name_shared_by_two_comments(
    names_session: DocumentSession,
) -> None:
    with names_session.lock, pytest.raises(InvalidArgs):
        current_name(names_session.document, 0, "p" * FIELD_LIMIT)
