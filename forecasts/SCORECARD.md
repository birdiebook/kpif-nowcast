# Scorecard – skarpa prognoser

Varje prognos committas före SCB:s snabb-KPI. Årstakt KPIF, procent.

| Månad   | Status      |   Prognos | 80%-intervall   |   Riksbanken | Utfall   | Fel   | Fel Riksbanken   | Manuell just.   |
|:--------|:------------|----------:|:----------------|-------------:|:---------|:------|:-----------------|:----------------|
| 2026-11 | PRELIMINARY |       2.1 | 1.5–2.6         |         1.73 |          |       |                  |                 |


## Snabb-KPI som referens

SCB:s snabb-KPI (KPIF årstakt, en decimal) kommer cirka en vecka före utfallet. Beskrivande: hur nära SCB:s egen tidiga siffra prognosen kommer, och hur nära utfallet snabb-KPI kommer.

_Snabb-KPI finns ännu inte för någon månad med skarp prognos._


## Champion/challenger

Skuggprognoser loggas i `forecasts/shadow/<modell>/<månad>.json` (genereras av `python -m kpif_nowcast.pipeline monthly`). Årstakt KPIF, absolut fel i procentenheter.

| Modell         | Roll                  | MAE 2015–26 (urval)   |   MAE 2024–26 (använd) | MAE live   | Första backtestmånad   |
|:---------------|:----------------------|:----------------------|-----------------------:|:-----------|:-----------------------|
| comp_fuel_el   | champion (live model) | –                     |                  0.375 | –          | 2023-12                |
| j2_el_dev      | challenger            | 0.243                 |                  0.252 | –          | 2014-12                |
| j1_comb_equal  | challenger            | 0.217                 |                  0.246 | –          | 2015-02                |
| k2_avg_ens_s   | challenger            | 0.202                 |                  0.22  | –          | 2015-02                |
| k2_avg_ridge_l | challenger            | 0.199                 |                  0.229 | –          | 2015-02                |
| rb_updated     | benchmark             | 0.256                 |                  0.267 | –          | 2015-02                |
| riksbank       | benchmark             | 0.320                 |                  0.326 | –          | 2015-02                |

- **MAE 2015–26 är urvalsevidens**: modellerna valdes på den perioden. Gemensamt urval 2015-02..2026-10, n = 141, bara modeller som finns från 2015 (`comp_fuel_el` har energikorrektion först från 2023-12 och saknas där).
- **MAE 2024–26** är en redan använd period, samma månader för alla modeller (2024-01..2026-10, n = 34). Rapporteras, väljs inte på.
- **Live**: FINAL-skuggprognoser med publicerat utfall, samma månader för alla modeller: **0 månader**. Än så länge finns ingen riktig evidens.

### Snabb-KPI som referens

SCB:s snabb-KPI (KPIF årstakt, en decimal) mot backtestprognoserna, samma månader för alla (2024-09..2026-10, n = 26). Beskrivande, inga tester. Alla rader, snabb-KPI inräknad, mäts mot samma utfall (yy_official). Snabb-KPI:s fel mot det: 1 av 26 månader ≠ 0, högst 0.1 pe, medel +0.004 pe. Mot först publicerat utfall (1987=100 före 2026-01): 3 av 26 månader ≠ 0, MAE 0.012, högst 0.1 pe.

| Modell         |   MAE mot utfall |   MAE mot snabb-KPI |   Medel prognos − snabb | Andel inom ±0,1 av snabb   |
|:---------------|-----------------:|--------------------:|------------------------:|:---------------------------|
| comp_fuel_el   |            0.383 |               0.387 |                   0.02  | 19%                        |
| j2_el_dev      |            0.262 |               0.266 |                   0.025 | 27%                        |
| j1_comb_equal  |            0.256 |               0.26  |                  -0.036 | 31%                        |
| k2_avg_ens_s   |            0.236 |               0.24  |                   0     | 35%                        |
| k2_avg_ridge_l |            0.252 |               0.255 |                   0.007 | 19%                        |
| rb_updated     |            0.281 |               0.285 |                  -0.097 | 42%                        |
| riksbank       |            0.33  |               0.334 |                  -0.133 | 31%                        |
| snabb_kpi      |            0.004 |               0     |                   0     | 100%                       |

- Perioden ingår i 2024–26, som redan är använd: urvalsevidens, väljs inte på. Prognoserna har två decimaler, snabb-KPI en.
