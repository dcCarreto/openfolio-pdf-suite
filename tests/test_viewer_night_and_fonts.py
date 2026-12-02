"""Modo noturno, a rotação da tela lembrada por documento e a fonte de reserva (CJK)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from core import fonts
from ui import preferences as preferences_module
from ui.annotation_state import AnnotationState
from ui.document_session import DocumentSession
from ui.redaction_state import RedactionState
from ui.viewer.page_canvas import PageCanvas
from ui.viewer.pdf_viewer import PdfViewer


@pytest.fixture(autouse=True)
def _preferences(monkeypatch):
    monkeypatch.setattr(preferences_module, "_current", preferences_module.Preferences())
    monkeypatch.setattr(PageCanvas, "night", False)


def _viewer(path) -> PdfViewer:
    QApplication.instance() or QApplication([])
    session = DocumentSession()
    session.open(str(path))
    viewer = PdfViewer(session, AnnotationState(), RedactionState())
    viewer.resize(800, 700)
    viewer.show()
    return viewer


def test_night_mode_darkens_the_page_on_screen_and_is_remembered(make_pdf):
    viewer = _viewer(make_pdf("doc.pdf", [(300, 300)]))
    try:
        canvas = viewer._page_labels[0]
        center = canvas.pixmap_offset().toPoint() + canvas.pixmap().rect().center() / canvas.pixmap().devicePixelRatio()
        assert canvas.grab().toImage().pixelColor(center).lightness() > 200  # papel branco
        viewer.night_action.trigger()
        assert canvas.grab().toImage().pixelColor(center).lightness() < 50  # papel escuro
        assert preferences_module.preferences().night_mode()
        viewer.set_night_mode(False)
        assert not viewer.night_action.isChecked() and not PageCanvas.night
    finally:
        viewer.close_document()


def test_the_screen_rotation_comes_back_with_the_document(make_pdf):
    path = make_pdf("doc.pdf", [(300, 500)])
    viewer = _viewer(path)
    viewer._rotate_view()
    viewer.close_document()  # guarda onde parou, com a rotação

    again = _viewer(path)
    try:
        assert again._view_rotation == 90
    finally:
        again.close_document()


def test_characters_the_font_lacks_go_to_the_fallback(monkeypatch):
    fonts.register_fonts()
    monkeypatch.setattr(fonts, "_fallback", True)  # como se o sistema tivesse uma fonte CJK
    monkeypatch.setattr(fonts, "_has_glyph", lambda font, char: font == fonts.FALLBACK or ord(char) < 0x3000)
    assert fonts.text_runs("Nome: 王小明 ok", fonts.SANS) == [
        ("Nome: ", fonts.SANS),
        ("王小明", fonts.FALLBACK),
        (" ok", fonts.SANS),
    ]
    monkeypatch.setattr(fonts, "_fallback", False)  # sem nenhuma no sistema: como antes, uma fonte só
    assert fonts.text_runs("王", fonts.SANS) == [("王", fonts.SANS)]
