"""Estado compartilhado da ferramenta de anotações: ferramenta/cor ativas e pendentes."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

if TYPE_CHECKING:  # o módulo traz o pypdf e o reportlab, que a janela não precisa para abrir
    from core.annotations import AnnotationSpec

TOOLS = ("select", "highlight", "underline", "strikeout", "note", "ink", "square", "circle", "arrow", "stamp")

DEFAULT_COLOR = "ffeb3b"
DEFAULT_STAMP_TEXT = "APROVADO"
DEFAULT_WIDTH = 2.5


class AnnotationState(QObject):
    """Guarda a ferramenta/cor ativas e a lista de anotações ainda não salvas.

    Compartilhado entre o PdfViewer (que desenha e captura o mouse) e a AnnotationsPage
    (que escolhe a ferramenta/cor e grava o resultado); sobrevive à troca de idioma porque
    vive em MainWindow, assim como DocumentSession.
    """

    tool_changed = Signal()
    style_changed = Signal()  # cor ou espessura
    pending_changed = Signal()
    selection_changed = Signal()  # comentário existente escolhido na lista da aba
    # O comentário escolhido foi arrastado no visualizador: (página, novo /Rect).
    comment_geometry_requested = Signal(int, object)
    page_requested = Signal(int)  # a lista de comentários pediu para mostrar uma página

    def __init__(self):
        super().__init__()
        self._active_tool: str | None = None
        self._active_color = DEFAULT_COLOR
        self._stamp_text = DEFAULT_STAMP_TEXT
        self._stamp_framed = True
        self._stamp_scale = 1.0  # o tamanho do carimbo posto com um clique, sem arrastar
        self._width = DEFAULT_WIDTH
        self._pending: list["AnnotationSpec"] = []
        self._page_active = False
        self._selected_comment: tuple[int, tuple[float, float, float, float]] | None = None

    def selected_comment(self) -> tuple[int, tuple[float, float, float, float]] | None:
        """(página, /Rect) do comentário já gravado que está escolhido na lista, ou None."""
        return self._selected_comment

    def set_selected_comment(self, comment: tuple[int, tuple[float, float, float, float]] | None) -> None:
        if comment == self._selected_comment:
            return
        self._selected_comment = comment
        self.selection_changed.emit()

    def is_page_active(self) -> bool:
        """Se a aba de Anotações é a que está em primeiro plano na sidebar agora.

        Separado da ferramenta ativa de propósito: navegar para outra ferramenta não deve
        "esquecer" qual ferramenta de marcação estava selecionada, só deve parar de
        interceptar o mouse do visualizador até o usuário voltar para esta aba.
        """
        return self._page_active

    def set_page_active(self, active: bool) -> None:
        if active == self._page_active:
            return
        self._page_active = active
        self.tool_changed.emit()

    def active_tool(self) -> str | None:
        return self._active_tool

    def set_tool(self, tool: str | None) -> None:
        if tool is not None and tool not in TOOLS:
            raise ValueError(f"Ferramenta de anotação inválida: {tool}")
        if tool == self._active_tool:
            return
        self._active_tool = tool
        self.tool_changed.emit()

    def active_color(self) -> str:
        return self._active_color

    def set_color(self, color: str) -> None:
        if color != self._active_color:
            self._active_color = color
            self.style_changed.emit()

    def width(self) -> float:
        """Espessura do traço da caneta e das formas, em pontos."""
        return self._width

    def set_width(self, width: float) -> None:
        if width != self._width:
            self._width = width
            self.style_changed.emit()

    def request_page(self, page_index: int) -> None:
        self.page_requested.emit(page_index)

    def request_comment_geometry(self, page_index: int, rect: tuple[float, float, float, float]) -> None:
        self.comment_geometry_requested.emit(page_index, rect)

    def stamp_text(self) -> str:
        return self._stamp_text

    def set_stamp_text(self, text: str) -> None:
        self._stamp_text = text

    def stamp_framed(self) -> bool:
        return self._stamp_framed

    def set_stamp_framed(self, framed: bool) -> None:
        self._stamp_framed = framed

    def stamp_scale(self) -> float:
        return self._stamp_scale

    def set_stamp_scale(self, scale: float) -> None:
        self._stamp_scale = scale

    def pending(self) -> list["AnnotationSpec"]:
        return list(self._pending)

    def add_pending(self, spec: "AnnotationSpec") -> None:
        self._pending.append(spec)
        self.pending_changed.emit()

    def remove_pending(self, spec: "AnnotationSpec") -> None:
        self._pending.remove(spec)
        self.pending_changed.emit()

    def clear_pending(self) -> None:
        if not self._pending:
            return
        self._pending = []
        self.pending_changed.emit()

    def set_pending(self, specs: list["AnnotationSpec"]) -> None:
        """Troca a lista inteira (desfazer/refazer)."""
        self._pending = list(specs)
        self.pending_changed.emit()
