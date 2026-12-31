"""A small Word (.docx) writer: headings, paragraphs, tables and line charts, without a library (as xlsx.py does for Excel)."""
import io
import re
import zipfile
from xml.sax.saxutils import escape

_ILLEGAL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f]')
NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
FONT = '맑은 고딕'


def _run(text, bold=False, size=20):
    lines = _ILLEGAL.sub('', str(text)).split('\n')
    body = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(x)}</w:t>' for x in lines)
    return f'<w:r><w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/></w:rPr>{body}</w:r>'


def _paragraph(text, style='', bold=False, size=20):
    look = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ''
    return f'<w:p>{look}{_run(text, bold, size)}</w:p>'


def _table(columns, rows):
    edges = ''.join(f'<w:{side} w:val="single" w:sz="4" w:color="A6A6A6"/>' for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))

    def line(cells, head=False):
        shade = '<w:shd w:val="clear" w:color="auto" w:fill="D9D9D9"/>' if head else ''
        return ('<w:tr>' + ('<w:trPr><w:tblHeader/></w:trPr>' if head else '')
                + ''.join(f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/>{shade}</w:tcPr>{_paragraph("" if x is None else x, bold=head, size=18)}</w:tc>' for x in cells) + '</w:tr>')
    grid = ''.join(f'<w:gridCol w:w="{9600 // len(columns)}"/>' for _ in columns)
    return (f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{edges}</w:tblBorders></w:tblPr><w:tblGrid>{grid}</w:tblGrid>'
            + line(columns, True) + ''.join(line(r) for r in rows) + '</w:tbl><w:p/>')


def _charts(charts, first):
    """One paragraph with the charts side by side, two in a row; `first` is the number of the first chart part."""
    from .ooxml_chart import frame
    wide, high = 3024000, 1980000  # 8.4 x 5.5 cm
    name = lambda c: escape(c['title'], {'"': '&quot;'})
    return '<w:p>' + ''.join(
        f'<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{wide}" cy="{high}"/>'
        f'<wp:docPr id="{n}" name="{name(c)}" descr="{name(c)} 꺾은선"/><wp:cNvGraphicFramePr/>{frame(f"rIdChart{n}")}</wp:inline></w:drawing></w:r>' for n, c in enumerate(charts, first)) + '</w:p>'


def _chart_part(c):
    """The chart and the small workbook that Word opens for [데이터 편집]."""
    from .ooxml_chart import lines
    from .xlsx import _col, workbook
    end = _col(len(c['labels']))
    part = lines(c['title'], (f'Sheet1!$B$1:${end}$1', c['labels']), [(f'Sheet1!$A${i}', name, f'Sheet1!$B${i}:${end}${i}', values) for i, (name, values) in enumerate(c['lines'], 2)], 'rId1')
    return part, workbook([('Sheet1', [['', *c['labels']], *[[name, *values] for name, values in c['lines']]])])


def document(blocks):
    """blocks: ('title' | 'heading' | 'text', text) ('table', columns, rows) or ('lines', charts), a chart being
    dict(title, labels, lines=[(name, numbers)]). Returns the .docx bytes."""
    out, charts = [], []
    for kind, *rest in blocks:
        if kind == 'table': out.append(_table(*rest))
        elif kind == 'lines':
            out.append(_charts(rest[0], len(charts) + 1))
            charts += rest[0]
        else: out.append(_paragraph(rest[0], {'title': 'Title', 'heading': 'Heading1'}.get(kind, ''), kind != 'text', {'title': 36, 'heading': 26}.get(kind, 20)))
    body = (f'<w:document {NS}><w:body>' + ''.join(out) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>')
    style = lambda ident, name, level: f'<w:style w:type="paragraph" w:styleId="{ident}"><w:name w:val="{name}"/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/>{level}</w:pPr></w:style>'
    styles = (f'<w:styles {NS}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:eastAsia="{FONT}"/><w:sz w:val="20"/></w:rPr></w:rPrDefault></w:docDefaults>'
              + style('Title', 'Title', '') + style('Heading1', 'heading 1', '<w:outlineLvl w:val="0"/>') + '</w:styles>')
    head, office = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    package = 'http://schemas.openxmlformats.org/package/2006'
    main = 'application/vnd.openxmlformats-officedocument.wordprocessingml'
    from .ooxml_chart import TYPE
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', f'{head}<Types xmlns="{package}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   + ('<Default Extension="xlsx" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"/>' if charts else '')
                   + ''.join(f'<Override PartName="/word/charts/chart{n}.xml" ContentType="{TYPE}"/>' for n in range(1, len(charts) + 1))
                   + f'<Override PartName="/word/document.xml" ContentType="{main}.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="{main}.styles+xml"/></Types>')
        z.writestr('_rels/.rels', f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/_rels/document.xml.rels', f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{office}/styles" Target="styles.xml"/>'
                   + ''.join(f'<Relationship Id="rIdChart{n}" Type="{office}/chart" Target="charts/chart{n}.xml"/>' for n in range(1, len(charts) + 1)) + '</Relationships>')
        z.writestr('word/document.xml', head + body)
        z.writestr('word/styles.xml', head + styles)
        for n, c in enumerate(charts, 1):
            part, data = _chart_part(c)
            z.writestr(f'word/charts/chart{n}.xml', part)
            z.writestr(f'word/embeddings/chart{n}.xlsx', data)
            z.writestr(f'word/charts/_rels/chart{n}.xml.rels', f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{office}/package" Target="../embeddings/chart{n}.xlsx"/></Relationships>')
    return buf.getvalue()
