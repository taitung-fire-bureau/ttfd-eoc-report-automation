"""未核可草稿的範本 A DOCX（`board_query.render_draft_docx`）。

這條路徑的存在理由是「格式不該取決於有沒有核可」，但它**不得**順手放寬核可規則。
所以測試分成兩組：

1. 產出的確實是範本 A 的樣式驅動 docx（承辦人設定的那一份）。
2. 草稿的三道標示（浮水印／檔名前綴／隔離目錄）一個都不能少。

輸出目錄以 monkeypatch 導到 tmp_path——這支函式會真的寫檔，不導的話測試會把
垃圾寫進專案的事件資料夾。
"""
import json
import re
import zipfile
from pathlib import Path

import pytest

from backend.scripts import board_query, board_replay_generate

SAMPLE_MD = """# 臺東縣災害應變中心處置報告

## 壹、災情簡要

測試內容。

## 貳、重點處置作為

| 項目 | 數量 |
| --- | --- |
| 道路搶通 | 2 |
"""


@pytest.fixture
def out_root(tmp_path, monkeypatch):
    monkeypatch.setattr(board_replay_generate, "EVENT_DIR", tmp_path)
    return tmp_path


def _render(payload_extra=None):
    payload = {"action": "render_draft_docx", "md": SAMPLE_MD}
    payload.update(payload_extra or {})
    return board_query.handle(payload)


def test_missing_content_is_rejected(out_root):
    for bad in (None, "", "   "):
        result = board_query.handle({"action": "render_draft_docx", "md": bad})
        assert result["ok"] is False
        assert result["reason_code"] == "MISSING_CONTENT"


def test_output_is_real_docx_using_template_a(out_root):
    result = _render({"event": "測試事件", "seq": 3,
                      "statisticsCutoff": "2026-09-19T15:00:00+08:00"})
    assert result["ok"] is True
    path = Path(result["docx_path"])
    assert path.is_file()

    # 真正的 OOXML，不是改副檔名的 HTML（這正是本次修正的起因）。
    assert path.read_bytes()[:2] == b"PK"

    with zipfile.ZipFile(path) as bundle:
        names = bundle.namelist()
        # 多層級自動編號是範本 A 的核心：沒有 numbering.xml 就不會有「按 Enter 續號」。
        assert "word/numbering.xml" in names
        document = bundle.read("word/document.xml").decode("utf-8")
        styles = bundle.read("word/styles.xml")

    # 樣式驅動：正文不得帶手動字型，否則承辦人改樣式改不動整份文件。
    assert document.count("<w:rFonts") == 0

    # styles.xml 必須來自範本 A，不是另一套長得像的東西。
    #
    # 這裡**不做位元組比對**：python-docx 會重新序列化 XML（連宣告的引號都會從
    # 雙引號變單引號），位元組必然不同，比了只會得到一個永遠紅燈的測試。比的是
    # 樣式定義本身——樣式 id 全集與字型設定，那才是「版面長什麼樣」的來源。
    template = (Path(board_replay_generate.__file__).resolve().parents[2]
                / "docx_template" / "範本A_自動編號.docx")
    with zipfile.ZipFile(template) as bundle:
        template_styles = bundle.read("word/styles.xml").decode("utf-8")
    style_ids = set(re.findall(r'w:styleId="([^"]+)"', styles.decode("utf-8")))
    assert set(re.findall(r'w:styleId="([^"]+)"', template_styles)) <= style_ids
    # 逆向山陀兒第 21 報定出來的字型組合：CJK 標楷體、Latin Times New Roman。
    # 範本裡寫的是中文字型名「標楷體」（不是 DFKai-SB），照著比才比得到。
    assert 'w:eastAsia="標楷體"' in styles.decode("utf-8")
    assert "Times New Roman" in styles.decode("utf-8")
    for style_id in ("Heading1", "Heading2", "TableText", "TableHeader"):
        assert style_id in style_ids

    for keyword in ("災情簡要", "重點處置作為", "道路搶通"):
        assert keyword in document


def test_draft_markings_cannot_be_omitted(out_root):
    result = _render({"event": "測試事件", "seq": 3})
    path = Path(result["docx_path"])

    # ① 檔名前綴 ② 隔離目錄
    assert path.name.startswith(board_replay_generate.DRAFT_FILE_PREFIX)
    assert path.parent.name == board_replay_generate.DRAFT_DIR_NAME

    # ③ 正文浮水印——且必須是 AI 草稿那一段，不是看板回溯那一段。
    #    兩段話對承辦人要做的查證不同，用錯等於浮水印在說謊。
    with zipfile.ZipFile(path) as bundle:
        document = bundle.read("word/document.xml").decode("utf-8")
    assert "未經人工核可之 AI 草稿" in document
    assert "災情看板資料庫直接回溯統計產生" not in document


def test_filename_carries_event_seq_and_time(out_root):
    result = _render({"event": "測試事件", "seq": 3,
                      "statisticsCutoff": "2026-09-19T15:00:00+08:00"})
    name = Path(result["docx_path"]).name
    assert "20260919-1500" in name
    assert "測試事件" in name
    assert "第03報" in name
    assert "AI草稿" in name


def test_missing_event_or_seq_is_omitted_not_invented(out_root):
    """報次取不到時不得寫「第00報」——比照 `_artifact_basename` 不編造的原則。"""
    result = _render({"event": None, "seq": None, "statisticsCutoff": None})
    name = Path(result["docx_path"]).name
    assert "第00報" not in name
    assert name.startswith(board_replay_generate.DRAFT_FILE_PREFIX)
    assert "AI草稿" in name


def test_same_content_is_reused_not_regenerated(out_root):
    first = _render({"event": "測試事件", "seq": 3})
    second = _render({"event": "測試事件", "seq": 3})
    assert first["docx_path"] == second["docx_path"]
    assert first["reused"] is False
    assert second["reused"] is True


def test_different_content_does_not_overwrite(out_root):
    first = _render({"event": "測試事件", "seq": 3})
    second = board_query.handle({
        "action": "render_draft_docx",
        "md": SAMPLE_MD + "\n## 參、災害基本資料\n\n追加段落。\n",
        "event": "測試事件", "seq": 3,
    })
    assert second["ok"] is True
    # 同事件同報次的兩份不同草稿必須並存：後者靜默蓋掉前者，承辦人不會知道。
    assert first["docx_path"] != second["docx_path"]
    assert Path(first["docx_path"]).is_file()
    assert Path(second["docx_path"]).is_file()


def test_format_update_creates_new_draft_without_overwriting_old(out_root, monkeypatch):
    from backend.services import report_renderer
    first = _render()
    original = Path(first["docx_path"]).read_bytes()
    monkeypatch.setattr(report_renderer, "rendering_fingerprint", lambda: "new-format")
    second = _render()
    assert first["content_sha256"] == second["content_sha256"]
    assert first["docx_path"] != second["docx_path"]
    assert second["reused"] is False
    assert Path(first["docx_path"]).read_bytes() == original
    assert _render()["reused"] is True


def test_render_draft_never_touches_publication_gate(out_root, monkeypatch):
    """草稿路徑不得碰發布閘——碰了就代表它有機會被當成正式發布。"""
    from backend.services import publication_gate

    def explode(*args, **kwargs):  # pragma: no cover - 只在回歸時被呼叫到
        raise AssertionError("草稿路徑不應呼叫發布閘")

    monkeypatch.setattr(publication_gate, "evaluate_publication", explode)
    monkeypatch.setattr(publication_gate, "assert_publishable", explode)
    assert _render({"event": "測試事件", "seq": 1})["ok"] is True


def test_handle_reports_errors_as_json(out_root, monkeypatch):
    """renderer 炸掉時要回 ok:false，不得把例外丟回 Node。"""
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(board_replay_generate, "_render_docx", explode)
    result = _render({"event": "測試事件", "seq": 2})
    assert result["ok"] is False
    # 例外原文只進伺服器日誌，回給 Node 的只有固定錯誤碼與白話說明。
    assert result["errorCode"] == "INTERNAL_ERROR"
    assert "boom" not in json.dumps(result, ensure_ascii=False)
