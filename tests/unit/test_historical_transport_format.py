"""Real historical report format regression, NOT source-grounding validation."""
from pathlib import Path

from backend.services.source_review_candidates import review_assessment
from backend.services.traffic_source import transport_sections


REFERENCE = Path(__file__).resolve().parents[2] / 'docs/reference/鳳凰颱風災害應變中心處置報告(第七報-09時).md'


def test_phoenix_historical_report_format_without_inventing_sources():
    text = REFERENCE.read_text(encoding='utf-8')
    start = text.index('      1. 海運：')
    end = text.index('      5. 滯留人數:', start)
    excerpt = text[start:end]
    assert [mode for mode, _ in transport_sections(excerpt)] == ['海運', '空運', '陸運', '公路', '鐵路']
    result = review_assessment({'raw_evidence': [{'content': {
        'category': '交通運輸(鐵路、公車、船班、航空)', 'content': excerpt}}]})
    route = next(row for row in result['coverage'] if row['rule'] == 'route_heading')
    dates = next(row for row in result['coverage'] if row['rule'] == 'multiple_dates')
    assert route['checked'] == 2
    assert route['finding_count'] == 0
    # Slash dates and relative dates are not silently treated as checked.
    assert dates['checked'] == 2
    assert dates['undetermined'] == 3
    assert dates['status'] == 'partial'
