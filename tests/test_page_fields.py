"""core/page_fields.py: as linhas e caixinhas de um formulário em papel, achadas no desenho."""

import pypdfium2 as pdfium
from reportlab.pdfgen import canvas as rl_canvas

from core.geometry import PageGeometry
from core.page_fields import box_at, line_below, paper_fields


def _fields(path):
    document = pdfium.PdfDocument(str(path))
    page = document[0]
    textpage = page.get_textpage()
    geometry = PageGeometry.from_pdfium_page(page)
    try:
        return paper_fields(page, textpage, geometry), geometry
    finally:
        textpage.close()
        page.close()
        document.close()


def test_lines_boxes_and_underscores_are_found_in_reading_order(tmp_path):
    path = tmp_path / "papel.pdf"
    canvas = rl_canvas.Canvas(str(path), pagesize=(400, 300))
    canvas.rect(60, 120, 12, 12)  # caixinha, mais abaixo
    canvas.line(70, 250, 380, 250)  # linha para escrever
    canvas.drawString(20, 200, "CPF: ______________")  # linha em texto
    canvas.rect(20, 20, 200, 60)  # um quadro grande: não é campo
    canvas.line(300, 100, 302, 160)  # um traço quase vertical: também não
    canvas.showPage()
    canvas.save()

    fields, geometry = _fields(path)

    assert [f.kind for f in fields] == ["line", "line", "box"]
    assert box_at(fields, geometry, 61, 121) == fields[2]  # no canto da caixinha
    assert box_at(fields, geometry, 100, 126) is None
    assert line_below(fields, geometry, 150, 258) == fields[0]  # um pouco acima da linha
    assert line_below(fields, geometry, 150, 280) is None  # longe demais
    assert line_below(fields, geometry, 90, 203) == fields[1]  # os "____" do CPF
