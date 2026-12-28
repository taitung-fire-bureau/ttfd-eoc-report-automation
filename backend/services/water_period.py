"""Arithmetic context only: it does not determine the structured table's period."""
import re
from datetime import date

_NUMBER = r'(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)'
_DAILY = re.compile(r'(?<![\d/])(\d{1,2}/\d{1,2})\s*停水\s*(' + _NUMBER + r')\s*戶(?!次)')
_TOTAL = re.compile(r'曾經停水\s*(' + _NUMBER + r')\s*戶(?!次)')


def cumulative_households(text):
    return [int(number.replace(',', '')) for number in _TOTAL.findall(text or '')]


def assess_daily_total(text):
    """Only evaluate explicitly supported wording, never infer unique households."""
    daily = _DAILY.findall(text or '')
    totals = _TOTAL.findall(text or '')
    if len(daily) < 2 or len(totals) != 1:
        return {'status': 'undetermined', 'reason': '缺少可辨識的每日數字或單一累計，不能判定'}
    normalized = []
    for label, _ in daily:
        month, day = map(int, label.split('/'))
        try:
            date(2000, month, day)
        except ValueError:
            return {'status': 'undetermined', 'reason': '日期格式無效'}
        normalized.append((month, day))
    if len(set(normalized)) != len(normalized):
        return {'status': 'undetermined', 'reason': '同日有多筆，不能直接相加'}
    values = [int(value.replace(',', '')) for _, value in daily]
    total = int(totals[0].replace(',', ''))
    return {'status': 'arithmetic_equal' if sum(values) == total else 'arithmetic_different',
            'reason': '僅比較已辨識數字的算式；不證明期間完整或用戶未重複',
            'daily': daily, 'values': values, 'total': total}


def consistent_daily_total(text):
    result = assess_daily_total(text)
    return result if result['status'] == 'arithmetic_equal' else None
