"""Automated tests for 2-Stage Stochastic SMILP + CVaR and visualization generation."""

from __future__ import annotations

import math
from pathlib import Path

from middle_mile_ssnd.analysis.visualizations import (
    plot_network_topology_comparison,
    plot_stochastic_vss_cvar,
)
from middle_mile_ssnd.model.ssnd_milp import SolverOptions, solve_ssnd_exact
from middle_mile_ssnd.model.stochastic_ssnd import (
    StochasticScenario,
    _build_two_stage_model,
    _compute_cvar,
    _extract_stochastic_metrics,
    build_default_us_scenarios,
)
from pyomo.contrib.appsi.solvers import Highs

from tests.test_ssnd_model import _build_mini_subset_instance


def test_discrete_cvar_formula_exactness() -> None:
    """Verify exact discrete VaR_alpha and CVaR_alpha against closed-form calculation."""
    probs = [0.5, 0.3, 0.2]
    costs = [100.0, 200.0, 500.0]
    # At alpha=0.80: top 20% tail is strictly 500.0 -> VaR=200 (cum=0.8), CVaR = 200 + (0.2*300)/0.2 = 500
    var_80, cvar_80 = _compute_cvar(probs, costs, alpha=0.80)
    assert math.isclose(var_80, 200.0, abs_tol=1e-6)
    assert math.isclose(cvar_80, 500.0, abs_tol=1e-6)

    # Default 5 US scenarios probabilities sum to 1.0
    scens = build_default_us_scenarios()
    assert math.isclose(sum(s.probability for s in scens), 1.0, abs_tol=1e-9)


def test_two_stage_stochastic_vss_and_cvar_dominance(tmp_path: Path) -> None:
    """Verify EEV >= RP(lambda=0) (VSS >= 0) and CVaR(lambda=0.5) <= CVaR(EV) on 7-node corridor."""
    inst = _build_mini_subset_instance()
    scens = (
        StochasticScenario("S_LOW", "Low", 0.25, 0.85, 0.95, {}),
        StochasticScenario("S_BASE", "Base", 0.50, 1.00, 1.00, {}),
        StochasticScenario("S_STRESS", "Storm+Peak", 0.25, 1.25, 1.30, {"HUB_PIT": 0.50}),
    )

    # 1. Deterministic EV first-stage plan
    sol_ev, _ = solve_ssnd_exact(inst, SolverOptions(time_limit_sec=20.0, mip_rel_gap=0.005))

    # 2. EEV: evaluate fixed EV plan on 3 scenarios
    m_eev = _build_two_stage_model(inst, scens, risk_lambda=0.0, cvar_alpha=0.75, fixed_first_stage=sol_ev)
    s = Highs()
    s.highs_options["mip_find_analytic_centre"] = False
    s.solve(m_eev)
    eev = _extract_stochastic_metrics(inst, m_eev, scens, 0.75, 0.1)

    # 3. Risk-Neutral RP (lambda=0.0)
    m_rp = _build_two_stage_model(inst, scens, risk_lambda=0.0, cvar_alpha=0.75, fixed_first_stage=None)
    s2 = Highs()
    s2.config.time_limit = 25.0
    s2.config.mip_gap = 0.005
    s2.highs_options["mip_find_analytic_centre"] = False
    s2.solve(m_rp)
    rp0 = _extract_stochastic_metrics(inst, m_rp, scens, 0.75, 0.1)

    # 4. Risk-Averse RP-CVaR (lambda=0.5, alpha=0.75)
    m_cv = _build_two_stage_model(inst, scens, risk_lambda=0.5, cvar_alpha=0.75, fixed_first_stage=None)
    s3 = Highs()
    s3.config.time_limit = 25.0
    s3.config.mip_gap = 0.005
    s3.highs_options["mip_find_analytic_centre"] = False
    s3.solve(m_cv)
    rpc = _extract_stochastic_metrics(inst, m_cv, scens, 0.75, 0.1)

    # Fundamental Stochastic Programming Theorems:
    # VSS = EEV - RP >= 0 (up to 0.5% MIP tolerance)
    assert rp0["expected_total_cost_usd"] <= eev["expected_total_cost_usd"] * 1.006
    # CVaR-averse objective <= EV composite objective
    ev_comp = 0.5 * eev["expected_total_cost_usd"] + 0.5 * eev["cvar_usd"]
    rpc_comp = 0.5 * rpc["expected_total_cost_usd"] + 0.5 * rpc["cvar_usd"]
    assert rpc_comp <= ev_comp * 1.006

    # Smoke-test visualization generators on temporary paths
    sol_dis, _ = solve_ssnd_exact(
        inst, SolverOptions(disabled_hubs=("HUB_PIT",), time_limit_sec=20.0, mip_rel_gap=0.01)
    )
    f_map = plot_network_topology_comparison(inst, sol_ev, sol_dis, "HUB_PIT", out_path=tmp_path / "map.png")
    assert f_map.exists() and f_map.stat().st_size > 20_000

    stoch_payload = {
        "cvar_alpha": 0.75,
        "scenario_definitions": [
            {"scenario_id": sc.scenario_id, "label": sc.label, "probability": sc.probability}
            for sc in scens
        ],
        "eev_deterministic": eev,
        "rp_risk_neutral": rp0,
        "rp_cvar_averse": rpc,
        "vss_usd": round(eev["expected_total_cost_usd"] - rp0["expected_total_cost_usd"], 2),
        "vss_pct": round(
            100.0 * (eev["expected_total_cost_usd"] - rp0["expected_total_cost_usd"])
            / max(1.0, eev["expected_total_cost_usd"]),
            2,
        ),
        "cvar_reduction_usd": round(eev["cvar_usd"] - rpc["cvar_usd"], 2),
    }
    f_st = plot_stochastic_vss_cvar(stoch_payload, out_path=tmp_path / "stoch.png")
    assert f_st.exists() and f_st.stat().st_size > 20_000
