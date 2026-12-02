"""Os campos de um formulário em papel, achados no desenho da página: as linhas para escrever
(um traço fino e comprido, ou "____" no texto) e as caixinhas de marcar (um quadrado pequeno).

Não são campos de formulário do PDF (esses têm `core/form_fields.py`): é o que um formulário
escaneado ou impresso para PDF tem. O visualizador usa para encaixar o "X" na caixinha, pôr o
texto em cima da linha e ir de um campo ao próximo com Tab. É um palpite pelo desenho: traços
de tabela e sublinhados também entram, e uma caixinha desenhada com quatro traços soltos não.
"""

from dataclasses import dataclass

import pypdfium2.raw as pdfium_c

from .geometry import PageGeometry, Rect

_BOX_SIDES = (5.0, 30.0)  # uma caixinha de marcar, em pt
_BOX_ASPECT = 1.4  # quase quadrada
_LINE_THICKNESS = 2.5  # um traço para escrever em cima: fino...
_LINE_LENGTH = 30.0  # ...e comprido
_UNDERSCORES = 3  # "___" no texto também é uma linha para escrever
_NEAR_LINE = 18.0  # um clique até esta altura acima da linha escreve nela


@dataclass(frozen=True)
class PaperField:
    kind: str  # "line" | "box"
    rect: Rect  # espaço do usuário


def paper_fields(page, textpage, geometry: PageGeometry) -> list[PaperField]:
    """As linhas e caixinhas da página (aberta, do pypdfium2), na ordem de leitura da tela:
    de cima para baixo e da esquerda para a direita. Quem chama segura o PDFIUM_LOCK."""
    found: list[PaperField] = []
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=1):
        rect = obj.get_bounds()
        kind = _shape(geometry.user_rect_to_visual(rect))
        if kind is not None:
            found.append(PaperField(kind, rect))
    text = textpage.get_text_range()
    start = text.find("_" * _UNDERSCORES)
    while start >= 0:
        end = start
        while end < len(text) and text[end] == "_":
            end += 1
        rects = [textpage.get_rect(i) for i in range(textpage.count_rects(start, end - start))]
        if rects:
            found.append(PaperField("line", _union(rects)))
        start = text.find("_" * _UNDERSCORES, end)
    unique = list(dict.fromkeys(found))  # o mesmo traço desenhado duas vezes conta uma
    return sorted(unique, key=lambda field: _reading_key(geometry, field.rect))


def _shape(visual: Rect) -> str | None:
    left, bottom, right, top = visual
    width, height = right - left, top - bottom
    low, high = _BOX_SIDES
    if low <= width <= high and low <= height <= high and max(width, height) / min(width, height) <= _BOX_ASPECT:
        return "box"
    if height <= _LINE_THICKNESS and width >= _LINE_LENGTH:
        return "line"
    return None


def _union(rects) -> Rect:
    return min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)


def _reading_key(geometry: PageGeometry, rect: Rect) -> tuple[float, float]:
    left, _bottom, _right, top = geometry.user_rect_to_visual(rect)
    return -round(top / 4), left  # na mesma faixa de 4 pt conta como a mesma linha da tela


def box_at(fields: list[PaperField], geometry: PageGeometry, x: float, y: float, slack: float = 3.0) -> PaperField | None:
    """A caixinha sob o ponto (com uma folga, para o clique um pouco fora dela), a menor se
    houver mais de uma."""
    vx, vy = geometry.user_to_visual(x, y)
    boxes = [
        f for f in fields if f.kind == "box" and _contains(geometry.user_rect_to_visual(f.rect), vx, vy, slack)
    ]
    return min(boxes, key=lambda f: _area(f.rect), default=None)


def line_below(fields: list[PaperField], geometry: PageGeometry, x: float, y: float) -> PaperField | None:
    """A linha para escrever logo abaixo do ponto (o clique um pouco acima dela, ou nela)."""
    vx, vy = geometry.user_to_visual(x, y)
    best = None
    for field in fields:
        if field.kind != "line":
            continue
        left, bottom, right, top = geometry.user_rect_to_visual(field.rect)
        if left - 3 <= vx <= right and bottom - 3 <= vy <= top + _NEAR_LINE:
            if best is None or top > geometry.user_rect_to_visual(best.rect)[3]:
                best = field  # a mais alta das que estão abaixo do clique
    return best


def _contains(rect: Rect, x: float, y: float, slack: float) -> bool:
    left, bottom, right, top = rect
    return left - slack <= x <= right + slack and bottom - slack <= y <= top + slack


def _area(rect: Rect) -> float:
    return abs(rect[2] - rect[0]) * abs(rect[3] - rect[1])
