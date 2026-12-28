# -*- coding: utf-8 -*-
"""QA vault 紅旗檢查的單元測試（階段 3）。

這支檢查器是「程式先驗、人只看紅旗」的第一道關，
如果它自己壞了，模型編造的內容就會直接流進知識庫而沒人發現——
所以每條規則都要有「該抓到」與「不該誤報」兩側的測試。
"""
from __future__ import annotations

import json

import pytest

import backend.scripts.qa_vault_check as vault_check
from backend.scripts.qa_vault_check import check_note, main

SOURCE = {
    5: "臺東縣消防局 帳號:ABC999 密碼:abc123@demo 驗證碼不分大小寫 忘記密碼 解除帳號鎖定",
    46: (
        "應變中心開設期間上傳時限：二級開設時，應於 6 時、12 時、18 時、24 時彙整更新通報表；"
        "一級開設時，應於 3 時、6 時、9 時、12 時、15 時、18 時、21 時、24 時彙整更新通報表。"
        "當該報無資料可填報，點選無資料可填報按鈕，再審核上傳通報表。"
        "每報通報表以累計方式統計，如第 1 報人數為 5 人，下一報人數新增 6 人時，須於第 2 報填寫 11 人。"
    ),
}

CLEAN_NOTE = """---
id: emic-report-upload-deadline
title: 通報表上傳時限
domain: emic
aliases: [上傳時限, 幾點要交]
source:
  kind: pptx
  slides: [46]
verify_tokens: ["彙整更新通報表", "累計方式統計"]
---

## 上傳時限

二級開設時，應於 6 時、12 時、18 時、24 時彙整更新通報表。

## 注意事項

- 該報無資料可填報時，點選「無資料可填報」按鈕。
- 每報以累計方式統計：第 1 報 5 人，下一報新增 6 人，第 2 報須填 11 人。
"""


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def _rules(flags):
    return sorted({f["rule"] for f in flags})


def test_clean_note_has_no_flags(tmp_path):
    """完全照原文寫的筆記不得產生任何紅旗（避免檢查器過度敏感把人淹沒）。"""
    path = _write(tmp_path, "good.md", CLEAN_NOTE)
    flags = check_note(path, SOURCE, {"emic-report-upload-deadline"})
    assert flags == [], f"clean note should pass, got {flags}"


def test_fabricated_verify_token_is_flagged(tmp_path):
    """verify_token 找不到原文 → R1。這是「模型宣稱的依據其實不存在」。"""
    note = CLEAN_NOTE.replace(
        'verify_tokens: ["彙整更新通報表", "累計方式統計"]',
        'verify_tokens: ["原文根本沒有這句話"]',
    )
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert "R1" in _rules(flags)


def test_fabricated_number_is_flagged(tmp_path):
    """正文冒出來源沒有的數字 → R2。專防編造時限/件數/天數。"""
    note = CLEAN_NOTE + "\n密碼每 90 天要更換一次。\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    r2 = [f for f in flags if f["rule"] == "R2"]
    assert r2 and any("90" in f["message"] for f in r2)


def test_structural_list_numbers_are_not_flagged(tmp_path):
    """條列序號是排版、不是知識 → 不得誤報（否則每篇都紅旗，人會直接略過）。"""
    note = CLEAN_NOTE + "\n## 步驟\n\n1. 選擇報表項目\n2. 填寫通報表內容\n3. 審核上傳\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert [f for f in flags if f["rule"] == "R2"] == []


def test_cross_page_number_is_flagged(tmp_path):
    """串頁：數字在別頁有、在自己宣告的來源頁沒有 → 仍要抓（來源必須對得上）。"""
    note = CLEAN_NOTE + "\n帳號是 ABC999。\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert any("ABC999" in f["message"] for f in flags if f["rule"] == "R2")


def test_known_real_name_is_flagged(tmp_path):
    """已確認的真實姓名一律攔（vault 要進版控，不能把承辦姓名推上 GitHub）。"""
    note = CLEAN_NOTE + "\n結案人員預設為王小明。\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert any("王小明" in f["message"] for f in flags if f["rule"] == "R5")


def test_common_word_is_not_mistaken_for_name(tmp_path):
    """「累計方式統計」不得被當成人名「方式統」（實測過的誤報，必須釘住）。"""
    flags = check_note(_write(tmp_path, "n.md", CLEAN_NOTE), SOURCE,
                       {"emic-report-upload-deadline"})
    assert [f for f in flags if f["rule"] == "R5"] == []


def test_password_email_phone_are_flagged(tmp_path):
    """密碼／email／手機一律攔（2026-09-19 裁示：vault 進版控、密碼遮蔽）。"""
    note = CLEAN_NOTE + "\n密碼 abc123@demo，信箱 a@b.gov.tw，手機 0987654321。\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    msgs = " ".join(f["message"] for f in flags if f["rule"] == "R5")
    assert "密碼" in msgs and "a@b.gov.tw" in msgs and "0987654321" in msgs


def test_broken_link_is_flagged(tmp_path):
    """[[連結]] 指向不存在的 id → R3（圖擴展會照著連結走，壞連結等於斷頭）。"""
    note = CLEAN_NOTE + "\n## 相關\n[[does-not-exist]]\n"
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert any("does-not-exist" in f["message"] for f in flags if f["rule"] == "R3")


def test_missing_required_field_is_flagged(tmp_path):
    """frontmatter 缺必填欄位 → R6，且不再往下驗（避免一路噴無意義的錯）。"""
    note = CLEAN_NOTE.replace("domain: emic\n", "")
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert any("domain" in f["message"] for f in flags if f["rule"] == "R6")


def test_main_exits_nonzero_when_flags_exist(tmp_path, monkeypatch):
    """CLI 有紅旗必須非 0 離開碼（要能直接接 CI）。"""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "bad.md").write_text(
        CLEAN_NOTE + "\n結案人員預設為王小明。\n", encoding="utf-8")
    source_file = tmp_path / "src.json"
    source_file.write_text(json.dumps({str(k): v for k, v in SOURCE.items()}),
                           encoding="utf-8")
    monkeypatch.setattr("backend.scripts.qa_vault_check.SOURCE_JSON", source_file)
    rc = main(["--vault", str(vault), "--report", str(tmp_path / "r.md")])
    assert rc == 1


def test_main_exits_zero_when_clean(tmp_path, monkeypatch):
    """全綠必須回 0，否則 CI 永遠紅燈、這道關就會被關掉。"""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "good.md").write_text(CLEAN_NOTE, encoding="utf-8")
    source_file = tmp_path / "src.json"
    # 只宣告第 46 頁為來源母體 → R4 涵蓋率才不會因為測試語料而誤報
    source_file.write_text(json.dumps({"46": SOURCE[46]}), encoding="utf-8")
    monkeypatch.setattr("backend.scripts.qa_vault_check.SOURCE_JSON", source_file)
    rc = main(["--vault", str(vault), "--report", str(tmp_path / "r.md")])
    assert rc == 0


@pytest.mark.parametrize("domain", ["emic", "report", "opendata"])
def test_all_three_domains_accepted(tmp_path, domain):
    """三個 domain 都要能通過（階段 9 拍板：EMIC／處置報告／開放資料對照）。"""
    note = CLEAN_NOTE.replace("domain: emic", f"domain: {domain}")
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert [f for f in flags if f["rule"] == "R6"] == []


# --- source.files：report／opendata domain 的回驗來源 --------------------------
# emic 回驗投影片原文，另外兩個 domain 的來源是專案內的規則／對照文件。
# 少了這段，那兩個 domain 的 R1/R2 會因為 corpus 是空的而整段跳過，
# 報表上卻仍然是綠的——「程式先驗」只對 1/3 的筆記有效而沒人看得出來。

DOC_NOTE = """---
id: report-e009-cumulative
title: 累計倒退檢查
domain: report
aliases: [累計倒退, E009]
source:
  kind: doc
  files: ["docs/sample_rule.md"]
verify_tokens: ["累計數字不得倒退"]
---

## 規則

- 累計數字不得倒退，倒退即觸發 E009。
- 門檻為 3 次。
"""


def _doc_source(tmp_path, monkeypatch, text):
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "sample_rule.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(vault_check, "ROOT", tmp_path)


def test_doc_source_note_is_verified_against_the_file(tmp_path, monkeypatch):
    """source.files 指到的文件內容有寫到的東西，不該被誤報。"""
    _doc_source(tmp_path, monkeypatch,
                "累計數字不得倒退，倒退即觸發 E009；重試門檻為 3 次。")
    flags = check_note(_write(tmp_path, "n.md", DOC_NOTE), {}, {"report-e009-cumulative"})
    assert flags == [], flags


def test_doc_source_catches_fabricated_content(tmp_path, monkeypatch):
    """文件裡沒有的數字與 verify_token 一樣要被抓到（這才是這條的意義）。"""
    _doc_source(tmp_path, monkeypatch, "這份文件完全沒提到那件事。")
    flags = check_note(_write(tmp_path, "n.md", DOC_NOTE), {}, {"report-e009-cumulative"})
    assert "R1" in _rules(flags)
    assert "R2" in _rules(flags)


def test_note_without_any_source_is_flagged(tmp_path):
    """既無 slides 也無 files = 這篇根本無法回驗，必須明白報出來而不是默默跳過。"""
    note = "\n".join(
        ln for ln in DOC_NOTE.splitlines() if "files:" not in ln
    )
    flags = check_note(_write(tmp_path, "n.md", note), {}, {"report-e009-cumulative"})
    assert any("無法回驗" in f["message"] for f in flags if f["rule"] == "R6"), flags


# --- R2 的兩個出處自註白名單（2026-09-20 WP-B 實跑後補）-----------------------
# 實跑 17 篇 emic 筆記時，10 個 R2 紅旗有 8 個是誤報：模型寫「第28頁畫面…」做出處自註，
# 而頁碼本來就不一定印在該頁畫面上；另一個是產品名「EMIC 2.0」的版本號。
# 放行這兩種，但**只放行宣告過的頁碼**——否則串頁就抓不到了。

def test_page_citation_of_declared_slide_is_not_flagged(tmp_path):
    note = CLEAN_NOTE.replace(
        "二級開設時，應於 6 時、12 時、18 時、24 時彙整更新通報表。",
        "第46頁畫面說明：二級開設時，應於 6 時、12 時、18 時、24 時彙整更新通報表。")
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert flags == [], flags


def test_page_citation_of_undeclared_slide_is_still_flagged(tmp_path):
    """寫「第50頁」而來源沒有第 50 頁 = 串頁，這才是 R2 要抓的。"""
    note = CLEAN_NOTE.replace(
        "二級開設時，", "第50頁畫面說明：二級開設時，")
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert any("50" in f["message"] for f in flags if f["rule"] == "R2"), flags


def test_product_version_in_name_is_not_flagged(tmp_path):
    note = CLEAN_NOTE.replace("二級開設時，", "在 EMIC 2.0 裡，二級開設時，")
    flags = check_note(_write(tmp_path, "n.md", note), SOURCE, {"emic-report-upload-deadline"})
    assert flags == [], flags


def test_markdown_emphasis_in_source_does_not_cause_false_flag(tmp_path):
    """來源把錯字標成粗體（`支援縣市**害**應變`）時，筆記引用同一串字不得被誤報。"""
    source = {9: "範本錯字：支援縣市**害**應變處理情形，出現 **210** 次。"}
    note = CLEAN_NOTE.replace("slides: [46]", "slides: [9]").replace(
        'verify_tokens: ["彙整更新通報表", "累計方式統計"]',
        'verify_tokens: ["支援縣市害應變處理情形", "210"]',
    )
    flags = check_note(_write(tmp_path, "n.md", note), source, {"emic-report-upload-deadline"})
    assert [f for f in flags if f["rule"] == "R1"] == [], flags
