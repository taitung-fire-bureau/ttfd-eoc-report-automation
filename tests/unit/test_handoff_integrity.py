"""
test_handoff_integrity — 交棒新鮮度檢查（DEVLOG-002）

驗證：
- evidence 指紋順序無關、內容變動即改變、缺 sha256 有 fallback
- 草稿新鮮度 VERIFIED / STALE / UNVERIFIED 三態判斷正確
"""

from backend.services.handoff_integrity import (
    STALE,
    UNVERIFIED,
    VERIFIED,
    compute_evidence_fingerprint,
    evaluate_draft_freshness,
)


def _ev(eid, sha):
    return {"evidence_id": eid, "sha256_hash": sha, "source_path": f"/p/{eid}"}


class TestComputeEvidenceFingerprint:
    def test_empty_returns_empty_string(self):
        assert compute_evidence_fingerprint([]) == ""
        assert compute_evidence_fingerprint(None) == ""

    def test_order_independent(self):
        a = [_ev("EVD-1", "h1"), _ev("EVD-2", "h2")]
        b = [_ev("EVD-2", "h2"), _ev("EVD-1", "h1")]
        assert compute_evidence_fingerprint(a) == compute_evidence_fingerprint(b)

    def test_content_change_changes_fingerprint(self):
        a = [_ev("EVD-1", "h1")]
        b = [_ev("EVD-1", "h1-CHANGED")]
        assert compute_evidence_fingerprint(a) != compute_evidence_fingerprint(b)

    def test_adding_evidence_changes_fingerprint(self):
        a = [_ev("EVD-1", "h1")]
        b = [_ev("EVD-1", "h1"), _ev("EVD-2", "h2")]
        assert compute_evidence_fingerprint(a) != compute_evidence_fingerprint(b)

    def test_fallback_when_no_sha(self):
        # 缺 sha256_hash 時用穩定欄位 fallback，仍能算出非空指紋且穩定
        ev = [{"evidence_id": "EVD-9", "source_path": "/x", "observation_time": "t"}]
        fp1 = compute_evidence_fingerprint(ev)
        fp2 = compute_evidence_fingerprint(ev)
        assert fp1 and fp1 == fp2


class TestEvaluateDraftFreshness:
    def test_verified_when_hash_matches(self):
        raw = [_ev("EVD-1", "h1")]
        fp = compute_evidence_fingerprint(raw)
        state = {"raw_evidence": raw, "draft_report": {"upstream_evidence_hash": fp}}
        result = evaluate_draft_freshness(state)
        assert result["status"] == VERIFIED
        assert result["upstream_evidence_hash"] == fp
        assert result["current_evidence_hash"] == fp

    def test_stale_when_upstream_changed(self):
        # 草稿蓋的是舊指紋，但 raw_evidence 已變動
        old_raw = [_ev("EVD-1", "h1")]
        old_fp = compute_evidence_fingerprint(old_raw)
        new_raw = [_ev("EVD-1", "h1"), _ev("EVD-2", "h2-new")]
        state = {"raw_evidence": new_raw, "draft_report": {"upstream_evidence_hash": old_fp}}
        result = evaluate_draft_freshness(state)
        assert result["status"] == STALE
        assert result["upstream_evidence_hash"] == old_fp
        assert result["current_evidence_hash"] == compute_evidence_fingerprint(new_raw)

    def test_unverified_when_no_draft(self):
        state = {"raw_evidence": [_ev("EVD-1", "h1")], "draft_report": None}
        assert evaluate_draft_freshness(state)["status"] == UNVERIFIED

    def test_unverified_when_draft_has_no_stamp(self):
        # 本功能上線前的舊草稿沒蓋章
        state = {"raw_evidence": [_ev("EVD-1", "h1")], "draft_report": {"body": "x"}}
        result = evaluate_draft_freshness(state)
        assert result["status"] == UNVERIFIED
        assert result["upstream_evidence_hash"] is None

    def test_result_has_evaluated_at(self):
        result = evaluate_draft_freshness({"raw_evidence": [], "draft_report": None})
        assert result["evaluated_at"]
