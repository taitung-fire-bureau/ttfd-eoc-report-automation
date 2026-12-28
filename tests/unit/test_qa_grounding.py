import pytest

from backend.services.qa import answering


@pytest.mark.parametrize("answer,passage,question", [
    ('請填寫「登入時間（含日期）」。', '登入時間顯示於畫面。結案時間含日期、時、分輸入框。', '有哪些欄位？'),
    ('請填寫「登入時間（含日期）」。', '登入時間、結案時間：含日期、時、分輸入框。', '有哪些欄位？'),
    ('請填寫「結案時間（含日期、秒）」。', '結案時間含日期、時、分輸入框。', '有哪些欄位？'),
    ('請按「重設密碼」。', '登入畫面只有帳號與密碼欄位。', '要按「重設密碼」嗎？'),
    ('最多可輸入2筆。', '最多可輸入12筆。', '可以輸入2筆嗎？'),
    ('最多可輸入2筆。', '最多可輸入2.5筆。', '可輸入幾筆？'),
    ('請按右上的黃色按鈕。', '畫面有登入按鈕。', '要按右上的黃色按鈕嗎？'),
    ('填寫「結案描述（必填）」。', '結案時間必填。結案描述：備註。', '有哪些欄位？'),
])
def test_unsupported_claim_is_rejected(answer, passage, question):
    assert answering.ungrounded_claims(answer, passage, question)


@pytest.mark.parametrize("answer,passage", [
    ('填寫「結案時間（含日期、時、分）」。', '**結案時間**（必填）：含日期、時、分輸入框。'),
    ('點選「無資料可填報」。', '**無資料可填報**'),
    ('最多可輸入12筆。', '最多可輸入１２筆。'),
    ('最多可輸入１２筆。', '最多可輸入12筆。'),
])
def test_supported_formatting_and_numbers_are_preserved(answer, passage):
    assert answering.ungrounded_claims(answer, passage) == []


def test_false_question_premise_falls_back_to_source(monkeypatch):
    chunk = {"slide": 5, "title": "登入", "text": "登入畫面只有帳號與密碼欄位。"}
    monkeypatch.setattr(answering, "hybrid_retrieve", lambda *a, **k: [
        {"chunk": chunk, "score": 1.0}])
    monkeypatch.setattr(answering, "is_confident_hit", lambda hit: True)
    result = answering.answer_question('要按「重設密碼」嗎？', [chunk],
        llm_fn=lambda *a: '請按「重設密碼」。（出處：第 5 頁）')
    assert result["degraded"] is True
    assert chunk["text"] in result["answer"]
    assert "重設密碼" not in result["answer"]


RULE_TEXT = (
    '第一報無上一報，跨報比對不適用。\n'
    '第 N 報須找同事件精確 N-1 的合格核准版本，不能任選更早的報告替代。\n'
    '缺少基準時先核對事件、報次與上一報是否已核准。'
)


def _rule_answer(monkeypatch, answer, text=RULE_TEXT):
    chunk = {'slide': 15, 'title': '跨報比對與缺少前報', 'text': text}
    monkeypatch.setattr(answering, 'hybrid_retrieve', lambda *a, **k: [
        {'chunk': chunk, 'score': 1.0}])
    monkeypatch.setattr(answering, 'is_confident_hit', lambda hit: True)
    return answering.answer_question('第三次通報可以拿第一次當基準嗎？', [chunk],
                                     llm_fn=lambda *a: answer)


@pytest.mark.parametrize('answer', [
    '第三次通報找不到第二次通報的基準，可以拿第一次通報作比較基準。（出處：第 15 頁）',
    '第三次通報可以拿第一次的當比較基準。手冊中說明「第 N 報須找同事件精確 N-1 的合格核准版本，不能任選更早的報告替代。」',
    '可以。',
    '能任選更早的報告替代。',
    '第 N 報須找同事件精確 N-1 的合格核准版本。',
    '任選更早的報告替代。',
])
def test_rule_reversal_or_partial_rule_falls_back(monkeypatch, answer):
    result = _rule_answer(monkeypatch, answer)
    assert result['degraded'] is True
    assert RULE_TEXT in result['answer']
    assert '第三次通報可以' not in result['answer']


def test_complete_source_rule_keeps_normal_answer(monkeypatch):
    answer = '第 N 報須找同事件精確 N-1 的合格核准版本，不能任選更早的報告替代。'
    result = _rule_answer(monkeypatch, answer + '（出處：第 15 頁）')
    assert result['degraded'] is False
    assert result['answer'] == answer + '（出處：第 15 頁）'


@pytest.mark.parametrize('text,answer', [
    ('登入後，只有管理者可以停用帳號。', '登入後，可以停用帳號。'),
    ('資料尚未核准，不得正式發布。', '資料尚未核准，可以正式發布。'),
    ('沒有資料不等於實際出動為零。', '沒有資料等於實際出動為零。'),
    ('完成下載不代表已核准。', '完成下載代表已核准。'),
    ('必須先保存提案，再重新檢核。', '直接重新檢核即可。'),
    ('報告不\n可以跳過核准。', '可以跳過核准。'),
    ('報告**不**可以跳過核准。', '可以跳過核准。'),
    ('可以跳過核准？不得跳過核准。', '可以跳過核准。'),
    ('必須找精確 N-1 報。', '必須找精確 N1 報。'),
    ('必須先核准；完成後才能下載。', '完成後才能下載。'),
    ('不得任選更早報告。', '可以任選更早報告。手冊中沒有足夠資訊。'),
])
def test_other_rules_and_wrapped_negation_are_protected(monkeypatch, text, answer):
    assert _rule_answer(monkeypatch, answer, text)['degraded'] is True


@pytest.mark.parametrize('answer', [
    '手冊中沒有足夠資訊回答這個問題。',
    '手冊中沒有足夠資訊回答這個問題。（出處：第 15 頁）',
    '抱歉，手冊中沒有提到第三次通報的例外處理。',
])
def test_pure_refusal_in_rule_context_keeps_honest_prefix(monkeypatch, answer):
    result = _rule_answer(monkeypatch, answer)
    assert result['degraded'] is True
    assert result['answer'].startswith('手冊中沒有直接寫到這題')
    assert RULE_TEXT in result['answer']


def test_false_permission_with_disclaimer_gets_no_refusal_prefix(monkeypatch):
    # A trailing "the manual doesn't say" must not turn a reversed rule into an
    # "the manual doesn't cover this" reply: the manual does cover it.
    result = _rule_answer(monkeypatch, '可以任選更早報告。手冊中沒有足夠資訊。', '不得任選更早報告。')
    assert result['degraded'] is True
    assert not result['answer'].startswith('手冊中沒有直接寫到這題')


def test_non_rule_paraphrase_is_unchanged(monkeypatch):
    result = _rule_answer(monkeypatch, '使用提供的帳密進入系統。', '使用提供的帳號與密碼登入。')
    assert result['degraded'] is False


def test_rule_preserves_source_condition_and_formatting(monkeypatch):
    text = '1. **只有管理者**可以停用帳號。\n2. 必須先核對對象，再按停用。'
    answer = '只有管理者可以停用帳號。\n必須先核對對象，再按停用。（出處：第 15 頁）'
    result = _rule_answer(monkeypatch, answer, text)
    assert result['degraded'] is False
