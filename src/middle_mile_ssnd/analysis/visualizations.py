"""Publication-grade geographic network maps and operational analytics charts (matplotlib).

Generates 4 high-DPI PNG figures in outputs/figures/:
1. 01_network_topology_map.png    — Geographic US Corridor Map (Base vs. Critical Hub Disruption)
2. 02_sensitivity_kpis_dashboard.png — 4-Panel Executive Sensitivity Dashboard
3. 03_scalability_and_ablation.png — Strong Forcing LP Ablation + 30-Node Scalability Benchmark
4. 04_stochastic_vss_cvar.png     — 2-Stage Stochastic SMILP + CVaR Risk Profile & OTD Protection
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np

from middle_mile_ssnd.etl.build_instance import SSNDInstance
from middle_mile_ssnd.etl.config import OUTPUTS_DIR
from middle_mile_ssnd.model.ssnd_milp import SSNDSolution


FIGURES_DIR = OUTPUTS_DIR / "figures"

# Clean corporate-engineering palette
C_NAVY = "#1B365D"
C_BLUE = "#2E86AB"
C_AMBER = "#F18F01"
C_RED = "#C73E1D"
C_TEAL = "#2A9D8F"
C_SLATE = "#5C6B73"
C_LIGHT_BG = "#F8FAFC"
C_GRID = "#E2E8F0"


def _apply_style() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": "white",
            "axes.facecolor": C_LIGHT_BG,
            "axes.edgecolor": "#CBD5E1",
            "axes.grid": True,
            "grid.color": C_GRID,
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.titlesize": 11.5,
            "axes.titleweight": "bold",
            "axes.labelsize": 10,
            "text.parse_math": False,
        }
    )


def _aggregate_physical_flows(sol: SSNDSolution) -> dict[tuple[str, str], float]:
    """Sum daily pallets flowing over each physical directed corridor (i, j)."""
    flows: dict[tuple[str, str], float] = defaultdict(float)
    for (_cid, i, j, _td, _ta), val in sol.cargo_flows.items():
        if val > 1e-4:
            flows[(i, j)] += val
    return dict(flows)


def plot_network_topology_comparison(
    inst: SSNDInstance,
    sol_base: SSNDSolution,
    sol_disrupt: SSNDSolution,
    disabled_hub: str,
    out_path: Path | None = None,
) -> Path:
    """Plot side-by-side geographic corridor maps: Base vs. Critical Hub Offline."""
    _apply_style()
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    target = out_path or (FIGURES_DIR / "01_network_topology_map.png")

    fig, axes = plt.subplots(1, 2, figsize=(16.5, 7.2), dpi=180, sharex=True, sharey=True)

    panels = [
        (axes[0], sol_base, "Cenário Base (FAF5 2024 + ATRI 2025)", None),
        (axes[1], sol_disrupt, f"Indisponibilidade do Hub Crítico ({disabled_hub} Offline)", disabled_hub),
    ]

    hub_set = set(inst.hub_nodes)
    # Small label offsets to prevent overlapping metro annotations (NJ/PHL/NYC, BWI/DCA)
    offsets: dict[str, tuple[float, float]] = {
        "FC_EWR": (0.22, -0.38),
        "FC_PHL": (-1.05, -0.42),
        "DS_NYC": (0.24, 0.22),
        "HUB_BWI": (0.26, 0.08),
        "DS_DCA": (-1.05, -0.38),
        "HUB_MDT": (-0.65, 0.45),
        "HUB_PIT": (-0.70, 0.48),
        "HUB_CLE": (-0.75, 0.48),
        "DS_BDL": (0.20, -0.28),
        "DS_BOS": (0.20, 0.18),
        "DS_RIC": (-0.85, -0.28),
        "DS_ORF": (0.20, -0.26),
    }

    for ax, sol, title, off_hub in panels:
        phys_flows = _aggregate_physical_flows(sol)
        open_hubs = set(sol.open_hubs)
        hub_vols: dict[str, float] = defaultdict(float)
        for (_i, j), v in phys_flows.items():
            if j in hub_set:
                hub_vols[j] += v

        # Draw active freight corridors (filter tiny noise < 5 pallets/day for visual clarity)
        for (i, j), plt_day in sorted(phys_flows.items(), key=lambda kv: kv[1]):
            if plt_day < 5.0:
                continue
            ni, nj = inst.nodes[i], inst.nodes[j]
            is_hub_leg = (i in hub_set) or (j in hub_set)
            color = C_AMBER if is_hub_leg else C_BLUE
            alpha = 0.85 if is_hub_leg else 0.48
            lw = max(0.8, min(5.5, 0.6 + (plt_day / 55.0)))
            ax.annotate(
                "",
                xy=(nj.lon, nj.lat),
                xytext=(ni.lon, ni.lat),
                arrowprops=dict(
                    arrowstyle="-|>",
                    color=color,
                    lw=lw,
                    alpha=alpha,
                    shrinkA=7,
                    shrinkB=7,
                    connectionstyle="arc3,rad=0.07",
                ),
                zorder=2,
            )

        # Draw nodes by role
        for nid, n in inst.nodes.items():
            if n.role == "FC":
                ax.scatter(
                    n.lon, n.lat, s=160, marker="s", color=C_NAVY, edgecolors="white", linewidth=1.4, zorder=5
                )
            elif n.role == "DS":
                ax.scatter(
                    n.lon, n.lat, s=115, marker="o", color=C_TEAL, edgecolors="white", linewidth=1.2, zorder=5
                )
            else:
                if nid == off_hub:
                    ax.scatter(
                        n.lon, n.lat, s=220, marker="X", color=C_RED, edgecolors="white", linewidth=1.5, zorder=6
                    )
                elif nid in open_hubs:
                    vol = hub_vols[nid]
                    sz = 210 + min(340, vol * 0.45)
                    ax.scatter(
                        n.lon, n.lat, s=sz, marker="D", color=C_AMBER, edgecolors=C_NAVY, linewidth=1.8, zorder=6
                    )
                else:
                    ax.scatter(
                        n.lon, n.lat, s=110, marker="D", color="#CBD5E1", edgecolors=C_SLATE, linewidth=1.0, zorder=4
                    )

            dx, dy = offsets.get(nid, (0.16, 0.16))
            lbl = n.node_id.replace("FC_", "").replace("DS_", "").replace("HUB_", "H:")
            if n.role == "HUB" and nid in open_hubs:
                lbl = f"{lbl}\n({hub_vols[nid]:.0f} plt/d)"
            elif nid == off_hub:
                lbl = f"{lbl}\n(OFFLINE)"
            ax.text(
                n.lon + dx,
                n.lat + dy,
                lbl,
                fontsize=8.2,
                fontweight="bold" if n.role != "DS" else "normal",
                color=C_RED if nid == off_hub else "#0F172A",
                zorder=7,
            )

        ax.set_title(
            f"{title}\nCusto: ${sol.objective_value:,.0f}/dia | Hubs Abertos: {', '.join(sol.open_hubs)}",
            pad=10,
        )
        ax.set_xlabel("Longitude (°W)")
        ax.set_xlim(-89.3, -70.0)
        ax.set_ylim(34.4, 43.9)

    axes[0].set_ylabel("Latitude (°N)")

    legend_handles = [
        plt.Line2D([0], [0], marker="s", color="w", markerfacecolor=C_NAVY, markersize=9, label="Fulfillment Center (FC)"),
        plt.Line2D([0], [0], marker="D", color="w", markerfacecolor=C_AMBER, markeredgecolor=C_NAVY, markersize=10, label="Sortation Hub Aberto"),
        plt.Line2D([0], [0], marker="D", color="w", markerfacecolor="#CBD5E1", markeredgecolor=C_SLATE, markersize=8, label="Hub Candidato Fechado"),
        plt.Line2D([0], [0], marker="X", color="w", markerfacecolor=C_RED, markersize=10, label="Hub Indisponível (Disruption)"),
        plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=C_TEAL, markersize=9, label="Delivery Station (DS)"),
        plt.Line2D([0], [0], color=C_BLUE, lw=2.5, label="Direct Injection (FC → DS)"),
        plt.Line2D([0], [0], color=C_AMBER, lw=2.5, label="Consolidação via Hub (Multi-Hop)"),
    ]
    fig.legend(handles=legend_handles, loc="lower center", ncol=4, frameon=True, fontsize=9, bbox_to_anchor=(0.5, 0.01))
    fig.suptitle(
        "Malha Middle Mile Ótima — Corredor Real EUA (20 Zonas FAF5.7.1 + OSRM)",
        fontsize=14,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0.0, 0.08, 1.0, 0.94])
    fig.savefig(target, dpi=180)
    plt.close(fig)
    return target


def plot_sensitivity_dashboard(results: dict[str, Any], out_path: Path | None = None) -> Path:
    """Plot 4-panel executive sensitivity dashboard from results_summary.json."""
    _apply_style()
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    target = out_path or (FIGURES_DIR / "02_sensitivity_kpis_dashboard.png")

    scens = results["sensitivity"]["scenarios"]
    crit_hub = results["sensitivity"]["critical_hub"]
    order = [
        ("base", "Base\n(2024/25)"),
        ("demand_plus_20pct", "Pico\n(+20% Dem)"),
        ("diesel_spot_plus_15pct", "Choque\n(+15% D/S)"),
        ("critical_hub_down", f"Disrupção\n({crit_hub}=0)"),
    ]
    labels = [lbl for _, lbl in order]
    x = np.arange(len(order))

    fig, axes = plt.subplots(2, 2, figsize=(15.5, 10.2), dpi=180)

    # Panel 1: Stacked Cost Breakdown ($k/day)
    ax = axes[0, 0]
    cats = [
        ("loaded_linehaul_usd", "Linehaul Carregado", C_NAVY),
        ("empty_repositioning_usd", "Empty Miles", C_RED),
        ("fleet_ownership_usd", "Posse Frota Própria", C_BLUE),
        ("hub_fixed_usd", "Hubs (Custo Fixo)", C_AMBER),
        ("hub_sortation_usd", "Triagem / Sortation", "#E9C46A"),
        ("cargo_handling_usd", "Manuseio & Espera", C_TEAL),
        ("sla_penalty_usd", "Penalidade SLA", "#6D597A"),
    ]
    bottom = np.zeros(len(order))
    for k, lbl, col in cats:
        vals = np.array([scens[sk]["cost_breakdown"][k] / 1000.0 for sk, _ in order])
        if k == "cargo_handling_usd":
            vals += np.array([scens[sk]["cost_breakdown"]["cargo_holding_usd"] / 1000.0 for sk, _ in order])
        ax.bar(x, vals, bottom=bottom, label=lbl, color=col, width=0.56)
        bottom += vals
    for i, tot in enumerate(bottom):
        ax.text(i, tot + 4.5, f"${tot:,.1f}k", ha="center", va="bottom", fontweight="bold", fontsize=9)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("Custo Diário (Milhares USD)")
    ax.set_title("A. Decomposição do Custo Total Diário por Cenário")
    ax.set_ylim(0, max(bottom) * 1.16)
    ax.legend(fontsize=7.8, loc="upper right", ncol=2)

    # Panel 2: Fleet Mix (% loaded vehicle-km)
    ax = axes[0, 1]
    v_specs = [
        ("OWN_53_SOLO", "Frota Própria 53' Solo", C_NAVY),
        ("OWN_53_TEAM", "Frota Própria 53' Team (HOS >11h)", C_BLUE),
        ("OWN_28_REGIONAL", "Frota Própria 28' Regional", C_TEAL),
        ("SPOT_53_ONEWAY", "Spot / 3PL One-Way", C_AMBER),
    ]
    b_mix = np.zeros(len(order))
    for vid, lbl, col in v_specs:
        vals = np.array([scens[sk]["fleet_mix_loaded_vkm_pct"].get(vid, 0.0) for sk, _ in order])
        ax.bar(x, vals, bottom=b_mix, label=lbl, color=col, width=0.56)
        for i, v in enumerate(vals):
            if v >= 9.0:
                ax.text(i, b_mix[i] + v / 2.0, f"{v:.1f}%", ha="center", va="center", color="white", fontweight="bold", fontsize=8.5)
        b_mix += vals
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("Participação nos Veículo-km Carregados (%)")
    ax.set_title("B. Mix Tático de Frota (Queda drástica do Spot no Choque +15%)")
    ax.set_ylim(0, 120)
    ax.legend(fontsize=8, loc="upper center", ncol=2, frameon=True)

    # Panel 3: Key Operational KPIs (%)
    ax = axes[1, 0]
    w = 0.2
    lf = [scens[sk]["load_factor_vol_pct"] for sk, _ in order]
    mh = [scens[sk]["total_multihop_pct"] for sk, _ in order]
    em = [scens[sk]["empty_miles_total_pct"] for sk, _ in order]
    otd = [scens[sk]["otd_cpt_pct"] for sk, _ in order]
    ax.bar(x - 1.5 * w, otd, w, label="OTD / CPT (%)", color=C_TEAL)
    ax.bar(x - 0.5 * w, lf, w, label="Load Factor Vol (%)", color=C_NAVY)
    ax.bar(x + 0.5 * w, mh, w, label="Multi-Hop Hub (%)", color=C_AMBER)
    ax.bar(x + 1.5 * w, em, w, label="Empty Miles Total (%)", color=C_RED)
    for i in range(len(order)):
        ax.text(x[i] - 1.5 * w, otd[i] + 1.2, f"{otd[i]:.1f}", ha="center", fontsize=7.5, fontweight="bold")
        ax.text(x[i] - 0.5 * w, lf[i] + 1.2, f"{lf[i]:.1f}", ha="center", fontsize=7.5)
        ax.text(x[i] + 0.5 * w, mh[i] + 1.2, f"{mh[i]:.1f}", ha="center", fontsize=7.5)
        ax.text(x[i] + 1.5 * w, em[i] + 1.2, f"{em[i]:.1f}", ha="center", fontsize=7.5)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("Percentual (%)")
    ax.set_ylim(0, 126)
    ax.set_title("C. Indicadores Operacionais (OTD, Load Factor, Multi-Hop, Empty Miles)")
    ax.legend(fontsize=8, ncol=2, loc="upper center", frameon=True)

    # Panel 4: Hub Throughput Utilization across Scenarios
    ax = axes[1, 1]
    hubs = ["HUB_MDT", "HUB_PIT", "HUB_CLE"]
    xh = np.arange(len(hubs))
    wh = 0.2
    colors_s = [C_NAVY, C_AMBER, C_TEAL, C_RED]
    for idx_s, ((sk, slbl), col) in enumerate(zip(order, colors_s)):
        vals = [scens[sk]["hub_metrics"][h]["daily_pallets"] for h in hubs]
        ax.bar(xh + (idx_s - 1.5) * wh, vals, wh, label=slbl.replace("\n", " "), color=col)
    ax.set_xticks(xh)
    ax.set_xticklabels(["HUB_MDT\n(Harrisburg PA)", "HUB_PIT\n(Pittsburgh PA)", "HUB_CLE\n(Cleveland OH)"])
    ax.set_ylabel("Throughput Diário (Pallets/dia)")
    ax.set_ylim(0, 920)
    ax.set_title("D. Redistribuição de Volume entre Sortation Hubs sob Estresse")
    ax.legend(fontsize=8, loc="upper left", frameon=True)

    fig.suptitle(
        "Análise de Sensibilidade Middle Mile — 4 Cenários Reais (Corredor EUA 20 Nós)",
        fontsize=14,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0.0, 0.0, 1.0, 0.95])
    fig.savefig(target, dpi=180)
    plt.close(fig)
    return target


def plot_scalability_and_ablation(results: dict[str, Any], out_path: Path | None = None) -> Path:
    """Plot Strong Forcing LP tightening ablation + 30-node scalability comparison."""
    _apply_style()
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    target = out_path or (FIGURES_DIR / "03_scalability_and_ablation.png")

    abl = results["ablation"]
    scal = results["scalability"]
    base = results["sensitivity"]["scenarios"]["base"]

    fig, axes = plt.subplots(1, 2, figsize=(15.0, 5.8), dpi=180)

    # Panel 1: Strong Forcing LP Ablation (20-node)
    ax = axes[0]
    cats = ["LP Fraco\n(Sem Strong Forcing)", "LP Forte\n(Com Strong Forcing)", "Dual Bound HiGHS\n(Após Cortes Raiz)", "Solução Inteira\n(Base Auditada)"]
    vals = [
        abl["lp_weak_usd"] / 1000.0,
        abl["lp_strong_usd"] / 1000.0,
        base["lower_bound_usd"] / 1000.0,
        base["total_cost_usd"] / 1000.0,
    ]
    cols = ["#94A3B8", C_BLUE, C_TEAL, C_NAVY]
    bars = ax.bar(range(len(cats)), vals, color=cols, width=0.55)
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2.0, v + 3.5, f"${v:,.1f}k", ha="center", fontweight="bold", fontsize=9.5)
    ax.annotate(
        f"+${abl['lp_bound_improvement_usd']:,.0f}\n(Fecha {abl['integrality_gap_closed_pct']:.1f}% do gap!)",
        xy=(1, vals[1] + 13),
        xytext=(0.25, vals[1] + 38),
        arrowprops=dict(arrowstyle="->", color=C_RED, lw=1.6),
        fontsize=9,
        fontweight="bold",
        color=C_RED,
    )
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels(cats, fontsize=9)
    ax.set_ylabel("Custo Diário (Milhares USD)")
    ax.set_ylim(0, max(vals) * 1.24)
    ax.set_title("A. Ablação Strong Forcing — Aperto da Relaxação Linear (20 Nós)")

    # Panel 2: 30-Node (dt=1h) Scalability Benchmark
    ax = axes[1]
    ex30 = scal["monolithic_exact"]
    fo30 = scal["dss_fix_and_optimize"]
    cg30 = scal["column_generation"]
    s_cats = [
        "Monolítico Exato\nHiGHS (45s cap)",
        "DSS Warm-Start\n(23.5s)",
        "DSS + Rolling-Horizon\nFix-and-Optimize (97s)",
        "Column Generation\nLP Lower Bound",
    ]
    s_vals = [
        ex30.get("objective_usd", 0.0) / 1000.0,
        fo30["warmstart_objective_usd"] / 1000.0,
        fo30["objective_usd"] / 1000.0,
        cg30["lp_lower_bound_usd"] / 1000.0,
    ]
    s_cols = [C_RED, C_AMBER, C_TEAL, C_BLUE]
    bars2 = ax.bar(range(len(s_cats)), s_vals, color=s_cols, width=0.55)
    for b, v in zip(bars2, s_vals):
        ax.text(b.get_x() + b.get_width() / 2.0, v + 35, f"${v:,.1f}k", ha="center", fontweight="bold", fontsize=9.5)
    reduction_pct = (1.0 - fo30["objective_usd"] / max(1.0, ex30.get("objective_usd", 1.0))) * 100.0
    ax.annotate(
        f"-{reduction_pct:.1f}% vs Monolítico\nem janela operacional!",
        xy=(2, s_vals[2] + 130),
        xytext=(1.55, s_vals[0] * 0.62),
        arrowprops=dict(arrowstyle="->", color=C_NAVY, lw=1.6),
        fontsize=9.5,
        fontweight="bold",
        color=C_NAVY,
    )
    ax.set_xticks(range(len(s_cats)))
    ax.set_xticklabels(s_cats, fontsize=9)
    ax.set_ylabel("Custo Diário (Milhares USD)")
    ax.set_ylim(0, max(s_vals) * 1.16)
    ax.set_title("B. Escalabilidade — 30 Nós Reais, Δt=1h (204 Commodities, 3,9M vars x)")

    fig.suptitle(
        "Evidência Empírica de Formulação Forte e Decomposição para Grande Porte",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0.0, 0.0, 1.0, 0.94])
    fig.savefig(target, dpi=180)
    plt.close(fig)
    return target


def plot_stochastic_vss_cvar(stoch: dict[str, Any], out_path: Path | None = None) -> Path:
    """Plot 2-panel comparison of Deterministic EV vs. Risk-Neutral RP vs. Risk-Averse CVaR."""
    _apply_style()
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    target = out_path or (FIGURES_DIR / "04_stochastic_vss_cvar.png")

    eev = stoch["eev_deterministic"]
    rp0 = stoch["rp_risk_neutral"]
    rpc = stoch["rp_cvar_averse"]
    s_defs = stoch["scenario_definitions"]
    s_ids = [s["scenario_id"] for s in s_defs]
    s_short = [
        f"{s['scenario_id'].split('_')[0]}\n(p={s['probability']:.2f})" for s in s_defs
    ]

    fig, axes = plt.subplots(1, 2, figsize=(15.5, 6.0), dpi=180)

    # Panel 1: Scenario-by-Scenario Total Cost + Expected & CVaR Summary
    ax = axes[0]
    x = np.arange(len(s_ids) + 2)
    w = 0.26
    eev_vals = [eev["scenarios"][sid]["total_cost_usd"] / 1000.0 for sid in s_ids] + [
        eev["expected_total_cost_usd"] / 1000.0,
        eev["cvar_usd"] / 1000.0,
    ]
    rp0_vals = [rp0["scenarios"][sid]["total_cost_usd"] / 1000.0 for sid in s_ids] + [
        rp0["expected_total_cost_usd"] / 1000.0,
        rp0["cvar_usd"] / 1000.0,
    ]
    rpc_vals = [rpc["scenarios"][sid]["total_cost_usd"] / 1000.0 for sid in s_ids] + [
        rpc["expected_total_cost_usd"] / 1000.0,
        rpc["cvar_usd"] / 1000.0,
    ]

    ax.bar(x - w, eev_vals, w, label="Plano Determinístico (EV fixo)", color=C_RED)
    ax.bar(x, rp0_vals, w, label="2-Stage SMILP Neutro (λ=0.0)", color=C_BLUE)
    ax.bar(x + w, rpc_vals, w, label=f"2-Stage SMILP + CVaR (λ=0.5, α={stoch['cvar_alpha']})", color=C_TEAL)
    ax.axvline(len(s_ids) - 0.5, color=C_SLATE, linestyle=":", linewidth=1.3)
    ax.set_xticks(x)
    ax.set_xticklabels(s_short + ["E[Custo]\nEsperado", f"CVaR\n(α={stoch['cvar_alpha']})"], fontsize=8.5)
    ax.set_ylabel("Custo Total Diário (Milhares USD)")
    ax.set_title(
        f"A. Custo por Cenário & Cauda\nVSS = ${stoch['vss_usd']:,.0f}/dia ({stoch['vss_pct']:+.2f}%) | "
        f"ΔCVaR = -${stoch['cvar_reduction_usd']:,.0f}/dia",
        fontsize=10.8,
    )
    ax.legend(fontsize=8.2, loc="upper left")

    # Panel 2: CPT On-Time Delivery (%) Resilience across the 5 Scenarios
    ax = axes[1]
    xs = np.arange(len(s_ids))
    eev_otd = [eev["scenarios"][sid]["otd_cpt_pct"] for sid in s_ids]
    rp0_otd = [rp0["scenarios"][sid]["otd_cpt_pct"] for sid in s_ids]
    rpc_otd = [rpc["scenarios"][sid]["otd_cpt_pct"] for sid in s_ids]

    ax.plot(xs, eev_otd, marker="o", lw=2.3, color=C_RED, label=f"Determinístico EV (Pior OTD: {eev['worst_case_otd_pct']:.1f}%)")
    ax.plot(xs, rp0_otd, marker="s", lw=2.3, color=C_BLUE, label=f"SMILP Neutro λ=0 (Pior OTD: {rp0['worst_case_otd_pct']:.1f}%)")
    ax.plot(xs, rpc_otd, marker="D", lw=2.3, color=C_TEAL, label=f"SMILP + CVaR λ=0.5 (Pior OTD: {rpc['worst_case_otd_pct']:.1f}%)")
    for i in range(len(s_ids)):
        ax.text(i, eev_otd[i] - 1.15, f"{eev_otd[i]:.1f}%", ha="center", fontsize=8, color=C_RED)
        ax.text(i, rpc_otd[i] + 0.55, f"{rpc_otd[i]:.1f}%", ha="center", fontsize=8, color=C_TEAL, fontweight="bold")
    ax.set_xticks(xs)
    short_names = {
        "S1_LOW": "S1: Baixa\n(-15%)",
        "S2_NOMINAL": "S2: Base\n(100%)",
        "S3_PROMO_SURGE": "S3: Promo\n(+15%)",
        "S4_HOLIDAY_PEAK": "S4: Pico\n(+28%)",
        "S5_WINTER_STORM": "S5: Temp.\nI-80/I-76",
    }
    s_otd_labels = [
        short_names.get(
            s["scenario_id"],
            f"{s['scenario_id'].split('_')[0]}\n(p={s['probability']:.2f})",
        )
        for s in s_defs
    ]
    ax.set_xticklabels(s_otd_labels, fontsize=8.8)
    ax.set_ylabel("Aderência ao CPT — OTD (%)")
    min_y = max(60.0, min(eev_otd + rp0_otd + rpc_otd) - 5.0)
    ax.set_ylim(min_y, 102.2)
    ax.set_title("B. Resiliência de SLA (OTD %)\nIncerteza de Demanda e Tempestade I-80/I-76", fontsize=10.8)
    ax.legend(fontsize=8.5, loc="lower left")

    fig.suptitle(
        "Otimização Estocástica de Dois Estágios (2-Stage SMILP + CVaR) vs. Planejamento Determinístico",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0.0, 0.0, 1.0, 0.94])
    fig.savefig(target, dpi=180)
    plt.close(fig)
    return target
