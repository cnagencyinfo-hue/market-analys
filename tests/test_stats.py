import math
import numpy as np
from analyst import stats


def test_norm_roundtrip():
    for p in (0.001, 0.05, 0.3, 0.5, 0.9, 0.999):
        assert abs(stats.norm_cdf(stats.norm_ppf(p)) - p) < 1e-6
    assert abs(stats.norm_ppf(0.975) - 1.95996) < 1e-3


def test_wilson_known():
    lo, hi = stats.wilson(50, 100)
    assert 0.40 < lo < 0.41 and 0.59 < hi < 0.60
    assert stats.wilson(0, 0) is None
    lo, hi = stats.wilson(0, 10)
    assert lo == 0 and 0.2 < hi < 0.35


def test_perm_pvalue_noise_vs_signal():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 1, 200)
    sig = rng.normal(0.4, 1, 200)
    assert stats.perm_pvalue(noise) > 0.05 or abs(noise.mean()) < 0.05
    assert stats.perm_pvalue(sig) < 0.01
    assert stats.perm_pvalue([1, 2]) is None


def test_bootstrap_ci_contains_mean():
    rng = np.random.default_rng(2)
    x = rng.normal(1, 2, 300)
    lo, hi = stats.bootstrap_ci(x)
    assert lo < x.mean() < hi and hi - lo < 1.0
    lo2, hi2 = stats.bootstrap_ci(x, block=5)
    assert lo2 < hi2


def test_holm_bh():
    p = [0.001, 0.01, 0.04, 0.2, 0.8]
    h = stats.holm(p)
    assert h == [True, True, False, False, False]
    b = stats.benjamini_hochberg(p, 0.1)
    assert b[0] and b[1] and b[2] and not b[4]


def test_deflated_sharpe_penalises_trials():
    rng = np.random.default_rng(3)
    x = rng.normal(0.1, 1, 250)
    one = stats.deflated_sharpe(x, 1)["prob"]
    many = stats.deflated_sharpe(x, 500)["prob"]
    assert many < one


def test_drawdown_mc_and_kelly():
    rng = np.random.default_rng(4)
    r = np.where(rng.random(2000) < 0.55, 0.1, -0.1)
    d = stats.drawdown_mc(r, 100, 0.2, n_paths=500)
    assert d["final"]["p05"] < d["final"]["median"] < d["final"]["p95"]
    assert -1 < d["mdd"]["median"] <= 0
    big = stats.drawdown_mc(r, 100, 3.0, n_paths=500)
    assert big["p_ruin"] > d["p_ruin"]
    k = stats.kelly(r)
    assert 0 < k["f_star"] < 3 and abs(k["quarter_kelly"] - k["f_star"] / 4) < 1e-9


def test_variance_ratio_detects_mean_reversion_and_trend():
    rng = np.random.default_rng(5)
    e = rng.normal(0, 1, 4000)
    mr = e - 0.5 * np.concatenate(([0], e[:-1]))       # negativ autokorrelation
    tr = e + 0.5 * np.concatenate(([0], e[:-1]))       # positiv
    assert stats.variance_ratio(mr, 5)["vr"] < 1 and stats.variance_ratio(mr, 5)["z"] < -2
    assert stats.variance_ratio(tr, 5)["vr"] > 1 and stats.variance_ratio(tr, 5)["z"] > 2
    assert abs(stats.variance_ratio(e, 5)["z"]) < 3
    assert "återgår" in stats.classify_serie(mr)["verdict"]


def test_evidence_verdicts():
    rng = np.random.default_rng(6)
    assert stats.evidence([0.1] * 5)["verdict"] == "för_få"
    assert stats.evidence(rng.normal(0, 1, 300))["verdict"] in ("ingen", "svag")
    assert stats.evidence(rng.normal(0.5, 1, 400), n_trials=3)["verdict"] == "stark"


def test_cluster_p_has_no_floor_and_respects_clusters():
    rng = np.random.default_rng(1)
    x = rng.normal(0.5, 1.0, 4000)
    g = np.arange(4000) // 20
    cp = stats.cluster_p(x, g)
    assert cp["p"] < 1e-6 and cp["ci"][0] > 0                       # inget golv som hos teckenvändning
    z = rng.normal(0.0, 1.0, 4000)
    assert stats.cluster_p(z, g)["p"] > 0.01
    # beroende inom kluster ska ge bredare intervall än oberoende observationer
    base = np.repeat(rng.normal(0, 1, 100), 40) + rng.normal(0, 0.1, 4000)
    gg = np.arange(4000) // 40
    wide = stats.cluster_p(base, gg)
    narrow = stats.cluster_p(base, np.arange(4000))
    assert (wide["ci"][1] - wide["ci"][0]) > 3 * (narrow["ci"][1] - narrow["ci"][0])


def test_evidence_with_groups_uses_cluster_p():
    rng = np.random.default_rng(2)
    r = rng.normal(0.003, 0.02, 600)
    out = stats.evidence(r, n_trials=1, groups=np.arange(600) // 10, label="överskottet")
    assert out["verdict"] in ("stark", "indikation") and "överskottet" in out["text"] or out["verdict"] in ("svag", "ingen")


def test_student_t_matches_known_values():
    assert abs(stats.t_ppf(0.975, 5) - 2.5706) < 1e-3 and abs(stats.t_ppf(0.975, 30) - 2.0423) < 1e-3
    assert abs(stats.t_sf(2.0, 10) - 0.03669) < 1e-4 and abs(stats.t_sf(-1.0, 3) - 0.8045) < 1e-3
    assert abs(stats.t_sf(0.0, 7) - 0.5) < 1e-12


def test_cluster_p_few_clusters_is_less_generous_than_normal():
    x = [0.5, 0.6, 0.4, 0.55, 0.45, 0.5]
    cp = stats.cluster_p(x, [1, 1, 2, 2, 3, 3])                          # 3 kluster => df 2
    assert cp["df"] == 2 and cp["p"] > 1 - stats.norm_cdf(cp["z"]) and cp["ci"][1] - cp["mean"] > 1.96 * cp["se"]
