"""Read and write OpenDocument files with the standard library only.

Writers produce the minimal files LibreOffice opens. Readers accept what
LibreOffice saves: repeated rows and columns, spans, spaces and embedded charts.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "chart": "urn:oasis:names:tc:opendocument:xmlns:chart:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
}
MAX_ROWS = 2000
MAX_COLS = 200


def q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{NS[prefix]}}}{local}"


_ROOT_ATTRS = " ".join(
    f'xmlns:{k}="{v}"' for k, v in NS.items() if k != "manifest"
)


def _write_package(path: Path, mime: str, content: str, extra: dict[str, str] | None = None,
                   extra_manifest: list[tuple[str, str]] = ()) -> None:
    entries = [("/", mime), ("content.xml", "text/xml")] + list(extra_manifest)
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<manifest:manifest xmlns:manifest="{NS["manifest"]}" manifest:version="1.2">'
        + "".join(
            f'<manifest:file-entry manifest:full-path="{p}" manifest:media-type="{m}"'
            + (' manifest:version="1.2"' if p == "/" else "")
            + "/>"
            for p, m in entries
        )
        + "</manifest:manifest>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), mime, compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
        for name, data in (extra or {}).items():
            z.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("META-INF/manifest.xml", manifest, compress_type=zipfile.ZIP_DEFLATED)
    tmp.replace(path)


def _cell_xml(cell) -> str:
    """cell: None, str, int/float, or ("=FORMULA", value)."""
    if cell is None:
        return "<table:table-cell/>"
    if isinstance(cell, tuple):
        formula, value = cell
        return (
            f'<table:table-cell table:formula="of:{escape(formula, {chr(34): "&quot;"})}" '
            f'office:value-type="float" office:value="{value}"><text:p>{value}</text:p>'
            "</table:table-cell>"
        )
    if isinstance(cell, (int, float)) and not isinstance(cell, bool):
        return (
            f'<table:table-cell office:value-type="float" office:value="{cell}">'
            f"<text:p>{cell}</text:p></table:table-cell>"
        )
    return (
        f'<table:table-cell office:value-type="string"><text:p>{escape(str(cell))}'
        "</text:p></table:table-cell>"
    )


def write_ods(path: Path, rows: list[list], sheet: str = "Sheet1", chart: dict | None = None) -> None:
    """chart: {"range": "Sheet1.A1:B4", "class": "bar", "legend": "end"} embeds a chart."""
    body = "".join(
        "<table:table-row>" + "".join(_cell_xml(c) for c in row) + "</table:table-row>"
        for row in rows
    )
    shapes = ""
    extra: dict[str, str] = {}
    manifest: list[tuple[str, str]] = []
    if chart:
        shapes = (
            "<table:shapes><draw:frame svg:width=\"12cm\" svg:height=\"7cm\" "
            'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0">'
            '<draw:object xlink:href="./Object 1" xlink:type="simple" xlink:show="embed" '
            'xlink:actuate="onLoad"/></draw:frame></table:shapes>'
        )
        legend = (
            f'<chart:legend chart:legend-position="{chart["legend"]}"/>' if chart.get("legend") else ""
        )
        extra["Object 1/content.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_ROOT_ATTRS} '
            'office:version="1.2"><office:body><office:chart>'
            f'<chart:chart chart:class="chart:{chart["class"]}">{legend}'
            f'<chart:plot-area table:cell-range-address="{chart["range"]}"/>'
            "</chart:chart></office:chart></office:body></office:document-content>"
        )
        manifest = [
            ("Object 1/", "application/vnd.oasis.opendocument.chart"),
            ("Object 1/content.xml", "text/xml"),
        ]
    content = (
        f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_ROOT_ATTRS} '
        'office:version="1.2"><office:body><office:spreadsheet>'
        f'<table:table table:name="{escape(sheet)}">{shapes}{body}</table:table>'
        "</office:spreadsheet></office:body></office:document-content>"
    )
    _write_package(path, "application/vnd.oasis.opendocument.spreadsheet", content, extra, manifest)


def write_odt(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<text:p>{escape(p)}</text:p>" for p in paragraphs)
    content = (
        f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_ROOT_ATTRS} '
        f'office:version="1.2"><office:body><office:text>{body}</office:text>'
        "</office:body></office:document-content>"
    )
    _write_package(path, "application/vnd.oasis.opendocument.text", content)


def _text(element) -> str:
    """Visible text of a text:p or text:h, with text:s, tab and line breaks."""
    parts: list[str] = []

    def walk(node):
        if node.text:
            parts.append(node.text)
        for child in node:
            if child.tag == q("text:s"):
                parts.append(" " * int(child.get(q("text:c"), "1")))
            elif child.tag == q("text:tab"):
                parts.append("\t")
            elif child.tag == q("text:line-break"):
                parts.append("\n")
            elif child.tag in (q("office:annotation"), q("text:note")):
                pass
            else:
                walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(element)
    return "".join(parts)


def _content(path: Path, member: str = "content.xml"):
    with zipfile.ZipFile(path) as z:
        return ET.fromstring(z.read(member))


class Cell:
    __slots__ = ("type", "value", "formula", "text")

    def __init__(self, type_: str = "", value: str = "", formula: str = "", text: str = ""):
        self.type, self.value, self.formula, self.text = type_, value, formula, text

    def number(self) -> float | None:
        if self.type in ("float", "currency", "percentage") and self.value:
            return float(self.value)
        return None

    def __repr__(self) -> str:
        return f"Cell({self.type!r}, {self.value!r}, {self.formula!r}, {self.text!r})"


def read_sheets(path: Path) -> dict[str, list[list[Cell]]]:
    root = _content(path)
    sheets: dict[str, list[list[Cell]]] = {}
    for table in root.iter(q("table:table")):
        grid: list[list[Cell]] = []
        for row in table.iter(q("table:table-row")):
            cells: list[Cell] = []
            for cell in row:
                if cell.tag not in (q("table:table-cell"), q("table:covered-table-cell")):
                    continue
                value = (
                    cell.get(q("office:value"))
                    or cell.get(q("office:date-value"))
                    or cell.get(q("office:boolean-value"))
                    or ""
                )
                item = Cell(
                    cell.get(q("office:value-type"), ""),
                    value,
                    cell.get(q("table:formula"), ""),
                    "\n".join(_text(p) for p in cell.iter(q("text:p"))),
                )
                repeat = min(int(cell.get(q("table:number-columns-repeated"), "1")), MAX_COLS)
                cells.extend(item if i == 0 else Cell(item.type, item.value, item.formula, item.text)
                             for i in range(repeat))
                if len(cells) >= MAX_COLS:
                    break
            repeat = int(row.get(q("table:number-rows-repeated"), "1"))
            for _ in range(min(repeat, MAX_ROWS - len(grid))):
                grid.append(list(cells))
            if len(grid) >= MAX_ROWS:
                break
        while grid and all(not (c.type or c.text) for c in grid[-1]):
            grid.pop()
        sheets[table.get(q("table:name"), "")] = grid
    return sheets


def cell(grid: list[list[Cell]], ref: str) -> Cell:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    row = int("".join(ch for ch in ref if ch.isdigit())) - 1
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - 64)
    col -= 1
    if row < len(grid) and col < len(grid[row]):
        return grid[row][col]
    return Cell()


def charts(path: Path) -> list[dict]:
    """Every chart embedded in a spreadsheet: class, legend position, range."""
    root = _content(path)
    found = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for obj in root.iter(q("draw:object")):
            href = obj.get(q("xlink:href"), "").removeprefix("./").rstrip("/")
            member = f"{href}/content.xml"
            if member not in names:
                continue
            doc = ET.fromstring(z.read(member))
            for chart in doc.iter(q("chart:chart")):
                legend = chart.find(q("chart:legend"))
                area = chart.find(q("chart:plot-area"))
                found.append({
                    "class": chart.get(q("chart:class"), "").removeprefix("chart:"),
                    "legend": None if legend is None else legend.get(q("chart:legend-position"), ""),
                    "range": "" if area is None else area.get(q("table:cell-range-address"), ""),
                })
    return found


def paragraphs(path: Path) -> list[str]:
    root = _content(path)
    body = root.find(f"{q('office:body')}/{q('office:text')}")
    if body is None:
        return []
    return [_text(el) for el in body.iter() if el.tag in (q("text:p"), q("text:h"))]
