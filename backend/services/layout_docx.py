"""Word layout for quick drafts only; formal/AI/replay exports remain unchanged."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, Twips


def format_fingerprint(base):
    return hashlib.sha256(base.encode() + Path(__file__).read_bytes()).hexdigest()[:12]


def _flag(parent, name):
    node = parent.find(qn('w:' + name))
    if node is None:
        node = OxmlElement('w:' + name)
        parent.append(node)
    return node


def _section_break(before, properties):
    paragraph = OxmlElement('w:p')
    ppr = OxmlElement('w:pPr')
    paragraph.append(ppr)
    section = deepcopy(properties)
    section.get_or_add_type().set(qn('w:val'), 'nextPage')
    # A section-break paragraph should not consume a full body line.
    spacing = OxmlElement('w:spacing')
    for key, value in [('before', '0'), ('after', '0'), ('line', '20'), ('lineRule', 'exact')]:
        spacing.set(qn('w:' + key), value)
    ppr.append(spacing)
    ppr.append(section)
    before.addprevious(paragraph)


def _landscape_dispatch(doc):
    """Put the complete dispatch chapter, including source notes, in landscape."""
    if len(doc.sections) != 1:
        return False  # Preserve a supplied template's existing section design.
    headings = [p for p in doc.paragraphs if p.style.style_id == 'Heading1']
    start = next((p for p in headings if p.text.startswith('出動救災人員及裝備')), None)
    if start is None:
        return False
    following = headings[headings.index(start) + 1:]
    portrait = deepcopy(doc.sections[0]._sectPr)
    landscape = deepcopy(portrait)
    size = landscape.find(qn('w:pgSz'))
    width, height = size.get(qn('w:w')), size.get(qn('w:h'))
    size.set(qn('w:w'), height)
    size.set(qn('w:h'), width)
    size.set(qn('w:orient'), 'landscape')
    # Recover one body line in the shorter landscape page while retaining the
    # normal footer clearance and the template's body font/line spacing.
    landscape.find(qn('w:pgMar')).set(qn('w:top'), '737')  # 1.3 cm
    _section_break(start._p, portrait)
    if following:
        _section_break(following[0]._p, landscape)
    else:
        final = doc.sections[-1]._sectPr
        final.replace(final.find(qn('w:pgSz')), deepcopy(size))
        final.replace(final.find(qn('w:pgMar')), deepcopy(landscape.find(qn('w:pgMar'))))
    return True


def _footer(doc):
    section = doc.sections[0]
    paragraph = section.footer.paragraphs[0]
    # Preserve any existing footer content instead of silently deleting it.
    if paragraph.text.strip():
        paragraph = section.footer.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = Pt(12)
    paragraph.add_run('快速產報・未核可草稿　 第 ')
    for field, tail in [('PAGE', ' / '), ('NUMPAGES', ' 頁')]:
        node = OxmlElement('w:fldSimple')
        node.set(qn('w:instr'), field)
        run = OxmlElement('w:r')
        properties = OxmlElement('w:rPr')
        size = OxmlElement('w:sz')
        size.set(qn('w:val'), '20')
        properties.append(size)
        run.append(properties)
        value = OxmlElement('w:t')
        value.text = '1'
        run.append(value)
        node.append(run)
        paragraph._p.append(node)
        paragraph.add_run(tail)
    for run in paragraph.runs:
        run.font.size = Pt(10)


def format_quick_docx(path):
    doc = Document(path)
    _footer(doc)
    has_dispatch = any(len(t.columns) == 20 and '出動救災人員裝備' in t.cell(0, 4).text
                       for t in doc.tables)
    landscape = _landscape_dispatch(doc) if has_dispatch else False
    portrait_section = doc.sections[0]
    portrait_width = int((portrait_section.page_width - portrait_section.left_margin -
                          portrait_section.right_margin) / 635)
    landscape_width = int((portrait_section.page_height - portrait_section.left_margin -
                           portrait_section.right_margin) / 635)

    for paragraph in doc.paragraphs:
        if paragraph.style.style_id.startswith('Heading') or paragraph.style.style_id in {'Title', 'Subtitle'}:
            paragraph.paragraph_format.keep_with_next = True
            paragraph.paragraph_format.keep_together = True
        paragraph.paragraph_format.widow_control = True

    for table in doc.tables:
        headers = tuple(cell.text for cell in table.rows[0].cells)
        cases = headers == ('案件編號', '災情類別', '內容', '處理情形')
        dispatch = len(table.columns) == 20 and '出動救災人員裝備' in table.cell(0, 4).text
        width = landscape_width if dispatch and landscape else portrait_width
        if dispatch:
            ratios = [2.6, 2.0, 2.0, 2.0] + [1.25] * 16
            table.cell(0, 4).text = '出動救災人員裝備（人次、輛次）'
        elif cases:
            ratios = [7, 4, 11, 10]
            # Keep the short source introduction and title with the first case.
            # Bound this to the case section; do not chain a whole report/table.
            from docx.text.paragraph import Paragraph
            previous = table._tbl.getprevious()
            intro = []
            while previous is not None and previous.tag == qn('w:p'):
                paragraph = Paragraph(previous, doc)
                intro.append(paragraph)
                if paragraph.style.style_id.startswith('Heading'):
                    for item in intro:
                        item.paragraph_format.keep_with_next = True
                    break
                previous = previous.getprevious()
        else:
            # The renderer already chose per-cell widths, but Word also needs
            # matching tblGrid widths to honor them consistently on continued pages.
            ratios = [cell.width.twips if cell.width else 1 for cell in table.rows[-1].cells]
        widths = [int(width * value / sum(ratios)) for value in ratios]
        widths[-1] += width - sum(widths)
        for column, value in zip(table.columns, widths):
            column.width = Twips(value)
        _flag(table._tbl.tblPr, 'tblW').set(qn('w:w'), str(width))
        _flag(table._tbl.tblPr, 'tblW').set(qn('w:type'), 'dxa')

        for row_index, row in enumerate(table.rows):
            properties = row._tr.get_or_add_trPr()
            _flag(properties, 'cantSplit')
            is_header = row_index < (3 if dispatch else 1)
            if is_header:
                _flag(properties, 'tblHeader')
            # Use actual grid spans: merged dispatch headers appear several
            # times through row.cells, so assigning each alias a single width breaks them.
            column_index = 0
            for tc in row._tr.tc_lst:
                span = tc.grid_span
                tc.width = Twips(sum(widths[column_index:column_index + span]))
                column_index += span
            seen = set()
            for column_index, cell in enumerate(row.cells):
                if cell._tc in seen:
                    continue
                seen.add(cell._tc)
                if dispatch and is_header and ''.join(cell.text.split()) == '民間救難團體':
                    cell.text = '民間救難\n團體'
                margins = _flag(cell._tc.get_or_add_tcPr(), 'tcMar')
                for side in ('top', 'bottom'):
                    margin = _flag(margins, side)
                    margin.set(qn('w:w'), '20' if dispatch else '40')
                    margin.set(qn('w:type'), 'dxa')
                for paragraph in cell.paragraphs:
                    # Let long case tables paginate normally, but do not leave
                    # a single final case alone on a continuation page.
                    paragraph.paragraph_format.keep_with_next = (
                        is_header or (cases and len(table.rows) > 2 and row_index == len(table.rows) - 2))
                    paragraph.paragraph_format.space_before = Pt(0)
                    paragraph.paragraph_format.space_after = Pt(0)
                    if not is_header and column_index < len(headers) and headers[column_index] in {
                        '內容', '處理情形', '備註', '說明', '鄉鎮市名稱', '收容場所', '地點',
                    }:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
                    if dispatch:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        paragraph.paragraph_format.line_spacing = Pt(12)
                        _flag(paragraph._p.get_or_add_pPr(), 'snapToGrid').set(qn('w:val'), '0')
                        for run in paragraph.runs:
                            run.font.size = Pt(10)
                            if is_header:
                                run.bold = True

        # Reduce the anonymous spacer after tables without touching body styles.
        following = table._tbl.getnext()
        if following is not None and following.tag == qn('w:p') and not following.xpath('.//w:t'):
            from docx.text.paragraph import Paragraph
            spacer = Paragraph(following, doc)
            spacer.paragraph_format.space_before = Pt(0)
            spacer.paragraph_format.space_after = Pt(0)
            spacer.paragraph_format.line_spacing = Pt(4)
    doc.save(path)
