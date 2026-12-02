"""Escrever e marcar direto na página: o modo Escrever e o botão direito, sem painel, sem
área e sem "Aplicar". Cada ação vira uma versão do documento (Ctrl+Z desfaz)."""

import io
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from pypdf import PdfReader
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication
from reportlab.pdfgen import canvas as rl_canvas

from core.annotations import ListAnnotations
from ui import preferences as preferences_module
from ui.annotation_state import AnnotationState
from ui.document_session import DocumentSession
from ui.redaction_state import RedactionState
from ui.tasks import wait_for_tasks
from ui.viewer.pdf_viewer import PdfViewer


def _viewer(path) -> PdfViewer:
    QApplication.instance() or QApplication([])
    session = DocumentSession()
    session.open(str(path))
    viewer = PdfViewer(session, AnnotationState(), RedactionState())
    viewer.resize(800, 700)
    return viewer


@pytest.fixture(autouse=True)
def _preferences(monkeypatch):
    monkeypatch.setattr(preferences_module, "_current", preferences_module.Preferences())


@pytest.fixture
def viewer(make_pdf):
    viewer = _viewer(make_pdf("form.pdf", [(400, 300)]))
    yield viewer
    viewer.close_document()


@pytest.fixture
def paper(tmp_path):
    """Um formulário em papel: duas linhas para escrever e duas caixinhas de 12 pt."""
    path = tmp_path / "papel.pdf"
    canvas = rl_canvas.Canvas(str(path), pagesize=(400, 300))
    canvas.drawString(20, 252, "Nome:")
    canvas.line(70, 250, 380, 250)
    canvas.drawString(20, 222, "Cidade:")
    canvas.line(70, 220, 380, 220)
    canvas.rect(60, 150, 12, 12)
    canvas.rect(60, 120, 12, 12)
    canvas.showPage()
    canvas.save()
    viewer = _viewer(path)
    yield viewer
    viewer.close_document()


def _comments(viewer):
    return ListAnnotations().run(viewer.session.path())


def _screen(viewer, x, y):
    point = viewer._user_rect_to_screen(0, (x, y, x, y)).topLeft()
    return point.x(), point.y()


def _menu_texts(viewer, x, y):
    canvas = viewer._page_labels[0]
    sx, sy = _screen(viewer, x, y)
    origin = canvas.mapToGlobal(canvas.pixmap_offset().toPoint())
    return [a.text() for a in viewer._context_menu(origin + QPoint(round(sx), round(sy))).actions()]


def _type(viewer, text, ok=True):
    editor = viewer._write_editor[0]
    editor.setPlainText(text)
    editor.finished.emit(ok)
    assert wait_for_tasks()


def _click(viewer, x, y):
    sx, sy = _screen(viewer, x, y)
    viewer._on_canvas_pressed(sx, sy)
    viewer._on_canvas_released(sx, sy)


def _center(rect):
    return (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2


def test_the_right_click_menu_offers_write_marks_date_and_signature(viewer):
    texts = _menu_texts(viewer, 200, 150)
    assert texts[:6] == ["Escrever aqui", "Marcar com X", "Marcar com ✓", "Data de hoje aqui", "Assinar aqui", "Iniciais aqui"]


def test_written_text_is_an_editable_printable_comment_and_undoable(viewer):
    viewer._start_writing(0, *_screen(viewer, 50, 150))
    _type(viewer, "Ana Souza")

    (comment,) = _comments(viewer)
    assert (comment.kind, comment.content) == ("FreeText", "Ana Souza")
    annotation = PdfReader(viewer.session.path()).pages[0]["/Annots"][0].get_object()
    assert annotation["/IT"] == "/FreeTextTypeWriter" and annotation["/F"] == 4  # sai na impressão
    viewer.session.undo()
    assert _comments(viewer) == []


def test_escape_or_empty_text_writes_nothing(viewer):
    path = viewer.session.path()
    viewer._start_writing(0, *_screen(viewer, 50, 150))
    _type(viewer, "Ana", ok=False)
    viewer._start_writing(0, *_screen(viewer, 50, 150))
    _type(viewer, "")

    assert viewer._write_editor is None and viewer.session.path() == path


def test_shift_enter_writes_several_lines_and_ctrl_wheel_changes_the_letter(viewer):
    preferences_module.preferences().set_text_color("1a3d8f")
    viewer._start_writing(0, *_screen(viewer, 50, 200))
    editor = viewer._write_editor[0]
    wheel = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    editor.wheelEvent(wheel)
    editor.wheelEvent(wheel)
    _type(viewer, "Rua A, 10\nCentro")

    (comment,) = _comments(viewer)
    left, bottom, right, top = comment.rect
    assert comment.content == "Rua A, 10\nCentro"
    assert top - bottom == pytest.approx(14 * (1.25 + 1.2))  # duas linhas de 14 pt (12 + 2 dentes)
    assert preferences_module.preferences().text_size() == 14  # vale para os próximos
    assert "0.10" in str(PdfReader(viewer.session.path()).pages[0]["/Annots"][0].get_object()["/DA"])  # a cor escolhida


def test_marking_a_checkbox_fits_the_box_without_any_setting(paper):
    preferences_module.preferences().set_text_size(30)  # o tamanho do texto não importa na caixinha
    paper._mark_at(0, *_screen(paper, 62, 152), "X")  # perto do canto, não no centro

    assert wait_for_tasks()
    (mark,) = _comments(paper)
    assert _center(mark.rect) == pytest.approx((66, 156), abs=0.6)  # o centro da caixinha
    assert mark.rect[3] - mark.rect[1] < 20  # do tamanho dela, não 30 pt


def test_a_mark_away_from_boxes_is_centered_on_the_click(viewer):
    preferences_module.preferences().set_text_size(10)
    viewer._mark_at(0, *_screen(viewer, 100, 100), "X")

    assert wait_for_tasks()
    (comment,) = _comments(viewer)
    assert _center(comment.rect) == pytest.approx((100, 100), abs=0.5)
    assert comment.rect[3] - comment.rect[1] == pytest.approx(12.5)  # a linha de uma letra de 10 pt


def test_write_mode_click_on_a_box_marks_it_and_a_second_click_unmarks(paper):
    paper.set_write_mode(True)
    _click(paper, 66, 126)
    assert wait_for_tasks()
    (mark,) = _comments(paper)
    assert mark.content == "X"

    _click(paper, *_center(mark.rect))
    assert wait_for_tasks()
    assert _comments(paper) == []


def test_text_sits_on_the_line_and_tab_goes_to_the_next_field(paper):
    paper.set_write_mode(True)
    _click(paper, 150, 258)  # um pouco acima da linha do Nome
    editor = paper._write_editor[0]
    editor.setPlainText("Ana")
    editor.tabbed.emit(1)  # grava e vai para a linha da Cidade
    assert wait_for_tasks()
    QApplication.processEvents()
    paper._after_layout()  # o que o timer de layout faria depois de carregar a versão nova
    assert paper._write_editor is not None
    _type(paper, "Recife")

    name, city = sorted(_comments(paper), key=lambda c: -c.rect[1])
    assert (name.content, city.content) == ("Ana", "Recife")
    assert name.rect[1] < 250 + 1.5 < name.rect[1] + 12 * 0.5  # a base do texto na linha
    assert city.rect[0] == pytest.approx(71, abs=1.5)  # o Tab começa no início da linha
    assert 218 < city.rect[1] < 222


def test_write_mode_click_edits_and_drag_moves_written_text(viewer):
    viewer.set_write_mode(True)
    assert viewer.write_button.isChecked()
    _click(viewer, 60, 200)
    _type(viewer, "Ana")
    (written,) = _comments(viewer)

    # Clicar no texto escrito abre para editar, com o texto dele; Enter troca no mesmo lugar.
    inside = (written.rect[0] + 3, (written.rect[1] + written.rect[3]) / 2)
    _click(viewer, *inside)
    assert viewer._write_editor[0].text() == "Ana"
    _type(viewer, "Ana Souza")
    (edited,) = _comments(viewer)
    assert edited.content == "Ana Souza"
    assert (edited.rect[0], edited.rect[3]) == pytest.approx((written.rect[0], written.rect[3]))

    # Arrastar leva para outro lugar.
    sx, sy = _screen(viewer, *inside)
    tx, ty = _screen(viewer, inside[0] + 50, inside[1] - 40)
    viewer._on_canvas_pressed(sx, sy)
    viewer._on_canvas_moved(tx, ty)
    viewer._on_canvas_released(tx, ty)
    assert wait_for_tasks()
    (moved,) = _comments(viewer)
    assert (moved.rect[0], moved.rect[1]) == pytest.approx((edited.rect[0] + 50, edited.rect[1] - 40), abs=0.5)

    viewer.set_hand_mode(True)  # a mão e o Escrever não ficam ligados juntos
    assert not viewer.write_button.isChecked()


def test_right_click_on_a_comment_edits_recolors_or_deletes_it(viewer):
    viewer._start_writing(0, *_screen(viewer, 50, 150))
    _type(viewer, "Ana")
    (written,) = _comments(viewer)
    inside = (written.rect[0] + 3, (written.rect[1] + written.rect[3]) / 2)

    assert _menu_texts(viewer, *inside)[:3] == ["Editar texto", "Cor", "Apagar"]
    viewer._recolor_comment(0, viewer._comment_at(0, inside), "f44336")
    assert wait_for_tasks()
    assert "0.95" in str(PdfReader(viewer.session.path()).pages[0]["/Annots"][0].get_object()["/DA"])  # vermelho
    viewer._remove_comment(0, viewer._comment_at(0, inside))
    assert wait_for_tasks()
    assert _comments(viewer) == []


def test_today_and_signature_go_where_clicked(viewer):
    buffer = io.BytesIO()
    Image.new("RGBA", (200, 80), (0, 0, 200, 255)).save(buffer, "PNG")
    preferences_module.preferences().set_saved_image("signature", buffer.getvalue())

    viewer._write_today(0, *_screen(viewer, 50, 250))
    assert wait_for_tasks()
    viewer._sign_at(0, *_screen(viewer, 200, 100), "signature")
    assert wait_for_tasks()

    date, signature = sorted(_comments(viewer), key=lambda c: c.kind)
    assert date.kind == "FreeText" and len(date.content) == 10 and date.content.count("/") == 2
    assert signature.kind == "Stamp" and _center(signature.rect) == pytest.approx((200, 100), abs=0.5)
    width, height = signature.rect[2] - signature.rect[0], signature.rect[3] - signature.rect[1]
    assert height == pytest.approx(36) and width == pytest.approx(90)  # 3 letras de 12 pt, sem distorcer


def test_selected_text_is_highlighted_from_the_right_click(make_text_pdf):
    viewer = _viewer(make_text_pdf("text.pdf", [(80, 650, "texto para marcar")]))
    try:
        viewer.select_all_text()
        assert _menu_texts(viewer, 100, 655)[:3] == ["Realçar", "Sublinhar", "Riscar"]
        viewer._mark_selection("highlight")
        assert wait_for_tasks()
        assert [c.kind for c in _comments(viewer)] == ["Highlight"]
        assert viewer._text_selection is None
    finally:
        viewer.close_document()


def test_a_line_of_the_pdf_text_is_edited_in_place(make_text_pdf):
    viewer = _viewer(make_text_pdf("text.pdf", [(80, 650, "Nome antigo"), (80, 500, "outra linha")]))
    try:
        assert "Editar este texto" in _menu_texts(viewer, 100, 655)
        text, rect, size, bold = viewer._line_at(0, (100, 655))
        assert text == "Nome antigo" and size == pytest.approx(20, abs=3) and bold  # Helvetica-Bold
        viewer._edit_page_text(0, rect, size, "Nome novo e bem mais comprido", bold)
        assert wait_for_tasks()
        page_text = PdfReader(viewer.session.path()).pages[0].extract_text()
        assert "Nome novo e bem mais comprido" in page_text and "antigo" not in page_text
    finally:
        viewer.close_document()
