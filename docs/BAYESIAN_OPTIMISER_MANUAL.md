# Bayesian optimiser technical manual

The optimiser searches for the operating point of a pilot-off NH3/H2 rich-quench-lean burner that
gives the lowest dry NO, corrected to a fixed dry-O2 reference. It suggests one test at a time. The
operator sets the flows, and the program checks the measurement before it joins the model.

The manual has three parts.

- [1. Theory](#1-theory) gives each quantity the program calculates as an equation, followed by a
  link to the line of code that evaluates it.
- [2. Implementation](#2-implementation) follows one campaign and one test through the code, and
  describes the saved records.
- [3. References](#3-references) lists the sources of the methods. A citation names the source of a
  method. It does not validate this burner, analyser or implementation.

Code links have the form `file.py:N` and open that line. The box beside or below each equation
quotes the lines that evaluate it, and a line holding `...` marks code left out between two quoted
pieces. `scripts/check_manual_links.py` checks that every link still points at a real line and that
every box still matches the source. Figures 2 to 5 are drawn by
`scripts/make_manual_figures.py`, which calls the application's own model functions.

Tolerances, counts and timeouts are engineering choices of this application unless a citation says
otherwise. Each one is given with its value and the line that sets it.

| Theory | Implementation |
| --- | --- |
| [1.1 Campaign loop](#11-campaign-loop) | [2.1 Code map](#21-code-map) |
| [1.2 Search variables and limits](#12-search-variables-and-limits) | [2.2 Campaign set-up and the campaign file](#22-campaign-set-up-and-the-campaign-file) |
| [1.3 Flow targets](#13-flow-targets) | [2.3 One test, step by step](#23-one-test-step-by-step) |
| [1.4 Bulk velocity as the throughput variable](#14-bulk-velocity-as-the-throughput-variable) | [2.4 NO response-time test](#24-no-response-time-test) |
| [1.5 Measured operating point](#15-measured-operating-point) | [2.5 Maps tab](#25-maps-tab) |
| [1.6 Corrected NO](#16-corrected-no) | [2.6 Importing earlier tests](#26-importing-earlier-tests) |
| [1.7 Pressure responses](#17-pressure-responses) | [2.7 Records and CSV export](#27-records-and-csv-export) |
| [1.8 NO response time and window timing](#18-no-response-time-and-window-timing) | [2.8 Tests that verify each calculation](#28-tests-that-verify-each-calculation) |
| [1.9 Initial space-filling design](#19-initial-space-filling-design) | |
| [1.10 Gaussian-process model](#110-gaussian-process-model) | |
| [1.11 Noisy expected improvement](#111-noisy-expected-improvement) | |
| [1.12 Convergence checks and campaign plan](#112-convergence-checks-and-campaign-plan) | |
| [1.13 Response maps](#113-response-maps) | |
| [1.14 Limits of the method](#114-limits-of-the-method) | |

## 1. Theory

### 1.1 Campaign loop

A campaign searches for the operating point with the lowest corrected NO, one test at a time.

```mermaid
flowchart TD
    new["New campaign<br/>limits, fixed settings, plan"] --> ready{"Initial design<br/>complete?"}
    ready -- no --> fill["Space-filling point<br/>(Section 1.9)"]
    ready -- yes --> fit["Fit the model to every completed test<br/>(Section 1.10)"]
    fit --> score["Score every feasible candidate<br/>by noisy expected improvement<br/>(Section 1.11)"]
    score --> pick["Suggest the highest-scoring point"]
    fill --> targets
    pick --> targets["Operator loads the flow targets<br/>and sets the flows (Section 1.3)"]
    targets --> window["Measurement window<br/>flows, NO, O2, pressure<br/>(Sections 1.5 to 1.8)"]
    window --> save["Save corrected NO<br/>at the measured operating point"]
    save --> readout["Convergence readout and plan<br/>(Section 1.12)"]
    readout --> ready
```

*Figure 1. One campaign. The program computes every box except the two the operator carries out:
setting the flows and approving the result.*

Figure 1 shows the loop. The program suggests and records. It never sends a flow command, and
the operator applies every set point with the existing controls. Each test runs these steps:

1. Suggest a point. Until `initial_points` tests are complete, the point is space-filling
   ([Section 1.9](#19-initial-space-filling-design)). After that, a Gaussian process is fitted
   to corrected NO ([Section 1.10](#110-gaussian-process-model)), and the feasible candidate
   with the highest noisy expected improvement is chosen
   ([Section 1.11](#111-noisy-expected-improvement)).
   Code: [`bayesian.py:289`](../flow_controller/domain/bayesian.py#L289).
2. Save the suggestion as a pending test. No flow changes.
   Code: [`optimisation.py:385`](../flow_controller/core/optimisation.py#L385).
3. Fill the target fields with the flow targets of [Section 1.3](#13-flow-targets). No command
   is sent. Code: [`optimiser_controller.py:287`](../flow_controller/core/optimiser_controller.py#L287).
4. The operator applies the targets. Once the flows settle, the program averages flows and NO
   over a window ([Section 1.8](#18-no-response-time-and-window-timing)).
5. Save the result. The program stores the measured point
   ([Section 1.5](#15-measured-operating-point)) and corrected NO
   ([Section 1.6](#16-corrected-no)). A test marked invalid stays on record but is left out of
   the model.
   Code: [`optimisation.py:506`](../flow_controller/core/optimisation.py#L506).
6. Optionally attach a pressure result ([Section 1.7](#17-pressure-responses)).
7. Recompute the convergence readout
   ([Section 1.12](#112-convergence-checks-and-campaign-plan)). Once the planned tests are
   complete, no suggestion is made until the plan is extended.
   Code: readout [`optimisation.py:272`](../flow_controller/core/optimisation.py#L272), plan check [`optimiser_controller.py:220`](../flow_controller/core/optimiser_controller.py#L220).

Maps fitted from the completed tests never change a suggestion
([Section 1.13](#113-response-maps)).

### 1.2 Search variables and limits

An **operating point** is one set of search-variable values for a single steady test.
`SearchConfig` holds the variables, their bounds $[l,h]$ and the fixed settings.

| Symbol | Name in code | Meaning | Unit | Bounds | Searched when |
| --- | --- | --- | --- | --- | --- |
| $x_{H2}$ | `h2_fraction` | H2 volume fraction of the NH3/H2 fuel | none | $0<l<h<1$ | always |
| $\phi_1$ | `phi_stage1` | Stage 1 equivalence ratio | none | $1\le l<h$ | always |
| $\phi_g$ | `phi_overall` | overall equivalence ratio | none | $0<l<h<1$ | always |
| $U_1$ | `bulk_velocity` | Stage 1 inlet bulk velocity ([Section 1.4](#14-bulk-velocity-as-the-throughput-variable)) | m s<sup>−1</sup> | $0<l<h$ | `throughput = "bulk_velocity"` |
| $P$ | `power_kw` | thermal input on lower heating value | kW | $0<l\le P_{nom}\le h$ | `optimise_power`, never with $U_1$ |
| $s$ | `split_rich` | fraction of fuel volume sent to Stage 1 | none | $0<l\le s_{nom}\le h\le1$ | `optimise_split` |

Coordinates follow the table order and skip unsearched rows, so the dimension $d$ is 3, 4 or 5.
An unsearched $P$ or $s$ takes its nominal value.

Code: bound checks [`bayesian.py:132`](../flow_controller/domain/bayesian.py#L132), coordinate order [`bayesian.py:149`](../flow_controller/domain/bayesian.py#L149).

Every model calculation uses coordinates normalised to the unit interval:

<table>
<tr>
<td>

```math
u_j=\frac{x_j-l_j}{h_j-l_j}
```

</td>
<td>

Code: bounds span [`bayesian.py:305`](../flow_controller/domain/bayesian.py#L305), measured points normalised [`bayesian.py:359`](../flow_controller/domain/bayesian.py#L359).

<!-- code: flow_controller/domain/bayesian.py:305,359 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
x = (np.array(observed) - lower) / span
```

</td>
</tr>
</table>

A candidate is feasible only if its six flow targets are finite and non-negative, and each is at
or below its controller's MAX FLOW. Bounds and ceilings are known constraints, not learned
flame-stability limits.

Code: finite non-negative targets [`bayesian.py:201`](../flow_controller/domain/bayesian.py#L201), MAX FLOW ceilings [`bayesian.py:324`](../flow_controller/domain/bayesian.py#L324).

| Name in code | Value | Meaning |
| --- | --- | --- |
| `initial_points` | $d+1$ to 100, default $d+1$ | completed tests before the first model fit ([`bayesian.py:110`](../flow_controller/domain/bayesian.py#L110)) |
| `inlet_area_mm2` | $0<A_1\le$ 3,141,592.6536 mm<sup>2</sup> (2 m bore) | Stage 1 inlet area, required for $U_1$ ([`bayesian.py:32`](../flow_controller/domain/bayesian.py#L32)) |
| `split_rich` | default 1.0 | nominal Stage 1 fuel split |
| `reference_o2` | default 15.0 %, $0\le O_{2,ref}<20.9$ | reference O2 for corrected NO ([Section 1.6](#16-corrected-no)) |
| `window_seconds` | default 30 s, 5 to 3600 s | minimum averaging duration $W$ ([`bayesian.py:97`](../flow_controller/domain/bayesian.py#L97)) |

### 1.3 Flow targets

`auto_calc` turns an operating point into six volumetric targets in SLPM, one per controller
role. Every SLPM is at Alicat's [default standard conditions](https://www.alicat.com/support/what-is-mass-flow/)
(table below). A request is rejected unless $0<x_{H2}<1$, $0<s\le1$, $\phi_1,\phi_g>0$ and $P>0$
([`rql.py:41`](../flow_controller/domain/rql.py#L41)). The code then evaluates
four groups of equations in order.

**Fuel composition and heating value.** Volume fractions become mass fractions because the
heating values are per unit mass.

<table>
<tr>
<td>

```math
\begin{aligned}
x_{NH3} &= 1-x_{H2}
\\ \rho_{mix} &= x_{NH3}\rho_{NH3}+x_{H2}\rho_{H2}
\\ y_i &= \frac{x_i\rho_i}{\rho_{mix}}
\\ LHV_{mix} &= y_{NH3}LHV_{NH3}+y_{H2}LHV_{H2}
\end{aligned}
```

</td>
<td>

Code: [`rql.py:103`](../flow_controller/domain/rql.py#L103) to [`rql.py:112`](../flow_controller/domain/rql.py#L112).

<!-- code: flow_controller/domain/rql.py:103-104,109-112 -->
```python
h2_frac = request.h2_fraction
nh3_frac = 1.0 - h2_frac
rho_mix = nh3_frac * DENSITY['NH3'] + h2_frac * DENSITY['H2']
m_nh3 = nh3_frac * DENSITY['NH3'] / rho_mix
m_h2 = h2_frac * DENSITY['H2'] / rho_mix
lhv_mix = m_nh3 * LHV_NH3 + m_h2 * LHV_H2
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $x_i$ | volume fraction of fuel $i$ |
| $\rho_i$ | density of gas $i$, kg m<sup>−3</sup> |
| $y_i$ | mass fraction of fuel $i$ |
| $LHV_i$ | lower heating value of fuel $i$, MJ kg<sup>−1</sup> |

**Fuel flows.**

<table>
<tr>
<td>

```math
\begin{aligned}
\dot m &= \frac{P}{1000\,LHV_{mix}}
\\ \dot V_{fuel} &= 60\,000\,\frac{\dot m}{\rho_{mix}}
\\ \dot V_{fuel,1} &= s\dot V_{fuel},\qquad \dot V_{fuel,2}=(1-s)\dot V_{fuel}
\\ \dot V_{NH3,j} &= x_{NH3}\dot V_{fuel,j},\qquad \dot V_{H2,j}=x_{H2}\dot V_{fuel,j}
\end{aligned}
```

</td>
<td>

Code: [`rql.py:114`](../flow_controller/domain/rql.py#L114) to [`rql.py:122`](../flow_controller/domain/rql.py#L122).

<!-- code: flow_controller/domain/rql.py:114-117,119-122 -->
```python
m_dot = request.power_kw / (lhv_mix * 1000.0)      # kg/s
v_total = m_dot / rho_mix * 60.0 * 1000.0          # SLPM
v_rich = v_total * split_rich
v_lean = v_total * (1.0 - split_rich)
nh3_rich = v_rich * nh3_frac
h2_rich = v_rich * h2_frac
nh3_lean = v_lean * nh3_frac
h2_lean = v_lean * h2_frac
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $P$ | thermal input, kW |
| $\dot m$ | fuel mass flow, kg s<sup>−1</sup> |
| $\dot V$ | standard volumetric flow, SLPM |
| $j$ | stage, 1 or 2 |
| 1000, 60 000 | convert MJ to kJ, and m<sup>3</sup> s<sup>−1</sup> to L min<sup>−1</sup> |

**Stoichiometric air.** Stoichiometric air burns the fuel with no fuel or oxygen left over. The
reaction model is $4NH_3+3O_2\rightarrow2N_2+6H_2O$ and $2H_2+O_2\rightarrow2H_2O$. All flows
share one standard-volume basis, so volume ratios equal mole ratios.

<table>
<tr>
<td>

```math
\dot V_{air,st}(\dot V_{NH3},\dot V_{H2})=\frac{0.75\,\dot V_{NH3}+0.50\,\dot V_{H2}}{x_{O2,air}}
```

</td>
<td>

Code: oxygen sum [`combustion.py:104`](../flow_controller/domain/combustion.py#L104), division by air O2 [`combustion.py:106`](../flow_controller/domain/combustion.py#L106).

<!-- code: flow_controller/domain/combustion.py:104-106 -->
```python
oxygen = sum(O2_PER_FUEL[fuel] * flow
             for fuel, flow in normalise(fuels).items())
return oxygen / O2_IN_AIR
```

</td>
</tr>
</table>

$x_{O2,air}$ is the O2 mole fraction of dry air.

**Air targets.** An **equivalence ratio** is $\phi=\dot V_{air,st}/\dot V_{air}$, so $\phi>1$ is
fuel-rich. Applying $\phi_1$ to Stage 1 and $\phi_g$ to the whole burner gives the air targets.

```math
\begin{aligned}
\dot V_{air,1} &= \frac{\dot V_{air,st}(\dot V_{NH3,1},\dot V_{H2,1})}{\phi_1}
\\ \dot V_{air,tot} &= \frac{\dot V_{air,st}(\dot V_{NH3},\dot V_{H2})}{\phi_g}
\\ \dot V_{air,2} &= \dot V_{air,tot}-\dot V_{air,1}
\end{aligned}
```

Code: [`rql.py:124`](../flow_controller/domain/rql.py#L124) to [`rql.py:128`](../flow_controller/domain/rql.py#L128).

<!-- code: flow_controller/domain/rql.py:124-128 -->
```python
air_stoich_rich = calc.stoich_air(nh3_rich, h2_rich)
air_stoich_total = calc.stoich_air(nh3_rich + nh3_lean, h2_rich + h2_lean)
air_rich = air_stoich_rich / request.phi_stage1
air_total = air_stoich_total / request.phi_global
air_lean = air_total - air_rich
```

A negative $\dot V_{air,2}$, which occurs when $\phi_1<s\phi_g$, is rejected
([`rql.py:132`](../flow_controller/domain/rql.py#L132)). The bounds of
[Section 1.2](#12-search-variables-and-limits) already exclude it.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `STANDARD_TEMPERATURE_C`, `STANDARD_PRESSURE_PSIA` | 25 °C, 14.696 psia | Alicat standard conditions for every SLPM ([`gas_properties.py:12`](../flow_controller/domain/gas_properties.py#L12)) |
| `DENSITY_KG_PER_M3` | NH3 0.70352, H2 0.08235, CH4 0.65688, air 1.18402 kg m<sup>−3</sup> | [Alicat Gas Select 5.0](https://documents.alicat.com/specifications/Alicat_Preloaded-Gases-and-Properties_Rev0.pdf) densities at 25 °C, 14.696 psia ([`gas_properties.py:31`](../flow_controller/domain/gas_properties.py#L31)) |
| `LHV_MJ_PER_KG` | NH3 18.6, H2 120, CH4 50 MJ kg<sup>−1</sup> | lower heating values ([`gas_properties.py:24`](../flow_controller/domain/gas_properties.py#L24)) |
| `O2_PER_FUEL` | NH3 0.75, H2 0.50, CH4 2.00 | mol O2 per mol fuel ([`combustion.py:46`](../flow_controller/domain/combustion.py#L46)) |
| `AIR_O2_FRACTION` | 0.209390 | O2 mole fraction of [NIST dry air](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=921756) ([`gas_properties.py:17`](../flow_controller/domain/gas_properties.py#L17)) |
| `KW_PER_SLPM` | NH3 0.218091, H2 0.164700, CH4 0.547400 kW per SLPM | $k_i=\rho_iLHV_i/60$, thermal power per SLPM of fuel $i$ ([`combustion.py:65`](../flow_controller/domain/combustion.py#L65)) |

**Measured thermal input.**

<table>
<tr>
<td>

```math
P=\sum_ik_i\dot V_i
```

</td>
<td>

Code: measured power [`combustion.py:131`](../flow_controller/domain/combustion.py#L131).

<!-- code: flow_controller/domain/combustion.py:131-132 -->
```python
return sum(KW_PER_SLPM[fuel] * flow
           for fuel, flow in normalise(fuels).items())
```

</td>
</tr>
</table>

This uses the same densities as the targets, so the power recovered from a set of targets equals
the power requested. Values quoted per Nm<sup>3</sup> at 0 °C must not be mixed with these. If a
controller's calibration sheet uses a different STP, `gas_properties.py` must be changed to match.

### 1.4 Bulk velocity as the throughput variable

$U_1$ is the cold-flow bulk velocity of everything entering the Stage 1 inlet with the pilot
off, at standard conditions. A campaign can search it in place of thermal input.

<table>
<tr>
<td>

```math
U_1=\frac{\dot V_{NH3,1}+\dot V_{H2,1}+\dot V_{air,1}}{60\,000\times A_1\times10^{-6}}
```

</td>
<td>

Code: bulk velocity [`rql.py:64`](../flow_controller/domain/rql.py#L64).

<!-- code: flow_controller/domain/rql.py:64 -->
```python
return total / 60000.0 / (float(area_mm2) * 1e-6)       # (m^3/s) / m^2
```

</td>
</tr>
</table>

$A_1$ is the Stage 1 inlet area in mm<sup>2</sup>, and the flows are in SLPM. $U_1$ ignores preheat and
chamber pressure, so it is not a hot-gas velocity.

A requested $U_1$ is converted to the thermal input that produces it. That $P$ then goes through
the unchanged equations of [Section 1.3](#13-flow-targets).

```math
\begin{aligned}
a_1 &= \frac{0.75\,x_{NH3}+0.50\,x_{H2}}{x_{O2,air}\,\phi_1}
\\ \dot V_{fuel,1} &= \frac{60\,000\,U_1A_1\times10^{-6}}{1+a_1}
\\ \dot V_{fuel} &= \frac{\dot V_{fuel,1}}{s}
\\ P &= \dot V_{fuel}\left(x_{NH3}k_{NH3}+x_{H2}k_{H2}\right)
\end{aligned}
```

Code: [`rql.py:82`](../flow_controller/domain/rql.py#L82) to [`rql.py:86`](../flow_controller/domain/rql.py#L86), called by `SearchConfig.values` [`bayesian.py:167`](../flow_controller/domain/bayesian.py#L167).

<!-- code: flow_controller/domain/rql.py:82-87 -->
```python
stage1_total = velocity_m_s * area_mm2 * 1e-6 * 60000.0          # SLPM
air_per_fuel = calc.stoich_air(nh3_frac, h2_fraction) / phi_stage1
fuel_stage1 = stage1_total / (1.0 + air_per_fuel)                # SLPM
fuel_total = fuel_stage1 / split_rich
return calc.power_kw({'NH3': fuel_total * nh3_frac,
                      'H2': fuel_total * h2_fraction})
```

| Symbol | Meaning |
| --- | --- |
| $a_1$ | Stage 1 air per unit volume of Stage 1 fuel |
| $k_i$ | thermal power per SLPM of fuel $i$ ([Section 1.3](#13-flow-targets)) |

Targets, flow ceilings, records and maps all see the same derived power. $P$ rises in proportion
to $U_1$. It also rises with $\phi_1$, because a richer Stage 1 carries less air per unit fuel
through the same inlet. $\phi_g$ only sets the Stage 2 air and does not change $P$.

### 1.5 Measured operating point

The model is trained on the operating point reconstructed from the measured flows, not on the
requested point. In every fresh pass of a window, each flow $q$ and its reported set point must
stay within this tolerance of the target, or the window is discarded:

```math
|q-q_{target}|\le\max(0.05\ \mathrm{SLPM},\ 0.03\,q_{target})
```

Code: `FLOW_ABS_TOL` and `FLOW_REL_TOL` applied [`optimisation.py:1395`](../flow_controller/core/optimisation.py#L1395).

<!-- code: flow_controller/core/optimisation.py:1395 -->
```python
if abs(value - target) > max(FLOW_ABS_TOL, FLOW_REL_TOL * target):
```

Each flow is averaged arithmetically over at least three passes
([`optimisation.py:1414`](../flow_controller/core/optimisation.py#L1414)). The measured
coordinates follow from the means $\bar V$, with $\dot V_{air,st}$ from
[Section 1.3](#13-flow-targets).

```math
\begin{aligned}
x_{H2,obs} &= \frac{\bar V_{H2}}{\bar V_{NH3}+\bar V_{H2}}
\\ \phi_{1,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3,1},\bar V_{H2,1})}{\bar V_{air,1}}
\\ \phi_{g,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3},\bar V_{H2})}{\bar V_{air,1}+\bar V_{air,2}}
\\ P_{obs} &= \sum_ik_i\bar V_i
\\ s_{obs} &= \frac{\bar V_{NH3,1}+\bar V_{H2,1}}{\bar V_{NH3}+\bar V_{H2}}
\end{aligned}
```

Code: [`optimisation.py:1123`](../flow_controller/core/optimisation.py#L1123) to [`optimisation.py:1126`](../flow_controller/core/optimisation.py#L1126), split [`optimisation.py:1136`](../flow_controller/core/optimisation.py#L1136).

<!-- code: flow_controller/core/optimisation.py:1123-1126,1136 -->
```python
point = [h2 / (nh3 + h2),
         calc.phi(flows["nh3_rich"], flows["h2_rich"], flows["rich_air"]),
         calc.phi(nh3, h2, flows["rich_air"] + flows["lean_air"])]
return point, calc.power_kw({"NH3": nh3, "H2": h2})
...
return rich / (rich + lean)
```

$\bar V_{NH3}$ and $\bar V_{H2}$ without a stage subscript are sums over both stages.

In a bulk-velocity campaign, $U_{1,obs}$ is the $U_1$ equation of
[Section 1.4](#14-bulk-velocity-as-the-throughput-variable) applied to the means
([`bayesian.py:185`](../flow_controller/domain/bayesian.py#L185)).
`SearchConfig.observed_vector` orders the coordinates as in
[Section 1.2](#12-search-variables-and-limits).

A window is rejected if a measured coordinate lies outside the campaign bounds
([`optimisation.py:1204`](../flow_controller/core/optimisation.py#L1204)).
With a fixed thermal input, it is also rejected if $P_{obs}$ differs from the nominal $P$ by more
than 3 % ([`optimisation.py:1178`](../flow_controller/core/optimisation.py#L1178)).
An imported test ([Section 2.6](#26-importing-earlier-tests)) is placed by the same calculation
and clipped to the bounds ([`optimisation.py:528`](../flow_controller/core/optimisation.py#L528)).

### 1.6 Corrected NO

The objective is the dry NO concentration corrected to a reference oxygen level.

<table>
<tr>
<td>

```math
\begin{aligned}
F &= \frac{20.9-O_{2,ref}}{20.9-O_{2,meas}}
\\ NO_{corr} &= NO_{raw}\,F,\qquad \sigma_{corr}=\sigma_{NO}\,F
\end{aligned}
```

</td>
<td>

Code: correction factor [`bayesian.py:222`](../flow_controller/domain/bayesian.py#L222), applied to NO and SEM [`bayesian.py:226`](../flow_controller/domain/bayesian.py#L226).

<!-- code: flow_controller/domain/bayesian.py:222,226 -->
```python
factor = (AIR_O2 - reference) / (AIR_O2 - oxygen)
...
return no * factor, None if sem is None else sem * factor
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $NO_{raw}$ | uncorrected dry NO averaged over the window, ppm |
| $O_{2,meas}$ | dry O2 averaged over the same window, volume % |
| $O_{2,ref}$ | `reference_o2`, volume % |
| $\sigma_{NO}$ | optional **standard error of the mean (SEM)** of $NO_{raw}$, ppm |

| Name in code | Value | Meaning |
| --- | --- | --- |
| `O2_CORRECTION_AIR_PERCENT` | 20.9 % | [EPA reporting convention](https://www.epa.gov/sites/default/files/2017-09/documents/10-6200.pdf), separate from the physical 20.9390 % of [Section 1.3](#13-flow-targets) ([`gas_properties.py:22`](../flow_controller/domain/gas_properties.py#L22)) |
| NO range | 0 to 5000 ppm | MEXA-584L range ([`bayesian.py:218`](../flow_controller/domain/bayesian.py#L218)) |
| O2 range | $0\le O_2<20.9$ % | measured and reference O2 ([`bayesian.py:220`](../flow_controller/domain/bayesian.py#L220)) |

Only a manually entered NO carries an SEM. A live MEXA result has none
([`optimisation.py:1369`](../flow_controller/core/optimisation.py#L1369)).
O2 uncertainty and analyser bias are not propagated.

The objective is NO, not total NOx, NO2, N2O or NH3 slip. The correction and the need to state
basis and species follow Baukal and Eleazer [[R1](#ref-r1)].

### 1.7 Pressure responses

A test can carry a pressure result from one or two transducers, recorded for the maps of
[Section 1.13](#113-response-maps). Pressure never enters the search.

Raw samples are calibrated, and the mean of the whole record is removed:

<table>
<tr>
<td>

```math
\begin{aligned}
p_i &= a\,r_i+b
\\ p'_i &= p_i-\bar p
\end{aligned}
```

</td>
<td>

Code: calibration [`pressure.py:402`](../flow_controller/domain/pressure.py#L402), mean removal [`pressure.py:403`](../flow_controller/domain/pressure.py#L403).

<!-- code: flow_controller/domain/pressure.py:402-403 -->
```python
pressure = samples * scale + offset
pressure -= pressure.mean()
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $r_i$ | raw sample $i$, $i=1\ldots N$ |
| $a$ | calibration scale, Pa per unit |
| $b$ | calibration offset, Pa |

Three responses are saved for each transducer:

```math
\begin{aligned}
p_{rms} &= \sqrt{\frac1N\sum_{i=1}^{N}\left(p'_i\right)^2}
\\ p_{peak} &= \max_i|p'_i|
\\ A_{dom} &= \sqrt{S_{k^{\ast}}},\qquad k^{\ast}=\arg\max_{f_{lo}\le f_k\le f_{hi}}S_k
\end{aligned}
```

<!-- code: flow_controller/domain/pressure.py:412,414-415 -->
```python
index = int(indices[np.argmax(spectrum[indices])])
peak = float(np.max(np.abs(pressure)))
rms = peak * float(np.sqrt(np.mean((pressure / peak) ** 2))) if peak else 0.0
```

| Symbol | Key in the record | What it is | Code |
| --- | --- | --- | --- |
| $p_{rms}$ | `rms_pa` | RMS of $p'$, computed as peak × RMS($p'$/peak) to avoid overflow | [`pressure.py:415`](../flow_controller/domain/pressure.py#L415) |
| $p_{peak}$ | `peak_abs_pa` | largest excursion from the mean, not peak-to-peak | [`pressure.py:414`](../flow_controller/domain/pressure.py#L414) |
| $A_{dom}$, $f_{k^{\ast}}$ | `dominant_amplitude_pa`, `dominant_frequency_hz` | strongest in-band spectrum bin, Pa RMS, and its frequency | [`pressure.py:412`](../flow_controller/domain/pressure.py#L412) |

$S_k$ is the Welch power spectrum in Pa<sup>2</sup> at frequency $f_k$. It averages the one-sided
periodograms of segments of $L$ samples overlapping by $L_o$. Each segment has its mean removed,
is multiplied by a periodic flattop window $w_n$ and is scaled by $(\sum_nw_n)^{-2}$
([`pressure.py:386`](../flow_controller/domain/pressure.py#L386)).
The band $[f_{lo},f_{hi}]$ limits only the bin search and does not filter $p_{rms}$ or $p_{peak}$.

The optional `rms_window_sd_pa` is the population standard deviation of $p_{rms}$ over
$\lfloor N/L\rfloor$ non-overlapping segments, zero with fewer than two
([`pressure.py:419`](../flow_controller/domain/pressure.py#L419)). It is
not a standard error.

| Name in code | Default | Meaning |
| --- | --- | --- |
| `segment_samples` | 4096 | Welch segment length $L$ ([`tdms_capture.py:68`](../flow_controller/domain/tdms_capture.py#L68)) |
| `overlap_samples` | 2048 | segment overlap $L_o$ ([`tdms_capture.py:69`](../flow_controller/domain/tdms_capture.py#L69)) |
| `band_low_hz`, `band_high_hz` | 0 Hz, Nyquist | band $[f_{lo},f_{hi}]$ |
| `min_recording_s` | 1 s | shortest accepted recording ([`tdms_capture.py:60`](../flow_controller/domain/tdms_capture.py#L60)) |

### 1.8 NO response time and window timing

The **NO response-time test** ([Section 2.4](#24-no-response-time-test)) steps the burner from
condition A to condition B and times the change in the streamed MEXA NO channel (ppm, not NOx).
It measures the whole path of flow transition, burner, sample line, analyser and acquisition
[[R2](#ref-r2), [R3](#ref-r3)], not the analyser alone. It sets the delay $d$ of later windows.

#### Step-response equations

**1. Window statistics.** For $n$ accepted samples at times $t_i$ (s) with NO $y_i$ (ppm), the
detector computes the mean, the sample standard deviation and the least-squares slope.

<table>
<tr>
<td>

```math
\begin{aligned}
\bar y &= \frac1n\sum_iy_i
\\ s &= \sqrt{\frac{1}{n-1}\sum_i(y_i-\bar y)^2}
\\ m &= \frac{\sum_i(t_i-\bar t)(y_i-\bar y)}{\sum_i(t_i-\bar t)^2}
\end{aligned}
```

</td>
<td>

Code: mean [`analyser_response.py:163`](../flow_controller/domain/analyser_response.py#L163), standard deviation [`analyser_response.py:164`](../flow_controller/domain/analyser_response.py#L164), slope [`analyser_response.py:167`](../flow_controller/domain/analyser_response.py#L167).

<!-- code: flow_controller/domain/analyser_response.py:163-164,167-169 -->
```python
mean = statistics.fmean(values)
sd = statistics.stdev(values) if len(values) >= 2 else 0.0
...
slope = (sum((time - time_mean) * (value - mean)
             for time, value in zip(times, values)) / denominator
         if denominator else 0.0)
```

</td>
</tr>
</table>

The slope $m$ is in ppm s<sup>−1</sup>. $T$ denotes the time span of a window.

**2. Baseline A is ready.** Baseline A holds the samples of the last 30 s. It is ready when all
three conditions hold:

```math
\begin{aligned}
n_A &\ge 6
\\ T_A &\ge 15\ \mathrm{s}
\\ |m_A|\,T_A &\le \max\bigl(1,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
\end{aligned}
```

Code: drift test [`analyser_response.py:333`](../flow_controller/domain/analyser_response.py#L333).

<!-- code: flow_controller/domain/analyser_response.py:333 -->
```python
stable = abs(metrics.slope_ppm_per_s) * metrics.span_s <= drift_band
```

**3. Departure and change time.** B is commanded at $t_{cmd}$. A sample departs when it lies
beyond $\bar y_A+D_A$ or below $\bar y_A-D_A$. The change time $t_c$ is the first of three
consecutive departing samples on the same side.

<table>
<tr>
<td>

```math
D_A=\max\bigl(2,\ 4s_A,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
```

</td>
<td>

Code: threshold [`analyser_response.py:231`](../flow_controller/domain/analyser_response.py#L231), change time [`analyser_response.py:356`](../flow_controller/domain/analyser_response.py#L356).

<!-- code: flow_controller/domain/analyser_response.py:229-234,356 -->
```python
return max(
    c.departure_abs_ppm,
    c.departure_sd_multiplier * self._baseline.sd_ppm,
    c.departure_rel * max(abs(self._baseline.mean_ppm),
                          c.relative_mean_floor_ppm),
)
...
self._change_at = self._departure_streak[0].timestamp_s
```

</td>
</tr>
</table>

**4. Final plateau B and crossing times.** Window B holds the samples of the last 20 s, with
$n_B\ge6$ and $T_B\ge20$ s. It is tested only after all B flows and set points have stayed within
the tolerance of [Section 1.5](#15-measured-operating-point) for 3 s.

```math
\begin{aligned}
\Delta &= \bar y_B-\bar y_A,\qquad |\Delta|\ge D_A
\\ |m_B|\,T_B &\le \max(1.5,\ 0.05|\Delta|)\ \mathrm{ppm}
\\ s_B &\le \max(1,\ 0.05|\Delta|)\ \mathrm{ppm}
\\ y_p &= \bar y_A+p\Delta,\qquad p\in\{0.1,0.5,0.9\}
\\ t_{10\text{-}90} &= t_{90}-t_{10}
\end{aligned}
```

Code: amplitude [`analyser_response.py:369`](../flow_controller/domain/analyser_response.py#L369), drift test [`analyser_response.py:382`](../flow_controller/domain/analyser_response.py#L382), SD test [`analyser_response.py:384`](../flow_controller/domain/analyser_response.py#L384), crossing level [`analyser_response.py:432`](../flow_controller/domain/analyser_response.py#L432), rise time [`analyser_response.py:400`](../flow_controller/domain/analyser_response.py#L400).

<!-- code: flow_controller/domain/analyser_response.py:369,382,384,400-401,432 -->
```python
amplitude = final.mean_ppm - self._baseline.mean_ppm
...
if abs(final.slope_ppm_per_s) * final.span_s > drift_band:
...
if final.sd_ppm > sd_band:
...
rise = (elapsed[2] - elapsed[0]
        if elapsed[0] is not None and elapsed[2] is not None else None)
...
target = self._baseline.mean_ppm + fraction * amplitude
```

- $\Delta$ is the signed amplitude. It must have the sign of the departure.
- The stability onset $t_s$ is the first sample of the accepted window B.
- $t_{10}$, $t_{50}$ and $t_{90}$ run from $t_{cmd}$ to the first of three consecutive samples at
  or past $y_{0.1}$, $y_{0.5}$ and $y_{0.9}$.

ISO 8178-1 uses the same points for a gas step at the probe [[R12](#ref-r12)]. This test steps
the burner, so it is not an ISO 8178-1 test.

**5. Recommended delay.** With $\lceil z\rceil_5$ meaning $z$ rounded up to a multiple of 5 s:

```math
d=\min\Bigl(3600,\ \max\bigl(5,\ \bigl\lceil1.25\max\bigl(\max(0,t_s-t_f),\ \delta t\bigr)\bigr\rceil_5\bigr)\Bigr)\ \mathrm{s}
```

Code: settled-flow time [`analyser_response_controller.py:319`](../flow_controller/core/analyser_response_controller.py#L319), sample interval [`analyser_response.py:395`](../flow_controller/domain/analyser_response.py#L395), delay [`analyser_response.py:130`](../flow_controller/domain/analyser_response.py#L130) to [`analyser_response.py:136`](../flow_controller/domain/analyser_response.py#L136).

<!-- code: flow_controller/core/analyser_response_controller.py:319; flow_controller/domain/analyser_response.py:130-139,395 -->
```python
# analyser_response_controller.py
self.flow_reached_at = self._flow_hold_started

# analyser_response.py
flow_to_stable = max(0.0, self.stable_window_start - value)
raw = self.criteria.recommendation_factor * max(
    flow_to_stable, self.sample_resolution_s
)
quantum = self.criteria.recommendation_quantum_s
rounded = math.ceil(raw / quantum) * quantum
recommended = min(
    self.criteria.recommendation_max_s,
    max(self.criteria.recommendation_min_s, rounded),
)
...
resolution = statistics.median(intervals) if intervals else 0.0
```

| Symbol | Meaning |
| --- | --- |
| $t_f$ | start of the 3 s settled-flow hold |
| $\delta t$ | median interval between accepted samples |

| Quantity | `ResponseCriteria` field | Value |
| --- | --- | --- |
| baseline window | `baseline_window_s` | 30 s |
| baseline minimum samples | `baseline_min_samples` | 6 |
| baseline minimum span | `baseline_min_span_s` | 15 s |
| baseline drift, absolute | `baseline_drift_abs_ppm` | 1 ppm |
| baseline drift, relative | `baseline_drift_rel` | 2 % |
| floor on $\lvert\bar y_A\rvert$ in relative terms | `relative_mean_floor_ppm` | 10 ppm |
| departure, absolute | `departure_abs_ppm` | 2 ppm |
| departure, multiple of $s_A$ | `departure_sd_multiplier` | 4 |
| departure, relative | `departure_rel` | 2 % |
| consecutive samples for departure and crossings | `departure_samples` | 3 |
| final window | `stable_window_s` | 20 s |
| final minimum samples | `stable_min_samples` | 6 |
| plateau drift, absolute and relative | `stable_drift_abs_ppm`, `stable_drift_rel_amplitude` | 1.5 ppm, 5 % |
| plateau SD, absolute and relative | `stable_sd_abs_ppm`, `stable_sd_rel_amplitude` | 1 ppm, 5 % |
| settled-flow hold | none (`FLOW_STABLE_HOLD_S`) | 3 s |
| largest sample gap | `max_gap_s` | 5 s |
| run timeout | `timeout_s` | 900 s |
| sample cap | `max_samples` | 4000 |
| delay margin | `recommendation_factor` | 1.25 |
| delay rounding | `recommendation_quantum_s` | 5 s |
| delay bounds | `recommendation_min_s`, `recommendation_max_s` | 5 s, 3600 s |

A run fails on a larger sample gap, after the timeout or at the sample cap. These thresholds are
local engineering choices.

#### Window timing

![Figure 2. Timing of the flow, pressure and NO intervals for the two ways of starting a window.](figures/window-timing.svg)

*Figure 2. Where the averaging intervals sit. d is the response delay of the selected response-time run and W is the campaign's measurement window.*

$d$ is the delay of the campaign's selected response run. It is zero with no selection and with
manual NO entry ([`optimisation.py:379`](../flow_controller/core/optimisation.py#L379)).
$W$ is `window_seconds`. Both are fixed before the test starts.

A start is accepted only when every flow is within tolerance. So $d$ counts from a settled-flow
moment, as $t_s-t_f$ did.

With the **Start window** button (Figure 2a), the delay $d$ runs from the button press while the
program checks flows and MEXA freshness. Flow and NO are then averaged together over the same
interval, which the operator ends after at least $W$.

Code: delay wait [`optimiser_controller.py:721`](../flow_controller/core/optimiser_controller.py#L721).

With the LabVIEW triggers (Figure 2b), the program runs these steps:

1. `log` arrives at $t_0$. Flow averaging and the pressure recording start. The NO window start
   is fixed at $t_0+d$.
   Code: [`optimiser_controller.py:447`](../flow_controller/core/optimiser_controller.py#L447).
2. `stop` arrives at $t_1$ and the pressure recording ends. LabVIEW sets $t_1-t_0$ (at least
   `min_recording_s`). The burner must hold the condition through a tail of at least
   $\max(d,\ t_0+d+W-t_1)$.
   Code: [`optimiser_controller.py:460`](../flow_controller/core/optimiser_controller.py#L460).
3. The window finishes at the first flow pass $t_e$ with $t_e\ge\max(t_1+d,\ t_0+d+W)$,
   $t_e-t_0\ge W$ and at least three MEXA samples in $[t_0+d,t_e]$ spanning $W$. $t_e$ is
   measured, because it depends on when samples arrive.
   Code: [`optimiser_controller.py:478`](../flow_controller/core/optimiser_controller.py#L478).
4. The flow average covers $[t_0,t_e]$, and the NO average (with O2) covers $[t_0+d,t_e]$.
   Code: [`optimiser_controller.py:781`](../flow_controller/core/optimiser_controller.py#L781).
5. The pressure (TDMS) file is matched to $[t_0,t_1]$ within 2 s.
   Code: [`tdms_capture.py:254`](../flow_controller/domain/tdms_capture.py#L254).

For example, a 2 s recording with $d=10$ s and $W=30$ s gives $t_e\ge t_0+40$ s, 38 s after
`stop`. A capture longer than one hour is discarded
([`optimiser_controller.py:758`](../flow_controller/core/optimiser_controller.py#L758)).

### 1.9 Initial space-filling design

Until $n_{init}$ tests are complete, the program has too few results to fit a model. It spreads the
first tests over the search box instead, picking each one from a pool of candidate points. The
branch that applies this rule is [`bayesian.py:350`](../flow_controller/domain/bayesian.py#L350).

Every candidate is held in normalised coordinates and converted to physical units when needed:

<table>
<tr>
<td>

```math
x_j=l_j+u_j\,(h_j-l_j)
```

</td>
<td>

Code: bound arrays [`bayesian.py:305`](../flow_controller/domain/bayesian.py#L305), conversion [`bayesian.py:322`](../flow_controller/domain/bayesian.py#L322).

<!-- code: flow_controller/domain/bayesian.py:305,322 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
point = lower + candidate * span
```

</td>
</tr>
</table>

- $u_j\in[0,1]$: normalised coordinate of variable $j$.
- $l_j$, $h_j$: lower and upper bound of variable $j$ ([Section 1.2](#12-search-variables-and-limits)).

The pool starts as a scrambled Sobol sequence, a set of points spread evenly over the box
[[R4](#ref-r4)], [[R5](#ref-r5)]. Once any test is complete, 128 local points are added around the
completed test with the lowest corrected NO.

```math
\begin{aligned}
N_S &= 2^{\lceil\log_2 n_{pool}\rceil}
\\ u_k^{loc} &= \mathrm{clip}_{[0,1]}\left(u_{best}+0.08\,\xi_k\right),\qquad k=1,\ldots,128
\end{aligned}
```

- $N_S$: number of Sobol points; $n_{pool}$: configured pool size.
- $u_{best}$: normalised requested point of the completed test with the lowest corrected NO.
- $\xi_k\sim\mathcal N(0,I_d)$: a standard normal vector in $d$ dimensions.

Code: Sobol pool [`bayesian.py:306`](../flow_controller/domain/bayesian.py#L306) to [`bayesian.py:307`](../flow_controller/domain/bayesian.py#L307), best test [`bayesian.py:311`](../flow_controller/domain/bayesian.py#L311), local points [`bayesian.py:314`](../flow_controller/domain/bayesian.py#L314).

<!-- code: flow_controller/domain/bayesian.py:306-307,311,313-314 -->
```python
pool = qmc.Sobol(dimensions, scramble=True, seed=seed).random_base2(
    int(math.ceil(math.log2(pool_size))))
...
best = min(completed, key=lambda t: t["result"]["corrected_no"])
...
pool = np.vstack((pool, np.clip(
    centre + rng.normal(0, .08, (128, dimensions)), 0, 1)))
```

The seed is $1729+n_t$, where $n_t$ is the number of trials, so each suggestion draws a new pool
([`optimiser_controller.py:35`](../flow_controller/core/optimiser_controller.py#L35)).

A candidate is then dropped if it repeats a tried point or if any of its flow targets would exceed
the ceiling of the controller that delivers it. Tried points include invalid tests, so an invalid
location is not offered again, but an invalid test never enters the model.

```math
\begin{aligned}
\min_{v\in T}\lVert u-v\rVert_2 &> 10^{-4}
\\ Q_r\big(x(u)\big) &\le Q_r^{max}\quad\text{for every role } r \text{ with a ceiling}
\end{aligned}
```

- $T$: normalised requested points of all trials, of any status.
- $Q_r$: flow target of role $r$ ([Section 1.3](#13-flow-targets)); $Q_r^{max}$: its ceiling.
- $\mathcal F$: the candidates that pass both tests, called the feasible pool.

Code: tried points [`bayesian.py:316`](../flow_controller/domain/bayesian.py#L316), repeat filter [`bayesian.py:319`](../flow_controller/domain/bayesian.py#L319), ceiling filter [`bayesian.py:324`](../flow_controller/domain/bayesian.py#L324).

<!-- code: flow_controller/domain/bayesian.py:316,319,324 -->
```python
tried = np.array([(np.asarray(t["point"]) - lower) / span for t in trials])
...
pool = pool[distance > 1e-4]
...
if all(targets.get(role, 0) <= ceiling for role, ceiling in (limits or {}).items()):
```

The first point of a campaign is the feasible candidate nearest the centre of the box. Every later
initial point is the candidate farthest from its nearest tried point, the maximin rule. Figure 3
shows the picks in order.

```math
\begin{aligned}
u^{\ast} &= \arg\min_{u\in\mathcal F}\left\lVert u-\tfrac12\mathbf 1\right\rVert_2 && (T=\varnothing)
\\ u^{\ast} &= \arg\max_{u\in\mathcal F}\,\min_{v\in T}\lVert u-v\rVert_2 && (T\ne\varnothing)
\end{aligned}
```

Code: centre rule [`bayesian.py:355`](../flow_controller/domain/bayesian.py#L355), maximin distances [`bayesian.py:352`](../flow_controller/domain/bayesian.py#L352), largest distance [`bayesian.py:353`](../flow_controller/domain/bayesian.py#L353).

<!-- code: flow_controller/domain/bayesian.py:351-355 -->
```python
if len(tried):
    scores = np.linalg.norm(pool[:, None, :] - tried[None, :, :], axis=2).min(axis=1)
    index = int(np.argmax(scores))
else:
    index = int(np.argmin(np.linalg.norm(pool - .5, axis=1)))
```

![Figure 3. Sobol candidate pool and the first six initial tests.](figures/initial-design.svg)

*Figure 3. The initial design in two variables. The first test is the candidate nearest the centre. Each later test is the candidate farthest from every test so far.*

| Name in code | Value ($d$ searched variables) | Meaning |
| --- | --- | --- |
| `initial_points` | default $d+1$, allowed $d+1$ to 100 | $n_{init}$ ([`bayesian.py:107`](../flow_controller/domain/bayesian.py#L107)) |
| `candidate_pool_size` | default $\max(1024,256d)$, allowed 64 to 65 536 | $n_{pool}$ ([`bayesian.py:116`](../flow_controller/domain/bayesian.py#L116)) |

### 1.10 Gaussian-process model

The Gaussian-process (GP) model predicts corrected NO at untested conditions, together with the
uncertainty of that prediction. The search and the maps both build it in
[`bayesian.py:244`](../flow_controller/domain/bayesian.py#L244). The conditioning equations are those
of Williams and Rasmussen [[R10](#ref-r10)].

The inputs are the measured operating points of the completed tests
([Section 1.5](#15-measured-operating-point)), normalised by the bounds. The response is corrected NO
([Section 1.6](#16-corrected-no)), centred on its mean and divided by its spread.

<table>
<tr>
<td>

```math
\begin{aligned}
u_{ij} &= \frac{x_{ij}-l_j}{h_j-l_j}
\\ \tilde y_i &= \frac{y_i-\bar y}{s_y}
\\ s_y &= \max\big(\mathrm{std}(y),\,1\ \mathrm{ppm}\big)
\end{aligned}
```

</td>
<td>

Code: inputs [`bayesian.py:359`](../flow_controller/domain/bayesian.py#L359), centre [`bayesian.py:255`](../flow_controller/domain/bayesian.py#L255), scaled response [`bayesian.py:262`](../flow_controller/domain/bayesian.py#L262), scale [`bayesian.py:361`](../flow_controller/domain/bayesian.py#L361).

<!-- code: flow_controller/domain/bayesian.py:255,262,359,361 -->
```python
centre = float(response.mean())
...
gp.fit(x, (response - centre) / scale)
...
x = (np.array(observed) - lower) / span
...
scale = max(float(y.std()), 1.0)
```

</td>
</tr>
</table>

- $x_{ij}$: measured value of variable $j$ in completed test $i$.
- $y_i$: corrected NO of completed test $i$, in ppm; $\bar y$: its mean.
- $\mathrm{std}$: population standard deviation over the completed tests.

The kernel sets how strongly the model links the NO at two conditions. It is a constant times a
Matérn-5/2 correlation, which falls with scaled distance, plus white noise.

```math
\begin{aligned}
k(u,u') &= C\,m(r)+\sigma_w^2\,\delta_{uu'}
\\ m(r) &= \left(1+\sqrt5\,r+\tfrac53r^2\right)e^{-\sqrt5\,r}
\\ r^2 &= \sum_{j=1}^{d}\frac{(u_j-u'_j)^2}{\ell_j^2}
\end{aligned}
```

- $C$: signal variance.
- $\ell_j$: length scale of variable $j$, one per variable.
- $\sigma_w^2$: white-noise variance; $\delta_{uu'}$: 1 for the same test and 0 otherwise.

Code: kernel [`bayesian.py:256`](../flow_controller/domain/bayesian.py#L256) to [`bayesian.py:257`](../flow_controller/domain/bayesian.py#L257).

<!-- code: flow_controller/domain/bayesian.py:256-257 -->
```python
kernel = ConstantKernel(1.0, (1e-3, 1e3)) * Matern(
    [.3] * x.shape[1], LENGTH_SCALE_BOUNDS, nu=2.5) + WhiteKernel(.01, (1e-6, 1.0))
```

![Figure 4. Matérn-5/2 correlation against distance for three length scales.](figures/matern-length-scale.svg)

*Figure 4. A short length scale means NO at nearby points is only weakly related, so the model's uncertainty grows quickly away from a test.*

This is the Matérn family [[R11](#ref-r11)] at smoothness 5/2, in the per-variable form that Snoek
et al. use for Bayesian optimisation [[R8](#ref-r8)]. Figure 4 plots $m(r)$. A short $\ell_j$ lets
the response change quickly along variable $j$.

Each test's supplied standard error adds a known noise variance. The white-noise term absorbs the
scatter that these known variances do not explain.

<table>
<tr>
<td>

```math
\alpha_i=\left(\frac{s_i}{s_y}\right)^2+10^{-8}
```

</td>
<td>

Code: standard errors [`bayesian.py:362`](../flow_controller/domain/bayesian.py#L362), known variance [`bayesian.py:258`](../flow_controller/domain/bayesian.py#L258).

<!-- code: flow_controller/domain/bayesian.py:258-259,362 -->
```python
gp = GaussianProcessRegressor(kernel=kernel, alpha=(sem / scale) ** 2 + 1e-8,
                             n_restarts_optimizer=1, random_state=seed)
...
errors = np.array([t["result"].get("corrected_sem") or 0 for t in completed])
```

</td>
</tr>
</table>

- $s_i$: standard error of $y_i$ in ppm, 0 when absent.

$C$, $\ell_j$ and $\sigma_w^2$ are point estimates that maximise the log marginal likelihood within
their bounds, from the starting values and one random restart
([`bayesian.py:259`](../flow_controller/domain/bayesian.py#L259)).

The **latent** posterior describes the noise-free response. The noise terms enter only through
$\Sigma$, the covariance of the noisy data.

```math
\begin{aligned}
\Sigma &= K+\sigma_w^2 I+\mathrm{diag}(\alpha)
\\ \mu(u) &= k(u)^{\mathsf T}\Sigma^{-1}\tilde y
\\ \sigma^2(u) &= \max\left(C-k(u)^{\mathsf T}\Sigma^{-1}k(u),\;0\right)
\end{aligned}
```

- $K$: matrix of $C m(r)$ between each pair of completed tests.
- $k(u)$: vector of $C m(r)$ between $u$ and each completed test.
- $\mu(u)$, $\sigma(u)$: latent mean and SD in standardised units; in ppm, $\bar y+s_y\mu(u)$ and $s_y\sigma(u)$.

Code: signal part [`bayesian.py:232`](../flow_controller/domain/bayesian.py#L232), Cholesky solve [`bayesian.py:235`](../flow_controller/domain/bayesian.py#L235), mean [`bayesian.py:236`](../flow_controller/domain/bayesian.py#L236), variance [`bayesian.py:240`](../flow_controller/domain/bayesian.py#L240), wrapper [`bayesian.py:266`](../flow_controller/domain/bayesian.py#L266).

<!-- code: flow_controller/domain/bayesian.py:232,235-236,240 -->
```python
kernel = gp.kernel_.k1
...
v = solve_triangular(gp.L_, cross.T, lower=True, check_finite=False)
mean = cross @ gp.alpha_
...
variance = np.maximum(kernel.diag(candidates) - np.sum(v[:, n:] ** 2, axis=0), 0)
```

The prior mean is zero in standardised units, so far from every test $\mu(u)$ returns to $\bar y$.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `ConstantKernel(1.0, (1e-3, 1e3))` | start 1, bounds $10^{-3}$ to $10^{3}$ | signal variance $C$ |
| `Matern([.3] * d, LENGTH_SCALE_BOUNDS, nu=2.5)` | start 0.3, bounds 0.03 to 3.0 | length scales $\ell_j$ ([`bayesian.py:42`](../flow_controller/domain/bayesian.py#L42)) |
| `WhiteKernel(.01, (1e-6, 1.0))` | start 0.01, bounds $10^{-6}$ to 1 | white-noise variance $\sigma_w^2$ |
| `alpha` | $+10^{-8}$ | numerical floor on each $\alpha_i$ |
| `max(..., 1.0)` | 1 ppm | floor on $s_y$ |
| `n_restarts_optimizer` | 1 | extra random starts of the hyperparameter fit |

### 1.11 Noisy expected improvement

After the initial design, the next test is the feasible candidate with the largest **noisy expected
improvement** (NEI) of corrected NO. Lower NO is better. The equations are in the standardised units
of [Section 1.10](#110-gaussian-process-model).

*(a) Expected improvement with a known best value.* Suppose the lowest NO so far, $b$, were known
exactly. The expected improvement of a candidate is the average amount by which its NO would fall
below $b$, counting zero when it would not.

```math
\begin{aligned}
\mathrm{EI} &= (b-\mu)\,\Phi(z)+\sigma\,\varphi(z)
\\ z &= \frac{b-\mu}{\sigma}
\end{aligned}
```

- $\mu$, $\sigma$: the model's mean and SD for the candidate's noise-free NO.
- $\Phi$, $\varphi$: standard normal distribution and density functions.

Code: closed form [`bayesian.py:285`](../flow_controller/domain/bayesian.py#L285) (evaluated with the values of step (d)).

<!-- code: flow_controller/domain/bayesian.py:285 -->
```python
ei = improvement * ndtr(z) + sigma[None, :] * np.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)
```

This is the minimisation form of the expected improvement of Jones et al. [[R7](#ref-r7)]. The first
term rewards a low predicted mean and the second rewards uncertainty. Figure 5 shows the model and
the expected improvement for one variable.

![Figure 5. A one-variable example of the model and the expected-improvement score.](figures/gp-and-ei.svg)

*Figure 5. A one-variable example computed by the application's own functions. The score is high where the mean is low or the uncertainty is wide, and falls to zero at points already tested.*

*(b) The best value is uncertain.* Every measurement contains noise, so the lowest reading may be
low partly by chance. Using it as $b$ would send the search back to a lucky point, so the program
treats the true NO at the tested conditions as uncertain.

<table>
<tr>
<td>

```math
f_B\sim\mathcal N\left(\mu_B,\,K_{BB}\right)
```

</td>
<td>

Code: tested conditions [`bayesian.py:363`](../flow_controller/domain/bayesian.py#L363), posterior blocks [`bayesian.py:276`](../flow_controller/domain/bayesian.py#L276).

<!-- code: flow_controller/domain/bayesian.py:276,363 -->
```python
mu_b, mu_c, cov_b, cov_bc, var_c = _latent_posterior(gp, baseline, candidates)
...
tested = np.unique(x, axis=0)
```

</td>
</tr>
</table>

- $B$: the distinct tested conditions; $f_B$: the noise-free NO at them.
- $\mu_B$, $K_{BB}$: their latent posterior mean vector and covariance matrix.

*(c) Fantasies.* The program draws $M=128$ plausible sets of true values at the tested conditions,
called **fantasies**. Each fantasy has its own best value.

```math
\begin{aligned}
\epsilon &= \max\left(10^{-10},\;10^{-8}\max_i(K_{BB})_{ii}\right)
\\ LL^{\mathsf T} &= K_{BB}+\epsilon I
\\ f_B^{(m)} &= \mu_B+L\,\xi^{(m)},\qquad \xi^{(m)}\sim\mathcal N(0,I)
\end{aligned}
```

- $L$: Cholesky factor; $\epsilon$: jitter that keeps the factorisation stable.
- $m=1,\ldots,M$ indexes the fantasies.

Code: jitter [`bayesian.py:277`](../flow_controller/domain/bayesian.py#L277), Cholesky factor [`bayesian.py:278`](../flow_controller/domain/bayesian.py#L278), draws [`bayesian.py:279`](../flow_controller/domain/bayesian.py#L279).

<!-- code: flow_controller/domain/bayesian.py:277-279 -->
```python
jitter = max(1e-10, float(np.max(np.diag(cov_b))) * 1e-8)
chol = np.linalg.cholesky(cov_b + np.eye(len(baseline)) * jitter)
fantasies = mu_b[:, None] + chol @ rng.standard_normal((len(baseline), draws))
```

*(d) The candidate given a fantasy.* If a fantasy were true, the prediction at each candidate would
shift towards it and become slightly less uncertain. Expected improvement is then computed against
that fantasy's best value.

```math
\begin{aligned}
W &= \left(K_{BB}+\epsilon I\right)^{-1}K_{Bc}
\\ \mu_c^{(m)} &= \mu_c+\left(f_B^{(m)}-\mu_B\right)^{\mathsf T}W
\\ \sigma_c^2 &= \max\left(\sigma^2(c)-K_{cB}W,\;10^{-12}\right)
\\ \Delta^{(m)} &= \min_i f_{B,i}^{(m)}-\mu_c^{(m)}
\\ z^{(m)} &= \Delta^{(m)}/\sigma_c
\\ \mathrm{EI}^{(m)}(c) &= \Delta^{(m)}\,\Phi\big(z^{(m)}\big)+\sigma_c\,\varphi\big(z^{(m)}\big)
\end{aligned}
```

- $c$: a candidate in the feasible pool $\mathcal F$; $\mu_c$, $\sigma^2(c)$: its latent mean and variance.
- $K_{Bc}=K_{cB}^{\mathsf T}$: latent posterior covariance between $B$ and $c$.
- $\min_i f_{B,i}^{(m)}$: the best value $b^{(m)}$ of fantasy $m$.

Code: weights [`bayesian.py:280`](../flow_controller/domain/bayesian.py#L280), conditional mean [`bayesian.py:281`](../flow_controller/domain/bayesian.py#L281), conditional SD [`bayesian.py:282`](../flow_controller/domain/bayesian.py#L282), improvement [`bayesian.py:283`](../flow_controller/domain/bayesian.py#L283), standardised gain [`bayesian.py:284`](../flow_controller/domain/bayesian.py#L284); $\mathrm{EI}^{(m)}$ is the line given in step (a).

<!-- code: flow_controller/domain/bayesian.py:280-284 -->
```python
weights = cho_solve((chol, True), cov_bc, check_finite=False)
means = mu_c[None, :] + (fantasies - mu_b[:, None]).T @ weights
sigma = np.sqrt(np.maximum(var_c - np.sum(cov_bc * weights, axis=0), 1e-12))
improvement = fantasies.min(axis=0)[:, None] - means
z = improvement / sigma[None, :]
```

*(e) Score and choice.* The score of a candidate is its expected improvement averaged over all
fantasies. The next test is the candidate with the highest score.

<table>
<tr>
<td>

```math
\begin{aligned}
\mathrm{NEI}(c) &= \max\left(\frac1M\sum_{m=1}^{M}\mathrm{EI}^{(m)}(c),\;0\right)
\\ u_{next} &= \arg\max_{c\in\mathcal F}\mathrm{NEI}(c)
\end{aligned}
```

</td>
<td>

Code: average over fantasies [`bayesian.py:286`](../flow_controller/domain/bayesian.py#L286), choice [`bayesian.py:370`](../flow_controller/domain/bayesian.py#L370).

<!-- code: flow_controller/domain/bayesian.py:286,370 -->
```python
return np.maximum(ei.mean(axis=0), 0), mu_c, np.sqrt(var_c)
...
index = int(np.argmax(acquisition))
```

</td>
</tr>
</table>

The suggestion stores three values for the chosen candidate, in ppm:

| Key | Value | Code |
| --- | --- | --- |
| `expected_improvement` | $s_y \mathrm{NEI}(u_{next})$ | [`bayesian.py:396`](../flow_controller/domain/bayesian.py#L396) |
| `predicted_no` | $\bar y+s_y\mu_c$ | [`bayesian.py:394`](../flow_controller/domain/bayesian.py#L394) |
| `latent_sd` | $s_y\sigma(c)$, the unconditional SD, not $\sigma_c$ | [`bayesian.py:395`](../flow_controller/domain/bayesian.py#L395) |

This is the noisy EI of Letham et al. [[R9](#ref-r9)] with ordinary rather than quasi-Monte Carlo
draws, no outcome constraints and a finite candidate pool. There is no exploration parameter.
Exploration still happens because the $\sigma_c\varphi$ term rewards uncertain candidates and the
spread of $b^{(m)}$ credits candidates that could beat an uncertain best value.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `MONTE_CARLO_DRAWS` | 128 | fantasies $M$ ([`bayesian.py:48`](../flow_controller/domain/bayesian.py#L48)) |
| `jitter` | $\max(10^{-10},10^{-8}\max_i(K_{BB})_{ii})$ | added to the diagonal of $K_{BB}$ |
| variance floor | $10^{-12}$ | lower limit on $\sigma_c^2$ |

### 1.12 Convergence checks and campaign plan

The convergence readout judges whether more tests are likely to lower corrected NO. It is a
stopping guide and never stops the campaign. The plan sets how many tests the campaign will run.

#### Diagnostics stored with each suggestion

Each model suggestion stores the values below, with NO values in ppm. They are computed after the
NEI scores with no further random draws, so they never change the suggested point. $B$, $\mu$,
$\sigma$ and $\mathcal F$ are as in [Section 1.11](#111-noisy-expected-improvement).

| Key | Equation | Code |
| --- | --- | --- |
| `best_model_point` | $x_b=l+u_b\odot(h-l)$, with $u_b=\arg\min_{u\in B}\mu(u)$ | [`bayesian.py:371`](../flow_controller/domain/bayesian.py#L371) |
| `best_model_no` | $\hat y_b=\bar y+s_y \mu(u_b)$ | [`bayesian.py:376`](../flow_controller/domain/bayesian.py#L376) |
| `lowest_lcb_elsewhere` | $L=\min\left[\bar y+s_y\big(\mu(u)-\kappa \sigma(u)\big)\right]$ over $u\in\mathcal F$ with $\max_j\lvert u_j-u_{b,j}\rvert>\rho$; null if there is none | [`bayesian.py:373`](../flow_controller/domain/bayesian.py#L373), [`bayesian.py:374`](../flow_controller/domain/bayesian.py#L374) |
| `noise_sd_ppm` | $\hat\sigma_{fit}=s_y \sigma_w$ | [`bayesian.py:381`](../flow_controller/domain/bayesian.py#L381) |
| `matern_length_scales` | $\ell_1,\ldots,\ell_d$ | [`bayesian.py:385`](../flow_controller/domain/bayesian.py#L385) |

The best point is always a tested condition. The lower-bound multiplier is $\kappa=2$ and the
exclusion radius is $\rho=0.15$ in normalised units.

Code: multiplier [`bayesian.py:45`](../flow_controller/domain/bayesian.py#L45), radius [`bayesian.py:46`](../flow_controller/domain/bayesian.py#L46).

#### Noise estimate and threshold

Repeated tests give a direct measure of the noise. Without enough repeats, the model's fitted noise
is used instead. The threshold is the larger of that noise and the smallest improvement that
matters, because a gain smaller than the noise could not be confirmed by another test.

```math
\begin{aligned}
\hat\sigma_{rep} &= \sqrt{\frac{1}{\nu}\sum_r\sum_{i=1}^{n_r}\left(y_{r,i}-\bar y_r\right)^2}
\\ \nu &= \sum_r(n_r-1)
\\ \hat\sigma &= \begin{cases}\hat\sigma_{rep}, & \nu\ge2\\ \hat\sigma_{fit}\ \text{of the latest considered suggestion}, & \text{otherwise}\end{cases}
\\ T &= \max\left(\Delta_{min},\,\hat\sigma\right)
\end{aligned}
```

- $r$: a replicate group, an original completed test with its completed repeats. A repeat of a
  repeat joins the original's group.
- $n_r$, $y_{r,i}$, $\bar y_r$: number of values, corrected NO values and mean of group $r$.
- $\hat\sigma=0$ when neither estimate exists; $\Delta_{min}$ is set in the plan (below).

Code: pooled SD [`convergence.py:123`](../flow_controller/domain/convergence.py#L123), replicate rule [`convergence.py:192`](../flow_controller/domain/convergence.py#L192), fitted fallback [`convergence.py:195`](../flow_controller/domain/convergence.py#L195), threshold [`convergence.py:197`](../flow_controller/domain/convergence.py#L197).

<!-- code: flow_controller/domain/convergence.py:118-123,191-197 -->
```python
for values in groups.values():
    if len(values) >= 2:
        mean = sum(values) / len(values)
        squares += sum((value - mean) ** 2 for value in values)
        dof += len(values) - 1
return (math.sqrt(squares / dof) if dof else None), dof
...
noise, dof = replicate_noise(trials)
if noise is not None and dof >= 2:
    source = "replicates"
else:
    noise = _gain(latest["trial"].get("noise_sd_ppm"))
    source = "model fit" if noise is not None else None
threshold = max(min_improvement, noise or 0.0)
```

#### Checks and states

The checks use the **considered suggestions**: trials of any status that carry
`expected_improvement`, `best_model_no`, `best_model_point` and `lowest_lcb_elsewhere`, all finite,
with a non-negative expected improvement and $L$ finite or null
([`convergence.py:168`](../flow_controller/domain/convergence.py#L168)).

The last $m$ considered suggestions are indexed $i=1,\ldots,m$, with $i=m$ the latest. Figure 6
shows the checks and states.

```mermaid
flowchart TD
    start["Completed tests"] --> design{"Fewer than the<br/>initial points?"}
    design -- yes --> s1(["Initial design in progress"])
    design -- no --> enough{"Fewer than m model suggestions<br/>with stored diagnostics?"}
    enough -- yes --> s2(["Not yet assessable"])
    enough -- no --> checks{"All four checks pass<br/>over the last m suggestions?"}
    checks -- no --> s3(["Not converged"])
    checks -- yes --> s4(["Converged"])
```

*Figure 6. The four states of the convergence readout. m is the number of consecutive suggestions
set in the plan (default 3).*

| Check | Passes when | Constant | Code |
| --- | --- | --- | --- |
| 1. Small expected improvement | $\mathrm{EI}_i\le T$ for every $i$ | $\Delta_{min}=1$ ppm by default ([`convergence.py:27`](../flow_controller/domain/convergence.py#L27)) | [`convergence.py:208`](../flow_controller/domain/convergence.py#L208) |
| 2. No better region elsewhere | $L_i\ge\hat y_{b,i}-T$, or $L_i$ null, for every $i$ | $\kappa=2$, $\rho=0.15$ | [`convergence.py:215`](../flow_controller/domain/convergence.py#L215) |
| 3. Stable best point | $D=\max_i\max_j\lvert x_{b,i,j}-x_{b,m,j}\rvert/(h_j-l_j)\le0.05$ | 0.05 ([`convergence.py:34`](../flow_controller/domain/convergence.py#L34)) | [`convergence.py:230`](../flow_controller/domain/convergence.py#L230), [`convergence.py:234`](../flow_controller/domain/convergence.py#L234) |
| 4. Enough tests | $n_a\ge n_{min}$ | $n_{min}=\max(5d,n_{init})$ by default ([`convergence.py:32`](../flow_controller/domain/convergence.py#L32)) | [`convergence.py:240`](../flow_controller/domain/convergence.py#L240) |

- Check 1 uses the stored `expected_improvement`, $\mathrm{EI}_i=s_y \mathrm{NEI}$, of suggestion $i$.
- Check 2 fails when the model allows a region away from its best point to beat the best estimate by more than $T$.
- Check 3 asks that the model's best point has stopped moving, by at most 5 % of any variable's range.
- Check 4 counts all completed tests $n_a$, imported ones included.

A value exactly at its threshold passes. The readout is in one of four states:

| State | When | Code |
| --- | --- | --- |
| `initial_design` | $n_a<n_{init}$ | [`convergence.py:153`](../flow_controller/domain/convergence.py#L153) |
| `insufficient` | fewer than $m$ considered suggestions | [`convergence.py:182`](../flow_controller/domain/convergence.py#L182) |
| `converged` | all four checks pass | [`convergence.py:243`](../flow_controller/domain/convergence.py#L243) |
| `not_converged` | any check fails | same line |

#### Warnings

Warnings come from the latest considered suggestion and never change the state.

| Condition | Constant | Code |
| --- | --- | --- |
| Best point within $0.02(h_j-l_j)$ of a bound of any variable | `BOUND_TOLERANCE = 0.02` | [`convergence.py:256`](../flow_controller/domain/convergence.py#L256), [`convergence.py:259`](../flow_controller/domain/convergence.py#L259) |
| $\ell_j\ge0.999\times3.0$: variable treated as having almost no effect | upper length-scale bound | [`convergence.py:266`](../flow_controller/domain/convergence.py#L266) |
| Noise not taken from replicates ($\nu<2$) | $\nu\ge2$ needed | [`convergence.py:269`](../flow_controller/domain/convergence.py#L269) |
| Converged: repeat the best test 2 to 3 times and test away from it | none | [`convergence.py:271`](../flow_controller/domain/convergence.py#L271) |

#### Campaign plan

The plan and the readout settings are fixed when the campaign is created and checked by
[`optimisation.py:68`](../flow_controller/core/optimisation.py#L68).

| Key | Symbol | Default | Allowed |
| --- | --- | --- | --- |
| `planned_tests` | $N$ | $10d$ in the dialog ([`qt_optimiser.py:487`](../flow_controller/ui/qt_optimiser.py#L487)); null (open-ended) in `default_plan` | null, or $n_{init}$ to 500 and at least $n_{min}$ |
| `min_tests` | $n_{min}$ | $\max(5d,n_{init})$ ([`convergence.py:42`](../flow_controller/domain/convergence.py#L42)) | $n_{init}$ to 500 |
| `min_improvement_ppm` | $\Delta_{min}$ | 1 ppm | above 0, at most 5000 ppm |
| `consecutive` | $m$ | 3 ([`convergence.py:28`](../flow_controller/domain/convergence.py#L28)) | 1 to 20 |

Tests imported from earlier campaigns ([Section 2.6](#26-importing-earlier-tests)) do not count
towards the plan, so $N$ planned tests means $N$ new tests on the rig. When the plan is reached, a
new suggestion is refused until the plan is extended. Repeats and invalidation still work.

```math
\begin{aligned}
\text{plan reached} &\iff N\ne\text{null}\ \text{and}\ n_c\ge N
\\ N' &= \max(N,\,n_c)+k
\\ N' &\le 500
\end{aligned}
```

- $n_c$: completed tests run by this campaign, imported tests excluded.
- $k\ge1$: tests added by **Extend plan**; $N=0$ for an open-ended plan.

Code: own completed tests [`optimisation.py:260`](../flow_controller/core/optimisation.py#L260), plan reached [`optimisation.py:270`](../flow_controller/core/optimisation.py#L270), refusal [`optimiser_controller.py:220`](../flow_controller/core/optimiser_controller.py#L220), extension base [`optimisation.py:284`](../flow_controller/core/optimisation.py#L284), new total [`optimisation.py:285`](../flow_controller/core/optimisation.py#L285), limit [`optimisation.py:286`](../flow_controller/core/optimisation.py#L286).

<!-- code: flow_controller/core/optimisation.py:260-261,270,284-288; flow_controller/core/optimiser_controller.py:220-223 -->
```python
# optimisation.py
return sum(trial["status"] == "completed" and not trial.get("imported_from")
           for trial in self.trials)
...
return planned is not None and self.completed_count >= planned
...
base = max(plan["planned_tests"] or 0, completed)
new = base + additional
if new > MAX_TRIALS:
    raise ValueError(f"The plan cannot exceed the {MAX_TRIALS}-test limit of one campaign "
                     f"({completed} tests completed). Start a new campaign.")

# optimiser_controller.py
if experiment.plan_reached:
    headline = experiment.convergence()["headline"]
    raise ValueError(f"The planned {experiment.planned_tests} tests are complete "
                     f"({headline.lower()}). Extend the plan to continue.")
```

$N'$ is then validated like a new plan and stored with the readout state at that moment.

### 1.13 Response maps

The maps are fitted after the fact, for display only. `suggest` never calls them, so no map changes
which test is proposed. Each map is a GP of [Section 1.10](#110-gaussian-process-model), fitted with
seed 0 and drawn from its latent mean and SD.

Code: fit [`response_maps.py:106`](../flow_controller/domain/response_maps.py#L106), prediction [`response_maps.py:107`](../flow_controller/domain/response_maps.py#L107).

| Map | Tests used | Scale and noise | Code |
| --- | --- | --- | --- |
| NO | every completed test, imported ones included; at least $n_{init}$ needed | $s_y$ and standard errors as in Section 1.10 | [`response_maps.py:71`](../flow_controller/domain/response_maps.py#L71), [`response_maps.py:88`](../flow_controller/domain/response_maps.py#L88) |
| Pressure | completed tests with a pressure result ([Section 1.7](#17-pressure-responses)); drawn only with at least $n_{init}$ of them | $s_P$ below; no standard error, so all noise is fitted | [`response_maps.py:90`](../flow_controller/domain/response_maps.py#L90), [`response_maps.py:99`](../flow_controller/domain/response_maps.py#L99) |

<table>
<tr>
<td>

```math
s_P=\begin{cases}\mathrm{std}(P), & \mathrm{std}(P)>0
\\ \max\left(\lvert\bar P\rvert,\,1\ \mathrm{Pa}\right), & \mathrm{std}(P)=0\end{cases}
```

</td>
<td>

Code: pressure scale [`response_maps.py:98`](../flow_controller/domain/response_maps.py#L98).

<!-- code: flow_controller/domain/response_maps.py:98 -->
```python
scale = float(column.std()) or max(abs(float(column.mean())), 1.0)
```

</td>
</tr>
</table>

- $P$: the chosen pressure response, in Pa, over the tests used; $\bar P$: its mean.

With no floor on a positive spread, rescaling the same pressure data does not change the map. One
transducer gives one pressure model. Two give three: one per transducer and one for the larger
reading at each test.

<table>
<tr>
<td>

```math
P_{max,i}=\max\left(P_{1,i},\,P_{2,i}\right)
```

</td>
<td>

Code: larger of two [`response_maps.py:94`](../flow_controller/domain/response_maps.py#L94).

<!-- code: flow_controller/domain/response_maps.py:92-94 -->
```python
columns = ([("pressure", pressure)] if pressure.ndim == 1 else
           [("pressure_1", pressure[:, 0]), ("pressure_2", pressure[:, 1]),
            ("pressure_larger", pressure.max(axis=1))])
```

</td>
</tr>
</table>

The larger-of-two map is a fit to $P_{max,i}$, so it need not equal the larger of the two transducer
maps. A campaign that mixes one- and two-transducer summaries is rejected
([`response_maps.py:30`](../flow_controller/domain/response_maps.py#L30)).
The tab is described in [Section 2.5](#25-maps-tab).

### 1.14 Limits of the method

- No finite set of tests proves a global minimum. A **Converged** readout says only that the model
  sees no better region.
- The model's uncertainty is only as good as its fitted length scales. A length scale at its upper
  bound of 3.0 makes the model confident along that variable with little evidence.
- A dip narrower than the spacing between tests can be missed. The model cannot resolve what no test
  has touched, whatever its shortest length scale.
- More variables need more tests. The defaults grow with $d$: $d+1$ initial points, a pool of
  $\max(1024,256d)$, $n_{min}=\max(5d,n_{init})$ and a dialog plan of $10d$.
- The search picks from a finite pool of $N_S$ Sobol points plus 128 local points. The best
  condition between candidates is approached over successive tests, never proposed exactly.
- Noise is modelled as one white-noise variance $\sigma_w^2$ over the whole space, plus the supplied
  standard errors. Noise that changes across the space, near an instability for example, is not
  represented.
- The corrected-NO standard error excludes O2 uncertainty ([Section 1.6](#16-corrected-no)). The
  model therefore treats corrected NO as more certain than it is.
- The convergence checks use the values stored when each test was suggested. They are not
  recomputed after later data, so they can be out of date.
- Tests cluster where NO is low, so the maps are uncertain away from them. A pressure boundary in a
  sparsely tested region is not established by a map.

## 2. Implementation

### 2.1 Code map

The numerical work is in `flow_controller/domain`, which holds pure functions and no reference to the
rig, so nothing there can send a command. Records and checks are in `flow_controller/core/optimisation.py`.
Orchestration, meaning the worker threads, the live session and the LabVIEW trigger, is in
`flow_controller/core/optimiser_controller.py`. The window is `flow_controller/ui/qt_optimiser.py`.
A suggestion never sends a setpoint. The operator loads the targets into the normal fields and applies
them through the normal controls ([Section 2.3](#23-one-test-step-by-step)).

| Calculation or job | File | Code | Theory |
| --- | --- | --- | --- |
| Search configuration and limits | `domain/bayesian.py` | [`bayesian.py:64`](../flow_controller/domain/bayesian.py#L64) | [1.2](#12-search-variables-and-limits) |
| Flow targets | `domain/rql.py` | [`rql.py:90`](../flow_controller/domain/rql.py#L90) | [1.3](#13-flow-targets) |
| Bulk velocity | `domain/rql.py` | [`rql.py:56`](../flow_controller/domain/rql.py#L56) | [1.4](#14-bulk-velocity-as-the-throughput-variable) |
| Measured operating point | `core/optimisation.py` | [`optimisation.py:1116`](../flow_controller/core/optimisation.py#L1116) | [1.5](#15-measured-operating-point) |
| Corrected NO | `domain/bayesian.py` | [`bayesian.py:209`](../flow_controller/domain/bayesian.py#L209) | [1.6](#16-corrected-no) |
| Initial design and suggestion | `domain/bayesian.py` | [`bayesian.py:289`](../flow_controller/domain/bayesian.py#L289) | [1.9](#19-initial-space-filling-design) |
| Model fit | `domain/bayesian.py` | [`bayesian.py:244`](../flow_controller/domain/bayesian.py#L244) | [1.10](#110-gaussian-process-model) |
| Noisy expected improvement | `domain/bayesian.py` | [`bayesian.py:272`](../flow_controller/domain/bayesian.py#L272) | [1.11](#111-noisy-expected-improvement) |
| Convergence | `domain/convergence.py` | [`convergence.py:130`](../flow_controller/domain/convergence.py#L130) | [1.12](#112-convergence-checks-and-campaign-plan) |
| Response maps | `domain/response_maps.py` | [`response_maps.py:54`](../flow_controller/domain/response_maps.py#L54) | [1.13](#113-response-maps) |
| Pressure metrics | `domain/pressure.py` | [`pressure.py:394`](../flow_controller/domain/pressure.py#L394) | [1.7](#17-pressure-responses) |
| TDMS search and matching | `domain/tdms_capture.py` | [`tdms_capture.py:405`](../flow_controller/domain/tdms_capture.py#L405) | [1.8](#18-no-response-time-and-window-timing) |
| Analyser response test | `domain/analyser_response.py` | [`analyser_response.py:173`](../flow_controller/domain/analyser_response.py#L173) | [1.8](#18-no-response-time-and-window-timing) |
| Campaign file | `core/optimisation.py` | [`optimisation.py:127`](../flow_controller/core/optimisation.py#L127) | none |
| Controller | `core/optimiser_controller.py` | [`optimiser_controller.py:84`](../flow_controller/core/optimiser_controller.py#L84) | none |
| Window (UI) | `ui/qt_optimiser.py` | [`qt_optimiser.py:725`](../flow_controller/ui/qt_optimiser.py#L725) | none |

### 2.2 Campaign set-up and the campaign file

The new-experiment dialog ([`qt_optimiser.py:459`](../flow_controller/ui/qt_optimiser.py#L459)) collects
the following.

1. The nominal or fixed thermal input and stage-1 fuel split, and lower and upper bounds for H2 fraction,
   stage-1 phi and overall phi.
2. Optional searched variables, each with its own bounds. The nominal value must lie inside them.
   Selecting **Search Stage 1 inlet bulk velocity** replaces thermal input as a search variable and takes
   the stage-1 inlet area from the combustion card. The area is then fixed for the campaign.
3. The initial design size and candidate pool size. Their minimum and default are set by
   [`bayesian.py:105`](../flow_controller/domain/bayesian.py#L105)
   and [`bayesian.py:116`](../flow_controller/domain/bayesian.py#L116). The initial design
   defaults to the number of variables plus one. The pool is 1024 points or more.
4. The reporting O2 reference. **Use current O₂** ([`qt_optimiser.py:706`](../flow_controller/ui/qt_optimiser.py#L706))
   copies one fresh, validated, uncorrected dry MEXA reading and does not average. The value is fixed once
   the campaign is saved.
5. The minimum averaging window, 30 s by default and 5 to 3600 s.
6. The plan and convergence settings of [Section 1.12](#112-convergence-checks-and-campaign-plan). The
   planned test count defaults to 10 per searched variable and the minimum test count to 5 per variable.

[`optimisation.py:135`](../flow_controller/core/optimisation.py#L135) validates the plan, writes the
campaign file atomically and refuses an existing file name. The file is `.fcbo.json`. Its top-level keys are:

| Key | Meaning |
| --- | --- |
| `schema` | Campaign schema number, 6 for new files. |
| `id`, `created_at` | Campaign UUID and creation time. |
| `config` | The `SearchConfig` as saved: variables, bounds, fixed values, reference O2, window length, pool size. |
| `trials` | One record per test, in order ([Section 2.7](#27-records-and-csv-export)). |
| `analyser_response` | Conditions A and B, retained response runs and the selected run ([Section 2.4](#24-no-response-time-test)). |
| `plan` | Planned tests, minimum tests, improvement threshold, consecutive count and the list of extensions. |
| `tdms_source` | The TDMS folder, channels and calibrations, if set. |
| `pressure_signature` | Comparison signature fixed by the first attached pressure result. |
| `objective`, `pilot` | Fixed text stating the NO basis and that the pilot is off during measurement. |

The current schema is [`optimisation.py:30`](../flow_controller/core/optimisation.py#L30). The loader accepts the schemas in
[`optimisation.py:31`](../flow_controller/core/optimisation.py#L31) and the next save writes
schema 6. Earlier applications cannot read schema 6, so a copy should be kept before an old file is saved.
Keys left by the removed mapping mode are ignored on load. A file without `plan` loads as open-ended with
the default settings. The plan is not written to the CSV export.

Every save goes through [`optimisation.py:110`](../flow_controller/core/optimisation.py#L110). The whole
snapshot is written to a temporary file, flushed to disk and swapped in at
[`optimisation.py:121`](../flow_controller/core/optimisation.py#L121), so a failure leaves the previous
complete file. A campaign holds at most [`optimisation.py:37`](../flow_controller/core/optimisation.py#L37) tests and a
file larger than [`optimisation.py:38`](../flow_controller/core/optimisation.py#L38) bytes is
refused on load.

Dummy-rig rehearsal. `rehearsal.bat` starts the real application against a simulated rig (see the README
section on rehearsing). The rehearsal script prefixes the schema with the tag set at
[`rehearsal.py:42`](../demos/rehearsal.py#L42) through
[`rehearsal.py:411`](../demos/rehearsal.py#L411), so rehearsal campaign
files are kept apart from real ones and neither version opens the other.

### 2.3 One test, step by step

The list follows one test through the code. For the LabVIEW and TDMS set-up that precedes step 5, see
[LABVIEW_PRESSURE_MAPPING.md](LABVIEW_PRESSURE_MAPPING.md).

1. **Suggest.** [`optimiser_controller.py:215`](../flow_controller/core/optimiser_controller.py#L215) refuses while a test is
   pending or the plan is reached, then starts a `SuggestionWorker` thread
   ([`optimiser_controller.py:25`](../flow_controller/core/optimiser_controller.py#L25)) that calls
   `suggest()`. The window stays responsive and no flow changes.
2. **Save the pending trial.** The answer is rechecked against the flow ceilings, then
   [`optimisation.py:385`](../flow_controller/core/optimisation.py#L385) saves it with status `pending`,
   a new `capture_id` and an empty window. Only one test can be pending.
3. **Load the targets.** [`optimiser_controller.py:287`](../flow_controller/core/optimiser_controller.py#L287) fills the
   target fields without sending commands. It requires staged mode, no running sequence and exactly one
   controller on every role that is needed or has a nonzero target
   ([`optimiser_controller.py:284`](../flow_controller/core/optimiser_controller.py#L284)).
   Each target must not exceed its current MAX FLOW
   ([`optimiser_controller.py:274`](../flow_controller/core/optimiser_controller.py#L274)).
   The operator then reviews and applies the flows through the normal controls and lets the rig settle.
4. **Start a window.** The operator presses **Start window**
   ([`optimiser_controller.py:704`](../flow_controller/core/optimiser_controller.py#L704)), which needs pilot off and settled
   confirmed. With an armed TDMS source, the LabVIEW `log` command starts it instead
   ([`optimiser_controller.py:432`](../flow_controller/core/optimiser_controller.py#L432)). Either way
   [`optimiser_controller.py:303`](../flow_controller/core/optimiser_controller.py#L303) first requires
   fresh telemetry, at most
   [`optimiser_controller.py:310`](../flow_controller/core/optimiser_controller.py#L310)
   old, and every assigned unit within tolerance of its target. Any line not in the target set must read
   zero. For live NO/O2 capture the response delay of the selected calibration is waited out before
   averaging starts ([Section 2.4](#24-no-response-time-test)).
5. **Check each sample.** [`optimisation.py:1389`](../flow_controller/core/optimisation.py#L1389)
   rejects a polling pass when a measured flow differs from its target by more than
   [`optimisation.py:1395`](../flow_controller/core/optimisation.py#L1395),
   that is the larger of 0.05 SLPM and 3 % of the target. A setpoint must match its target to the same
   tolerance, or to 1e-6 when the target is zero. A telemetry gap above the freshness limit or a window
   longer than one hour discards the window
   ([`optimiser_controller.py:759`](../flow_controller/core/optimiser_controller.py#L759)).
   The flow tolerance is an acceptance check on the measurement, not a safety limit.
6. **Finish the window.** [`optimiser_controller.py:771`](../flow_controller/core/optimiser_controller.py#L771) summarises
   the flows (mean, sample SD, minimum, maximum), recomputes the measured operating point and calls
   [`optimisation.py:1165`](../flow_controller/core/optimisation.py#L1165). A window needs at least three
   fresh passes, a duration from the configured minimum to 3600 s, all measured coordinates inside the
   bounds, and a fixed thermal input within 3 % of its set value
   ([`optimisation.py:1178`](../flow_controller/core/optimisation.py#L1178)).
   For a LabVIEW window, [`optimiser_controller.py:471`](../flow_controller/core/optimiser_controller.py#L471) first
   requires `stop`, the NO tail to have elapsed and fresh flow and MEXA coverage of at least the minimum
   window. The deadline is set at
   [`optimiser_controller.py:460`](../flow_controller/core/optimiser_controller.py#L460).
7. **Find the TDMS file.** If a TDMS source is configured,
   [`optimiser_controller.py:627`](../flow_controller/core/optimiser_controller.py#L627) starts a worker that calls
   [`tdms_capture.py:405`](../flow_controller/domain/tdms_capture.py#L405). It waits for a new or changed file to stay
   unchanged for 2 s, gives up after 60 s, and never picks the newest file when several match. Selected
   samples come from `process_tdms_capture`
   ([`tdms_capture.py:274`](../flow_controller/domain/tdms_capture.py#L274)), which crops a continuous waveform to
   the `log` to `stop` interval. The pressure metrics are then computed by
   [`pressure.py:394`](../flow_controller/domain/pressure.py#L394). The source file is not modified.
8. **Attach pressure.** [`optimisation.py:485`](../flow_controller/core/optimisation.py#L485) calls
   [`optimisation.py:445`](../flow_controller/core/optimisation.py#L445). The pressure IDs must match the
   acquisition, and the recording must lie inside the LabVIEW interval within
   [`optimisation.py:474`](../flow_controller/core/optimisation.py#L474), that is 2 s. It
   must last at least the minimum pressure recording (1 s by default) and match the campaign's pressure
   signature. An identical retry is accepted. A different result for the same capture, or any attach to a
   completed test, is refused
   ([`optimisation.py:499`](../flow_controller/core/optimisation.py#L499)).
9. **Save the result.** The operator confirms the uncorrected dry basis. A manual window uses
   [`optimiser_controller.py:907`](../flow_controller/core/optimiser_controller.py#L907) and a live window uses
   [`optimiser_controller.py:919`](../flow_controller/core/optimiser_controller.py#L919). Both end in
   [`optimisation.py:506`](../flow_controller/core/optimisation.py#L506), which revalidates the window, computes
   corrected NO ([Section 1.6](#16-corrected-no)), writes the condition log and saves. The result is saved
   whether or not pressure is attached. A test saved first stays without pressure.
10. **Or mark the test invalid.** [`optimiser_controller.py:938`](../flow_controller/core/optimiser_controller.py#L938)
    needs a written reason, saves a condition log and excludes the point from the model. Flows are unchanged.

A window can also be started and finished by hand without LabVIEW. That path records no pressure.

### 2.4 NO response-time test

The quantities and acceptance criteria are in [Section 1.8](#18-no-response-time-and-window-timing). The
**NO response time** tab is built in [`qt_optimiser.py:1194`](../flow_controller/ui/qt_optimiser.py#L1194).
The operator steps are as follows.

1. Settle a live condition and press **Store live as A**
   ([`analyser_response_controller.py:137`](../flow_controller/core/analyser_response_controller.py#L137)).
2. Settle a different condition and press **Store live as B**. Storing either condition clears an earlier
   selected run.
3. Return the rig to A and let every flow settle.
4. Press **Start A → B response test** and confirm the displayed transition, including any direct step or
   ramp ([`analyser_response_controller.py:218`](../flow_controller/core/analyser_response_controller.py#L218)).
5. Leave the rig alone. The controller records the baseline, commands B, checks the B flows and detects the
   final plateau.

A stored condition holds target and measured flows, controller assignments, capture time and the flow
request. Start is refused unless both conditions use the same assignments, the rig is back at A, flow data
are fresh and the transition is confirmed. B is commanded only after a stable baseline of at least 15 s,
through [`analyser_response_controller.py:243`](../flow_controller/core/analyser_response_controller.py#L243) and
`FlowSession.set_role_setpoint`, so the controller assignment, MAX FLOW ceiling, zero lock and configured
ramps all apply. A ramped transition is therefore not an instantaneous step. A cancelled run sends no
return-to-A command and does not zero the rig. The operator remains responsible for the physical state.

Results are stored in `analyser_response` by
[`optimisation.py:332`](../flow_controller/core/optimisation.py#L332), with the raw accepted NO
samples, criteria, timings and receiver-log provenance. At most 20 runs are retained. A successful run is
selected for the campaign
([`optimisation.py:370`](../flow_controller/core/optimisation.py#L370)). Later live windows wait through
its recommended delay
([`optimisation.py:377`](../flow_controller/core/optimisation.py#L377)) before
[`optimiser_controller.py:732`](../flow_controller/core/optimiser_controller.py#L732) creates the averaging
window. Samples received during the delay stay in the receiver audit logs and are excluded from the mean.
Each live window stores `pre_window_delay_s`, `response_run_id` and `total_observation_s`. Manual windows use
no delay. In an armed LabVIEW window the delay is measured from `log` and is stored under `labview_capture`.

| Rule | Value | Code |
| --- | --- | --- |
| NO range of an accepted sample | 0 to 5000 ppm | [`analyser_response.py:293`](../flow_controller/domain/analyser_response.py#L293) |
| Same source ID throughout | non-empty, unchanged | [`analyser_response.py:303`](../flow_controller/domain/analyser_response.py#L303) |
| Sequence numbers | advance by exactly 1 | [`analyser_response.py:305`](../flow_controller/domain/analyser_response.py#L305) |
| Largest gap between samples | 5 s | [`analyser_response.py:35`](../flow_controller/domain/analyser_response.py#L35) |
| Samples per run | 4000 | [`analyser_response.py:37`](../flow_controller/domain/analyser_response.py#L37) |
| Minimum stable baseline | 15 s | [`analyser_response.py:20`](../flow_controller/domain/analyser_response.py#L20) |
| Baseline search timeout | 120 s | [`analyser_response_controller.py:20`](../flow_controller/core/analyser_response_controller.py#L20) |
| B flows held in tolerance before the plateau is accepted | 3 s | [`analyser_response_controller.py:19`](../flow_controller/core/analyser_response_controller.py#L19) |
| Response timeout after B is commanded | 900 s | [`analyser_response.py:36`](../flow_controller/domain/analyser_response.py#L36) |

The controller also requires every live reading to be valid, not simulated, validated, dry and uncorrected,
from the same receiver log. Loss of MEXA data, flow telemetry or flow tracking, or a change of assignment,
mode, connection, ceiling or ramp policy, discards the run
([`analyser_response_controller.py:403`](../flow_controller/core/analyser_response_controller.py#L403)).

### 2.5 Maps tab

**Operating-space maps** is available for every campaign. **Refresh maps** is enabled when a campaign is
open, at least `initial_points` tests are completed and no calculation or controller job is running
([`qt_optimiser.py:1158`](../flow_controller/ui/qt_optimiser.py#L1158)).

1. Choose the horizontal and vertical variables. Other variables stay at the selected completed test's
   measured value, or at the middle of their bounds.
2. Choose the **Pressure response** (RMS, peak excursion or dominant spectral amplitude, RMS by default).
3. Press **Refresh maps**. [`qt_optimiser.py:1029`](../flow_controller/ui/qt_optimiser.py#L1029) starts a
   [`qt_optimiser.py:409`](../flow_controller/ui/qt_optimiser.py#L409) thread that calls
   `predict_maps` ([Section 1.13](#113-response-maps)) on a 20 × 20 slice. Infeasible cells are blank.
4. **Show uncertainty (latent SD)** switches between predicted means and latent standard deviations.

The plots are corrected NO in ppm, then pressure in Pa when at least `initial_points` completed tests have a
pressure result. A two-transducer campaign gives one plot per transducer and one for the larger reading. A
bulk-velocity campaign adds a thermal-input plot in kW, calculated at each cell from the flow equations and
not fitted, so it has no uncertainty view. A status line says how many of the completed tests had pressure.
Changing the campaign, slice, flow ceilings or pressure response clears the drawn maps. The maps never affect
which test is suggested and send no flow command.

### 2.6 Importing earlier tests

**Import earlier tests…** ([`qt_optimiser.py:1271`](../flow_controller/ui/qt_optimiser.py#L1271)) calls
[`optimiser_controller.py:176`](../flow_controller/core/optimiser_controller.py#L176), which calls
[`optimisation.py:531`](../flow_controller/core/optimisation.py#L531) for each chosen `.fcbo.json` file. It
is refused while a test is pending, and a campaign cannot import its own file. No flow command is sent. Only
campaign files can be imported, because only they tie a saved flow window to its NO, O2 and pressure.

Each completed test is copied into the open campaign. Three things are copied unchanged, the flow window with
its statistics, the raw NO, O2 and optional NO SEM, and the pressure summary when it passes this campaign's
pressure checks (it is dropped otherwise). Three things are recomputed.

- The operating point, from the saved mean flows in this campaign's variables
  ([`optimisation.py:525`](../flow_controller/core/optimisation.py#L525)).
- Corrected NO, at this campaign's reference O2
  ([`optimisation.py:577`](../flow_controller/core/optimisation.py#L577)).
- The condition log, and the suggestion method, which reads
  [`optimisation.py:52`](../flow_controller/core/optimisation.py#L52).

A test is skipped, and counted by reason in the status line, when this campaign could not have recorded it.

| Rule | Tolerance |
| --- | --- |
| Measured coordinate outside this campaign's bounds | bounds, 1e-10 slack |
| Fixed thermal input differs from the measured value | 3 % |
| Fixed stage-1 split differs from the measured value | 3 % ([`optimisation.py:571`](../flow_controller/core/optimisation.py#L571)) |
| Saved window shorter than this campaign's minimum | configured window, a check in `validate_window` |
| Same original test already present | by source campaign ID and test ID ([`optimisation.py:565`](../flow_controller/core/optimisation.py#L565)) |
| Campaign full | 500 tests |

Pending and invalid source tests are ignored, and a test is never skipped for its pressure. Each imported test
carries an `imported_from` record with the source campaign ID, test ID and number, file name and SHA-256,
import time, and the source test's point, variable names, reference O2 and method. The identity is the
original measurement, so a test imported through a chain still names its first campaign and cannot enter
twice. Repeats imported together stay grouped for the replicate noise estimate. On load,
[`optimisation.py:201`](../flow_controller/core/optimisation.py#L201)
and [`optimisation.py:926`](../flow_controller/core/optimisation.py#L926) reject an edited or
malformed record.

Imported tests count as completed tests for the initial design, the model and the minimum-tests check. They
do not count towards the plan ([`optimisation.py:264`](../flow_controller/core/optimisation.py#L264) reports
them separately). If they cover the initial design, the first suggestion comes from the model. The model has
no term for a shift between test days, so only tests from the same rig, calibration and transducer
positions should be imported.

### 2.7 Records and CSV export

A trial record in `trials` has these groups of keys.

| Group | Keys |
| --- | --- |
| Identity | `id`, `number`, `status` (`pending`, `completed` or `invalid`), `method`, `created_at`, `repeat_of`, `capture_id` |
| Suggestion | `point`, and for model suggestions the predicted NO, latent SD, expected improvement, seed, pool counts, flow ceilings, training-data SHA-256 and the fitted kernel, noise and normalisation |
| Window | `window`, holding times, target flows, mean setpoints and flows with per-role statistics, observed point, assignments, rig context at start and end, `mexa` means and statistics, `labview_capture`, pre-window delay |
| Result | `result`, holding raw NO and O2, optional NO SEM, corrected NO, corrected SEM, notes and source (`manual` or `mexa_stream`) |
| Pressure | `pressure`, the validated summary with both channels, calibration, analysis settings, file hash and timing association |
| Provenance | `condition_log` (schema 1, built at completion or invalidation by [`optimisation.py:880`](../flow_controller/core/optimisation.py#L880)), `imported_from` |

On load, [`optimisation.py:157`](../flow_controller/core/optimisation.py#L157) rechecks every trial. It requires
contiguous numbers, unique IDs, at most one pending test, a valid window, a stored corrected NO that matches
the raw readings to 1e-7 ([`optimisation.py:221`](../flow_controller/core/optimisation.py#L221)),
a valid pressure summary, and a condition log that agrees with the trial
([`optimisation.py:946`](../flow_controller/core/optimisation.py#L946)). A damaged file is
rejected with a message rather than repaired. Raw MEXA, flow and TDMS files are not copied into the campaign.
Only their paths, hashes and bounded summaries are kept, so those files must be kept beside the campaign
when packet-level reconstruction is needed.

The CSV export ([`optimisation.py:631`](../flow_controller/core/optimisation.py#L631)) is an on-demand view
and not the authoritative record. It refuses to overwrite the campaign file. Its column groups are as
follows.

| Group | Contents |
| --- | --- |
| Test | number, status, requested variables, power, split, reference O2, notes |
| Result | raw dry NO and O2, corrected NO and SEM, observed variables |
| Window | start, end, delay, response run, total observation, flow statistics as JSON cells |
| MEXA | source ID, sequence range, sample count, channel SDs, audit-log path, channel statistics as JSON |
| Suggestion and model | method, seed, pool counts, training hash, kernel, length scales, noise, Monte Carlo draws |
| Pressure | capture ID, RMS, peak, dominant amplitude and frequency per transducer, raw file, summary JSON |
| Import | `imported_from_file`, `imported_from_test`, `imported_from_experiment_id`, `imported_from_trial_id` |
| Log | the full compact `condition_log_json` cell |

Text that begins with `=`, `+`, `-` or `@` is prefixed with an apostrophe
([`optimisation.py:792`](../flow_controller/core/optimisation.py#L792)) so a spreadsheet does not run it as a formula.

### 2.8 Tests that verify each calculation

| Calculation | Test file |
| --- | --- |
| Search configuration, corrected NO, suggestion, model fit, expected improvement, campaign file, CSV | `tests/test_bayesian.py` |
| Flow targets and combustion balances | `tests/test_combustion.py`, `tests/test_staged_combustion.py` |
| Bulk-velocity limits, derived thermal input, suggestion independent of pressure | `tests/test_velocity_mapping.py` |
| Convergence checks, replicate noise, campaign plan and extension | `tests/test_campaign_plan.py` |
| Response maps and pressure values | `tests/test_pressure_mapping.py` |
| Map controls and worker lifetime, TDMS source dialog | `tests/test_qt_pressure_mapping.py` |
| Pressure metrics and summary checks | `tests/test_pressure.py` |
| TDMS timing, file completeness, matching | `tests/test_tdms_capture.py` |
| LabVIEW trigger, delayed collection, pressure attachment, recovery | `tests/test_pressure_integration.py` |
| Analyser response detector | `tests/test_analyser_response.py` |
| Response test controller and tab | `tests/test_qt_analyser_response.py` |
| Condition log and audit records | `tests/test_optimiser_audit_log.py` |
| Importing earlier tests | `tests/test_import_trials.py` |
| Optimiser window and controller | `tests/test_qt_optimiser.py` |
| Dummy-rig rehearsal | `tests/test_rehearsal.py` |

These tests use synthetic records and hardware-free sessions. They do not replace checks against the actual
LabVIEW channels, calibration, clocks, analyser and burner. `scripts/check_manual_links.py` checks every code
link and code box in this manual. Run it with `--refresh` to rewrite the boxes after the source moves.

## 3. References

A citation identifies the source of a method and does not validate this burner or implementation.

<a id="ref-r1"></a>**R1.** C. E. Baukal and P. B. Eleazer, “Quantifying NOx
for Industrial Combustion Processes,” *Journal of the Air & Waste Management
Association*, 48(1), 52–58, 1998.
[doi:10.1080/10473289.1998.10463664](https://doi.org/10.1080/10473289.1998.10463664).

<a id="ref-r2"></a>**R2.** M. Takriti, P. M. Wynn, D. M. O. Elias, S. E.
Ward, S. Oakley and N. P. McNamara, “Mobile methane measurements: effects of
instrument specifications on data interpretation, reproducibility, and
isotopic precision,” *Atmospheric Environment*, 246, 118067, 2021.
[doi:10.1016/j.atmosenv.2020.118067](https://doi.org/10.1016/j.atmosenv.2020.118067).

<a id="ref-r3"></a>**R3.** A. Horsley, K. Macleod, R. Gupta, N. Goddard and
N. Bell, “Enhanced Photoacoustic Gas Analyser Response Time and Impact on
Accuracy at Fast Ventilation Rates during Multiple Breath Washout,” *PLOS ONE*,
9(6), e98487, 2014.
[doi:10.1371/journal.pone.0098487](https://doi.org/10.1371/journal.pone.0098487).

<a id="ref-r4"></a>**R4.** I. M. Sobol', “On the distribution of points in a
cube and the approximate evaluation of integrals,” *USSR Computational
Mathematics and Mathematical Physics*, 7(4), 86–112, 1967.
[doi:10.1016/0041-5553(67)90144-9](https://doi.org/10.1016/0041-5553(67)90144-9).

<a id="ref-r5"></a>**R5.** A. B. Owen, “Scrambling Sobol' and
Niederreiter–Xing Points,” *Journal of Complexity*, 14(4), 466–489, 1998.
[doi:10.1006/jcom.1998.0487](https://doi.org/10.1006/jcom.1998.0487).

<a id="ref-r7"></a>**R7.** D. R. Jones, M. Schonlau and W. J. Welch,
“Efficient Global Optimization of Expensive Black-Box Functions,” *Journal of
Global Optimization*, 13, 455–492, 1998.
[doi:10.1023/A:1008306431147](https://doi.org/10.1023/A:1008306431147).

<a id="ref-r8"></a>**R8.** J. Snoek, H. Larochelle and R. P. Adams,
“Practical Bayesian Optimization of Machine Learning Algorithms,” *Advances in
Neural Information Processing Systems 25*, 2012.
[Official paper](https://proceedings.neurips.cc/paper/2012/hash/05311655a15b75fab86956663e1819cd-Abstract.html).

<a id="ref-r9"></a>**R9.** B. Letham, B. Karrer, G. Ottoni and E. Bakshy,
“Constrained Bayesian Optimization with Noisy Experiments,” *Bayesian
Analysis*, 14(2), 495–519, 2019.
[doi:10.1214/18-BA1110](https://doi.org/10.1214/18-BA1110).

<a id="ref-r10"></a>**R10.** C. K. I. Williams and C. E. Rasmussen,
“Gaussian Processes for Regression,” *Advances in Neural Information Processing
Systems 8*, 514–520, 1996.
[Official paper](https://proceedings.neurips.cc/paper_files/paper/1995/hash/7cce53cf90577442771720a370c3c723-Abstract.html).

<a id="ref-r11"></a>**R11.** M. S. Handcock and M. L. Stein, “A Bayesian
Analysis of Kriging,” *Technometrics*, 35(4), 403–410, 1993.
[doi:10.1080/00401706.1993.10485354](https://doi.org/10.1080/00401706.1993.10485354).

<a id="ref-r12"></a>**R12.** ISO 8178-1:2020, *Reciprocating internal
combustion engines — Exhaust emission measurement — Part 1: Test-bed
measurement systems of gaseous and particulate emissions*, fourth edition,
2020. [Official standard record](https://www.iso.org/standard/79330.html).
