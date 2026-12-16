"""Write the fixture workbook: a small studio's year, with December as the last row."""
from pathlib import Path

ROWS = [("January", 12000, 21400, 1850, 940), ("February", 12000, 21400, 1850, 1210),
        ("March", 12000, 22100, 1920, 2480), ("April", 12000, 22100, 1920, 760),
        ("May", 12000, 22100, 2040, 3120), ("June", 12000, 24800, 2040, 1890),
        ("July", 12400, 24800, 2040, 640), ("August", 12400, 24800, 2110, 310),
        ("September", 12400, 26200, 2110, 4250), ("October", 12400, 26200, 2260, 2930),
        ("November", 12400, 28900, 2260, 1480), ("December", 12400, 31200, 2260, 2350)]
HEAD = ("", "Rent", "Salaries", "Tools", "Travel", "Total")
NS = ' '.join(f'xmlns:{p}="urn:oasis:names:tc:opendocument:xmlns:{u}:1.0"' for p, u in (
    ("office", "office"), ("table", "table"), ("text", "text"), ("style", "style"),
    ("fo", "xsl-fo-compatible"), ("number", "datastyle")))


def write(path: Path) -> Path:
    def words(value, style):
        return (f'<table:table-cell table:style-name="{style}" office:value-type="string">'
                f"<text:p>{value}</text:p></table:table-cell>")

    def number(value, style="n"):
        return (f'<table:table-cell table:style-name="{style}" office:value-type="float" '
                f'office:value="{value}"><text:p>{value:,}</text:p></table:table-cell>')

    rows = ['<table:table-row table:style-name="r">' + "".join(words(h, "h") for h in HEAD) + "</table:table-row>"]
    for month, *values in ROWS:
        rows.append('<table:table-row table:style-name="r">' + words(month, "m") +
                    "".join(number(v) for v in values) + number(sum(values), "t") + "</table:table-row>")
    font = 'style:font-name="Liberation Sans" fo:font-size="10.5pt"'
    pad = '<style:table-cell-properties style:vertical-align="middle" fo:padding="0.05in"/>'
    right = '<style:paragraph-properties fo:text-align="end"/>'
    path.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document {NS} office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.spreadsheet">
<office:automatic-styles>
<number:number-style style:name="N"><number:number number:decimal-places="0" number:min-integer-digits="1" number:grouping="true"/></number:number-style>
<style:style style:name="c" style:family="table-column"><style:table-column-properties style:column-width="0.98in"/></style:style>
<style:style style:name="r" style:family="table-row"><style:table-row-properties style:row-height="0.27in" style:use-optimal-row-height="false"/></style:style>
<style:style style:name="h" style:family="table-cell">{pad}{right}<style:text-properties {font} fo:font-weight="bold"/></style:style>
<style:style style:name="m" style:family="table-cell">{pad}<style:text-properties {font}/></style:style>
<style:style style:name="n" style:family="table-cell" style:data-style-name="N">{pad}{right}<style:text-properties {font}/></style:style>
<style:style style:name="t" style:family="table-cell" style:data-style-name="N">{pad}{right}<style:text-properties {font} fo:font-weight="bold"/></style:style>
</office:automatic-styles><office:body><office:spreadsheet><table:table table:name="2026">
<table:table-column table:style-name="c" table:number-columns-repeated="6"/>
{"".join(rows)}</table:table></office:spreadsheet></office:body></office:document>''', "utf-8")
    return path
