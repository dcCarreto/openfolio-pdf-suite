"""As páginas pelas miniaturas: o botão direito (girar, duplicar, em branco, excluir, extrair) e
PDFs soltos sobre elas, sem abrir Organizar."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from pypdf import PdfReader
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QFileDialog

from ui.annotation_state import AnnotationState
from ui.document_session import DocumentSession
from ui.redaction_state import RedactionState
from ui.tasks import wait_for_tasks
from ui.viewer.pdf_viewer import PdfViewer, format_page_list


@pytest.fixture
def viewer(make_pdf):
    QApplication.instance() or QApplication([])
    session = DocumentSession()
    session.open(str(make_pdf("doc.pdf", [(100, 100), (200, 200), (300, 300)])))
    viewer = PdfViewer(session, AnnotationState(), RedactionState())
    viewer.resize(800, 700)
    yield viewer
    viewer.close_document()


def _pages(path):
    """(largura, giro) de cada página: as larguras de make_pdf identificam a página de origem."""
    return [(round(float(page.mediabox.width)), page.rotation) for page in PdfReader(str(path)).pages]


def test_rotate_duplicate_blank_and_delete_from_the_thumbnails(viewer):
    viewer._arrange_pages([1], rotate=90)
    assert wait_for_tasks()
    assert _pages(viewer.session.path()) == [(100, 0), (200, 90), (300, 0)]

    viewer._arrange_pages([0], duplicate=True)
    assert wait_for_tasks()
    assert [w for w, _r in _pages(viewer.session.path())] == [100, 100, 200, 300]

    viewer._arrange_pages([1], blank_after=True)
    assert wait_for_tasks()
    assert len(_pages(viewer.session.path())) == 5

    viewer._arrange_pages([0, 1, 2], delete=True)  # as duas de 100 e a em branco
    assert wait_for_tasks()
    assert [w for w, _r in _pages(viewer.session.path())] == [200, 300]

    viewer.session.undo()  # cada passo é uma versão
    assert len(_pages(viewer.session.path())) == 5


def test_extract_saves_the_pages_to_a_new_file(viewer, tmp_path, monkeypatch):
    target = tmp_path / "extraido.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(target), ""))
    path = viewer.session.path()
    viewer._extract_pages([0, 2])

    assert wait_for_tasks()
    assert [w for w, _r in _pages(target)] == [100, 300]
    assert viewer.session.path() == path  # o documento aberto não muda


def test_dropped_pdfs_go_in_where_they_were_dropped_in_one_version(viewer, make_pdf):
    first, second = make_pdf("a.pdf", [(410, 410)]), make_pdf("b.pdf", [(420, 420), (430, 430)])
    viewer._insert_pdfs([str(first), str(second)], 1)

    assert wait_for_tasks()
    assert [w for w, _r in _pages(viewer.session.path())] == [100, 410, 420, 430, 200, 300]
    viewer.session.undo()
    assert len(_pages(viewer.session.path())) == 3


def test_thumbnails_tell_which_pages_and_where_a_drop_lands(viewer):
    thumbnails = viewer.thumbnail_list
    thumbnails.menu_requested.disconnect(viewer._show_pages_menu)  # o menu de verdade esperaria um clique
    asked = []
    thumbnails.menu_requested.connect(lambda pages, _point: asked.append(pages))
    second = thumbnails.visualItemRect(thumbnails.item(1))
    thumbnails._on_menu_requested(second.center())
    thumbnails.item(0).setSelected(True)
    thumbnails.item(1).setSelected(True)
    thumbnails._on_menu_requested(second.center())

    assert asked == [[1], [0, 1]]
    assert thumbnails.drop_index(second.topLeft() + QPoint(5, 5)) == 1  # metade de cima: antes
    assert thumbnails.drop_index(second.bottomLeft() - QPoint(-5, 5)) == 2  # metade de baixo: depois


def test_page_lists_are_written_as_ranges():
    assert format_page_list([0, 1, 2, 4, 6, 7]) == "1-3, 5, 7-8"
