"""
報告相關 Pydantic 模型（Layer 2 資料合約）
A5 Drafting Specialist 使用此模型驗證 draft_report 結構。
"""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class SourceCitation(BaseModel):
    """單筆來源引用（對應報告末尾「參考來源」清單的每一行）"""
    evidence_id: str     # EVD-YYYYMMDD-SOURCE-NNN
    source_path: str     # 原始資料端點
    summary: str         # 人類可讀摘要
    source: Optional[Dict[str, Any]] = None  # SourceDescriptor.to_dict()；舊資料可省略


class DraftReport(BaseModel):
    """A5 生成的報告草稿（Pydantic 驗證版，供 A5 內部使用）"""
    title: str
    body: str
    sources: List[SourceCitation] = Field(default_factory=list)
    generated_at: str    # ISO8601
