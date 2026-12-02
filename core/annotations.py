"""Anotações e marcação sobre PDFs: realce, sublinhado, riscado, notas, caneta, formas
(retângulo, círculo e seta) e carimbo; e, nas já gravadas, mover, redimensionar e trocar a cor.

Realce/Sublinhado/Riscado e Nota renderizam corretamente sem aparência (/AP) explícita —
o pdfium (e a maioria dos leitores) gera uma aparência padrão a partir de /QuadPoints ou do
ícone padrão de nota. Caneta (Ink) e Carimbo (FreeText), porém, não: confirmado visualmente
nesta sessão que o pdfium não desenha nada sem um /AP, então ambos ganham uma appearance
stream (Form XObject) construída à mão, como as formas: o pdfium não gera a da seta.
"""

import dataclasses
import datetime
import re
import math
import getpass
import io
import uuid
from dataclasses import dataclass, field

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import FreeText, Highlight, Text
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

from .base import READ, add_object, open_reader, require_valid_page_index, write_pdf
from .fonts import SANS, SANS_BOLD, register_fonts, text_width
from .geometry import normalize_rect
from .messages import Message
from .tabular import write_table

_NOTE_SIZE = 24
_STAMP_SIZE = (160, 40)
_INK_STROKE_WIDTH = 2.5
STAMP_FONT_SIZE = 14
_MIN_STAMP_SCALE = 0.3  # menor que isso a letra fica ilegível
_MIN_MARK_SCALE = 0.1  # uma marca solta ("X" numa caixinha de formulário) pode ter 4 pt
_MARK_BASELINE = 0.135  # a linha de base que centraliza na altura uma letra maiúscula da fonte
# O texto escrito na página: a caixa tem a linha inteira, com as descendentes (g, p, j).
_TEXT_HEIGHT = 1.25
_TEXT_BASELINE = 0.3
_TEXT_LINE_GAP = 1.2  # de uma linha à seguinte, no texto de várias linhas
_TYPEWRITER = "/FreeTextTypeWriter"  # o /IT do texto de "máquina de escrever" (Preencher dos leitores)
_PRINT_FLAG = 4  # /F: sem ele o Acrobat e a maioria dos leitores não imprimem a anotação


@dataclass
class AnnotationSpec:
    """Descreve uma anotação pendente antes de ser gravada no PDF."""

    page_index: int
    # "highlight" | "underline" | "strikeout" | "note" | "ink" | "square" | "circle" | "arrow" | "stamp" | "text"
    # | "image" (assinatura ou iniciais postas com um clique)
    kind: str
    color: str = "ffeb3b"
    quads: list[tuple[float, float, float, float]] = field(default_factory=list)
    points: list[tuple[float, float]] = field(default_factory=list)
    position: tuple[float, float] | None = None
    text: str = ""
    # /Rotate da página: nota e carimbo crescem para a direita e para cima *na tela* a
    # partir de `position`, e o texto do carimbo fica de pé também em páginas giradas.
    rotation: int = 0
    width: float = _INK_STROKE_WIDTH  # espessura do traço: caneta e formas
    scale: float = 1.0  # tamanho do carimbo: caixa e letra crescem juntas, sem distorcer
    # Carimbo com caixa branca e borda, ou só a letra (um "X" para marcar uma caixinha).
    framed: bool = True
    font_size: float = 12  # do texto escrito na página ("text")
    image: bytes = b""  # PNG/JPEG de "image"...
    box: tuple[float, float] = (0.0, 0.0)  # ...e a largura e a altura dela na tela da página


def stamp_size(spec: AnnotationSpec) -> tuple[float, float]:
    height = _STAMP_SIZE[1] * spec.scale
    if spec.framed:
        return _STAMP_SIZE[0] * spec.scale, height
    register_fonts()  # sem moldura a caixa abraça o texto, com a letra da altura da caixa
    return text_width(spec.text, SANS_BOLD, height) + 0.2 * height, height


def stamp_box(start: tuple[float, float], end: tuple[float, float], spec: AnnotationSpec) -> tuple[tuple[float, float], float]:
    """(position, scale) do carimbo `spec` arrastado de `start` até `end`: a caixa cresce a
    partir de `start` na direção do arrasto, sempre na proporção do carimbo (o lado mais
    puxado manda), em pé na tela da página com o /Rotate de `spec`."""
    (ux, uy), (vx, vy) = _VISUAL_AXES.get(spec.rotation % 360, _VISUAL_AXES[0])
    base_width, base_height = stamp_size(dataclasses.replace(spec, scale=1.0))
    dx, dy = end[0] - start[0], end[1] - start[1]
    across, up = dx * ux + dy * uy, dx * vx + dy * vy  # o arrasto nos eixos da tela
    minimum = _MIN_STAMP_SCALE if spec.framed else _MIN_MARK_SCALE
    scale = max(minimum, abs(across) / base_width, abs(up) / base_height)
    shift_x = -base_width * scale if across < 0 else 0.0
    shift_y = -base_height * scale if up < 0 else 0.0
    return (start[0] + shift_x * ux + shift_y * vx, start[1] + shift_x * uy + shift_y * vy), scale


def text_size(spec: AnnotationSpec) -> tuple[float, float]:
    """Largura e altura do texto escrito na página: a caixa abraça o texto, sem limite."""
    register_fonts()
    size = spec.font_size
    lines = spec.text.split("\n")
    width = max(text_width(line, SANS, size) for line in lines) + 0.2 * size
    return width, size * _text_height_in_lines(len(lines))


def _text_height_in_lines(lines: int) -> float:
    """A altura do texto escrito, em letras: a primeira linha inteira e o passo das outras."""
    return _TEXT_HEIGHT + (lines - 1) * _TEXT_LINE_GAP


def _box_size(spec: AnnotationSpec) -> tuple[float, float]:
    if spec.kind == "image":
        return spec.box
    return text_size(spec) if spec.kind == "text" else stamp_size(spec)


def place_at(point: tuple[float, float], spec: AnnotationSpec, centered: bool = True) -> tuple[float, float]:
    """A `position` do carimbo ou texto `spec` clicado em `point`: com o centro nele (o "X"
    numa caixinha) ou, sem `centered`, começando nele, na altura do meio da linha."""
    (ux, uy), (vx, vy) = _VISUAL_AXES.get(spec.rotation % 360, _VISUAL_AXES[0])
    width, height = _box_size(spec)
    across, up = (width / 2 if centered else 0.0), height / 2
    if spec.kind == "text" and not centered:  # o clique fica no meio da primeira linha
        up = height - spec.font_size * _TEXT_HEIGHT / 2
    return point[0] - across * ux - up * vx, point[1] - across * uy - up * vy


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    hex_color = hex_color.lstrip("#")
    red, green, blue = (int(hex_color[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return red, green, blue


def _color_array(hex_color: str) -> ArrayObject:
    return ArrayObject([FloatObject(round(v, 4)) for v in _hex_to_rgb01(hex_color)])


def _pdf_date(moment: datetime.datetime) -> str:
    offset = moment.utcoffset() or datetime.timedelta(0)
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return moment.strftime("D:%Y%m%d%H%M%S") + f"{sign}{minutes // 60:02d}'{minutes % 60:02d}'"


def default_author() -> str:
    """O nome de usuário do sistema, como o Acrobat usa por padrão no autor dos comentários."""
    try:
        return getpass.getuser()
    except Exception:
        return ""


def _quad_points(quads: list[tuple[float, float, float, float]]) -> ArrayObject:
    values: list[float] = []
    for left, bottom, right, top in quads:
        values.extend([left, top, right, top, left, bottom, right, bottom])
    return ArrayObject([FloatObject(v) for v in values])


def _bounding_rect(quads: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    lefts = [q[0] for q in quads]
    bottoms = [q[1] for q in quads]
    rights = [q[2] for q in quads]
    tops = [q[3] for q in quads]
    return (min(lefts), min(bottoms), max(rights), max(tops))


def _points_bounding_rect(points: list[tuple[float, float]], pad: float = _INK_STROKE_WIDTH) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


SHAPES = ("square", "circle", "arrow")


def _arrow_head_length(width: float) -> float:
    return 6 + 3 * width


def arrow_head(start, end, width: float) -> list[tuple[float, float]]:
    """As duas pontas da seta (aberta, 25° para cada lado), em volta de `end`."""
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    length = _arrow_head_length(width)
    return [
        (end[0] - length * math.cos(angle + side), end[1] - length * math.sin(angle + side))
        for side in (math.radians(25), -math.radians(25))
    ]


# Direção, no espaço do usuário, dos eixos x e y da tela para cada /Rotate.
_VISUAL_AXES = {
    0: ((1, 0), (0, 1)),
    90: ((0, 1), (-1, 0)),
    180: ((-1, 0), (0, -1)),
    270: ((0, -1), (1, 0)),
}


def _visual_box(x: float, y: float, width: float, height: float, rotation: int) -> tuple[float, float, float, float]:
    """Retângulo do espaço do usuário ocupado por uma caixa `width` x `height` que, na tela,
    começa em (x, y) e cresce para a direita e para cima."""
    (ux, uy), (vx, vy) = _VISUAL_AXES.get(rotation % 360, _VISUAL_AXES[0])
    corners = [(x + a * ux + b * vx, y + a * uy + b * vy) for a in (0, width) for b in (0, height)]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def spec_rect(spec: AnnotationSpec) -> tuple[float, float, float, float]:
    """Retângulo (left, bottom, right, top) ocupado por uma anotação pendente.

    Usado tanto para montar /Rect ao gravar quanto pelo visualizador para testar cliques
    da ferramenta "Selecionar/Apagar" contra as anotações ainda não salvas.
    """
    if spec.kind in ("highlight", "underline", "strikeout"):
        return _bounding_rect(spec.quads)
    if spec.kind == "ink":
        return _points_bounding_rect(spec.points, spec.width)
    if spec.kind in ("square", "circle"):
        return normalize_rect((*spec.points[0], *spec.points[-1]))
    if spec.kind == "arrow":
        return _points_bounding_rect([spec.points[0], spec.points[-1]], spec.width + _arrow_head_length(spec.width))
    if spec.kind == "note":
        assert spec.position is not None
        x, y = spec.position
        return _visual_box(x, y, _NOTE_SIZE, _NOTE_SIZE, spec.rotation)
    if spec.kind in ("stamp", "text", "image"):
        assert spec.position is not None
        x, y = spec.position
        return _visual_box(x, y, *_box_size(spec), spec.rotation)
    raise ValueError(f"Tipo de anotação desconhecido: {spec.kind}")


def _make_appearance_stream(writer: PdfWriter, rect, content: bytes | str, resources=None, matrix=None):
    """Registra uma appearance stream (Form XObject) no writer e retorna sua referência.
    `rect` vira a /BBox; `matrix`, se informada, é a /Matrix do formulário."""
    stream = DecodedStreamObject()
    stream.set_data(content if isinstance(content, bytes) else content.encode("latin-1"))
    resources = resources if resources is not None else DictionaryObject()

    left, bottom, right, top = rect
    stream.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/FormType"): NumberObject(1),
            NameObject("/BBox"): ArrayObject(
                [FloatObject(left), FloatObject(bottom), FloatObject(right), FloatObject(top)]
            ),
            NameObject("/Resources"): resources,
        }
    )
    if matrix is not None:
        stream[NameObject("/Matrix")] = ArrayObject([FloatObject(v) for v in matrix])
    return add_object(writer, stream)


def _ink_appearance_content(
    strokes: list[list[tuple[float, float]]], color: str, width: float = _INK_STROKE_WIDTH, closed: bool = False
) -> str:
    """Traços (caneta, linha, polígono) da aparência; `closed` fecha cada traço."""
    r, g, b = _hex_to_rgb01(color)
    lines = [f"{width:.2f} w", "1 J", "1 j", f"{r:.3f} {g:.3f} {b:.3f} RG"]
    for points in strokes:
        x0, y0 = points[0]
        lines.append(f"{x0:.2f} {y0:.2f} m")
        for x, y in points[1:]:
            lines.append(f"{x:.2f} {y:.2f} l")
        lines.append("s" if closed else "S")
    return "\n".join(lines) + "\n"


def _shape_appearance_content(kind: str, rect, color: str, width: float, line=None) -> str:
    """O desenho de um retângulo, elipse (dentro de `rect`, recuado meio traço), seta ou
    linha sem ponta (`line` = (x1, y1, x2, y2)), no espaço do usuário."""
    r, g, b = _hex_to_rgb01(color)
    lines = [f"{width:.2f} w", "1 J", "1 j", f"{r:.3f} {g:.3f} {b:.3f} RG"]
    if kind in ("arrow", "line"):
        start, end = (line[0], line[1]), (line[2], line[3])
        lines += [f"{start[0]:.2f} {start[1]:.2f} m {end[0]:.2f} {end[1]:.2f} l S"]
        if kind == "arrow":
            (lx, ly), (rx, ry) = arrow_head(start, end, width)
            lines += [f"{lx:.2f} {ly:.2f} m {end[0]:.2f} {end[1]:.2f} l {rx:.2f} {ry:.2f} l S"]
        return "\n".join(lines) + "\n"
    half = width / 2
    left, bottom, right, top = rect[0] + half, rect[1] + half, rect[2] - half, rect[3] - half
    if kind == "square":
        lines.append(f"{left:.2f} {bottom:.2f} {right - left:.2f} {top - bottom:.2f} re S")
    else:
        # Elipse com quatro curvas de Bézier (constante 0,5523 da aproximação do círculo).
        cx, cy, rx, ry = (left + right) / 2, (bottom + top) / 2, (right - left) / 2, (top - bottom) / 2
        kx, ky = 0.5523 * rx, 0.5523 * ry
        lines += [
            f"{cx + rx:.2f} {cy:.2f} m",
            f"{cx + rx:.2f} {cy + ky:.2f} {cx + kx:.2f} {cy + ry:.2f} {cx:.2f} {cy + ry:.2f} c",
            f"{cx - kx:.2f} {cy + ry:.2f} {cx - rx:.2f} {cy + ky:.2f} {cx - rx:.2f} {cy:.2f} c",
            f"{cx - rx:.2f} {cy - ky:.2f} {cx - kx:.2f} {cy - ry:.2f} {cx:.2f} {cy - ry:.2f} c",
            f"{cx + kx:.2f} {cy - ry:.2f} {cx + rx:.2f} {cy - ky:.2f} {cx + rx:.2f} {cy:.2f} c",
            "S",
        ]
    return "\n".join(lines) + "\n"


def _border(width: float) -> DictionaryObject:
    return DictionaryObject({NameObject("/W"): FloatObject(width), NameObject("/S"): NameObject("/S")})


def _stamp_appearance(
    writer: PdfWriter, width: float, height: float, text: str, color: str, scale: float = 1.0, framed: bool = True
):
    """Conteúdo e recursos da aparência do carimbo, desenhados pelo reportlab com a fonte
    embutida (`core/fonts.py`): antes a aparência usava a Helvetica base14, e acentos fora
    do Latin-1, grego ou cirílico viravam "?". Um texto longo encolhe para caber na caixa."""
    register_fonts()
    r, g, b = _hex_to_rgb01(color)
    if not framed:  # só a letra, transparente em volta, para não cobrir a caixinha do formulário

        def draw_mark(canvas):
            canvas.setFillColorRGB(r, g, b)
            canvas.setFont(SANS_BOLD, height)
            canvas.drawCentredString(width / 2, height * _MARK_BASELINE, text)

        return canvas_appearance(writer, width, height, draw_mark)
    margin = 8 * scale
    available = width - 2 * margin
    size: float = STAMP_FONT_SIZE * scale
    natural = text_width(text, SANS_BOLD, size)
    if natural > available > 0:
        size = max(6.0 * scale, size * available / natural)

    def draw(canvas):
        canvas.setFillColorRGB(1, 1, 1)
        canvas.rect(0, 0, width, height, stroke=0, fill=1)
        canvas.setStrokeColorRGB(r, g, b)
        canvas.setLineWidth(2)
        canvas.rect(1, 1, width - 2, height - 2, stroke=1, fill=0)
        canvas.setFillColorRGB(r, g, b)
        canvas.setFont(SANS_BOLD, size)
        canvas.drawString(margin, height / 2 - size / 3, text)

    return canvas_appearance(writer, width, height, draw)


def canvas_appearance(writer: PdfWriter, width: float, height: float, draw):
    """Conteúdo e recursos de uma aparência `width` x `height` desenhada pelo reportlab
    com `draw(canvas)`, prontos para `_make_appearance_stream`."""
    buffer = io.BytesIO()
    canvas = rl_canvas.Canvas(buffer, pagesize=(width, height))
    draw(canvas)
    canvas.showPage()
    canvas.save()
    buffer.seek(0)
    page = PdfReader(buffer).pages[0]
    contents = page.get_contents()
    assert contents is not None  # o reportlab sempre grava o conteúdo
    return contents.get_data(), page["/Resources"].clone(writer)


def _text_markup_annotation(subtype: str, spec: AnnotationSpec) -> DictionaryObject:
    # Underline/StrikeOut não têm classe de conveniência no pypdf. Highlight já monta a
    # estrutura correta (/Rect, /QuadPoints, /C sobre uma MarkupAnnotation); só trocamos o
    # /Subtype depois de construído em vez de duplicar essa montagem.
    annotation = Highlight(
        rect=_bounding_rect(spec.quads),
        quad_points=_quad_points(spec.quads),
        highlight_color=spec.color,
    )
    annotation[NameObject("/Subtype")] = NameObject(f"/{subtype}")
    return annotation


def _build_annotation(writer: PdfWriter, spec: AnnotationSpec):
    if spec.kind == "highlight":
        return Highlight(
            rect=_bounding_rect(spec.quads),
            quad_points=_quad_points(spec.quads),
            highlight_color=spec.color,
        )
    if spec.kind == "underline":
        return _text_markup_annotation("Underline", spec)
    if spec.kind == "strikeout":
        return _text_markup_annotation("StrikeOut", spec)
    if spec.kind == "note":
        note = Text(rect=spec_rect(spec), text=spec.text)
        note[NameObject("/C")] = _color_array(spec.color)  # antes a cor escolhida era ignorada
        return note
    if spec.kind == "ink":
        # Caneta é /Ink com /InkList (antes era gravada como /PolyLine, sem cor nem
        # espessura: leitores que regeneram a aparência mostravam outro traço).
        rect = spec_rect(spec)
        annotation = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Ink"),
                NameObject("/Rect"): ArrayObject([FloatObject(v) for v in rect]),
                NameObject("/InkList"): ArrayObject(
                    [ArrayObject([FloatObject(v) for point in spec.points for v in point])]
                ),
                NameObject("/C"): _color_array(spec.color),
                NameObject("/BS"): _border(spec.width),
            }
        )
        appearance_ref = _make_appearance_stream(
            writer, rect, _ink_appearance_content([spec.points], spec.color, spec.width)
        )
        annotation[NameObject("/AP")] = DictionaryObject({NameObject("/N"): appearance_ref})
        return annotation
    if spec.kind in SHAPES:
        rect = spec_rect(spec)
        subtype = {"square": "/Square", "circle": "/Circle", "arrow": "/Line"}[spec.kind]
        annotation = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject(subtype),
                NameObject("/Rect"): ArrayObject([FloatObject(v) for v in rect]),
                NameObject("/C"): _color_array(spec.color),
                NameObject("/BS"): _border(spec.width),
            }
        )
        line = None
        if spec.kind == "arrow":
            line = (*spec.points[0], *spec.points[-1])
            annotation[NameObject("/L")] = ArrayObject([FloatObject(v) for v in line])
            annotation[NameObject("/LE")] = ArrayObject([NameObject("/None"), NameObject("/OpenArrow")])
        content = _shape_appearance_content(spec.kind, rect, spec.color, spec.width, line)
        annotation[NameObject("/AP")] = DictionaryObject({NameObject("/N"): _make_appearance_stream(writer, rect, content)})
        return annotation
    if spec.kind == "image":
        width, height = spec.box
        annotation = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Stamp"),
                NameObject("/Rect"): ArrayObject(FloatObject(v) for v in spec_rect(spec)),
                NameObject("/Contents"): TextStringObject(spec.text),
            }
        )
        picture = ImageReader(io.BytesIO(spec.image))

        def draw_image(canvas):
            canvas.drawImage(picture, 0, 0, width, height, mask="auto", preserveAspectRatio=True, anchor="c")

        return _upright_text_annotation(writer, annotation, spec, width, height, canvas_appearance(writer, width, height, draw_image), 0)
    if spec.kind == "text":
        width, height = text_size(spec)
        annotation = FreeText(
            text=spec.text,
            rect=spec_rect(spec),
            font="Helvetica",
            font_size=f"{spec.font_size:g}pt",
            font_color=spec.color,
            border_color=None,
            background_color=None,
        )
        annotation[NameObject("/IT")] = NameObject(_TYPEWRITER)
        r, g, b = _hex_to_rgb01(spec.color)

        def paint_text(canvas):
            canvas.setFillColorRGB(r, g, b)
            canvas.setFont(SANS, spec.font_size)
            first = height - spec.font_size * (_TEXT_HEIGHT - _TEXT_BASELINE)  # a base da primeira linha
            for number, line in enumerate(spec.text.split("\n")):
                canvas.drawString(0.1 * spec.font_size, first - number * spec.font_size * _TEXT_LINE_GAP, line)

        appearance = canvas_appearance(writer, width, height, paint_text)
        return _upright_text_annotation(writer, annotation, spec, width, height, appearance, 0)
    if spec.kind == "stamp":
        width, height = stamp_size(spec)
        annotation = FreeText(
            text=spec.text,
            rect=spec_rect(spec),
            font="Helvetica-Bold",
            bold=True,
            font_size=f"{(STAMP_FONT_SIZE * spec.scale if spec.framed else height):g}pt",
            font_color=spec.color,
            border_color=spec.color if spec.framed else None,
            background_color="ffffff" if spec.framed else None,
        )
        appearance = _stamp_appearance(writer, width, height, spec.text, spec.color, spec.scale, spec.framed)
        # A borda de 2 pt da aparência; sem /BS, quem refaz a aparência (ou o XFDF) usa 1 pt.
        return _upright_text_annotation(writer, annotation, spec, width, height, appearance, 2 if spec.framed else 0)
    raise ValueError(f"Tipo de anotação desconhecido: {spec.kind}")


def _upright_text_annotation(writer: PdfWriter, annotation, spec: AnnotationSpec, width, height, appearance, border):
    """Põe no carimbo ou texto a aparência desenhada "de pé" num quadro local (0, 0, largura,
    altura); a /Matrix gira esse quadro junto com os eixos da tela, e o leitor o encaixa no /Rect."""
    rotation = spec.rotation % 360
    (ux, uy), (vx, vy) = _VISUAL_AXES.get(rotation, _VISUAL_AXES[0])
    content, resources = appearance
    appearance_ref = _make_appearance_stream(
        writer, (0, 0, width, height), content, resources=resources, matrix=(ux, uy, vx, vy, 0, 0)
    )
    if rotation:
        annotation[NameObject("/Rotate")] = NumberObject(rotation)
    annotation[NameObject("/BS")] = DictionaryObject({NameObject("/W"): FloatObject(border), NameObject("/S"): NameObject("/S")})
    annotation[NameObject("/AP")] = DictionaryObject({NameObject("/N"): appearance_ref})
    return annotation


class AddAnnotations:
    """Grava uma lista de anotações pendentes em um PDF. Cada uma recebe autor (`/T`; por
    padrão o usuário do sistema) e data (`/M`), que os leitores mostram na lista de
    comentários."""

    def run(self, input_path: str, output_path: str, specs: list[AnnotationSpec], author: str | None = None) -> None:
        reader = open_reader(input_path)
        total_pages = len(reader.pages)
        for spec in specs:
            require_valid_page_index(total_pages, spec.page_index)

        author = default_author() if author is None else author
        now = _pdf_date(datetime.datetime.now().astimezone())
        writer = PdfWriter(clone_from=reader)
        for spec in specs:
            annotation = _build_annotation(writer, spec)
            annotation[NameObject("/F")] = NumberObject(_PRINT_FLAG)
            if author:
                annotation[NameObject("/T")] = TextStringObject(author)
            annotation[NameObject("/M")] = TextStringObject(now)
            annotation[NameObject("/CreationDate")] = TextStringObject(now)
            # Nome único: o XFDF identifica a anotação por ele (reimportar atualiza, não duplica).
            annotation[NameObject("/NM")] = TextStringObject(str(uuid.uuid4()))
            writer.add_annotation(page_number=spec.page_index, annotation=annotation)
        write_pdf(writer, output_path)


@dataclass
class AnnotationInfo:
    """Descrição resumida de uma anotação/comentário já existente num PDF."""

    page_index: int
    kind: str
    author: str
    content: str
    color: str
    index: int = 0  # posição em /Annots da página: identifica a anotação para editar/remover
    rect: tuple[float, float, float, float] | None = None
    date: str = ""  # /M, como está no PDF ("D:20261019143000-03'00'")


_NON_COMMENT_SUBTYPES = {"/Link", "/Widget", "/Popup"}


def comment_annotations(page):
    """(posição em /Annots, anotação) de cada comentário da página: links, widgets de
    formulário e popups ficam de fora (não são comentários de revisão)."""
    for index, annotation_ref in enumerate(page.get("/Annots", None) or []):
        annotation = annotation_ref.get_object()
        if str(annotation.get("/Subtype", "")) not in _NON_COMMENT_SUBTYPES:
            yield index, annotation


def _object_key(value):
    """Identidade de um objeto do PDF, seja a referência indireta ou o próprio objeto."""
    if hasattr(value, "idnum"):
        return (value.idnum, value.generation)
    reference = getattr(value, "indirect_reference", None)
    return (reference.idnum, reference.generation) if reference is not None else id(value)


def remove_page_annotations(page, indexes: set[int]) -> int:
    """Tira de /Annots as anotações nessas posições, com o popup delas e as respostas (/IRT)
    a elas, como o Acrobat faz ao apagar um comentário. Devolve quantas saíram."""
    annots = page.get("/Annots", None)
    if not annots or not indexes:
        return 0
    annots = annots.get_object()
    removed = {_object_key(annots[i]) for i in indexes}
    changed = True
    while changed:  # respostas a respostas
        changed = False
        for entry in annots:
            key = _object_key(entry)
            annotation = entry.get_object()
            linked = annotation.get("/IRT") if "/IRT" in annotation else annotation.get("/Parent")
            if key not in removed and linked is not None and _object_key(linked) in removed:
                removed.add(key)
                changed = True
    kept = [entry for entry in annots if _object_key(entry) not in removed]
    page[NameObject("/Annots")] = ArrayObject(kept)
    return len(annots) - len(kept)


def _comment_at(writer: PdfWriter, page_index: int, index: int):
    require_valid_page_index(len(writer.pages), page_index)
    for position, annotation in comment_annotations(writer.pages[page_index]):
        if position == index:
            return annotation
    raise ValueError(Message("A anotação escolhida não existe mais no documento."))


class ListAnnotations:
    """Os comentários já existentes no PDF, página a página, na ordem de /Annots."""

    def run(self, input_path: str) -> list[AnnotationInfo]:
        reader = open_reader(input_path, purpose=READ)
        result = []
        for page_index, page in enumerate(reader.pages):
            for index, annotation in comment_annotations(page):
                rect = annotation.get("/Rect")
                result.append(
                    AnnotationInfo(
                        page_index=page_index,
                        kind=str(annotation.get("/Subtype", "")).lstrip("/"),
                        author=str(annotation.get("/T", "") or ""),
                        content=str(annotation.get("/Contents", "") or ""),
                        color=_describe_annotation_color(annotation.get("/C")),
                        index=index,
                        rect=normalize_rect(rect) if rect and len(rect) == 4 else None,
                        date=str(annotation.get("/M", "") or ""),
                    )
                )
        return result


class UpdateAnnotation:
    """Troca o texto e o autor de um comentário existente e atualiza a data de alteração.
    O texto formatado (/RC) sai junto: o Acrobat o mostra no lugar de /Contents, e ele
    continuaria com o texto antigo."""

    def run(self, input_path: str, output_path: str, page_index: int, index: int, content: str, author: str) -> None:
        writer = PdfWriter(clone_from=open_reader(input_path))
        annotation = _comment_at(writer, page_index, index)
        annotation[NameObject("/Contents")] = TextStringObject(content)
        if author:
            annotation[NameObject("/T")] = TextStringObject(author)
        else:
            annotation.pop("/T", None)
        annotation.pop("/RC", None)
        annotation[NameObject("/M")] = TextStringObject(_pdf_date(datetime.datetime.now().astimezone()))
        write_pdf(writer, output_path)


class RemoveAnnotations:
    """Remove comentários existentes, dados como (página, posição em /Annots), com os
    popups e as respostas deles. Devolve quantas anotações saíram."""

    def run(self, input_path: str, output_path: str, items: list[tuple[int, int]]) -> int:
        writer = PdfWriter(clone_from=open_reader(input_path))
        by_page: dict[int, set[int]] = {}
        for page_index, index in items:
            _comment_at(writer, page_index, index)
            by_page.setdefault(page_index, set()).add(index)
        removed = sum(remove_page_annotations(writer.pages[p], indexes) for p, indexes in by_page.items())
        write_pdf(writer, output_path)
        return removed


_POINT_LISTS = ("/QuadPoints", "/Vertices", "/CL", "/L")


def _visual_origin(rect, rotation: int) -> tuple[float, float]:
    """O canto do /Rect de onde a caixa cresce para a direita e para cima na tela (`_visual_box`)."""
    left, bottom, right, top = rect
    (ux, uy), (vx, vy) = _VISUAL_AXES.get(rotation % 360, _VISUAL_AXES[0])
    return (left if ux > 0 or vx > 0 else right), (bottom if uy > 0 or vy > 0 else top)


def is_written_text(annotation) -> bool:
    """Se a anotação é um texto escrito na página (FreeText de máquina de escrever)."""
    return annotation.get("/Subtype") == "/FreeText" and annotation.get("/IT") == _TYPEWRITER


class ReplaceWrittenText:
    """Troca o texto, a letra ou a cor de um texto escrito na página (`kind="text"`); o que vier
    None fica como estava. A primeira linha continua no mesmo lugar e a caixa acompanha o texto."""

    def run(
        self,
        input_path: str,
        output_path: str,
        page_index: int,
        index: int,
        text: str | None = None,
        font_size: float | None = None,
        color: str | None = None,
    ) -> None:
        if text is not None and not text.strip():
            raise ValueError(Message("Escreva algum texto."))
        writer = PdfWriter(clone_from=open_reader(input_path))
        old = _comment_at(writer, page_index, index)
        if not is_written_text(old):
            raise ValueError(Message("Só um texto escrito na página pode ser editado assim."))
        rotation = int(old.get("/Rotate", 0)) % 360
        rect = normalize_rect(old["/Rect"])
        height = (rect[3] - rect[1]) if rotation in (0, 180) else (rect[2] - rect[0])
        old_text = str(old.get("/Contents", ""))
        old_color = re.search(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg", str(old.get("/DA", "")))
        spec = AnnotationSpec(
            page_index=page_index,
            kind="text",
            text=old_text if text is None else text,
            color=color or ("".join(f"{round(float(c) * 255):02x}" for c in old_color.groups()) if old_color else "000000"),
            font_size=font_size or height / _text_height_in_lines(len(old_text.split("\n"))),
            rotation=rotation,
        )
        # O canto de cima à esquerda fica: a caixa cresce (ou encolhe) para baixo e à direita.
        (_ux, _uy), (vx, vy) = _VISUAL_AXES.get(rotation, _VISUAL_AXES[0])
        x, y = _visual_origin(rect, rotation)
        drop = height - text_size(spec)[1]
        spec.position = (x + drop * vx, y + drop * vy)
        new = _build_annotation(writer, spec)
        for key in ("/F", "/T", "/NM", "/CreationDate"):
            if key in old:
                new[NameObject(key)] = old[key]
        new[NameObject("/M")] = TextStringObject(_pdf_date(datetime.datetime.now().astimezone()))
        annotations = writer.pages[page_index]["/Annots"].get_object()
        assert isinstance(annotations, ArrayObject)  # `_comment_at` já a achou lá
        annotations[index] = add_object(writer, new)
        write_pdf(writer, output_path)


class MoveAnnotation:
    """Leva um comentário existente para `new_rect` (left, bottom, right, top, no espaço do
    usuário): move e muda o tamanho junto o /Rect e os pontos que desenham a anotação
    (realce, caneta, seta, polígono). A aparência gravada (/AP) acompanha sozinha, porque o
    leitor a encaixa no /Rect."""

    def run(
        self, input_path: str, output_path: str, page_index: int, index: int, new_rect: tuple[float, float, float, float]
    ) -> None:
        new_left, new_bottom, new_right, new_top = normalize_rect(new_rect)
        if new_right - new_left < 1 or new_top - new_bottom < 1:
            raise ValueError(Message("A anotação ficaria pequena demais."))
        writer = PdfWriter(clone_from=open_reader(input_path))
        annotation = _comment_at(writer, page_index, index)
        left, bottom, right, top = normalize_rect(annotation["/Rect"])
        scale_x = (new_right - new_left) / (right - left) if right > left else 1
        scale_y = (new_top - new_bottom) / (top - bottom) if top > bottom else 1

        def moved(values) -> ArrayObject:
            return ArrayObject(
                FloatObject(
                    round(new_left + (float(v) - left) * scale_x if i % 2 == 0 else new_bottom + (float(v) - bottom) * scale_y, 4)
                )
                for i, v in enumerate(values)
            )

        annotation[NameObject("/Rect")] = ArrayObject(FloatObject(v) for v in (new_left, new_bottom, new_right, new_top))
        for key in _POINT_LISTS:
            if key in annotation:
                annotation[NameObject(key)] = moved(annotation[key])
        if "/InkList" in annotation:
            annotation[NameObject("/InkList")] = ArrayObject(moved(stroke) for stroke in annotation["/InkList"])
        annotation[NameObject("/M")] = TextStringObject(_pdf_date(datetime.datetime.now().astimezone()))
        write_pdf(writer, output_path)


# O pdfium (e os leitores em geral) desenha estes sozinhos, pela cor, quando não há /AP.
_REDRAWN_BY_READERS = {"/Highlight", "/Underline", "/StrikeOut", "/Squiggly", "/Text"}
_REDRAWN_HERE = {"/Ink", "/Square", "/Circle", "/Line"}


class RecolorAnnotations:
    """Troca a cor de comentários existentes, dados como (página, posição em /Annots).
    Realces, sublinhados, riscados e notas perdem a aparência gravada (os leitores a refazem
    com a cor nova); caneta, retângulo, círculo e linha ganham uma aparência nova, desenhada
    aqui. Os outros (carimbo, texto livre, polígono...) têm o desenho fixo e ficam como
    estão. Devolve (trocados, deixados como estavam)."""

    def run(self, input_path: str, output_path: str, items: list[tuple[int, int]], color: str) -> tuple[int, int]:
        writer = PdfWriter(clone_from=open_reader(input_path))
        changed = skipped = 0
        now = TextStringObject(_pdf_date(datetime.datetime.now().astimezone()))
        for page_index, index in items:
            annotation = _comment_at(writer, page_index, index)
            subtype = str(annotation.get("/Subtype", ""))
            if subtype not in _REDRAWN_BY_READERS | _REDRAWN_HERE:
                skipped += 1
                continue
            annotation[NameObject("/C")] = _color_array(color)
            annotation[NameObject("/M")] = now
            if subtype in _REDRAWN_BY_READERS:
                annotation.pop("/AP", None)
            else:
                annotation[NameObject("/AP")] = DictionaryObject({NameObject("/N"): _redraw(writer, annotation, color)})
            changed += 1
        write_pdf(writer, output_path)
        return changed, skipped


def _redraw(writer: PdfWriter, annotation, color: str):
    """Aparência nova de caneta, retângulo, círculo ou linha, pela geometria gravada."""
    rect = normalize_rect(annotation["/Rect"])
    width = float(annotation.get("/BS", {}).get("/W", 1))
    subtype = str(annotation["/Subtype"])
    if subtype == "/Ink":
        strokes = [
            [(float(stroke[i]), float(stroke[i + 1])) for i in range(0, len(stroke) - 1, 2)]
            for stroke in annotation["/InkList"]
        ]
        content = _ink_appearance_content([stroke for stroke in strokes if stroke], color, width)
    elif subtype == "/Line":
        line = tuple(float(v) for v in annotation["/L"])
        # shortcut: só a ponta aberta no fim (a que o app grava); outras pontas viram traço simples.
        kind = "arrow" if "/OpenArrow" in [str(name) for name in annotation.get("/LE", [])] else "line"
        content = _shape_appearance_content(kind, rect, color, width, line)
    else:
        content = _shape_appearance_content("square" if subtype == "/Square" else "circle", rect, color, width)
    return _make_appearance_stream(writer, rect, content)


def _describe_annotation_color(color_array) -> str:
    if not color_array:
        return ""
    values = [float(v) for v in color_array]
    if len(values) == 1:
        gray = round(values[0] * 255)
        return f"{gray:02x}{gray:02x}{gray:02x}"
    if len(values) == 3:
        return "".join(f"{round(v * 255):02x}" for v in values)
    if len(values) == 4:
        return ",".join(f"{v:.2f}" for v in values)  # CMYK: sem conversão exata para hex RGB
    return ""


class ExportAnnotationsCSV:
    """Exporta os comentários/anotações já existentes num PDF para CSV (ou Excel, se o
    arquivo terminar em .xlsx — ver `core/tabular.py`): página (a partir de 1), tipo, autor,
    texto e cor. Ignora links, widgets de formulário e popups de anotação (não são
    "comentários" no sentido de revisão de documento)."""

    def run(self, input_path: str, output_path: str) -> int:
        rows = ListAnnotations().run(input_path)
        write_table(
            output_path,
            ["pagina", "tipo", "autor", "texto", "cor"],
            ([row.page_index + 1, row.kind, row.author, row.content, row.color] for row in rows),
        )

        return len(rows)
