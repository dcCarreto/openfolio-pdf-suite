"""A caixa de escrever direto na página do visualizador: o texto novo, a edição de um texto
escrito e a de uma linha do PDF usam esta.

Enter entrega o texto e Shift+Enter quebra a linha; Esc desiste; Tab e Shift+Tab vão ao campo
seguinte e ao anterior do formulário; Ctrl + roda do mouse muda o tamanho da letra. Clicar fora
entrega, como nos leitores de PDF. A caixa cresce com o que se escreve.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPlainTextEdit

from ui.i18n import tr

SIZE_RANGE = (4, 72)


class PageEditor(QPlainTextEdit):
    finished = Signal(bool)  # True: entregar o texto; False: desistir
    tabbed = Signal(int)  # 1 (Tab) ou -1 (Shift+Tab)

    def __init__(self, text: str, font_size: float, scale: float, parent, multiline: bool = True, resizable: bool = True):
        super().__init__(parent)
        self.font_size = font_size
        self._scale = scale
        self._multiline = multiline
        self._resizable = resizable
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setPlaceholderText(tr("Escreva e tecle Enter"))
        self.setPlainText(text)
        self.selectAll()
        self.textChanged.connect(self._fit)
        self._apply_font()

    def text(self) -> str:
        return self.toPlainText().strip()

    def _apply_font(self):
        font = self.font()
        font.setPixelSize(max(6, round(self.font_size * self._scale)))
        self.setFont(font)
        self._fit()

    def _fit(self):
        """Larga e alta o bastante para o texto (e nunca menor que o tamanho de abertura)."""
        metrics = self.fontMetrics()
        lines = self.toPlainText().split("\n")
        width = max(metrics.horizontalAdvance(line) for line in lines) + 24
        height = metrics.lineSpacing() * len(lines) + 2 * round(self.document().documentMargin()) + 4
        self.resize(max(self.minimumWidth(), width), max(self.minimumHeight(), height))

    def keyPressEvent(self, event):
        key, shift = event.key(), bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (shift and self._multiline):
            self.finished.emit(True)
        elif key == Qt.Key.Key_Escape:
            self.finished.emit(False)
        elif key == Qt.Key.Key_Tab:
            self.tabbed.emit(1)
        elif key == Qt.Key.Key_Backtab:
            self.tabbed.emit(-1)
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        if self._resizable and event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.angleDelta().y():
            step = 1 if event.angleDelta().y() > 0 else -1
            self.font_size = max(SIZE_RANGE[0], min(SIZE_RANGE[1], round(self.font_size) + step))
            self._apply_font()
            event.accept()
            return
        super().wheelEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        # Um menu de contexto da própria caixa tira o foco sem que o texto esteja pronto.
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self.finished.emit(True)
