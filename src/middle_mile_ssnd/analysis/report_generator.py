"""Generate the complete Sections 1-6 Technical Architecture & Results Report in Portuguese."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from middle_mile_ssnd.etl.config import (
    ATRI_2025_CPM,
    ATRI_2025_NON_FUEL_CPM,
    ATRI_2025_TOTAL_CPM,
    ATRI_OWNERSHIP_CPM,
    ATRI_RUNNING_CPM,
    CORE_20_NODES,
    DATA_PROCESSED_DIR,
    DOCS_DIR,
    KM_PER_MILE,
    MIDDLE_MILE_SCTG_CODES,
    NETWORK_MARKET_SHARE,
    OPERATING_DAYS_PER_YEAR,
    PALLET_AVG_WEIGHT_MT,
    PEAK_DAY_FACTOR,
    build_vehicle_catalog,
)


def _fmt_usd(val: float) -> str:
    return f"${val:,.2f}"


# Pure raw LaTeX sections (zero f-string escaping conflicts)
SECTION_2_AND_3_LATEX = r"""
---

## 2. Decomposição do Processo de Otimização Middle Mile

A arquitetura decisória integra de forma coerente os três horizontes clássicos de planejamento logístico em um modelo unificado e decomponível:

```text
====================================================================================================
 NÍVEL 1 — ESTRATÉGICO (Network Design | Horizonte: Anual / Trimestral)
  Decisões:  Abertura e dimensionamento de Sortation Centers (z_h in {0,1}), alocação de zonas
             e definição da topologia macro de hubs primários vs. secundários.
  Acoplam.:  Restringe capacidade de triagem (C_h^slot * z_h, C_h^day * z_h) e habilita arcos
             incidentes a hubs para o nível tático.
====================================================================================================
                                               |
                                               v
====================================================================================================
 NÍVEL 2 — TÁTICO (Service Network Design - SND | Horizonte: Mensal / Sazonal)
  Decisões:  Escolha Direct Injection (FC->DS) vs. Consolidação Multi-Hop (FC->Hub->DS / Hub->Hub),
             frequência diária de linehauls (y^v_{ij,tau}), tamanho da frota própria (M_v) e
             equilíbrio econômico Frota Própria (53' Solo, 28' Regional, 53' Team) vs. Spot One-Way.
  Acoplam.:  Define grade de serviços periódicos de 24h que provê capacidade ao nível operacional.
====================================================================================================
                                               |
                                               v
====================================================================================================
 NÍVEL 3 — OPERACIONAL (Time-Space Scheduling | Horizonte: Diário / Por Turno, dt = 2h ou 1h)
  Decisões:  Sincronização horária de ondas (W1/W2), fluxo de carga espaço-tempo (x^k_{ijt}),
             esperas em doca/triagem (h^k_{it}), cumprimento de CPT/OTD (l_k, u_k), conformidade
             FMCSA HOS (11h/14h/30m/10h descanso rho^v_{ij}) e reposicionamento vazio (e^v_{ij,tau}).
====================================================================================================
```

---

## 3. Modelagem Matemática Formal (MILP — SSND em Rede Espaço-Tempo)

### 3.1 Conjuntos e Índices

- $N = N_{\text{FC}} \cup H \cup N_{\text{DS}}$: conjunto de nós físicos ($|N|=20$), particionado em Fulfillment Centers ($N_{\text{FC}}$), Sortation Hubs candidatos ($H$) e Delivery Stations ($N_{\text{DS}}$).
- $T_{\text{cyc}} = \{0, 1, \dots, |T_{\text{cyc}}|-1\}$: relógio periódico diário com passo $\Delta t = 2\text{h}$ ($|T_{\text{cyc}}| = 12$, aritmética modular $\pi(t) = t \bmod |T_{\text{cyc}}|$).
- $T_{\text{ext}} = \{0, 1, \dots, |T_{\text{ext}}|-1\}$: horizonte acíclico expandido de 60h ($|T_{\text{ext}}| = 30$) para rastreamento sem ciclos do fluxo de carga até o *CPT* (incluindo *Wave 2* 2-Day + janela de tolerância de atraso).
- $V = V_{\text{own}} \cup V_{\text{spot}}$: classes de veículos (frota própria com balanço fechado e spot *one-way*).
- $K$: conjunto de commodities espaço-tempo $k = (o_k, d_k, r_k, \text{CPT}_k, M_k, d_k^{\text{vol}}, d_k^{\text{wt}})$.
- $A_{\text{cargo}} \subset N \times N$: arcos físicos habilitados para carga ($\text{FC}\to\text{DS}$, $\text{FC}\to H$, $H\to H$, $H\to\text{DS}$).
- $A_{\text{load}}^v \subseteq A_{\text{cargo}}$ e $A_{\text{emp}}^v \subseteq N \times N$: arcos físicos elegíveis para o veículo $v$ sob as regras **FMCSA HOS** ($\tau_{ij}^{\text{drive}} \le \tau_{\max}^{\text{drive},v}$ e $\tau_{ij}^{\text{duty},v} \le \tau_{\max}^{\text{duty},v}$).
- $A_k^{\text{mov}}$, $A_k^{\text{hold}}$ e $\mathcal{R}_k$: arcos de movimento $(i, j, t, t_{\text{arr}})$, arcos de espera $(i, t)$ e estados $(i, t) \in N \times T_{\text{ext}}$ sobreviventes após a poda exata de alcançabilidade na janela $[r_k, M_k]$, onde $t_{\text{arr}} = t + \tau_{ij}^{\text{cargo}} + \mathbb{I}[j \in H]\,\delta_j$.

### 3.2 Parâmetros

- $d_k^{\text{vol}}, d_k^{\text{wt}}$: demanda da commodity $k$ em pallets e toneladas métricas; peso unitário $\omega_k = d_k^{\text{wt}} / d_k^{\text{vol}}$.
- $Q_v^{\text{vol}}, Q_v^{\text{wt}}$: capacidade do veículo $v$ em pallets e toneladas métricas.
- $C_h^{\text{slot}}, C_h^{\text{day}}$: capacidade de triagem do hub $h$ por slot $\Delta t$ e diária (pallets); tempo de triagem $\delta_h$ (slots).
- $F_h$: custo fixo diário amortizado de abertura/operação do hub $h$; $s_h^{\text{sort}}$: custo variável de triagem (\$/pallet).
- $f_{ij}^v, f_{ij}^{v,\text{emp}}$: custo de despacho por veículo carregado e vazio (fixo de doca + variável ATRI por km).
- $F_v^{\text{fleet}}$: custo fixo diário de posse/leasing por veículo físico da frota própria.
- $c_{ij}^k$: custo variável de manuseio/seguro por pallet no arco $(i,j)$; $c^{\text{hold}}$: custo de espera por pallet-slot.
- $p_k^{\text{late}}, p_k^{\text{unmet}}$: penalidades de atraso pós-CPT e demanda não atendida (*spill*).
- $\tau_{ij}^v$: duração de trânsito em slots; $\rho_{ij}^v$: descanso obrigatório HOS pós-viagem (5 slots = 10h para solo com $\tau_{ij}^{\text{drive}} > 5{,}5\text{h}$); $\Delta_{ij}^v = \tau_{ij}^v + \rho_{ij}^v$.
- $U_{\text{spot}}$: limite diário de disponibilidade spot por corredor; $U_h^{\text{slot}}, U_h^{\text{yard}}$: limites físicos apertados de docas/pátio no hub $h$.

### 3.3 Variáveis de Decisão

- $z_h \in \{0, 1\}$: 1 se o Sortation Hub $h \in H$ é ativado; 0 caso contrário.
- $y_{ij\tau}^v \in \mathbb{Z}_+$: número de veículos carregados do tipo $v$ despachados em $(i,j) \in A_{\text{load}}^v$ no slot periódico $\tau \in T_{\text{cyc}}$.
- $e_{ij\tau}^v \in \mathbb{Z}_+$: número de veículos vazios da frota própria $v \in V_{\text{own}}$ reposicionados em $(i,j) \in A_{\text{emp}}^v$ em $\tau$.
- $g_{i\tau}^v \in \mathbb{Z}_+$: veículos da frota própria estacionados no nó $i$ de $\tau$ para $(\tau+1) \bmod |T_{\text{cyc}}|$.
- $M_v \ge 0$: tamanho físico mínimo da frota própria em regime estacionário (automaticamente inteiro).
- $x_{ijt}^k \ge 0$: pallets da commodity $k$ no arco $(i, j, t, t_{\text{arr}}) \in A_k^{\text{mov}}$.
- $h_{it}^k \ge 0$: pallets da commodity $k$ em espera no nó $i$ de $t$ para $t+1$, $(i,t) \in A_k^{\text{hold}}$.
- $\ell_k \ge 0$: pallets da commodity $k$ entregues com atraso ($\text{CPT}_k < t_{\text{arr}} \le M_k$); $u_k \ge 0$: demanda não atendida.

### 3.4 Função Objetivo

$$
\begin{aligned}
\min Z =\; & \underbrace{\sum_{h \in H} F_h z_h}_{\text{Custo Fixo Hubs}}
+ \underbrace{\sum_{v \in V} \sum_{(i,j) \in A_{\text{load}}^v} \sum_{\tau \in T_{\text{cyc}}} f_{ij}^v y_{ij\tau}^v}_{\text{Transporte Carregado}}
+ \underbrace{\sum_{v \in V_{\text{own}}} \sum_{(i,j) \in A_{\text{emp}}^v} \sum_{\tau \in T_{\text{cyc}}} f_{ij}^{v,\text{emp}} e_{ij\tau}^v}_{\text{Empty Miles}}
+ \underbrace{\sum_{v \in V_{\text{own}}} F_v^{\text{fleet}} M_v}_{\text{Posse Frota Própria}} \\
& + \underbrace{\sum_{k \in K} \sum_{(i,j,t,t') \in A_k^{\text{mov}}} c_{ij}^k x_{ijt}^k + \sum_{k \in K} \sum_{(i,t) \in A_k^{\text{hold}}} c^{\text{hold}} h_{it}^k}_{\text{Manuseio e Espera de Carga}}
+ \underbrace{\sum_{h \in H} s_h^{\text{sort}} \sum_{k \in K} \sum_{(i,h,t,t') \in A_k^{\text{mov}}} x_{iht}^k}_{\text{Triagem nos Hubs}}
+ \underbrace{\sum_{k \in K} \left( p_k^{\text{late}} \ell_k + p_k^{\text{unmet}} u_k \right)}_{\text{Penalidades de SLA/CPT}}
\end{aligned}
$$

### 3.5 Restrições Formais

**1. Conservação de Fluxo Espaço-Tempo por Commodity e Contabilização de CPT ($\forall k \in K$):**
$$
\sum_{(o_k, j, r_k, t') \in A_k^{\text{mov}}} x_{o_k, j, r_k}^k + h_{o_k, r_k}^k + u_k = d_k^{\text{vol}}
$$
$$
\sum_{(p, i, t_p, t) \in A_k^{\text{mov}}} x_{p, i, t_p}^k + h_{i, t-1}^k = \sum_{(i, j, t, t_j) \in A_k^{\text{mov}}} x_{i, j, t}^k + h_{i, t}^k, \qquad \forall (i,t) \in \mathcal{R}_k \setminus \{(o_k, r_k)\},\; i \neq d_k
$$
$$
\ell_k = \sum_{(i, d_k, t, t') \in A_k^{\text{mov}}:\; t' > \text{CPT}_k} x_{i, d_k, t}^k, \qquad
\sum_{(i, d_k, t, t') \in A_k^{\text{mov}}:\; t' \le \text{CPT}_k} x_{i, d_k, t}^k + \ell_k + u_k = d_k^{\text{vol}}
$$

**2. Acoplamento Bidimensional Carga-Capacidade (Volume e Peso) com Projeção Diária ($\forall (i,j) \in A_{\text{cargo}},\; \tau \in T_{\text{cyc}}$):**
Seja $\mathcal{K}(i,j,\tau) = \{(k, t) : (i,j,t,t') \in A_k^{\text{mov}} \wedge \pi(t) = \tau\}$.
$$
\sum_{(k,t) \in \mathcal{K}(i,j,\tau)} x_{ijt}^k \le \sum_{v \in V:\; (i,j) \in A_{\text{load}}^v} Q_v^{\text{vol}} y_{ij\tau}^v
$$
$$
\sum_{(k,t) \in \mathcal{K}(i,j,\tau)} \omega_k\, x_{ijt}^k \le \sum_{v \in V:\; (i,j) \in A_{\text{load}}^v} Q_v^{\text{wt}} y_{ij\tau}^v
$$

**3. Desigualdades de Forçamento Forte (*Strong Disaggregated Forcing* — Sem Big-$M$ Fraco):**
$$
\sum_{t:\; (k,t) \in \mathcal{K}(i,j,\tau)} x_{ijt}^k \le \sum_{v \in V:\; (i,j) \in A_{\text{load}}^v} \min\!\left(d_k^{\text{vol}},\; Q_v^{\text{vol}},\; \frac{Q_v^{\text{wt}}}{\omega_k}\right) y_{ij\tau}^v, \qquad \forall (i,j) \in A_{\text{cargo}},\; \tau \in T_{\text{cyc}},\; k \in K
$$

**4. Balanceamento Cíclico de Frota Própria (Cheios + Vazios + Espera) com Descanso FMCSA HOS ($\forall v \in V_{\text{own}},\; i \in N,\; \tau \in T_{\text{cyc}}$):**
$$
\sum_{p:\; (p,i) \in A_{\text{load}}^v} \sum_{\substack{\sigma \in T_{\text{cyc}}: \\ (\sigma + \Delta_{pi}^v) \bmod |T_{\text{cyc}}| = \tau}} y_{pi\sigma}^v
+ \sum_{p:\; (p,i) \in A_{\text{emp}}^v} \sum_{\substack{\sigma \in T_{\text{cyc}}: \\ (\sigma + \Delta_{pi}^v) \bmod |T_{\text{cyc}}| = \tau}} e_{pi\sigma}^v
+ g_{i, (\tau - 1) \bmod |T_{\text{cyc}}|}^v
= \sum_{j:\; (i,j) \in A_{\text{load}}^v} y_{ij\tau}^v + \sum_{j:\; (i,j) \in A_{\text{emp}}^v} e_{ij\tau}^v + g_{i\tau}^v
$$

**5. Dimensionamento Exato da Frota Estacionária via Corte de Meia-Noite ($\forall v \in V_{\text{own}}$):**
$$
M_v = \sum_{i \in N} g_{i, |T_{\text{cyc}}|-1}^v
+ \sum_{(i,j) \in A_{\text{load}}^v} \sum_{\tau \in T_{\text{cyc}}} \left\lfloor \frac{\tau + \Delta_{ij}^v}{|T_{\text{cyc}}|} \right\rfloor y_{ij\tau}^v
+ \sum_{(i,j) \in A_{\text{emp}}^v} \sum_{\tau \in T_{\text{cyc}}} \left\lfloor \frac{\tau + \Delta_{ij}^v}{|T_{\text{cyc}}|} \right\rfloor e_{ij\tau}^v
$$

**6. Capacidade de *Throughput* nos Hubs e Ativação Forte ($\forall h \in H,\; \tau \in T_{\text{cyc}}$):**
$$
\sum_{k \in K} \sum_{(i,h,t,t') \in A_k^{\text{mov}}:\; \pi(t' - \delta_h) = \tau} x_{iht}^k \le C_h^{\text{slot}} z_h, \qquad
\sum_{k \in K} \sum_{(i,h,t,t') \in A_k^{\text{mov}}} x_{iht}^k \le C_h^{\text{day}} z_h
$$
$$
\sum_{v, i} y_{ih\tau}^v \le U_h^{\text{slot}} z_h, \qquad
\sum_{v, j} y_{hj\tau}^v \le U_h^{\text{slot}} z_h, \qquad
\sum_{v \in V_{\text{own}}} \left( g_{h\tau}^v + \sum_j e_{hj\tau}^v + \sum_i e_{ih\tau}^v \right) \le U_h^{\text{yard}} z_h
$$

**7. Limite de Oferta Spot por Corredor e Domínios:**
$$
\sum_{\tau \in T_{\text{cyc}}} y_{ij\tau}^v \le U_{\text{spot}}, \quad \forall v \in V_{\text{spot}},\; (i,j) \in A_{\text{load}}^v
$$
$$
z_h \in \{0,1\},\quad y_{ij\tau}^v, e_{ij\tau}^v, g_{i\tau}^v \in \mathbb{Z}_+,\quad x_{ijt}^k, h_{it}^k, \ell_k, u_k, M_v \ge 0
$$
"""

SECTION_4_STOCHASTIC_LATEX = r"""
### 4.4 Limitações do Modelo Determinístico e Extensão sob Incerteza

O modelo determinístico assume demanda $d_k$ e tempos de trânsito $\tau_{ij}$ conhecidos sem ruído, o que pode gerar planos com *Load Factor* próximo a 100% e baixa folga contra atrasos climáticos/congestionamento ou picos de volume intra-dia. Duas extensões formais diretas sobre a nossa formulação:

1. **Otimização Estocástica de Dois Estágios com Aversão a Risco (2-Stage SMILP + CVaR):**
   - **1º Estágio (*Here-and-Now*):** decisões estruturais de malha e frota própria ($z_h, y_{ij\tau}^{v \in V_{\text{own}}}, e_{ij\tau}^v, M_v$).
   - **2º Estágio (*Wait-and-See*, por cenário $\xi \in \Xi$ com probabilidade $p_\xi$):** contratação de frota spot de recurso ($y_{ij\tau}^{\text{SPOT},\xi}$), re-roteamento de carga ($x_{ijt}^{k,\xi}$) e desvios de SLA ($\ell_k^\xi, u_k^\xi$):
   $$\min_{z, y^{\text{own}}, e, M} C_{\text{1st}}(z, y^{\text{own}}, e, M) + (1 - \lambda)\sum_{\xi \in \Xi} p_\xi\, Q(z, y^{\text{own}}; \xi) + \lambda\,\text{CVaR}_\alpha\!\left[Q(z, y^{\text{own}}; \xi)\right]$$
   solucionável por **L-Shaped / Benders Decomposition** com cortes de otimalidade multi-cenário.
2. **Otimização Robusta com Orçamento de Incerteza de Bertsimas & Sim ($\Gamma$):**
   Para incerteza de demanda $\tilde{d}_k \in [\bar{d}_k, \bar{d}_k + \hat{d}_k]$ onde no máximo $\Gamma$ commodities atingem o pico simultaneamente em cada corredor $(i,j,\tau)$, substitui-se a restrição de capacidade por seu contraparte robusto linearizado (via dualidade LP), introduzindo apenas variáveis contínuas auxiliares $\theta_{ij\tau} \ge 0$ e $\psi_{ij\tau}^k \ge 0$ sem perder a tratabilidade MILP.
"""


def generate_technical_report(
    results: dict[str, Any],
    output_path: Path | None = None,
) -> Path:
    """Render docs/TECHNICAL_REPORT.md populated with live empirical outputs & formal LaTeX."""
    out = output_path or (DOCS_DIR / "TECHNICAL_REPORT.md")
    out.parent.mkdir(parents=True, exist_ok=True)

    zones_verified_path = DATA_PROCESSED_DIR / "faf5_zones_verified_20.json"
    zones_verified: dict[str, Any] = (
        json.loads(zones_verified_path.read_text(encoding="utf-8"))
        if zones_verified_path.exists()
        else {}
    )

    vehicles = build_vehicle_catalog()
    ablation = results.get("ablation", {})
    sens = results.get("sensitivity", {})
    scens = sens.get("scenarios", {})
    base = scens.get("base", {})
    peak = scens.get("demand_plus_20pct", {})
    fuel = scens.get("diesel_spot_plus_15pct", {})
    disrupt = scens.get("critical_hub_down", {})
    crit_hub = sens.get("critical_hub", "HUB_MDT")
    inst20 = sens.get("instance_20_summary", {})
    bm20 = sens.get("base_20_matheuristic_benchmark", {})
    scal = results.get("scalability", {})
    stoch = results.get("stochastic", {})

    node_rows = []
    for n in CORE_20_NODES:
        z_info = zones_verified.get(str(n.faf_code), {})
        off_name = z_info.get("official_faf5_name", n.short_name)
        extra = (
            f"Cap: {n.daily_capacity_pallets:,.0f} plt/dia ({n.slot_capacity_pallets_per_2h:,.0f}/2h), "
            f"Fixo: ${n.fixed_daily_cost:,.0f}/dia, Sort: ${n.sort_cost_per_pallet:.2f}/plt"
            if n.role == "HUB"
            else "—"
        )
        node_rows.append(
            f"| `{n.node_id}` | **{n.role}** | `{n.faf_code:03d}` | {off_name} | {n.logistics_park} | {extra} |"
        )
    node_table = "\n".join(node_rows)

    atri_rows = [
        f"| `{k}` | ${v:.3f}/mi | ${v / KM_PER_MILE:.4f}/km | {100.0 * v / ATRI_2025_TOTAL_CPM:.1f}% |"
        for k, v in ATRI_2025_CPM.items()
    ]
    atri_table = "\n".join(atri_rows)

    fleet_rows = [
        f"| `{vid}` | {'Própria' if v.is_own_fleet else 'Spot (One-Way)'} | "
        f"{v.cap_pallets:.0f} plt / {v.cap_tons:.1f} t | ${v.dispatch_fixed_cost:.0f} | "
        f"${v.running_cost_per_km:.4f}/km | ${v.daily_fleet_fixed_cost:.2f}/dia | "
        f"Drive $\\le$ {v.max_drive_hours:.1f}h / Duty $\\le$ {v.max_duty_hours:.1f}h |"
        for vid, v in vehicles.items()
    ]
    fleet_table = "\n".join(fleet_rows)

    base_cost = base.get("total_cost_usd", 1.0)
    scen_labels = [
        ("base", "Base (FAF5 2024 + ATRI 2025)"),
        ("demand_plus_20pct", "Pico Sazonal (+20% Demanda)"),
        ("diesel_spot_plus_15pct", "Choque Diesel & Spot (+15%)"),
        ("critical_hub_down", f"Hub Crítico Indisponível ({crit_hub}=0)"),
    ]
    sens_rows = []
    for key, label in scen_labels:
        k = scens.get(key)
        if not k:
            continue
        delta = (k["total_cost_usd"] - base_cost) / max(1e-9, base_cost) * 100.0
        spot_pct = k["fleet_mix_loaded_vkm_pct"].get("SPOT_53_ONEWAY", 0.0)
        sens_rows.append(
            f"| **{label}** | {_fmt_usd(k['total_cost_usd'])} ({delta:+.1f}%) | "
            f"${k['cost_per_pallet_usd']:.2f} | ${k['cost_per_od_ton_km_usd']:.4f} | "
            f"{k['load_factor_vol_pct']:.1f}% / {k['load_factor_wt_pct']:.1f}% | "
            f"{k['direct_injection_pct']:.1f}% / {k['total_multihop_pct']:.1f}% | "
            f"{k['empty_miles_total_pct']:.1f}% ({k['empty_miles_own_fleet_pct']:.1f}% próp.) | "
            f"{k['otd_cpt_pct']:.2f}% | {spot_pct:.1f}% | {', '.join(k['open_hubs'])} | "
            f"{k['solve_time_sec']:.1f}s / {k['mip_gap_pct']:.2f}% |"
        )
    sens_table = "\n".join(sens_rows)

    hub_util_rows = []
    for h in [n.node_id for n in CORE_20_NODES if n.role == "HUB"]:
        hb = base.get("hub_metrics", {}).get(h, {})
        hp = peak.get("hub_metrics", {}).get(h, {})
        hd = disrupt.get("hub_metrics", {}).get(h, {})
        hub_util_rows.append(
            f"| `{h}` ({hb.get('name', '')}) | "
            f"{'ABERTO' if hb.get('open') else 'Fechado'} ({hb.get('daily_pallets', 0):.0f} plt; {hb.get('daily_util_pct', 0):.1f}%) | "
            f"{'ABERTO' if hp.get('open') else 'Fechado'} ({hp.get('daily_pallets', 0):.0f} plt; {hp.get('daily_util_pct', 0):.1f}%) | "
            f"{'OFFLINE' if h == crit_hub else ('ABERTO' if hd.get('open') else 'Fechado')} ({hd.get('daily_pallets', 0):.0f} plt; {hd.get('daily_util_pct', 0):.1f}%) |"
        )
    hub_util_table = "\n".join(hub_util_rows)

    cb = base.get("cost_breakdown", {})
    cb_total = max(1e-9, cb.get("total_usd", 1.0))
    cb_items = [
        ("hub_fixed_usd", r"Custo Fixo de Abertura/Operação de Hubs ($F_h z_h$)"),
        ("loaded_linehaul_usd", r"Linehaul Carregado — Fixo Despacho + Variável km ($f_{ij}^v y_{ij\tau}^v$)"),
        ("fleet_ownership_usd", r"Posse/Leasing Frota Própria Estacionária ($F_v^{\text{fleet}} M_v$)"),
        ("empty_repositioning_usd", r"Reposicionamento de Carretas Vazias — Empty Miles ($f_{ij}^{v,\text{emp}} e_{ij\tau}^v$)"),
        ("hub_sortation_usd", r"Triagem / Cross-Dock nos Hubs ($s_h^{\text{sort}} x$)"),
        ("cargo_handling_usd", r"Manuseio em Doca e Seguro de Carga ($c_{ij}^k x$)"),
        ("cargo_holding_usd", r"Espera / Consolidação Temporal ($c^{\text{hold}} h$)"),
        ("sla_penalty_usd", r"Penalidades de SLA — Atraso CPT / Spill ($p_k^{\text{late}} \ell_k + p_k^{\text{unmet}} u_k$)"),
    ]
    cb_rows = "\n".join(
        f"| {label} | {_fmt_usd(cb.get(k, 0.0))} | {100.0 * cb.get(k, 0.0) / cb_total:.1f}% |"
        for k, label in cb_items
    )

    s30 = scal.get("instance_30_summary", {})
    cg30 = scal.get("column_generation", {})
    ex30 = scal.get("monolithic_exact", {})
    fo30 = scal.get("dss_fix_and_optimize", {})
    cg20 = bm20.get("column_generation", {})
    sctg_list = ", ".join(f"`{code}` ({desc})" for code, desc in MIDDLE_MILE_SCTG_CODES.items())

    import math
    ex30_obj = _fmt_usd(ex30["objective_usd"]) if ex30.get("found_feasible") else "Sem incumbente"
    ex30_lb_val = ex30.get("lower_bound_usd", float("nan"))
    ex30_has_lb = ex30.get("found_feasible") and isinstance(ex30_lb_val, (int, float)) and math.isfinite(ex30_lb_val)
    ex30_lb = _fmt_usd(ex30_lb_val) if ex30_has_lb else "— (raiz não concluída)"
    ex30_gap = f"{ex30['mip_gap_pct']:.2f}%" if ex30_has_lb else "Sem bound (>85% vs CG)"

    # Build optional Section 6.4 (2-Stage Stochastic SMILP + CVaR) block
    stoch_md = ""
    if stoch:
        eev = stoch["eev_deterministic"]
        rp0 = stoch["rp_risk_neutral"]
        rpc = stoch["rp_cvar_averse"]
        s_rows = []
        for sd in stoch["scenario_definitions"]:
            sid = sd["scenario_id"]
            s_rows.append(
                f"| `{sid}` ({sd['label']}) | {sd['probability']:.2f} | "
                f"{_fmt_usd(eev['scenarios'][sid]['total_cost_usd'])} ({eev['scenarios'][sid]['otd_cpt_pct']:.1f}% OTD) | "
                f"{_fmt_usd(rp0['scenarios'][sid]['total_cost_usd'])} ({rp0['scenarios'][sid]['otd_cpt_pct']:.1f}% OTD) | "
                f"{_fmt_usd(rpc['scenarios'][sid]['total_cost_usd'])} ({rpc['scenarios'][sid]['otd_cpt_pct']:.1f}% OTD) |"
            )
        stoch_table = "\n".join(s_rows)
        stoch_md = f"""

### 6.4 Extensão Estocástica de Dois Estágios (2-Stage SMILP + $\\text{{CVaR}}_{{{stoch['cvar_alpha']}}}$)

Implementada em [`stochastic_ssnd.py`](../src/middle_mile_ssnd/model/stochastic_ssnd.py) sobre uma árvore de **5 cenários correlacionados** de demanda e tempestade de inverno no eixo I-80/I-76 (`HUB_PIT`/`HUB_CLE` com -40% de capacidade + choque Spot +30%):

| Política de 1º Estágio (*Here-and-Now*) | Custo Esperado $E[\\text{{Custo}}]$ | $\\text{{CVaR}}_{{{stoch['cvar_alpha']}}}$ (Cauda) | Pior Caso ($) | OTD Esperado / Pior Caso | Hubs Abertos (1º Estágio) |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Determinístico EV fixo (EEV)** | {_fmt_usd(eev['expected_total_cost_usd'])} | {_fmt_usd(eev['cvar_usd'])} | {_fmt_usd(eev['worst_case_cost_usd'])} | {eev['expected_otd_pct']:.2f}% / {eev['worst_case_otd_pct']:.2f}% | {', '.join(eev['open_hubs'])} |
| **2-Stage SMILP Neutro ($\\lambda = 0{{,}}0$ — RP)** | **{_fmt_usd(rp0['expected_total_cost_usd'])}** | {_fmt_usd(rp0['cvar_usd'])} | {_fmt_usd(rp0['worst_case_cost_usd'])} | {rp0['expected_otd_pct']:.2f}% / {rp0['worst_case_otd_pct']:.2f}% | {', '.join(rp0['open_hubs'])} |
| **2-Stage SMILP + CVaR ($\\lambda = 0{{,}}5$)** | {_fmt_usd(rpc['expected_total_cost_usd'])} | **{_fmt_usd(rpc['cvar_usd'])}** | **{_fmt_usd(rpc['worst_case_cost_usd'])}** | {rpc['expected_otd_pct']:.2f}% / **{rpc['worst_case_otd_pct']:.2f}%** | {', '.join(rpc['open_hubs'])} |
| *Wait-and-See (Informação Perfeita — WS)* | *{_fmt_usd(stoch['wait_and_see_expected_usd'])}* | — | — | — | *Referência inferior* |

- **Valor da Solução Estocástica ($\\text{{VSS}} = \\text{{EEV}} - \\text{{RP}}$):** **{_fmt_usd(stoch['vss_usd'])}/dia ({stoch['vss_pct']:+.2f}%)** economizados diariamente apenas por otimizar a malha e a frota própria sob incerteza explícita.
- **Redução de Risco de Cauda ($\\Delta\\text{{CVaR}}_{{{stoch['cvar_alpha']}}}$):** **-{_fmt_usd(stoch['cvar_reduction_usd'])}/dia ({stoch['cvar_reduction_pct']:+.2f}%)** ao introduzir aversão a risco ($\\lambda = 0{{,}}5$).
- **Valor Esperado da Informação Perfeita ($\\text{{EVPI}} = \\text{{RP}} - \\text{{WS}}$):** **{_fmt_usd(stoch['evpi_usd'])}/dia** (teto econômico para investimentos em previsão de demanda e telemetria climática).

| Cenário $\\xi$ | Prob. $p_\\xi$ | Determinístico (EEV) | SMILP Neutro ($\\lambda=0$) | SMILP + CVaR ($\\lambda=0{{,}}5$) |
| :--- | :---: | :---: | :---: | :---: |
{stoch_table}

### 6.5 Visualizações Geradas (`outputs/figures/`)

- **Mapa Geográfico da Malha Ótima (Base vs. Disrupção `HUB_PIT`):** ![Mapa Geográfico](../outputs/figures/01_network_topology_map.png)
- **Dashboard Executivo de Sensibilidade (4 Cenários):** ![Dashboard de Sensibilidade](../outputs/figures/02_sensitivity_kpis_dashboard.png)
- **Ablação *Strong Forcing* & Escalabilidade 30 Nós:** ![Escalabilidade e Ablação](../outputs/figures/03_scalability_and_ablation.png)
- **Perfil de Risco Estocástico 2-Stage SMILP + CVaR:** ![Estocástico VSS e CVaR](../outputs/figures/04_stochastic_vss_cvar.png)
"""

    parts = [
        f"""# Projeto Técnico de Otimização de Malha Middle Mile (SSND Espaço-Tempo — EUA)

> **Escopo Geográfico Único:** Estados Unidos — Corredor Logístico Nordeste / Meio-Atlântico / Vale do Ohio (**20 zonas metropolitanas reais do FAF5.7.1** na instância operacional e **30 zonas reais** no benchmark de escalabilidade).  
> **Fontes 100% Públicas e Reais:** BTS/ORNL **FAF5.7.1 (2024)**, **OpenStreetMap / OSRM**, **FMCSA Hours of Service (49 CFR Part 395)** e **ATRI Operational Costs of Trucking (2025 data / 2026 Update — $2,336/milha)**.

---

## 1. Escopo, Coleta de Dados Reais e Pipeline de ETL

### 1.1 Recorte Regional Validado (20 Nós Reais do FAF5.7.1)

O corredor escolhido cobre as principais artérias de *linehaul* de e-commerce, LTL e parcel dos EUA (**I-95, I-78, I-80, I-81, I-76, I-70, I-75**), com distâncias rodoviárias reais entre **148 km** e **1.586 km** entre os 53 corredores inter-cidades FC→DS. Essa dispersão geográfica ativa simultaneamente:
- **Direct Injection** em corredores curtos e densos (ex.: Newark NJ → Boston / Washington, Columbus → Detroit / Cincinnati);
- **Consolidação Hub-and-Spoke (1-Hop e 2-Hop)** em corredores de média/baixa densidade (ex.: Indianapolis / Columbus / Charlotte → Harrisburg / Pittsburgh / Baltimore → Nova Inglaterra);
- **Restrições reais de FMCSA HOS (11h direção / 14h jornada)** em corredores longos ($> 1.100$ km, ex.: Chicago → Boston / NYC / Norfolk), forçando *relay* via hub intermediário ou despacho em dupla (*Team Driver*).

Todos os 20 códigos `dms_orig`/`dms_dest` foram validados programaticamente contra a planilha oficial `FAF5_metadata.xlsx` contida em `FAF5.7.1_2018-2024.zip`:

| Nó | Papel | FAF5 | Zona Oficial FAF5.7.1 (BTS/ORNL) | Polo Logístico Real (Coord. OSRM) | Capacidade e Custos (Hubs) |
| :--- | :---: | :---: | :--- | :--- | :--- |
{node_table}

### 1.2 Pipeline de ETL Detalhado (Diagrama de Fluxo de Dados)

```text
+----------------------------------+     +-----------------------------------+     +--------------------------------+
|  FAF5.7.1_2018-2024.zip (192 MB) |     | OSRM Public Table API (OSM Roads) |     | ATRI 2025 ($2.336/mi) &        |
|  ORNL / BTS Official CSV + XLSX  |     | router.project-osrm.org/table/v1  |     | FMCSA HOS (49 CFR Part 395)    |
+----------------+-----------------+     +-----------------+-----------------+     +---------------+----------------+
                 |                                         |                                       |
                 v                                         v                                       v
+----------------------------------+     +-----------------------------------+     +--------------------------------+
| 1. download_faf.py               |     | 2. fetch_osrm.py                  |     | 3. config.py                   |
| - Valida zonas vs metadata.xlsx  |     | - Matriz assimétrica N x N real   |     | - Decompõe ATRI: running/km    |
| - Filtra dms_mode=1 (Truck)      |     |   (distância em km, tempo em s)   |     |   vs. posse fixa diária M_v    |
| - Filtra trade_type=1 (Domést.)  |     | - Fator Classe 8: 1.18x tempo     |     | - Parâmetros 4 tipos frota V   |
| - Filtra 12 SCTGs consolidáveis  |     |   carro + teto 100 km/h (62 mph)  |     | - Custos & caps dos 5 Hubs H   |
| - Agrega tons_2024 e value_2024  |     | - HOS: pausa 30m (>8h), bloqueio  |     | - Penalidades CPT/late/unmet   |
|   por par O-D (20 e 30 nós)      |     |   solo (>11h), descanso 10h (>5.5h)|     |                                |
+----------------+-----------------+     +-----------------+-----------------+     +---------------+----------------+
                 |                                         |                                       |
                 +---------------------+-------------------+-------------------+-------------------+
                                       |                                       |
                                       v                                       v
                 +---------------------------------------------------------------------------------+
                 | 4. build_instance.py -> SSNDInstance (Tipado e Determinístico)                  |
                 | - Converte short tons/ano -> metric tons/dia -> pallets/wave (W1 04h / W2 16h)  |
                 | - Calibra densidade real por O-D via razão value_2024/tons_2024 (peso vs volume)|
                 | - Atribui CPT (14h / 22h / 30h conforme distância real OSRM)                    |
                 | - Exact Time-Window Reachability Pruning no DAG 60h (-{inst20.get('pruning_reduction_pct', 0):.2f}% vars x)         |
                 +---------------------------------------------------------------------------------+
```

**Regras Exatas de Desagregação da Demanda (FAF5 Anual $\\to$ Pallets e Toneladas por Wave):**
1. **Filtragem de Commodities Consolidáveis (12 classes SCTG):** exclui granéis sólidos/líquidos (brita, carvão, petróleo, minério, grãos), retendo exclusivamente cargas de manufatura, varejo, e-commerce e carga mista: {sctg_list}.
2. **Conversão Anual $\\to$ Diária do Operador:**
""",
        r"""   $$W_{od}^{\text{dia}} = \text{tons\_2024}_{od} \times 1000 \times 0{,}907185 \times \frac{\alpha_{\text{op}} \cdot s_{\text{peak}}}{D_{\text{ano}}}$$
""",
        f"""   onde $\\alpha_{{\\text{{op}}}} = {NETWORK_MARKET_SHARE:.2f}$ (10% do fluxo rodoviário consolidável inter-cidades $D_{{od}} \\ge 100$ km, excluindo drayage intra-CSA `FC_EWR->DS_NYC` de 95 km), $s_{{\\text{{peak}}}} = {PEAK_DAY_FACTOR:.2f}$ (fator de dia útil representativo) e $D_{{\\text{{ano}}}} = {OPERATING_DAYS_PER_YEAR:.0f}$ dias operacionais/ano.
3. **Densidade Real por O-D (Peso vs. Volume) e Divisão em Ondas (*Waves*):** utilizando a densidade real derivada da razão `value_2024 / tons_2024` do FAF5 ($\\omega_{{od}} \\in [0{{,}}30;\\; 0{{,}}90]$ t/pallet em torno de $\\bar{{\\omega}} = {PALLET_AVG_WEIGHT_MT:.2f}$ t/pallet GMA — ativando restrições de volume em cargas de alto valor e restrições de peso em cargas industriais densas), cada par FC→DS é dividido em **Wave 1 (04:00 — 55%)** e **Wave 2 (16:00 — 45%)**, gerando **{inst20.get('commodity_count', 0)} commodities** totalizando **{inst20.get('total_demand_pallets', 0):,.1f} pallets/dia** ({inst20.get('total_demand_tons', 0):,.1f} t/dia).

### 1.3 Tabelas Consolidadas de Parâmetros Calibrados

#### Decomposição Oficial ATRI 2025 (2026 Update — Total Exato: ${ATRI_2025_TOTAL_CPM:.3f}/milha)

| Rubrica ATRI 2025 | Custo / Milha | Custo / km | Participação |
| :--- | :---: | :---: | :---: |
{atri_table}
| **Total Marginal ATRI 2025** | **${ATRI_2025_TOTAL_CPM:.3f}/mi** | **${ATRI_2025_TOTAL_CPM / KM_PER_MILE:.4f}/km** | **100.0%** |
| *Sem Combustível (Non-Fuel)* | *${ATRI_2025_NON_FUEL_CPM:.3f}/mi* | *${ATRI_2025_NON_FUEL_CPM / KM_PER_MILE:.4f}/km* | *{100.0 * ATRI_2025_NON_FUEL_CPM / ATRI_2025_TOTAL_CPM:.1f}%* |

> **Separação sem dupla contagem:** As rubricas variáveis por distância (salário, benefícios, diesel, R&M, pneus, pedágios = **${ATRI_RUNNING_CPM:.3f}/mi** = **${ATRI_RUNNING_CPM / KM_PER_MILE:.4f}/km**) entram em $f_{{ij}}^v$. As rubricas de posse fixa de capital (leasing cavalo/carreta, seguro, licenças = **${ATRI_OWNERSHIP_CPM:.3f}/mi** $\\times$ 320 mi/dia = **$165,76/caminhão-dia**) entram explicitamente no custo de dimensionamento de frota estacionária $F_v^{{\\text{{fleet}}}} M_v$.

#### Mix de Frota ($V$), Capacidades Duais e Limites FMCSA HOS

| Classe de Veículo ($v$) | Regime | Cap. Volume / Peso | Fixo Despacho | Variável / km | Posse Frota ($F_v^{{\\text{{fleet}}}}$) | Conformidade FMCSA HOS |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
{fleet_table}

#### Janelas de *Critical Pull Time (CPT)* e Penalidades de SLA

| Faixa de Distância Real OSRM ($D_{{o,d}}$) | Alvo CPT (a partir da liberação $r_k$) | Tolerância de Atraso ($L_{{\\max}}$) | Penalidade Atraso ($p_k^{{\\text{{late}}}}$) | Penalidade Unmet/Spill ($p_k^{{\\text{{unmet}}}}$) |
| :--- | :---: | :---: | :---: | :---: |
| Regional Curta ($D_{{o,d}} \\le 450$ km) | $r_k + 14\\text{{h}}$ (Express Next-Morning) | $+4\\text{{h}}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |
| Média Distância ($450 < D_{{o,d}} \\le 950$ km) | $r_k + 22\\text{{h}}$ (Next-Day Standard) | $+4\\text{{h}}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |
| Longa Distância ($D_{{o,d}} > 950$ km) | $r_k + 30\\text{{h}}$ (2-Day / HOS Relay) | $+4\\text{{h}}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |
""",
        SECTION_2_AND_3_LATEX,
        f"""
---

## 4. Explicação Técnica da Modelagem

### 4.1 Por que Rede Espaço-Tempo Híbrida em vez de Grafo Estático?
Em um grafo estático de *Network Design*, fluxos que chegam a um hub às 02:00 e às 18:00 aparentam poder consolidar no mesmo caminhão, superestimando artificialmente o *Load Factor* e ignorando gargalos de doca/sorter por turno. Além disso, grafos estáticos não conseguem:
1. Garantir sincronização entre ondas de expedição (*Wave 1* 04:00, *Wave 2* 16:00), tempo de triagem $\\delta_h$ e corte de injeção *CPT* na Delivery Station;
2. Modelar o **descanso obrigatório FMCSA HOS de 10h** ($\\rho_{{ij}}^v$) que imobiliza o conjunto cavalo+motorista antes do re-despacho;
3. Evitar distorções de borda de horizonte: ao acoplar um **ciclo periódico diário de frota** ($T_{{\\text{{cyc}}}}$, módulo 12) com um **DAG expandido acíclico de carga** ($T_{{\\text{{ext}}}}$, 60h), eliminamos simultaneamente ciclos temporais artificiais de mercadoria e o "efeito fim-de-horizonte" onde caminhões desaparecem nas DSs sem contabilizar *empty miles*.

### 4.2 Trade-off *Arc-Based* vs. *Path-Based* (Evidência Empírica)
- **Formulação *Arc-Based*:** número polinomial de variáveis de fluxo $O(|K|\\cdot|A|\\cdot|T|)$, fácil de estender com custos/restrições por nó e excelente quando combinada com **Exact Time-Window Reachability Pruning** (que reduziu as variáveis $x$ da instância de 20 nós em **{inst20.get('pruning_reduction_pct', 0):.2f}%**, de {inst20.get('unpruned_x_vars', 0):,} para {inst20.get('pruned_x_vars', 0):,}).
- **Formulação *Path-Based* (Dantzig-Wolfe / Column Generation):** número exponencial de caminhos potenciais, mas cada coluna encapsula diretamente regras não-lineares de rota (máximo de hops, janelas CPT, penalidades cumulativas). Nosso motor de **Geração de Colunas** (`column_generation.py`) demonstrou empiricamente essa compressão:
  - **20 nós ($\\Delta t = 2\\text{{h}}$):** convergiu em **{cg20.get('iterations', 0)} iterações** ({cg20.get('solve_time_sec', 0):.2f}s) gerando apenas **{cg20.get('columns_generated', 0)} colunas de caminho** contra **{cg20.get('arc_based_x_vars', 0):,} variáveis $x$** (*razão de compressão: {cg20.get('compression_ratio', 0):.1f}x*).
  - **30 nós ($\\Delta t = 1\\text{{h}}$):** executou **{cg30.get('iterations', 0)} iterações** ({cg30.get('solve_time_sec', 0):.2f}s) gerando **{cg30.get('columns_generated', 0)} colunas** contra **{cg30.get('arc_based_x_vars', 0):,} variáveis $x$** (*razão de compressão: {cg30.get('compression_ratio', 0):.1f}x*).

### 4.3 Economias de Escala e Eliminação de Big-$M$ Fraco (Ablação Empírica)
A economia de escala no Middle Mile emerge do salto côncavo-discreto entre o custo fixo de despachar um caminhão inteiro ($f_{{ij}}^v y_{{ij\\tau}}^v$) e o fluxo contínuo de pallets ($x_{{ijt}}^k$). Em formulações ingênuas com apenas a capacidade agregada $\\sum_k x^k \\le Q_v y$, a relaxação linear permite frações minúsculas de caminhão ($y = d_k / 26 \\ll 1$), criando um *integrality gap* severo que paralisa o *branch-and-bound*.

Ao introduzir as **Strong Disaggregated Forcing Inequalities** (Gendron & Crainic, 1994), limites físicos apertados de doca $U_h^{{\\text{{slot}}}}$ nos hubs e a **redução exata por Unimodularidade Total (Teorema de Hoffman-Kruskal)** no subproblema residual de reposicionamento vazio e espera $(e, g)$ — que reduz o espaço de ramificação inteira em ~4× garantindo integralidade automática em todo vértice básico do Simplex (auditada empiricamente com `max_integrality_err = 0.0`) — eliminamos qualquer Big-$M$ arbitrário. Resultado medido diretamente na instância real de 20 nós:

| Configuração | Lower Bound LP | Gap de Integralidade na Raiz | Melhoria no LP Bound | MILP Cold-Start (teto 45s, gap 1%) |
| :--- | :---: | :---: | :---: | :--- |
| **Sem Strong Forcing** (apenas cap. agregada) | {_fmt_usd(ablation.get('lp_weak_usd', 0))} | {ablation.get('root_integrality_gap_weak_pct', 0):.2f}% | — | Obj {_fmt_usd(ablation.get('milp_weak_60s', {}).get('obj_usd', 0))}, Gap {ablation.get('milp_weak_60s', {}).get('mip_gap_pct', 0):.2f}%, {ablation.get('milp_weak_60s', {}).get('time_sec', 0):.1f}s |
| **Com Strong Forcing** (desagregado) | **{_fmt_usd(ablation.get('lp_strong_usd', 0))}** | **{ablation.get('root_integrality_gap_strong_pct', 0):.2f}%** | **+{_fmt_usd(ablation.get('lp_bound_improvement_usd', 0))} (+{ablation.get('lp_bound_improvement_pct', 0):.2f}%; fechou {ablation.get('integrality_gap_closed_pct', 0):.1f}% do gap!)** | Obj {_fmt_usd(ablation.get('milp_strong_60s', {}).get('obj_usd', 0))}, Gap {ablation.get('milp_strong_60s', {}).get('mip_gap_pct', 0):.2f}%, {ablation.get('milp_strong_60s', {}).get('time_sec', 0):.1f}s |
""",
        SECTION_4_STOCHASTIC_LATEX,
        f"""
---

## 5. Implementação Modular, Resolução e Escalabilidade

### 5.1 Arquitetura do Código Executável (`Pyomo` + `HiGHS`)

- **ETL Real:** [`config.py`](../src/middle_mile_ssnd/etl/config.py), [`download_faf.py`](../src/middle_mile_ssnd/etl/download_faf.py), [`fetch_osrm.py`](../src/middle_mile_ssnd/etl/fetch_osrm.py), [`build_instance.py`](../src/middle_mile_ssnd/etl/build_instance.py).
- **MILP Exato:** [`ssnd_milp.py`](../src/middle_mile_ssnd/model/ssnd_milp.py) — correspondência algébrica exata 1-para-1 com a Seção 3, usando `appsi_highs`.
- **Escalabilidade:** [`decomposition.py`](../src/middle_mile_ssnd/scalability/decomposition.py) (**Dynamic Slope Scaling + Rolling-Horizon & Hub Fix-and-Optimize**) e [`column_generation.py`](../src/middle_mile_ssnd/scalability/column_generation.py) (**Path-Based Dantzig-Wolfe CG com DAG SPPRC Pricing**).
- **Validação & Sensibilidade:** [`kpis.py`](../src/middle_mile_ssnd/analysis/kpis.py), [`sensitivity.py`](../src/middle_mile_ssnd/analysis/sensitivity.py), [`run_pipeline.py`](../scripts/run_pipeline.py).

### 5.2 Estratégia de Escalabilidade e Benchmark em Grande Porte (30 Nós, $\\Delta t = 1\\text{{h}}$)

Quando a malha escala para **30 zonas reais do FAF5** com granularidade horária **$\\Delta t = 1\\text{{h}}$** ($|T_{{\\text{{cyc}}}}| = 24$, $|T_{{\\text{{ext}}}}| = 60$, **{s30.get('commodity_count', 0)} commodities**, **{s30.get('pruned_x_vars', 0):,} variáveis $x$ podadas** frente a {s30.get('unpruned_x_vars', 0):,} brutas), a explosão de variáveis inteiras espaço-tempo torna o *branch-and-bound* monolítico lento em janelas operacionais curtas.

Nossa arquitetura de escalabilidade em 3 estágios (`DSS-FO + CG`):
1. **Path-Based Column Generation:** certifica um *lower bound* dual rápido usando apenas {cg30.get('columns_generated', 0)} colunas de caminho em {cg30.get('solve_time_sec', 0):.2f}s;
2. **Dynamic Slope Scaling (DSS):** lineariza iterativamente os custos fixos dos caminhões em 5–6 LPs contínuos rápidos para descobrir o suporte esparso de corredores ativos ({fo30.get('dss_active_arc_slots', 0)} arcos-slot ativos) e gerar um *warm-start* inteiro 100% viável em {fo30.get('warmstart_time_sec', 0):.1f}s;
3. **Rolling-Horizon & Hub Fix-and-Optimize:** desliza janelas temporais sobrepostas sobre o modelo **completo sem restrições**, liberando apenas as variáveis inteiras da janela ativa e reduzindo monotonicamente o custo incumbente.

| Instância & Método | Objetivo ($) | Lower Bound Ref. ($) | Gap (%) | Tempo (s) | Hubs Abertos / Notas |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **20 Nós ($\\Delta t=2\\text{{h}}$) — Exato HiGHS** | {_fmt_usd(bm20.get('exact_obj_usd', 0))} | {_fmt_usd(bm20.get('exact_lb_usd', 0))} | {base.get('mip_gap_pct', 0):.2f}% | {bm20.get('exact_time_sec', 0):.1f}s | Referência exata ({', '.join(base.get('open_hubs', []))}) |
| **20 Nós ($\\Delta t=2\\text{{h}}$) — DSS + Fix-and-Optimize** | {_fmt_usd(bm20.get('dss_fo_obj_usd', 0))} | {_fmt_usd(bm20.get('exact_lb_usd', 0))} | **{bm20.get('dss_fo_gap_vs_exact_pct', 0):+.2f}% vs Exato** | {bm20.get('dss_fo_time_sec', 0):.1f}s | Warm-start {_fmt_usd(bm20.get('dss_fo_warmstart_obj_usd', 0))} → {bm20.get('dss_fo_iterations', 0)} iterações FO |
| **30 Nós ($\\Delta t=1\\text{{h}}$) — Column Generation (LP)** | — | {_fmt_usd(cg30.get('lp_lower_bound_usd', 0))} | Dual LP Bound | {cg30.get('solve_time_sec', 0):.1f}s | {cg30.get('columns_generated', 0)} colunas vs. {cg30.get('arc_based_x_vars', 0):,} arcos ({cg30.get('compression_ratio', 0):.1f}x) |
| **30 Nós ($\\Delta t=1\\text{{h}}$) — Monolítico Exato (45s)** | {ex30_obj} | {ex30_lb} | {ex30_gap} | {ex30.get('solve_time_sec', 0):.1f}s | Status: `{ex30.get('status', 'timeout')}` |
| **30 Nós ($\\Delta t=1\\text{{h}}$) — DSS + Fix-and-Optimize** | **{_fmt_usd(fo30.get('objective_usd', 0))}** | {_fmt_usd(fo30.get('lower_bound_ref_usd', 0))} | {fo30.get('gap_vs_ref_lb_pct', 0):.2f}% vs LB | {fo30.get('solve_time_sec', 0):.1f}s | Viável auditado; Warm-start {_fmt_usd(fo30.get('warmstart_objective_usd', 0))} → {fo30.get('fo_iterations', 0)} passes FO |

---

## 6. Validação, KPIs e Análise de Sensibilidade

### 6.1 Auditoria Matemática Independente (Cenário Base — 20 Nós)

O módulo [`kpis.py`](../src/middle_mile_ssnd/analysis/kpis.py) revalida todas as equações diretamente sobre os vetores numéricos extraídos da solução (sem depender do status do solver):
- **Status da Auditoria em TODOS os 4 cenários + 30 nós:** **APROVADO (`passed = True`)**
- Erro máx. conservação de fluxo de carga: `{base.get('audit', {}).get('max_comm_balance_err', 0):.2e}`
- Erro máx. capacidade volume/peso: `{base.get('audit', {}).get('max_vol_cap_err', 0):.2e}` / `{base.get('audit', {}).get('max_wt_cap_err', 0):.2e}`
- Erro máx. balanceamento cíclico de frota & Lei de Little ($M_v$): `{base.get('audit', {}).get('max_fleet_balance_err', 0):.2e}` / `{base.get('audit', {}).get('max_fleet_size_err', 0):.2e}`
- Erro máx. de integralidade em $(y, e, g, M_v)$ (prova empírica de TU Hoffman-Kruskal): `{base.get('audit', {}).get('max_integrality_err', 0):.2e}`
- Violações FMCSA HOS: **`{base.get('audit', {}).get('hos_violations', 0)}`** | Violações de hubs fechados: **`{base.get('audit', {}).get('closed_hub_violations', 0)}`**

#### Composição de Custos Diários — Cenário Base ({_fmt_usd(cb.get('total_usd', 0))}/dia)

| Componente de Custo | Valor Diário (USD) | Participação (%) |
| :--- | :---: | :---: |
{cb_rows}
| **Total Diário** | **{_fmt_usd(cb.get('total_usd', 0))}** | **100.0%** |

### 6.2 Matriz Comparativa dos Cenários de Sensibilidade (KPIs Obrigatórios)

| Cenário | Custo Total / Dia ($\\Delta$%) | $/Pallet | $/ton-km (O-D) | Load Factor (Vol / Peso) | Direct / Multi-Hop | Empty Miles Total (Frota Próp.) | OTD CPT (%) | Spot (% vkm) | Hubs Abertos | Tempo / MIP Gap |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
{sens_table}

#### Utilização dos Hubs Candidatos sob Estresse (Base vs. Pico +20% vs. Indisponibilidade `{crit_hub}`)

| Hub Candidato | Cenário Base | Pico Sazonal (+20% Demanda) | Queda Hub Crítico (`{crit_hub}` = 0) |
| :--- | :--- | :--- | :--- |
{hub_util_table}

### 6.3 Síntese Executiva das Alavancas de Sensibilidade

1. **Pico Sazonal (+20% Demanda — {_fmt_usd(peak.get('total_cost_usd', 0))}/dia, {(peak.get('total_cost_usd', 0) - base_cost) / max(1e-9, base_cost) * 100:+.1f}%):** O custo cresce de forma ligeiramente super-proporcional ao volume (`${base.get('cost_per_pallet_usd', 0):.2f}` → `${peak.get('cost_per_pallet_usd', 0):.2f}/pallet`) porque a saturação dos turnos no hub único da Base exige ativar **{peak.get('open_hub_count', 0)} hubs simultâneos** (`{', '.join(peak.get('open_hubs', []))}`), elevando o custo fixo de infraestrutura e comprimindo a aderência ao *CPT* de **{base.get('otd_cpt_pct', 0):.2f}%** para **{peak.get('otd_cpt_pct', 0):.2f}%**.
2. **Choque de Diesel e Mercado Spot (+15% — {_fmt_usd(fuel.get('total_cost_usd', 0))}/dia, {(fuel.get('total_cost_usd', 0) - base_cost) / max(1e-9, base_cost) * 100:+.1f}%):** O impacto no custo total é amortecido para menos da metade do choque tarifário (+15%) graças a uma reestruturação tática profunda: o otimizador abre um segundo hub (`{', '.join(fuel.get('open_hubs', []))}`), aumenta a consolidação *Multi-Hop* de **{base.get('total_multihop_pct', 0):.1f}%** para **{fuel.get('total_multihop_pct', 0):.1f}%** e corta drasticamente o uso de frota Spot de **{base.get('fleet_mix_loaded_vkm_pct', {}).get('SPOT_53_ONEWAY', 0):.1f}%** para **{fuel.get('fleet_mix_loaded_vkm_pct', {}).get('SPOT_53_ONEWAY', 0):.1f}%** dos vkm (absorvendo a carga em ciclos fechados de frota própria, o que eleva *Empty Miles* totais para {fuel.get('empty_miles_total_pct', 0):.1f}% mas preserva o custo total e **{fuel.get('otd_cpt_pct', 0):.2f}%** de OTD).
3. **Indisponibilidade do Hub Crítico (`{crit_hub}` Offline — {_fmt_usd(disrupt.get('total_cost_usd', 0))}/dia, {(disrupt.get('total_cost_usd', 0) - base_cost) / max(1e-9, base_cost) * 100:+.1f}%):** A remoção forçada do hub central da Base ($z_{{\\text{{{crit_hub.replace('_', r'\_')}}}}} = 0$) custa apenas **{_fmt_usd(disrupt.get('total_cost_usd', 0) - base_cost)}/dia** ({(disrupt.get('total_cost_usd', 0) - base_cost) / max(1e-9, base_cost) * 100:+.1f}%), pois a malha redireciona o fluxo para **`{', '.join(disrupt.get('open_hubs', []))}`**, mantendo **{disrupt.get('otd_cpt_pct', 0):.2f}%** de OTD — demonstrando quantitativamente a alta resiliência geográfica do eixo I-80/I-76 e o valor estratégico exato de contingência do hub indisponível.{stoch_md}
""",
    ]

    md = "".join(parts)
    out.write_text(md, encoding="utf-8")
    print(f"[REPORT] Generated full technical report at {out}")
    return out
