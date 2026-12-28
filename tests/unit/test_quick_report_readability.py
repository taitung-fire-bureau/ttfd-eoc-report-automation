"""Quick-report regressions: missing counts, preserved evidence and Word isolation."""
from copy import deepcopy
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
import pytest

from backend.scripts import board_query, board_replay_generate
from backend.services.report_composer import compose_markdown, compose_markdown_with_values
from backend.services.layout_readability import flooding_references, summary_overrides


def evidence(category, text, record, department='測試單位'):
    return {'source_type': 'Fire_Dept_Scraper',
            'source': {'source_system': 'TTFD_BOARD_DB', 'source_mode': 'primary',
                       'source_locator': 'eventdetail', 'source_record_id': f'eventdetail#{record}',
                       'source_field': 'eventdetail.content',
                       'observation_time': '2026-10-23T22:00:00+08:00',
                       'fetched_at': '2026-10-23T23:34:00+08:00'},
            'content': {'category': category, 'content': text, 'department': department}}


@pytest.fixture
def quick_state():
    return {'layout_preview': True, 'layout_event': '測試颱風災害應變中心',
            'layout_generated_at': '2026-10-23T23:34:00+08:00',
            'report_seq': 3, 'electricity': {}, 'water_facility': [],
            'summary_power': '(一)電力：未提供，待確認。(二)民生用水：未提供，待確認。(三)電信：未提供。',
            'raw_evidence': [
                evidence('維生管線(電力)', '曾停1655戶；停電中0戶。本縣轄區已全數復電。', 1),
                evidence('維生管線(自來水)', '截至23時，供水正常。', 2),
                evidence('維生管線(通訊)', '上午3部基地台失聯；下午基地台全部恢復。障礙剩20個。', 3),
                evidence('交通運輸(道路)', '路段積淹水，封閉外側車道。', 4),
                evidence('交通運輸(鐵路、公車、船班、航空)', '一、海運：航線全日停駛。\n二、空運：班機取消。', 5),
                evidence('疏散撤離', '成功公所：依親1人。', 6),
                evidence('收容安置', '收容所能量177所，容額13,338人。物資整備中。', 7),
            ],
            'traffic_incidents': [{'類別': '道路', '內容': '路段積淹水，封閉外側車道。', '來源單位': '測試單位'}]}


def chapter(md, title):
    return md.split('## ' + title, 1)[1].split('\n## ', 1)[0]


def test_quick_summary_does_not_mislabel_notices_or_capacity(quick_state):
    original = deepcopy(quick_state)
    md = compose_markdown(quick_state)
    summary = chapter(md, '災情簡要')
    assert '全數復電' in summary and '供水正常' in summary
    assert '電力：未提供，待確認' not in summary
    assert '13,338' in summary and '容量及整備數不等於實際收容人數' in summary
    assert '障礙剩20個' in summary and '依親1人' in summary
    assert '航線全日停駛' in summary and '班機取消' in summary
    assert '詳陸、三' not in summary and '詳伍' not in summary
    assert '成功公所：依親1人。社會處' not in md
    assert '臺東縣測試颱風災害應變中心' in md
    assert quick_state == original


def test_notices_are_retained_once_with_their_source_time(quick_state):
    md = compose_markdown(quick_state)
    details = chapter(md, '災情統計')
    for event in quick_state['raw_evidence'][:5]:
        for line in event['content']['content'].splitlines():
            assert details.count(line) == 1
    assert '來源登錄時間：2026/10/23 22:00（臺北時間）' in details
    assert '故障及恢復狀態依原通報時點判讀' in details
    assert '實際收容人數的結構化明細' in chapter(md, '撤離及收容情形')
    assert '容額13,338人' in chapter(md, '撤離及收容情形')
    assert '| 電力 | 未提供 | 未提供 | 未提供 | 已取得文字通報' in details


def test_quick_narrative_number_keeps_exact_record_and_location(quick_state):
    md, records = compose_markdown_with_values(quick_state)
    record = next(r for r in records if r.get('field') == 'notice_content'
                  and str(r.get('rendered')) == '1655')
    assert record['source']['source_record_id'] == 'eventdetail#1'
    assert record['source']['source_field'] == 'eventdetail.content'
    assert record['location_bound']
    assert md.splitlines()[record['line_no'] - 1][record['start']:record['end']] == '1655'


def test_flood_references_only_point_to_visible_related_content(quick_state):
    assert flooding_references(quick_state) == ['陸、三交通災情']
    md = compose_markdown(quick_state)
    assert '尚未取得完整地區淹水統計' in md
    assert '已取得含淹水相關敘述的通報，詳陸、三交通災情' in md
    assert flooding_references({}) == []
    closed = {'layout_emic_cases': {'selected': {'rows': [
        {'CLOSE_STATUS': '是', 'CASE_DESCRIPTION': '積淹水'}]}}}
    assert flooding_references(closed) == []


def test_formal_composer_remains_on_existing_path(quick_state):
    md = compose_markdown({**quick_state, 'layout_preview': False})
    summary = chapter(md, '災情簡要')
    assert '電力：未提供，待確認' in summary
    assert '物資整備中' in summary
    assert '大眾運輸通報原文' not in md
    assert '| 道路 | 路段積淹水' in md
    assert '數量欄位未提供；已取得文字通報' not in md


def test_quick_summary_keeps_available_structured_data_without_prebuilt_summary():
    result = summary_overrides({'electricity': {'影響數目': 0}, 'water_facility': [{}],
                                'evacuation_rows': [{}], 'shelter_rows': [{}]}, {})
    assert '曾停電 0' in result['power'] and '修復 未提供' in result['power']
    assert '影響戶數 未提供' in result['power']
    assert '累計撤離：未提供' in result['shelter']
    assert '收容合計：未提供' in result['shelter']


def test_quick_excerpt_preserves_negation_and_explicit_time(quick_state):
    quick_state['raw_evidence'][2]['content']['content'] = (
        '10月23日\n1.基地台失聯3部。\n10/23下午\n1.基地台未全部恢復，仍有1部失聯。\n2.電話障礙剩8個。')
    summary = chapter(compose_markdown(quick_state), '災情簡要')
    assert '10/23下午／基地台未全部恢復，仍有1部失聯' in summary
    assert '電話障礙剩8個' in summary
    assert '基地台全部恢復' not in summary


def test_summary_numbers_bind_to_notice_content_not_registration_time(quick_state):
    md, records = compose_markdown_with_values(quick_state)
    for value, record_id in [('20', 'eventdetail#3'), ('1', 'eventdetail#6'), ('13,338', 'eventdetail#7')]:
        record = next(r for r in records if r.get('chapter') == '壹、災情簡要'
                      and str(r.get('rendered')) == value and (r.get('source') or {}).get('source_record_id') == record_id
                      and (r.get('source') or {}).get('source_field') == 'eventdetail.content')
        assert record['location_bound']
        assert md.splitlines()[record['line_no'] - 1][record['start']:record['end']] == value


def test_structured_conflict_summary_is_not_discarded(quick_state):
    quick_state['electricity'] = {'影響數目': '9', '尚待修復': '4'}
    quick_state['summary_power'] = '(一)電力（資料來源落差，待人工確認）：結構表仍停電4戶；文字仍停電2戶。(二)民生用水：未提供。(三)電信：未提供。'
    summary = chapter(compose_markdown(quick_state), '災情簡要')
    assert '資料來源落差' in summary and '仍停電4戶' in summary and '仍停電2戶' in summary


def test_traffic_excerpt_uses_registration_time_without_discarding_other_notices(quick_state):
    previous = quick_state['raw_evidence'][4]
    previous['content']['content'] = '一、海運：上午部分停駛。'
    later = deepcopy(previous)
    later['content']['content'] = '一、海運：下午恢復航行。'
    later['source']['observation_time'] = '2026-10-23T23:00:00+08:00'
    quick_state['raw_evidence'].append(later)
    md = compose_markdown(quick_state)
    assert '下午恢復航行' in chapter(md, '災情簡要')
    assert '上午部分停駛' not in chapter(md, '災情簡要')
    assert '上午部分停駛' in chapter(md, '災情統計')
    # An unknown time cannot silently be considered older than a dated notice.
    previous['source']['observation_time'] = None
    assert '上午部分停駛' in chapter(compose_markdown(quick_state), '災情簡要')


def test_road_summary_prefers_existing_closures_over_preparation(quick_state):
    quick_state['raw_evidence'][3]['content']['content'] = '1.必要時得預警性封路。\n5.197縣道施工封閉；請改道。'
    summary = chapter(compose_markdown(quick_state), '災情簡要')
    assert '197縣道施工封閉' in summary and '5.197' not in summary
    assert '必要時得預警性封路' not in summary


def test_transport_compaction_keeps_dates_qualifications_and_routes():
    from backend.services.layout_readability import _compact_transport, _lines
    excerpts = ['甲線：10/23(五)全日停駛。', '乙線：10/23(五)全日停駛。',
                '丙線：10/24(六)全日停駛。', '丁線：10/23(五)全日停駛，惟接駁車照常。',
                '戊線：10/23(五)未全日停駛。', '己線：視風雨機動行駛。']
    result = _compact_transport(excerpts)
    assert result[0] == '10/23(五)全日停駛（甲線；乙線）'
    assert result[1] == '10/24(六)全日停駛（丙線）'
    assert result[2:] == excerpts[3:]
    assert _lines('3.5毫米\n10.23\n5.197縣道封閉') == ['3.5毫米', '10.23', '197縣道封閉']


def test_transport_summary_separates_modes_and_marks_ambiguous_status(quick_state):
    notice = ('一、空運：\n華信：台東-台北航班10月24日(六) AE391、AE392航班取消。\n'
              '德安：台東-蘭嶼10月23日(五)全日取消。\n'
              '二、陸運：市區客運：普悠瑪10/24(六)正常停駛。')
    quick_state['raw_evidence'][4]['content']['content'] = notice
    original = deepcopy(quick_state)
    md, records = compose_markdown_with_values(quick_state)
    summary = chapter(md, '災情簡要')
    assert '\n空運：' in summary and '\n陸運：' in summary
    assert '10月24日(六)列示航班取消' in summary and '10月23日(五)全日取消' in summary
    assert 'AE391' not in summary and '原文用語待確認' in summary
    details = chapter(md, '災情統計')
    assert all(line in details for line in notice.splitlines())
    assert '未推定為正常行駛或停駛' in details
    assert '本次彙整時間：' in md and '統計截止時間：' not in md
    assert '登錄及擷取時間不等於觀測或發生時間' in md
    assert quick_state == original
    # The abbreviated summary must not leave phantom flight-value records.
    assert not any(r.get('chapter') == '壹、災情簡要' and r.get('rendered') == '391' for r in records)


def test_flight_compaction_keeps_qualifiers_and_nonflight_identifiers():
    from backend.services.layout_readability import _compact_transport
    lines = ['華信10月24日 AE391航班取消，惟加班機待確認。',
             '10月24日台9線取消管制。', '華信10月24日 AE391可能取消。']
    assert _compact_transport(lines) == lines


def test_quick_road_prefix_repairs_keep_raw_offsets_and_formal_text(tmp_path, monkeypatch):
    from backend.services.report_renderer import _enumerator_spans
    for raw, expected in [('5.197縣道22k+300封閉', '197縣道22k+300封閉'),
                          ('2臺東縣太麻里鄉台9線402K+600封閉', '臺東縣太麻里鄉台9線402K+600封閉')]:
        prefix, items = _enumerator_spans(raw, quick_layout=True)
        _, text, start, end = items[0]
        assert not prefix and raw[start:end] == expected == text
        assert _enumerator_spans(raw) is None
    for raw in ['3.5毫米', '10.23', '197縣道封閉', '台9線402.1公里', '2026/10/24']:
        assert _enumerator_spans(raw, quick_layout=True) is None
    md = '# 測試\n本次彙整時間：115/10/24 06：10\n## 災情統計\n### 交通災情\n5.197縣道封閉\n2臺東縣太麻里鄉台9線封閉\n航線10/24`全日停駛'
    _, doc = render(tmp_path, monkeypatch, md)
    assert any(p.text == '197縣道封閉' and p.style.style_id == 'ListBody2' for p in doc.paragraphs)
    assert not any('`' in p.text for p in doc.paragraphs)
    assert any(p.text.startswith('本次彙整時間') and p.style.style_id == 'Subtitle' for p in doc.paragraphs)
    _, formal = render(tmp_path, monkeypatch, md, layout=False)
    assert any(p.text == '5.197縣道封閉' for p in formal.paragraphs)
    assert any('`' in p.text for p in formal.paragraphs)


def test_case_intro_stays_with_first_row_without_chaining_all_cases(tmp_path, monkeypatch):
    md = ('# 測試\n## 災情簡要\n前章正文。\n## 重點處置作為\n### 案件管制\n'
          '來源事件與時間。\n案件統計與說明。\n'
          '| 案件編號 | 災情類別 | 內容 | 處理情形 |\n|---|---|---|---|\n'
          '| 00001 | 積淹水 | 案情 | 未結案 |\n| 00002 | 積淹水 | 案情 | 未結案 |\n'
          '| 00003 | 積淹水 | 案情 | 未結案 |')
    _, doc = render(tmp_path, monkeypatch, md)
    for text in ['來源事件與時間。', '案件統計與說明。']:
        assert next(p for p in doc.paragraphs if p.text == text).paragraph_format.keep_with_next
    assert not next(p for p in doc.paragraphs if p.text == '前章正文。').paragraph_format.keep_with_next
    assert all(not p.paragraph_format.keep_with_next for row in [doc.tables[0].rows[1], doc.tables[0].rows[-1]]
               for cell in row.cells for p in cell.paragraphs)
    assert all(p.paragraph_format.keep_with_next for cell in doc.tables[0].rows[-2].cells for p in cell.paragraphs)


def render(tmp_path, monkeypatch, md, layout=True):
    monkeypatch.setattr(board_replay_generate, 'EVENT_DIR', tmp_path)
    payload = {'action': 'render_draft_docx', 'md': md, 'event': '測試事件', 'seq': 3}
    if layout:
        payload['draftType'] = 'layout'
    result = board_query.handle(payload)
    assert result['ok'], result
    return result, Document(result['docx_path'])


def test_notice_caption_does_not_add_a_numbering_level(tmp_path, monkeypatch, quick_state):
    quick_state['raw_evidence'][6]['content']['content'] = '1.全縣收容所能量：\n(1)容額13,338人。\n2.物資整備。'
    md = compose_markdown(quick_state)
    assert '#### 收容通報' not in md
    _, doc = render(tmp_path, monkeypatch, md)
    caption = next(p for p in doc.paragraphs if p.text.startswith('通報來源｜收容通報'))
    assert caption.style.style_id == 'BodyText'
    assert caption._p.find('w:pPr/w:numPr', caption._p.nsmap) is None
    assert caption.paragraph_format.keep_with_next
    item = next(p for p in doc.paragraphs if p.text == '全縣收容所能量：')
    child = next(p for p in doc.paragraphs if p.text == '容額13,338人。')
    assert item.style.style_id == 'ListBody2'
    assert child.style.style_id == 'ListBody3'
    assert child.style.paragraph_format.left_indent.twips == 1130


def test_quick_word_header_widths_pagination_and_bookkeeping(tmp_path, monkeypatch):
    md = '# 測試報告\n## 重點處置作為\n### 案件管制\n' + (
        '| 案件編號 | 災情類別 | 內容 | 處理情形 |\n|---|---|---|---|\n'
        '| 0000123 | 積淹水 | 地點及發生時間原文 | 已處理；未結案 |\n')
    result, doc = render(tmp_path, monkeypatch, md)
    table = doc.tables[0]
    assert table.cell(1, 0).text == '0000123'
    assert table.rows[0]._tr.find('w:trPr/w:tblHeader', table._tbl.nsmap) is not None
    assert all(row._tr.find('w:trPr/w:cantSplit', table._tbl.nsmap) is not None for row in table.rows)
    assert table.columns[2].width > table.columns[1].width
    assert [c.width for c in table.columns] == [c.width for c in table.rows[1].cells]
    assert table.cell(1, 2).paragraphs[0].alignment == 0
    assert doc.sections[0].footer._element.xpath('.//w:fldSimple[@w:instr="PAGE"]')
    again, _ = render(tmp_path, monkeypatch, md)
    assert again['reused'] and again['docx_path'] == result['docx_path']
    _, standard = render(tmp_path, monkeypatch, md, layout=False)
    assert not standard.sections[0].footer._element.xpath('.//w:fldSimple')
    assert standard.tables[0].rows[1]._tr.find('w:trPr/w:cantSplit', table._tbl.nsmap) is None


def test_dispatch_landscape_keeps_twenty_columns_values_and_continuous_pages(tmp_path, monkeypatch):
    headers = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)']
    for unit in ['消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡']:
        headers += [unit + '(人)', unit + '(車)']
    values = ['測試鄉'] + [str(i) for i in range(1, 20)]
    md = ('# 測試\n## 災情簡要\n內文。\n## 出動救災人員及裝備情形\n來源說明。\n' +
          '| ' + ' | '.join(headers) + ' |\n|' + '---|' * 20 + '\n| ' + ' | '.join(values) + ' |\n' +
          '來源報別與本系統報次分開。\n## 支援縣市應變處理情形\n待確認。')
    _, doc = render(tmp_path, monkeypatch, md)
    assert len(doc.sections) == 3
    assert doc.sections[0].page_width < doc.sections[0].page_height
    assert doc.sections[1].page_width > doc.sections[1].page_height
    assert doc.sections[2].page_width < doc.sections[2].page_height
    assert all(s._sectPr.find(qn('w:pgNumType')) is None for s in doc.sections)
    table = doc.tables[0]
    assert [cell.text for cell in table.rows[-1].cells] == values
    assert len(table.columns) == 20 and '艘次' not in table.cell(0, 4).text
    assert sum(c.width for c in table.columns) <= (doc.sections[1].page_width - doc.sections[1].left_margin - doc.sections[1].right_margin)


def test_layout_formatter_version_creates_new_file_without_overwriting(tmp_path, monkeypatch):
    from backend.services import layout_docx
    first, _ = render(tmp_path, monkeypatch, '# 測試\n## 災情簡要\n文字')
    original = Path(first['docx_path']).read_bytes()
    monkeypatch.setattr(layout_docx, 'format_fingerprint', lambda base: 'quick-format-new')
    second, _ = render(tmp_path, monkeypatch, '# 測試\n## 災情簡要\n文字')
    assert first['docx_path'] != second['docx_path']
    assert Path(first['docx_path']).read_bytes() == original
