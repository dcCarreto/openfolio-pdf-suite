"""Impressão do documento aberto (A01).

O pdfium renderiza cada página (com anotações e campos de formulário) e o Qt a envia à
impressora escolhida no diálogo do sistema. A página é ajustada à área imprimível sem
distorcer e girada quando a orientação dela não bate com a do papel, como fazem os leitores
de PDF. Roda na thread de trabalho (`ui/tasks.py`): o Qt permite pintar num `QPrinter` fora
da thread da interface.
"""

from PIL.ImageQt import ImageQt
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPrintSupport import QPrinter

from core.base import PRINT, open_pdfium, open_reader, render_scale
from core.messages import Message
from core.progress import PDFIUM_LOCK, OperationCancelled, Progress, ensure_progress

# Acima disso a impressora não ganha nitidez visível e cada página A4 passaria de 35 MB.
_MAX_DPI = 300


def page_count_for_printing(path: str) -> int:
    """Número de páginas, ou `RestrictedPDFError` se o autor não permite imprimir."""
    return len(open_reader(path, purpose=PRINT).pages)


def pages_to_print(printer: QPrinter, page_count: int, current_page: int, selected_pages: list[int]) -> list[int]:
    """Índices (a partir de 0) das páginas escolhidas no diálogo de impressão."""
    mode = printer.printRange()
    if mode == QPrinter.PrintRange.CurrentPage:
        return [current_page]
    if mode == QPrinter.PrintRange.Selection:
        return sorted(page for page in selected_pages if 0 <= page < page_count)
    if mode == QPrinter.PrintRange.PageRange:
        ranges = printer.pageRanges()
        return [index for index in range(page_count) if ranges.contains(index + 1)]
    return list(range(page_count))


def sheet_cells(area: QRectF, per_sheet: int) -> list[QRectF]:
    """As áreas de cada página numa folha: uma; duas uma sobre a outra (ou lado a lado, no papel
    deitado); quatro em 2 x 2. Na ordem de leitura."""
    if per_sheet == 1:
        return [area]
    columns, rows = (2, 2) if per_sheet == 4 else ((1, 2) if area.height() >= area.width() else (2, 1))
    width, height = area.width() / columns, area.height() / rows
    return [QRectF(area.left() + c * width, area.top() + r * height, width, height) for r in range(rows) for c in range(columns)]


def print_pages(
    path: str,
    printer: QPrinter,
    pages: list[int],
    progress: Progress | None = None,
    actual_size: bool = False,
    per_sheet: int = 1,
) -> int:
    """Imprime `pages` de `path` em `printer`: ajustadas ao papel ou, com `actual_size`, no
    tamanho real (centradas; o que passa do papel fica de fora), `per_sheet` por folha.
    Devolve o número de páginas enviadas."""
    progress = ensure_progress(progress)
    open_reader(path, purpose=PRINT)  # confere a permissão de novo: o arquivo pode ter mudado
    if not pages:
        raise ValueError(Message("Nenhuma página escolhida para imprimir."))

    # Com driver que não faz cópias sozinho, o Qt deixa as cópias para o aplicativo.
    copies = 1 if printer.supportsMultipleCopies() else max(1, printer.copyCount())
    sequence = pages * copies if printer.collateCopies() else [page for page in pages for _ in range(copies)]

    painter = QPainter()
    if not painter.begin(printer):
        raise ValueError(Message("Não foi possível iniciar a impressão."))
    with PDFIUM_LOCK:
        document = open_pdfium(path)
        document.init_forms()
    try:
        cells = sheet_cells(QRectF(0, 0, printer.width(), printer.height()), per_sheet)
        scale = min(printer.resolution(), _MAX_DPI) / 72
        device_per_point = printer.resolution() / 72
        for printed, index in enumerate(progress.steps(sequence, message="Imprimindo páginas")):
            if printed and printed % len(cells) == 0:
                printer.newPage()
            area = cells[printed % len(cells)]
            with PDFIUM_LOCK:
                page = document[index]
                width, height = page.get_size()  # já com a /Rotate da página
                rotation = 90 if (width > height) != (area.width() > area.height()) else 0
                image = page.render(
                    scale=render_scale(page, scale), draw_annots=True, may_draw_forms=True, rotation=rotation
                ).to_pil()
                page.close()
            if actual_size:  # 1 pt do PDF é 1 pt no papel
                size = (height, width) if rotation else (width, height)
                target = QRectF(0, 0, size[0] * device_per_point, size[1] * device_per_point)
            else:
                fit = min(area.width() / image.width, area.height() / image.height)
                target = QRectF(0, 0, image.width * fit, image.height * fit)
            target.moveCenter(area.center())
            painter.save()
            painter.setClipRect(area)
            painter.drawImage(target, QImage(ImageQt(image)))
            painter.restore()
    except OperationCancelled:
        printer.abort()
        raise
    finally:
        painter.end()
        with PDFIUM_LOCK:
            document.close()
    return len(sequence)
