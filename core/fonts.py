"""Fontes TrueType embutidas em todo texto que o app desenha nos PDFs.

As fontes base14 do PDF (Helvetica, Courier...) não são embutidas e só cobrem o WinAnsi
(Latin-1, mais ou menos): "Ł", "ő", "€" em alguns leitores, grego, cirílico e símbolos
saíam como "?" ou sumiam — em marca d'água, numeração, carimbos, edição de texto, OCR, XML e
na conversão do Office. As fontes DejaVu (licença livre, ver `data/fonts/LICENSE-DejaVu.txt`)
cobrem latim estendido, grego, cirílico e muitos símbolos, e o reportlab embute só os glifos
usados (subconjunto), então o arquivo quase não cresce.

Chinês, japonês e coreano a DejaVu não tem: esses caracteres saem numa fonte do sistema que os
tenha (`FALLBACK`, achada na primeira vez), em vez de virar quadrados. Embutir uma fonte CJK
deixaria o instalador dezenas de MB maior; sem nenhuma no sistema, continua como antes. Emoji
colorido o reportlab não desenha.
"""

import os
import sys
import threading
from pathlib import Path

from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

FONTS_DIR = Path(__file__).resolve().parent / "data" / "fonts"

SANS = "OpenFolioSans"
SANS_BOLD = "OpenFolioSans-Bold"
MONO = "OpenFolioMono"

_FILES = {
    SANS: "DejaVuSans.ttf",
    SANS_BOLD: "DejaVuSans-Bold.ttf",
    MONO: "DejaVuSansMono.ttf",
}

FALLBACK = "OpenFolioFallback"
# Fontes TrueType com CJK que costumam vir no sistema, da preferida à última opção (as Noto CJK
# do Linux são OpenType com contornos CFF, que o reportlab não lê).
_FALLBACK_CANDIDATES = {
    "win32": [
        (os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name), index)
        for name, index in (("msyh.ttc", 0), ("YuGothR.ttc", 0), ("malgun.ttf", 0), ("msgothic.ttc", 0), ("simsun.ttc", 0))
    ],
    "darwin": [
        ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
        ("/Library/Fonts/Arial Unicode.ttf", 0),
        ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 0),
    ],
    "linux": [
        ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
        ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ],
}

_lock = threading.Lock()
_registered = False
_fallback: bool | None = None  # None: ainda não procurada


def register_fonts() -> None:
    """Registra as fontes no reportlab (uma vez por processo, de qualquer thread)."""
    global _registered
    if _registered:
        return
    with _lock:
        if _registered:
            return
        for name, filename in _FILES.items():
            pdfmetrics.registerFont(TTFont(name, str(FONTS_DIR / filename)))
        pdfmetrics.registerFontFamily(SANS, normal=SANS, bold=SANS_BOLD, italic=SANS, boldItalic=SANS_BOLD)
        _registered = True


def font_file(name: str) -> Path:
    return FONTS_DIR / _FILES[name]


def _has_fallback() -> bool:
    """Registra a fonte de reserva na primeira vez que ela faz falta; False se não há nenhuma."""
    global _fallback
    if _fallback is None:
        with _lock:
            if _fallback is None:
                _fallback = False
                platform = "linux" if sys.platform.startswith("linux") else sys.platform
                for path, index in _FALLBACK_CANDIDATES.get(platform, []):
                    if not os.path.isfile(path):
                        continue
                    try:
                        pdfmetrics.registerFont(TTFont(FALLBACK, path, subfontIndex=index))
                    except Exception:  # noqa: BLE001 — formato que o reportlab não lê: a próxima
                        continue
                    _fallback = True
                    break
    return _fallback


def _has_glyph(font: str, char: str) -> bool:
    face = getattr(pdfmetrics.getFont(font), "face", None)
    return face is None or ord(char) in face.charToGlyph or char in "\n\r\t"


def text_runs(text: str, font: str) -> list[tuple[str, str]]:
    """O texto em pedaços (texto, fonte): o que a `font` não tem e a reserva tem vai na reserva."""
    register_fonts()
    if all(_has_glyph(font, char) for char in text) or not _has_fallback():
        return [(text, font)]
    runs: list[tuple[str, str]] = []
    for char in text:
        chosen = font if _has_glyph(font, char) or not _has_glyph(FALLBACK, char) else FALLBACK
        if runs and runs[-1][1] == chosen:
            runs[-1] = (runs[-1][0] + char, chosen)
        else:
            runs.append((char, chosen))
    return runs


def text_width(text: str, font: str, size: float) -> float:
    register_fonts()
    return sum(pdfmetrics.stringWidth(run, run_font, size) for run, run_font in text_runs(text, font))


def draw_text(canvas, x: float, y: float, text: str, font: str, size: float, centered: bool = False) -> None:
    """`canvas.drawString` com a fonte de reserva para o que a `font` não tem (centrado em x,
    com `centered`). Deixa a `font` escolhida no canvas."""
    if centered:
        x -= text_width(text, font, size) / 2
    for run, run_font in text_runs(text, font):
        canvas.setFont(run_font, size)
        canvas.drawString(x, y, run)
        x += pdfmetrics.stringWidth(run, run_font, size)
    canvas.setFont(font, size)


def wrap_text(text: str, font: str, size: float, max_width: float) -> list[str]:
    """Quebra `text` em linhas que cabem em `max_width`, respeitando as quebras de linha que
    já existem no texto. Uma palavra mais larga que a linha é quebrada no meio."""
    register_fonts()
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        if not paragraph.strip():
            lines.append("")
            continue
        for line in simpleSplit(paragraph, font, size, max_width):
            lines.extend(_split_long_word(line, font, size, max_width))
    return lines


def _split_long_word(line: str, font: str, size: float, max_width: float) -> list[str]:
    if pdfmetrics.stringWidth(line, font, size) <= max_width or len(line) <= 1:
        return [line]
    pieces, current = [], ""
    for char in line:
        if current and pdfmetrics.stringWidth(current + char, font, size) > max_width:
            pieces.append(current)
            current = char
        else:
            current += char
    if current:
        pieces.append(current)
    return pieces
