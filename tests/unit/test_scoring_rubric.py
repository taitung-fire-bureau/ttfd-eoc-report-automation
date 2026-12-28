"""
TDD：Scoring Rubric Freeze（Agent B 反諂媚 / DEVLOG-004）
純函式單元測試：快照、指紋、一致性三態。
執行：pytest tests/unit/test_scoring_rubric.py -v
"""

from backend.services.scoring_rubric import (
    RUBRIC_CONSISTENT,
    RUBRIC_DRIFTED,
    RUBRIC_UNVERIFIED,
    build_rubric_snapshot,
    compute_rubric_hash,
    evaluate_rubric_consistency,
)

# ── 共用 rubric 範本 ───────────────────────────────────────────
WEIGHTS = {"faithfulness": 0.40, "context_recall": 0.25, "answer_relevancy": 0.20, "coherence": 0.15}
THRESHOLD = 0.85
PER_DIM = {"faithfulness": 0.70, "context_recall": 0.65, "answer_relevancy": 0.60, "coherence": 0.60}
PENALTY = 0.15


def _hash(weights=None, threshold=None, per_dim=None, penalty=None):
    snap = build_rubric_snapshot(
        weights or WEIGHTS,
        THRESHOLD if threshold is None else threshold,
        per_dim or PER_DIM,
        PENALTY if penalty is None else penalty,
    )
    return compute_rubric_hash(snap)


# ── TestSnapshot：快照 canonical 化 ────────────────────────────

class TestSnapshot:

    def test_snapshot_contains_all_rubric_parts(self):
        snap = build_rubric_snapshot(WEIGHTS, THRESHOLD, PER_DIM, PENALTY)
        assert set(snap.keys()) == {
            "weights", "passing_threshold", "per_dim_thresholds", "rule_violation_penalty"
        }

    def test_snapshot_is_json_serializable(self):
        import json
        snap = build_rubric_snapshot(WEIGHTS, THRESHOLD, PER_DIM, PENALTY)
        json.dumps(snap)  # 不應拋錯

    def test_snapshot_rounds_float_representation_noise(self):
        # 0.1 + 0.2 == 0.30000000000000004；round 後應與 0.3 一致
        a = build_rubric_snapshot(WEIGHTS, 0.1 + 0.2, PER_DIM, PENALTY)
        b = build_rubric_snapshot(WEIGHTS, 0.3, PER_DIM, PENALTY)
        assert a == b


# ── TestHash：指紋穩定性與敏感度 ───────────────────────────────

class TestHash:

    def test_hash_is_deterministic(self):
        assert _hash() == _hash()

    def test_hash_ignores_dict_insertion_order(self):
        shuffled = {"coherence": 0.15, "faithfulness": 0.40, "answer_relevancy": 0.20, "context_recall": 0.25}
        assert _hash(weights=shuffled) == _hash()

    def test_hash_changes_when_threshold_lowered(self):
        # 「事後偷偷降門檻」必須改變指紋（這正是反諂媚要抓的）
        assert _hash(threshold=0.70) != _hash()

    def test_hash_changes_when_weight_changes(self):
        tweaked = {**WEIGHTS, "faithfulness": 0.50, "coherence": 0.05}
        assert _hash(weights=tweaked) != _hash()

    def test_hash_changes_when_per_dim_changes(self):
        tweaked = {**PER_DIM, "faithfulness": 0.50}
        assert _hash(per_dim=tweaked) != _hash()

    def test_hash_changes_when_penalty_changes(self):
        assert _hash(penalty=0.05) != _hash()


# ── TestConsistency：三態一致性 ────────────────────────────────

class TestConsistency:

    def test_no_frozen_hash_is_unverified(self):
        assert evaluate_rubric_consistency(None, "abc") == RUBRIC_UNVERIFIED
        assert evaluate_rubric_consistency("", "abc") == RUBRIC_UNVERIFIED

    def test_matching_hash_is_consistent(self):
        h = _hash()
        assert evaluate_rubric_consistency(h, h) == RUBRIC_CONSISTENT

    def test_mismatching_hash_is_drifted(self):
        frozen = _hash()
        current = _hash(threshold=0.70)  # 標準被改動
        assert evaluate_rubric_consistency(frozen, current) == RUBRIC_DRIFTED
