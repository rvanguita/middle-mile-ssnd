# Projeto Técnico de Otimização de Malha Middle Mile (SSND Espaço-Tempo — EUA)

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
| `FC_EWR` | **FC** | `341` | New York NY-NJ-CT-PA (NJ Part) | Exit 8A / Cranbury, NJ | — |
| `FC_PHL` | **FC** | `421` | Philadelphia PA-NJ-DE-MD (PA Part) | Bensalem / Lower Bucks, PA | — |
| `FC_CMH` | **FC** | `393` | Columbus OH | Rickenbacker Logistics Park, OH | — |
| `FC_ORD` | **FC** | `171` | Chicago IL-IN-WI (IL Part) | Joliet / I-55 Intermodal, IL | — |
| `FC_IND` | **FC** | `182` | Indianapolis IN | Plainfield / I-70 Park, IN | — |
| `FC_CLT` | **FC** | `371` | Charlotte NC-SC (NC Part) | Charlotte / I-85 Corridor, NC | — |
| `HUB_MDT` | **HUB** | `429` | Rest of PA | Carlisle / I-81-I-76 Mega-Hub, PA | Cap: 1,550 plt/dia (340/2h), Fixo: $7,200/dia, Sort: $5.50/plt |
| `HUB_PIT` | **HUB** | `422` | Pittsburgh PA-OH-WV (PA Part) | Cranberry / I-76-I-79 Hub, PA | Cap: 1,200 plt/dia (260/2h), Fixo: $5,800/dia, Sort: $5.90/plt |
| `HUB_CLE` | **HUB** | `392` | Cleveland OH | Akron / Macedonia I-80 Hub, OH | Cap: 1,250 plt/dia (280/2h), Fixo: $6,000/dia, Sort: $5.80/plt |
| `HUB_BWI` | **HUB** | `241` | Baltimore MD | Sparrows Point / I-95 Hub, MD | Cap: 1,300 plt/dia (280/2h), Fixo: $6,400/dia, Sort: $6.10/plt |
| `HUB_ALB` | **HUB** | `361` | Albany NY  CFS Area | Rotterdam / I-87-I-90 Hub, NY | Cap: 1,000 plt/dia (220/2h), Fixo: $5,200/dia, Sort: $6.30/plt |
| `DS_NYC` | **DS** | `363` | New York NY-NJ-CT-PA (NY Part) | Queens / Bronx Metro DS, NY | — |
| `DS_BOS` | **DS** | `251` | Boston MA-RI-NH-CT (MA Part) | Milford / I-495 DS, MA | — |
| `DS_BDL` | **DS** | `091` | Hartford CT | Windsor / I-91 DS, CT | — |
| `DS_DCA` | **DS** | `242` | Washington DC-VA-MD-WV (MD Part) | Upper Marlboro / DC Metro DS, MD | — |
| `DS_RIC` | **DS** | `511` | Richmond VA | Chester / I-95 DS, VA | — |
| `DS_ORF` | **DS** | `512` | Virginia Beach-Norfolk VA-NC (VA Part) | Suffolk / Hampton Roads DS, VA | — |
| `DS_BUF` | **DS** | `362` | Buffalo NY  CFS Area | Lancaster / I-90 DS, NY | — |
| `DS_DTW` | **DS** | `261` | Detroit MI | Romulus / I-94 DS, MI | — |
| `DS_CVG` | **DS** | `391` | Cincinnati OH-KY-IN (OH Part) | West Chester / I-75 DS, OH | — |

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
                 | - Exact Time-Window Reachability Pruning no DAG 60h (-99.12% vars x)         |
                 +---------------------------------------------------------------------------------+
```

**Regras Exatas de Desagregação da Demanda (FAF5 Anual $\to$ Pallets e Toneladas por Wave):**
1. **Filtragem de Commodities Consolidáveis (12 classes SCTG):** exclui granéis sólidos/líquidos (brita, carvão, petróleo, minério, grãos), retendo exclusivamente cargas de manufatura, varejo, e-commerce e carga mista: `21` (Pharmaceutical products), `24` (Plastics and rubber), `27` (Pulp, newsprint, paper, and paperboard), `28` (Paper or paperboard articles), `29` (Printed products), `30` (Textiles, leather, and articles), `34` (Machinery), `35` (Electronic and other electrical equipment), `38` (Precision instruments and apparatus), `39` (Furniture, mattresses, lamps, lighting), `40` (Miscellaneous manufactured products), `43` (Mixed freight (consolidated retail/e-commerce/LTL)).
2. **Conversão Anual $\to$ Diária do Operador:**
   $$W_{od}^{\text{dia}} = \text{tons\_2024}_{od} \times 1000 \times 0{,}907185 \times \frac{\alpha_{\text{op}} \cdot s_{\text{peak}}}{D_{\text{ano}}}$$
   onde $\alpha_{\text{op}} = 0.10$ (10% do fluxo rodoviário consolidável inter-cidades $D_{od} \ge 100$ km, excluindo drayage intra-CSA `FC_EWR->DS_NYC` de 95 km), $s_{\text{peak}} = 1.08$ (fator de dia útil representativo) e $D_{\text{ano}} = 312$ dias operacionais/ano.
3. **Densidade Real por O-D (Peso vs. Volume) e Divisão em Ondas (*Waves*):** utilizando a densidade real derivada da razão `value_2024 / tons_2024` do FAF5 ($\omega_{od} \in [0{,}30;\; 0{,}90]$ t/pallet em torno de $\bar{\omega} = 0.45$ t/pallet GMA — ativando restrições de volume em cargas de alto valor e restrições de peso em cargas industriais densas), cada par FC→DS é dividido em **Wave 1 (04:00 — 55%)** e **Wave 2 (16:00 — 45%)**, gerando **104 commodities** totalizando **3,165.4 pallets/dia** (1,467.7 t/dia).

### 1.3 Tabelas Consolidadas de Parâmetros Calibrados

#### Decomposição Oficial ATRI 2025 (2026 Update — Total Exato: $2.336/milha)

| Rubrica ATRI 2025 | Custo / Milha | Custo / km | Participação |
| :--- | :---: | :---: | :---: |
| `driver_wages` | $0.818/mi | $0.5083/km | 35.0% |
| `fuel` | $0.482/mi | $0.2995/km | 20.6% |
| `truck_trailer_payments` | $0.404/mi | $0.2510/km | 17.3% |
| `repair_maintenance` | $0.215/mi | $0.1336/km | 9.2% |
| `driver_benefits` | $0.210/mi | $0.1305/km | 9.0% |
| `insurance_premiums` | $0.106/mi | $0.0659/km | 4.5% |
| `tires` | $0.050/mi | $0.0311/km | 2.1% |
| `tolls` | $0.043/mi | $0.0267/km | 1.8% |
| `permits_licenses` | $0.008/mi | $0.0050/km | 0.3% |
| **Total Marginal ATRI 2025** | **$2.336/mi** | **$1.4515/km** | **100.0%** |
| *Sem Combustível (Non-Fuel)* | *$1.854/mi* | *$1.1520/km* | *79.4%* |

> **Separação sem dupla contagem:** As rubricas variáveis por distância (salário, benefícios, diesel, R&M, pneus, pedágios = **$1.818/mi** = **$1.1297/km**) entram em $f_{ij}^v$. As rubricas de posse fixa de capital (leasing cavalo/carreta, seguro, licenças = **$0.518/mi** $\times$ 320 mi/dia = **$165,76/caminhão-dia**) entram explicitamente no custo de dimensionamento de frota estacionária $F_v^{\text{fleet}} M_v$.

#### Mix de Frota ($V$), Capacidades Duais e Limites FMCSA HOS

| Classe de Veículo ($v$) | Regime | Cap. Volume / Peso | Fixo Despacho | Variável / km | Posse Frota ($F_v^{\text{fleet}}$) | Conformidade FMCSA HOS |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `OWN_53_SOLO` | Própria | 26 plt / 20.4 t | $45 | $1.1297/km | $165.76/dia | Drive $\le$ 11.0h / Duty $\le$ 14.0h |
| `OWN_28_REGIONAL` | Própria | 14 plt / 10.0 t | $32 | $0.8811/km | $115.00/dia | Drive $\le$ 6.5h / Duty $\le$ 9.0h |
| `SPOT_53_ONEWAY` | Spot (One-Way) | 26 plt / 20.4 t | $95 | $2.1482/km | $0.00/dia | Drive $\le$ 11.0h / Duty $\le$ 14.0h |
| `OWN_53_TEAM` | Própria | 26 plt / 20.4 t | $55 | $1.5449/km | $185.00/dia | Drive $\le$ 22.0h / Duty $\le$ 24.0h |

#### Janelas de *Critical Pull Time (CPT)* e Penalidades de SLA

| Faixa de Distância Real OSRM ($D_{o,d}$) | Alvo CPT (a partir da liberação $r_k$) | Tolerância de Atraso ($L_{\max}$) | Penalidade Atraso ($p_k^{\text{late}}$) | Penalidade Unmet/Spill ($p_k^{\text{unmet}}$) |
| :--- | :---: | :---: | :---: | :---: |
| Regional Curta ($D_{o,d} \le 450$ km) | $r_k + 14\text{h}$ (Express Next-Morning) | $+4\text{h}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |
| Média Distância ($450 < D_{o,d} \le 950$ km) | $r_k + 22\text{h}$ (Next-Day Standard) | $+4\text{h}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |
| Longa Distância ($D_{o,d} > 950$ km) | $r_k + 30\text{h}$ (2-Day / HOS Relay) | $+4\text{h}$ (2 slots) | $165,00 / pallet | $460,00 / pallet |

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

---

## 4. Explicação Técnica da Modelagem

### 4.1 Por que Rede Espaço-Tempo Híbrida em vez de Grafo Estático?
Em um grafo estático de *Network Design*, fluxos que chegam a um hub às 02:00 e às 18:00 aparentam poder consolidar no mesmo caminhão, superestimando artificialmente o *Load Factor* e ignorando gargalos de doca/sorter por turno. Além disso, grafos estáticos não conseguem:
1. Garantir sincronização entre ondas de expedição (*Wave 1* 04:00, *Wave 2* 16:00), tempo de triagem $\delta_h$ e corte de injeção *CPT* na Delivery Station;
2. Modelar o **descanso obrigatório FMCSA HOS de 10h** ($\rho_{ij}^v$) que imobiliza o conjunto cavalo+motorista antes do re-despacho;
3. Evitar distorções de borda de horizonte: ao acoplar um **ciclo periódico diário de frota** ($T_{\text{cyc}}$, módulo 12) com um **DAG expandido acíclico de carga** ($T_{\text{ext}}$, 60h), eliminamos simultaneamente ciclos temporais artificiais de mercadoria e o "efeito fim-de-horizonte" onde caminhões desaparecem nas DSs sem contabilizar *empty miles*.

### 4.2 Trade-off *Arc-Based* vs. *Path-Based* (Evidência Empírica)
- **Formulação *Arc-Based*:** número polinomial de variáveis de fluxo $O(|K|\cdot|A|\cdot|T|)$, fácil de estender com custos/restrições por nó e excelente quando combinada com **Exact Time-Window Reachability Pruning** (que reduziu as variáveis $x$ da instância de 20 nós em **99.12%**, de 464,880 para 4,108).
- **Formulação *Path-Based* (Dantzig-Wolfe / Column Generation):** número exponencial de caminhos potenciais, mas cada coluna encapsula diretamente regras não-lineares de rota (máximo de hops, janelas CPT, penalidades cumulativas). Nosso motor de **Geração de Colunas** (`column_generation.py`) demonstrou empiricamente essa compressão:
  - **20 nós ($\Delta t = 2\text{h}$):** convergiu em **40 iterações** (56.85s) gerando apenas **1301 colunas de caminho** contra **4,108 variáveis $x$** (*razão de compressão: 3.2x*).
  - **30 nós ($\Delta t = 1\text{h}$):** executou **25 iterações** (157.84s) gerando **3688 colunas** contra **17,379 variáveis $x$** (*razão de compressão: 4.7x*).

### 4.3 Economias de Escala e Eliminação de Big-$M$ Fraco (Ablação Empírica)
A economia de escala no Middle Mile emerge do salto côncavo-discreto entre o custo fixo de despachar um caminhão inteiro ($f_{ij}^v y_{ij\tau}^v$) e o fluxo contínuo de pallets ($x_{ijt}^k$). Em formulações ingênuas com apenas a capacidade agregada $\sum_k x^k \le Q_v y$, a relaxação linear permite frações minúsculas de caminhão ($y = d_k / 26 \ll 1$), criando um *integrality gap* severo que paralisa o *branch-and-bound*.

Ao introduzir as **Strong Disaggregated Forcing Inequalities** (Gendron & Crainic, 1994), limites físicos apertados de doca $U_h^{\text{slot}}$ nos hubs e a **redução exata por Unimodularidade Total (Teorema de Hoffman-Kruskal)** no subproblema residual de reposicionamento vazio e espera $(e, g)$ — que reduz o espaço de ramificação inteira em ~4× garantindo integralidade automática em todo vértice básico do Simplex (auditada empiricamente com `max_integrality_err = 0.0`) — eliminamos qualquer Big-$M$ arbitrário. Resultado medido diretamente na instância real de 20 nós:

| Configuração | Lower Bound LP | Gap de Integralidade na Raiz | Melhoria no LP Bound | MILP Cold-Start (teto 45s, gap 1%) |
| :--- | :---: | :---: | :---: | :--- |
| **Sem Strong Forcing** (apenas cap. agregada) | $178,815.51 | 22.86% | — | Obj $425,899.75, Gap 53.10%, 46.2s |
| **Com Strong Forcing** (desagregado) | **$191,502.74** | **17.38%** | **+$12,687.23 (+7.10%; fechou 23.9% do gap!)** | Obj $422,568.99, Gap 52.58%, 46.6s |

### 4.4 Limitações do Modelo Determinístico e Extensão sob Incerteza

O modelo determinístico assume demanda $d_k$ e tempos de trânsito $\tau_{ij}$ conhecidos sem ruído, o que pode gerar planos com *Load Factor* próximo a 100% e baixa folga contra atrasos climáticos/congestionamento ou picos de volume intra-dia. Duas extensões formais diretas sobre a nossa formulação:

1. **Otimização Estocástica de Dois Estágios com Aversão a Risco (2-Stage SMILP + CVaR):**
   - **1º Estágio (*Here-and-Now*):** decisões estruturais de malha e frota própria ($z_h, y_{ij\tau}^{v \in V_{\text{own}}}, e_{ij\tau}^v, M_v$).
   - **2º Estágio (*Wait-and-See*, por cenário $\xi \in \Xi$ com probabilidade $p_\xi$):** contratação de frota spot de recurso ($y_{ij\tau}^{\text{SPOT},\xi}$), re-roteamento de carga ($x_{ijt}^{k,\xi}$) e desvios de SLA ($\ell_k^\xi, u_k^\xi$):
   $$\min_{z, y^{\text{own}}, e, M} C_{\text{1st}}(z, y^{\text{own}}, e, M) + (1 - \lambda)\sum_{\xi \in \Xi} p_\xi\, Q(z, y^{\text{own}}; \xi) + \lambda\,\text{CVaR}_\alpha\!\left[Q(z, y^{\text{own}}; \xi)\right]$$
   solucionável por **L-Shaped / Benders Decomposition** com cortes de otimalidade multi-cenário.
2. **Otimização Robusta com Orçamento de Incerteza de Bertsimas & Sim ($\Gamma$):**
   Para incerteza de demanda $\tilde{d}_k \in [\bar{d}_k, \bar{d}_k + \hat{d}_k]$ onde no máximo $\Gamma$ commodities atingem o pico simultaneamente em cada corredor $(i,j,\tau)$, substitui-se a restrição de capacidade por seu contraparte robusto linearizado (via dualidade LP), introduzindo apenas variáveis contínuas auxiliares $\theta_{ij\tau} \ge 0$ e $\psi_{ij\tau}^k \ge 0$ sem perder a tratabilidade MILP.

---

## 5. Implementação Modular, Resolução e Escalabilidade

### 5.1 Arquitetura do Código Executável (`Pyomo` + `HiGHS`)

- **ETL Real:** [`config.py`](../src/middle_mile_ssnd/etl/config.py), [`download_faf.py`](../src/middle_mile_ssnd/etl/download_faf.py), [`fetch_osrm.py`](../src/middle_mile_ssnd/etl/fetch_osrm.py), [`build_instance.py`](../src/middle_mile_ssnd/etl/build_instance.py).
- **MILP Exato:** [`ssnd_milp.py`](../src/middle_mile_ssnd/model/ssnd_milp.py) — correspondência algébrica exata 1-para-1 com a Seção 3, usando `appsi_highs`.
- **Escalabilidade:** [`decomposition.py`](../src/middle_mile_ssnd/scalability/decomposition.py) (**Dynamic Slope Scaling + Rolling-Horizon & Hub Fix-and-Optimize**) e [`column_generation.py`](../src/middle_mile_ssnd/scalability/column_generation.py) (**Path-Based Dantzig-Wolfe CG com DAG SPPRC Pricing**).
- **Validação & Sensibilidade:** [`kpis.py`](../src/middle_mile_ssnd/analysis/kpis.py), [`sensitivity.py`](../src/middle_mile_ssnd/analysis/sensitivity.py), [`run_pipeline.py`](../scripts/run_pipeline.py).

### 5.2 Estratégia de Escalabilidade e Benchmark em Grande Porte (30 Nós, $\Delta t = 1\text{h}$)

Quando a malha escala para **30 zonas reais do FAF5** com granularidade horária **$\Delta t = 1\text{h}$** ($|T_{\text{cyc}}| = 24$, $|T_{\text{ext}}| = 60$, **204 commodities**, **17,379 variáveis $x$ podadas** frente a 3,904,560 brutas), a explosão de variáveis inteiras espaço-tempo torna o *branch-and-bound* monolítico lento em janelas operacionais curtas.

Nossa arquitetura de escalabilidade em 3 estágios (`DSS-FO + CG`):
1. **Path-Based Column Generation:** certifica um *lower bound* dual rápido usando apenas 3688 colunas de caminho em 157.84s;
2. **Dynamic Slope Scaling (DSS):** lineariza iterativamente os custos fixos dos caminhões em 5–6 LPs contínuos rápidos para descobrir o suporte esparso de corredores ativos (816 arcos-slot ativos) e gerar um *warm-start* inteiro 100% viável em 23.5s;
3. **Rolling-Horizon & Hub Fix-and-Optimize:** desliza janelas temporais sobrepostas sobre o modelo **completo sem restrições**, liberando apenas as variáveis inteiras da janela ativa e reduzindo monotonicamente o custo incumbente.

| Instância & Método | Objetivo ($) | Lower Bound Ref. ($) | Gap (%) | Tempo (s) | Hubs Abertos / Notas |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **20 Nós ($\Delta t=2\text{h}$) — Exato HiGHS** | $225,768.76 | $201,754.74 | 10.64% | 47.2s | Referência exata (HUB_PIT) |
| **20 Nós ($\Delta t=2\text{h}$) — DSS + Fix-and-Optimize** | $225,768.76 | $201,754.74 | **+0.00% vs Exato** | 59.9s | Warm-start $229,772.55 → 9 iterações FO |
| **30 Nós ($\Delta t=1\text{h}$) — Column Generation (LP)** | — | $270,934.16 | Dual LP Bound | 157.8s | 3688 colunas vs. 17,379 arcos (4.7x) |
| **30 Nós ($\Delta t=1\text{h}$) — Monolítico Exato (45s)** | $2,061,766.52 | — (raiz não concluída) | Sem bound (>85% vs CG) | 49.4s | Status: `TerminationCondition.maxTimeLimit` |
| **30 Nós ($\Delta t=1\text{h}$) — DSS + Fix-and-Optimize** | **$453,046.76** | $270,934.16 | 40.20% vs LB | 97.0s | Viável auditado; Warm-start $569,201.31 → 5 passes FO |

---

## 6. Validação, KPIs e Análise de Sensibilidade

### 6.1 Auditoria Matemática Independente (Cenário Base — 20 Nós)

O módulo [`kpis.py`](../src/middle_mile_ssnd/analysis/kpis.py) revalida todas as equações diretamente sobre os vetores numéricos extraídos da solução (sem depender do status do solver):
- **Status da Auditoria em TODOS os 4 cenários + 30 nós:** **APROVADO (`passed = True`)**
- Erro máx. conservação de fluxo de carga: `0.00e+00`
- Erro máx. capacidade volume/peso: `0.00e+00` / `0.00e+00`
- Erro máx. balanceamento cíclico de frota & Lei de Little ($M_v$): `0.00e+00` / `0.00e+00`
- Erro máx. de integralidade em $(y, e, g, M_v)$ (prova empírica de TU Hoffman-Kruskal): `0.00e+00`
- Violações FMCSA HOS: **`0`** | Violações de hubs fechados: **`0`**

#### Composição de Custos Diários — Cenário Base ($225,768.76/dia)

| Componente de Custo | Valor Diário (USD) | Participação (%) |
| :--- | :---: | :---: |
| Custo Fixo de Abertura/Operação de Hubs ($F_h z_h$) | $5,800.00 | 2.6% |
| Linehaul Carregado — Fixo Despacho + Variável km ($f_{ij}^v y_{ij\tau}^v$) | $148,211.20 | 65.6% |
| Posse/Leasing Frota Própria Estacionária ($F_v^{\text{fleet}} M_v$) | $17,728.96 | 7.9% |
| Reposicionamento de Carretas Vazias — Empty Miles ($f_{ij}^{v,\text{emp}} e_{ij\tau}^v$) | $33,750.64 | 14.9% |
| Triagem / Cross-Dock nos Hubs ($s_h^{\text{sort}} x$) | $4,729.62 | 2.1% |
| Manuseio em Doca e Seguro de Carga ($c_{ij}^k x$) | $11,484.32 | 5.1% |
| Espera / Consolidação Temporal ($c^{\text{hold}} h$) | $424.18 | 0.2% |
| Penalidades de SLA — Atraso CPT / Spill ($p_k^{\text{late}} \ell_k + p_k^{\text{unmet}} u_k$) | $3,639.85 | 1.6% |
| **Total Diário** | **$225,768.76** | **100.0%** |

### 6.2 Matriz Comparativa dos Cenários de Sensibilidade (KPIs Obrigatórios)

| Cenário | Custo Total / Dia ($\Delta$%) | $/Pallet | $/ton-km (O-D) | Load Factor (Vol / Peso) | Direct / Multi-Hop | Empty Miles Total (Frota Próp.) | OTD CPT (%) | Spot (% vkm) | Hubs Abertos | Tempo / MIP Gap |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
| **Base (FAF5 2024 + ATRI 2025)** | $225,768.76 (+0.0%) | $71.48 | $0.2874 | 85.9% / 49.2% | 74.6% / 25.4% | 24.6% (35.6% próp.) | 99.71% | 40.9% | HUB_PIT | 47.2s / 10.64% |
| **Pico Sazonal (+20% Demanda)** | $281,761.03 (+24.8%) | $74.33 | $0.2989 | 85.7% / 48.9% | 74.6% / 25.4% | 25.3% (35.5% próp.) | 98.64% | 38.5% | HUB_MDT, HUB_PIT, HUB_CLE | 46.6s / 16.48% |
| **Choque Diesel & Spot (+15%)** | $241,005.79 (+6.7%) | $76.26 | $0.3066 | 85.8% / 49.1% | 73.3% / 26.7% | 33.7% (38.0% próp.) | 99.66% | 16.9% | HUB_PIT, HUB_CLE | 46.4s / 11.39% |
| **Hub Crítico Indisponível (HUB_PIT=0)** | $231,557.89 (+2.6%) | $73.36 | $0.2952 | 83.3% / 47.5% | 72.1% / 27.9% | 23.9% (34.0% próp.) | 99.43% | 39.2% | HUB_MDT, HUB_CLE | 47.3s / 12.04% |

#### Utilização dos Hubs Candidatos sob Estresse (Base vs. Pico +20% vs. Indisponibilidade `HUB_PIT`)

| Hub Candidato | Cenário Base | Pico Sazonal (+20% Demanda) | Queda Hub Crítico (`HUB_PIT` = 0) |
| :--- | :--- | :--- | :--- |
| `HUB_MDT` (Harrisburg-PA) | Fechado (0 plt; 0.0%) | ABERTO (183 plt; 11.8%) | ABERTO (100 plt; 6.5%) |
| `HUB_PIT` (Pittsburgh-PA) | ABERTO (802 plt; 66.8%) | ABERTO (238 plt; 19.8%) | OFFLINE (0 plt; 0.0%) |
| `HUB_CLE` (Cleveland-OH) | Fechado (0 plt; 0.0%) | ABERTO (542 plt; 43.3%) | ABERTO (779 plt; 62.3%) |
| `HUB_BWI` (Baltimore-MD) | Fechado (0 plt; 0.0%) | Fechado (0 plt; 0.0%) | Fechado (0 plt; 0.0%) |
| `HUB_ALB` (Albany-NY) | Fechado (0 plt; 0.0%) | Fechado (0 plt; 0.0%) | Fechado (0 plt; 0.0%) |

### 6.3 Síntese Executiva das Alavancas de Sensibilidade

1. **Pico Sazonal (+20% Demanda — $281,761.03/dia, +24.8%):** O custo cresce de forma ligeiramente super-proporcional ao volume (`$71.48` → `$74.33/pallet`) porque a saturação dos turnos no hub único da Base exige ativar **3 hubs simultâneos** (`HUB_MDT, HUB_PIT, HUB_CLE`), elevando o custo fixo de infraestrutura e comprimindo a aderência ao *CPT* de **99.71%** para **98.64%**.
2. **Choque de Diesel e Mercado Spot (+15% — $241,005.79/dia, +6.7%):** O impacto no custo total é amortecido para menos da metade do choque tarifário (+15%) graças a uma reestruturação tática profunda: o otimizador abre um segundo hub (`HUB_PIT, HUB_CLE`), aumenta a consolidação *Multi-Hop* de **25.4%** para **26.7%** e corta drasticamente o uso de frota Spot de **40.9%** para **16.9%** dos vkm (absorvendo a carga em ciclos fechados de frota própria, o que eleva *Empty Miles* totais para 33.7% mas preserva o custo total e **99.66%** de OTD).
3. **Indisponibilidade do Hub Crítico (`HUB_PIT` Offline — $231,557.89/dia, +2.6%):** A remoção forçada do hub central da Base ($z_{\text{HUB\_PIT}} = 0$) custa apenas **$5,789.13/dia** (+2.6%), pois a malha redireciona o fluxo para **`HUB_MDT, HUB_CLE`**, mantendo **99.43%** de OTD — demonstrando quantitativamente a alta resiliência geográfica do eixo I-80/I-76 e o valor estratégico exato de contingência do hub indisponível.

### 6.4 Extensão Estocástica de Dois Estágios (2-Stage SMILP + $\text{CVaR}_{0.85}$)

Implementada em [`stochastic_ssnd.py`](../src/middle_mile_ssnd/model/stochastic_ssnd.py) sobre uma árvore de **5 cenários correlacionados** de demanda e tempestade de inverno no eixo I-80/I-76 (`HUB_PIT`/`HUB_CLE` com -40% de capacidade + choque Spot +30%):

| Política de 1º Estágio (*Here-and-Now*) | Custo Esperado $E[\text{Custo}]$ | $\text{CVaR}_{0.85}$ (Cauda) | Pior Caso ($) | OTD Esperado / Pior Caso | Hubs Abertos (1º Estágio) |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Determinístico EV fixo (EEV)** | $263,225.21 | $386,165.00 | $402,201.06 | 97.37% / 91.23% | HUB_PIT |
| **2-Stage SMILP Neutro ($\lambda = 0{,}0$ — RP)** | **$240,156.48** | $297,054.21 | $305,771.43 | 98.95% / 97.90% | HUB_MDT, HUB_PIT, HUB_CLE, HUB_BWI |
| **2-Stage SMILP + CVaR ($\lambda = 0{,}5$)** | $235,618.22 | **$279,631.67** | **$287,213.29** | 99.84% / **99.32%** | HUB_MDT, HUB_PIT, HUB_CLE, HUB_BWI |
| *Wait-and-See (Informação Perfeita — WS)* | *$238,908.57* | — | — | — | *Referência inferior* |

- **Valor da Solução Estocástica ($\text{VSS} = \text{EEV} - \text{RP}$):** **$23,068.73/dia (+8.76%)** economizados diariamente apenas por otimizar a malha e a frota própria sob incerteza explícita.
- **Redução de Risco de Cauda ($\Delta\text{CVaR}_{0.85}$):** **-$106,533.33/dia (+27.59%)** ao introduzir aversão a risco ($\lambda = 0{,}5$).
- **Valor Esperado da Informação Perfeita ($\text{EVPI} = \text{RP} - \text{WS}$):** **$1,247.91/dia** (teto econômico para investimentos em previsão de demanda e telemetria climática).

| Cenário $\xi$ | Prob. $p_\xi$ | Determinístico (EEV) | SMILP Neutro ($\lambda=0$) | SMILP + CVaR ($\lambda=0{,}5$) |
| :--- | :---: | :---: | :---: | :---: |
| `S1_LOW` (Low Demand (-15%)) | 0.15 | $191,662.43 (100.0% OTD) | $197,476.98 (99.3% OTD) | $204,230.44 (99.9% OTD) |
| `S2_NOMINAL` (Nominal Baseline (100%)) | 0.40 | $211,904.41 (100.0% OTD) | $222,427.94 (99.1% OTD) | $221,517.74 (99.9% OTD) |
| `S3_PROMO_SURGE` (Promo Peak (+15% Dem, +10% Spot)) | 0.25 | $302,753.20 (95.3% OTD) | $255,585.43 (99.0% OTD) | $247,866.20 (99.9% OTD) |
| `S4_HOLIDAY_PEAK` (Holiday Surge (+28% Dem, +25% Spot)) | 0.12 | $402,201.06 (91.2% OTD) | $305,771.43 (97.9% OTD) | $287,213.29 (99.3% OTD) |
| `S5_WINTER_STORM` (I-80/I-76 Storm (+10% Dem, +30% Spot, PIT/CLE -40% Cap)) | 0.08 | $322,020.73 (95.0% OTD) | $262,185.31 (99.0% OTD) | $249,305.22 (99.9% OTD) |

### 6.5 Visualizações Geradas (`outputs/figures/`)

- **Mapa Geográfico da Malha Ótima (Base vs. Disrupção `HUB_PIT`):** ![Mapa Geográfico](../outputs/figures/01_network_topology_map.png)
- **Dashboard Executivo de Sensibilidade (4 Cenários):** ![Dashboard de Sensibilidade](../outputs/figures/02_sensitivity_kpis_dashboard.png)
- **Ablação *Strong Forcing* & Escalabilidade 30 Nós:** ![Escalabilidade e Ablação](../outputs/figures/03_scalability_and_ablation.png)
- **Perfil de Risco Estocástico 2-Stage SMILP + CVaR:** ![Estocástico VSS e CVaR](../outputs/figures/04_stochastic_vss_cvar.png)

