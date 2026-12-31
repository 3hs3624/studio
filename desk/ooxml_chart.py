"""Line charts for the Excel and Word writers (xlsx.py, docx.py), as the native chart part of Office: the reader can resize
and edit them. No dependency, as in the two writers."""
from xml.sax.saxutils import escape

TYPE = 'application/vnd.openxmlformats-officedocument.drawingml.chart+xml'
RELATION = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = ('xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      f'xmlns:r="{RELATION}"')
COLORS, MARKS, INK, GRID = ('4C5EE8', '2A9D8F'), ('circle', 'square'), '465763', 'D9DFE4'  # as on the screen; the mark tells the lines apart in print


def _text(size, bold=0): return f'<a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{size}" b="{bold}"><a:solidFill><a:srgbClr val="{INK}"/></a:solidFill></a:defRPr></a:pPr>'


def _strings(ref, values): return f'<c:strRef><c:f>{escape(ref)}</c:f><c:strCache><c:ptCount val="{len(values)}"/>' + ''.join(f'<c:pt idx="{i}"><c:v>{escape(str(v))}</c:v></c:pt>' for i, v in enumerate(values)) + '</c:strCache></c:strRef>'


def _numbers(ref, values): return f'<c:numRef><c:f>{escape(ref)}</c:f><c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{len(values)}"/>' + ''.join(f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>' for i, v in enumerate(values)) + '</c:numCache></c:numRef>'


def lines(title, labels, series, data=''):
    """The chart part. labels: (ref, values); series: (name ref, name, values ref, values), at most two. `data`: relation id of the workbook a Word chart carries."""
    line = lambda color, width: f'<a:ln w="{width}" cap="rnd"><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:round/></a:ln>'
    drawn = ''.join(
        f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx>{_strings(name_ref, [name])}</c:tx><c:spPr>{line(COLORS[i], 25400)}</c:spPr>'
        f'<c:marker><c:symbol val="{MARKS[i]}"/><c:size val="6"/><c:spPr><a:solidFill><a:srgbClr val="{COLORS[i]}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr></c:marker>'
        f'<c:cat>{_strings(*labels)}</c:cat><c:val>{_numbers(ref, values)}</c:val><c:smooth val="0"/></c:ser>' for i, (name_ref, name, ref, values) in enumerate(series))
    axis = f'<c:txPr>{_text(800)}<a:endParaRPr lang="ko-KR"/></a:p></c:txPr>'
    whole = '<c:majorUnit val="1"/>' if max((v for *_, values in series for v in values), default=0) < 5 else ''  # records are counted in whole numbers
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<c:chartSpace {NS}><c:roundedCorners val="0"/><c:chart><c:title><c:tx><c:rich>{_text(1100, 1)}<a:r><a:rPr lang="ko-KR" sz="1100" b="1"><a:solidFill><a:srgbClr val="{INK}"/></a:solidFill></a:rPr><a:t>{escape(title)}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
            f'<c:autoTitleDeleted val="0"/><c:plotArea><c:layout/><c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{drawn}<c:marker val="1"/><c:axId val="1001"/><c:axId val="1002"/></c:lineChart>'
            f'<c:catAx><c:axId val="1001"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/><c:numFmt formatCode="General" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="low"/><c:spPr>{line(GRID, 9525)}</c:spPr>{axis}<c:crossAx val="1002"/><c:crosses val="autoZero"/></c:catAx>'
            f'<c:valAx><c:axId val="1002"/><c:scaling><c:orientation val="minMax"/><c:min val="0"/></c:scaling><c:delete val="0"/><c:axPos val="l"/><c:majorGridlines><c:spPr>{line(GRID, 9525)}</c:spPr></c:majorGridlines><c:numFmt formatCode="#,##0" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/><c:spPr><a:ln><a:noFill/></a:ln></c:spPr>{axis}<c:crossAx val="1001"/><c:crosses val="autoZero"/><c:crossBetween val="between"/>{whole}</c:valAx>'
            f'</c:plotArea><c:legend><c:legendPos val="b"/><c:overlay val="0"/>{axis}</c:legend><c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
            + (f'<c:externalData r:id="{data}"><c:autoUpdate val="0"/></c:externalData>' if data else '') + '</c:chartSpace>')


def frame(relation):
    """The graphic that points to a chart part, for a drawing."""
    return f'<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:r="{RELATION}" r:id="{relation}"/></a:graphicData></a:graphic>'
