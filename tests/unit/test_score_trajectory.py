"""
TDD：Score Trajectory + 回歸偵測（DEVLOG-006）
執行：pytest tests/unit/test_score_trajectory.py -v

純函式層：建點 / append-only / 三態回歸判斷（NO_REGRESSION / REGRESSED / INSUFFICIENT）。
"""
from backend.services.score_trajectory import (
    REGRESSION_EPSILON,
    TRAJECTORY_INSUFFICIENT,
    TRAJECTORY_NO_REGRESSION,
    TRAJECTORY_REGRESSED,
    append_score_point,
    build_score_point,
    evaluate_trajectory,
)


def _pt(overall, retry_count=0, verdict=None):
    return build_score_point(
        overall=overall, retry_count=retry_count,
        recorded_at="2026-05-24T09:00:00+08:00", verdict=verdict,
    )


class TestBuildScorePoint:

    def test_rounds_score_to_4dp(self):
        p = _pt(0.123456789)
        assert p["score"] == 0.1235

    def test_records_retry_count_and_verdict(self):
        p = _pt(0.9, retry_count=2, verdict="PASS")
        assert p["retry_count"] == 2
        assert p["verdict"] == "PASS"
        assert p["recorded_at"] == "2026-05-24T09:00:00+08:00"


class TestAppendScorePoint:

    def test_append_is_immutable(self):
        original = [_pt(0.5)]
        appended = append_score_point(original, _pt(0.6))
        assert len(original) == 1          # 原 list 不被就地修改
        assert len(appended) == 2

    def test_append_to_none_starts_fresh(self):
        traj = append_score_point(None, _pt(0.7))
        assert len(traj) == 1
        assert traj[0]["round"] == 1

    def test_round_numbers_are_sequential(self):
        traj = append_score_point(None, _pt(0.5))
        traj = append_score_point(traj, _pt(0.6))
        traj = append_score_point(traj, _pt(0.7))
        assert [p["round"] for p in traj] == [1, 2, 3]


class TestEvaluateTrajectory:

    def test_empty_is_insufficient(self):
        result = evaluate_trajectory([])
        assert result["status"] == TRAJECTORY_INSUFFICIENT
        assert result["latest_score"] is None

    def test_single_point_is_insufficient(self):
        traj = append_score_point(None, _pt(0.80))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_INSUFFICIENT
        assert result["latest_score"] == 0.80
        assert result["point_count"] == 1

    def test_improving_is_no_regression(self):
        traj = append_score_point(None, _pt(0.70))
        traj = append_score_point(traj, _pt(0.82))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_NO_REGRESSION
        assert result["delta_from_best"] > 0
        assert result["scores"] == [0.70, 0.82]

    def test_drop_below_best_is_regressed(self):
        traj = append_score_point(None, _pt(0.84))
        traj = append_score_point(traj, _pt(0.79))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_REGRESSED
        assert result["best_score"] == 0.84
        assert result["best_round"] == 1
        assert result["delta_from_best"] < 0

    def test_regression_measured_against_best_not_previous(self):
        # 0.84 → 0.88 → 0.85：相對前一輪(0.88)退步，但 0.85 仍 < 先前最佳 0.88 → REGRESSED
        traj = append_score_point(None, _pt(0.84))
        traj = append_score_point(traj, _pt(0.88))
        traj = append_score_point(traj, _pt(0.85))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_REGRESSED
        assert result["best_score"] == 0.88
        assert result["best_round"] == 2
        assert result["delta_from_previous"] == -0.03

    def test_within_epsilon_is_not_regression(self):
        # 落差小於容差 → 視為持平，不算回歸（避免 RAGAS / LLM 微抖動誤判）
        traj = append_score_point(None, _pt(0.850))
        traj = append_score_point(traj, _pt(0.850 - REGRESSION_EPSILON / 2))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_NO_REGRESSION

    def test_recovery_to_best_is_no_regression(self):
        # 退步後又回到先前最佳水準 → 不算回歸
        traj = append_score_point(None, _pt(0.80))
        traj = append_score_point(traj, _pt(0.70))
        traj = append_score_point(traj, _pt(0.81))
        result = evaluate_trajectory(traj)
        assert result["status"] == TRAJECTORY_NO_REGRESSION
        assert result["best_round"] == 1  # 先前最佳是第 1 輪 0.80
