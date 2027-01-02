# Driver validation history through 5bb5fab

This archive preserves the results previously reported in [PR #12](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/pull/12). Counts and scenarios refer to the named revisions. Older tests include controls that have since been removed. Simulations describe offline behavior only. See the [local checks](development.md#driver-coverage-and-mutation-tests) for the current procedure.

## Driver architecture and CI · [cf80e44](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/cf80e44eeb2bc8b67b00632282d922b83bcd042f)

Separated Modbus reads, D-Bus publication, polling and Shadow sample matching. Timer ticks cannot overlap reads. Failed worker submissions invalidate readings and schedule a retry. Clock rollback invalidates cached blocks.

The lifecycle test now verifies boot and removal from `/` under `sh`. This exposed a Bash-only path lookup in both scripts. Both now use `$0`. No deployment, Huawei writes or changes to trial 42019.

**2,704 tests and 242 subtests passed** locally and on GitHub with Python 3.12.16. All 350 synthetic polling cycles matched ecc988f, including requests and published values. The monitoring contract checks 304 D-Bus paths, initial types and write permissions. The PyModbus TCP loopback observed only FC03 reads.

| Local coverage | ecc988f | cf80e44 | Required |
|---|---:|---:|---:|
| Driver statements | 99.32% | 3,199/3,220 (99.35%) | 99% |
| Driver branches | 98.08% | 926/940 (98.51%) | 98% |
| Tool branches | 95.82% | 3,734/3,896 (95.84%) | 95% |
| Tools combined | 97.38% | 13,917/14,291 (97.38%) | 95% |

Coverage uses `--branch --source=src,tools`. CI checks raw counts and all source files even if the parent run fails.

- **Extended Hypothesis run** (`HUAWEI_STRESS=1`) passed 120,000 examples across six properties plus 500 event sequences. Cases included signed phase readings, stale samples, invalid power, midnight rollover, backoff, BMS and MPPT constraints, source changes, connection loss and restart. CI uses the shorter profile.
- **Mutation tests** detected 100 of 101 selected changes. The remaining comparison in `pv_summary` is a reviewed equivalent. No unreviewed survivors.
- Black, Flake8, McCabe ≤ 10, strict mypy (99 files) and diff checks passed. The Debian lifecycle test verified configuration, installation, boot and removal. The isolated Venus container verified PV and Smart Meter telemetry. These runs do not establish physical inverter response.

[First CI run](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53275402731) confirmed the local counts. The parent tests passed in 370 s, beyond the 6 min step limit, so GitHub omitted the deltas. [5bb5fab](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/5bb5fab66dceb5769dced31fc9026f3803846b30) allows 10 min for the parent, 25 min overall and warns on comparison failure.

[Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53277115268) and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53277110431) passed. All six coverage deltas were 0.00 pp against cf80e44, as expected for a workflow-only change. The table compares the driver refactor to ecc988f.

## Offline tool coverage · ecc988f

The install checks through ecc988f could return success before testing installation. The later lifecycle test requires a completion marker and checks boot and removal from `/` under `sh`.

**2,677 tests and 242 subtests passed** locally on Python 3.15.3. Black, Flake8/C901, strict mypy (94 files) and `git diff --check` passed.

| `tools/` | dfa1478 | aea9f45 | ecc988f |
|---|---:|---:|---:|
| Statements | 80.94% | 97.13% | 10,154/10,366 (97.95%) |
| Branches | 78.52% | 93.74% | **3,733/3,896 (95.82%)** |
| Combined | 80.28% | 96.21% | **97.37%** |

Both local 95% checks passed with `--branch --source=tools`. With the same 62 files and exclusions as aea9f45, 80 new tests added 81 covered branches across 15 modules without losses. README checks raw branch counts.

Tests cover malformed Modbus replies, crash recovery, stale readings, shading, generator limits and GX backups. Tests and README only. No hardware writes or changes to trial 42019.

[Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53271989132) matched both counts on Python 3.12.16. Audit, PyModbus TCP, install/uninstall, Compose and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53271985193) passed.

aea9f45 · 2,597 tests + 242 subtests · [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53270140825) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53270137018)

## Offline tool refactor checks · [dfa1478](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/dfa14781a8e96946280308f6dbbc967c72117671)

Split 46 complex functions across 30 tools. The ESS planner now handles readback, limit calculation and dispatch separately. Shadow replay advances each policy on the same sample, while house accounting and CSV output run independently. CI now checks McCabe complexity across `src/` and `tools/` with a limit of 10. This revision leaves the installed driver, Cerbo configuration and scheduled 42019 trial unchanged.

2,443 local tests passed, including 13 regressions for foreign limits, ramps, inputs and meter history.

| McCabe complexity | ccb30b9 | dfa1478 |
|---|---:|---:|
| Functions over 10 in `src/` and `tools/` | 46 | 0 |
| Highest score | 27 | 10 |
| `ess_response._measure` | 27 | 9 |
| `analyze_ess_trial.read_trial` | 23 | 7 |
| `VenusPlanner.tick` | 22 | 7 |
| `replay_victron_shadow.replay` | 21 | 9 |

**Against ccb30b9**, 18 CLI outputs matched byte for byte (synthetic day, AC coupling, grid return, fault sweeps, write budgets, five 90 s timer cases). All 568 serialized results matched too (56 Shadow and house reports or traces, 300 seeded analyses with altered readings, 192 ESS and 20 timer/recovery simulations).

**Four offline lab suites passed** on Python 3.12.3 with private D-Bus and networking disabled. Venus OS 3.90 beta22 `hub4control` 1.4.6 sent no limit requests in monitoring mode. First limits matched Shadow (8,950 W Total on AC-In 2 and AC-Out, 5,950 W Per Phase on AC-Out). All three returned to 30,000 W 58 simulated seconds after the last effective request. Physical timer expiry remains unverified.

[Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53267871406) and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53267865580) passed for dfa1478.

## Driver and simulator refactor · [ccb30b9](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/ccb30b9afc5e25b9d2d950db1a060b06d1647c6d)

D-Bus path registration, Modbus group decoding and cache freshness, and Shadow Mode target calculations now live in separate modules. Single and grouped reads share the same scaling rules. The private ESS lab separates writer identity, telemetry checks, command planning and feedback. The write-budget replay keeps plant state and energy totals across a simulated controller restart.

[Strict mypy](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/blob/ccb30b9afc5e25b9d2d950db1a060b06d1647c6d/README.md#strict-type-checks) covers all 32 driver modules and 62 tool modules for Python 3.12, using local platform stubs. Dynamic D-Bus values and JSON still require runtime checks. Control stays in the lab. No deployment, hardware writes or changes to the scheduled 42019 trial.

**2,430 local tests passed** on Python 3.15.3 (+18). New tests cover invalid meter totals, text in numeric registers, scaled status codes, isolated caches, failed refreshes, fallback settings and loss or replacement of the D-Bus writer. Black, Flake8, strict mypy and `git diff --check` passed locally.

| Local measurement | Driver | Offline tools |
|---|---:|---:|
| Statement coverage | 3,049/3,070 (99.32%) | 8,122/10,094 (80.46%) |
| Branch coverage | 920/938 (98.08%) | 3,028/3,874 (78.16%) |
| McCabe complexity above 10, before → after | 8 → 0 | 53 → 46 |

Coverage uses `--branch --source=src,tools`, grouped by directory. The C901 counts compare against c509772. `VictronShadow.evaluate` fell from 36 to 5, `PowerLimitModel.step` from 38 to 10, `ResponseGuard.filter` from 29 to 7 and budget `replay` from 27 to 4.

**Mutation tests.** Tests detected 99 of 100 selected mutations. The only survivor was the reviewed equivalent in `pv_summary`. Including zero current adds zero to both sums for finite string voltages.

**Simulation parity with c509772.** All 18,000 synthetic Shadow snapshots matched field for field across 60 seeds, including grid, island, generator, stale readings and missing inputs. Results also matched byte for byte in 36 budget runs (six scenarios × two ramps × three restart conditions) and six CLI reports covering three PV positions, the fault sweep, stability and the eight-hour budget comparison.

**Isolated Venus lab.** Python 3.12.3, private D-Bus, PyModbus 2.5.3 loopback, the Smart Dongle emulator and fault checks passed. The pinned Venus OS 3.90 beta22 controller `hub4control` 1.4.6 ran against synthetic sites. Monitoring on AC-In 2 received zero limit requests. The first requests matched Shadow Mode at 8,950 W for Total on AC-In 2 and AC-Out, and 5,950 W for Per Phase on AC-Out. In all three controllable simulations, readback returned to 30,000 W 58 simulated seconds after the last request took effect. These results do not establish physical inverter response or timer expiry.

**GitHub checks.** [Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53265224548) passed all 2,430 tests on Python 3.12.16, the dependency audit, lint, PyModbus TCP, installation and removal, and Docker Compose. [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53265221896) passed for Python and GitHub Actions.

## Load drops · c509772

**2,412 local tests passed** (+16). Black, Flake8, mypy, [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53198310957) and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53198305089) passed.

Discharge, export and load-drop peaks fell in 281 of 520 runs vs 3c5fbc1 and tied in 239. Write counts matched. After selection, 213 improved and 307 tied.

3c5fbc1 · 2,396 tests · [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53195449148) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53195444657)

145462f · 2,382 tests · [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53192782132) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53192778235)

7879bdb · 2,358 tests · [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53186483334) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53186478149)

03c8ffb · 2,345 tests · [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53182792775) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53182789126)

## [Battery discharge and write budgets](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/87c857dd068876f791c1d35382ed5b77a3ecd38e) · 87c857d

2,319 tests, 40 cases and three 25 h runs. [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53180718392) and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53180713687) passed.

## [String health and write budget tests](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/10e7627fb122621d210266c38e30a97167e3c1f0) · 10e7627

2,281 tests, 99.24% driver statements, 97.82% branches, 98/99 mutations (one equivalent). [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53178387437) and [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53178381411) passed. [Original comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/blob/10e7627fb122621d210266c38e30a97167e3c1f0/docs/write-budget.md) includes kcbam f8480a6.

## [Driver refactor and mutation tests](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/commit/a37335a11070abef093bfd88b214d7155e50d19b) · a37335a

Polling state, measurement calculations and display formatting now live in separate modules. The D-Bus constructor went from 215 to 52 lines. A failed publication no longer advances the committed `/UpdateIndex`. A mismatched Modbus reply invalidates the sample even when cached energy is available. Regression tests cover retries, missing values, index rollover, reconnects and recovery of the read-only panel.

**Local checks on Python 3.15.3.** Both runs used `coverage run --branch --source=src` on the driver, excluding tools and tests. [Reproduction steps](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/blob/a37335a11070abef093bfd88b214d7155e50d19b/README.md#driver-coverage-and-mutation-tests).

| Metric | d690eb9 | a37335a |
|---|---:|---:|
| Tests passed | 2,149 | 2,213 (+64) |
| Statements | 2,336/2,534 (92.19%) | 2,489/2,511 (99.12%) |
| Branches | 708/794 (89.17%) | 759/778 (97.56%) |

**[Mutation testing](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/blob/a37335a11070abef093bfd88b214d7155e50d19b/tools/mutate_driver.py).** Tests detected 98/99 changes (98.99%) across 17 selected functions in nine modules. The one survivor changed `current > 0` to `current >= 0` in `pv_summary`. For finite voltages, including zero current adds zero to both sums. This reviewed equivalent stays in the denominator. No unreviewed survivors. These offline checks cannot establish hardware safety.

Black, Flake8, `git diff --check` and the PyModbus 2.5.3 TCP loopback test passed. mypy passed for five driver modules and the mutation runner targeting Python 3.12 with missing platform imports allowed.

**GitHub checks.** [Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53174294844) passed on Python 3.12.16 with 2,213 tests, dependency audit, lint, PyModbus TCP, install/uninstall and Docker Compose. The 23 driver modules listed in the CI report covered 2,503/2,522 statements (99.25%). CI uses `--cov=.` and omits the unexecuted driver `__main__.py` from that subtotal. [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53174291760) passed for Python and Actions.

## Rolling house replay

d690eb90e83f · [Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53170293706) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53170289280)

**2,149 tests passed** (+30), Python 3.15.3 and CI 3.12. Black, Flake8, diff, PyModbus 2.5.3 loopback, audit, install/uninstall, Compose and CodeQL passed. The CI report covered 2,350/2,545 statements (92.34%) in the reported driver modules. The local comparison with branch coverage uses the full `src` tree on Python 3.15.3 and has a different denominator.

## Earlier verification

CI, lint and diff checks passed. CodeQL and Python 3.12.16 checks started at 421 tests, with Python 3.15.3 added at 489 tests.

|Commit|Tests|Checks|
|---|---:|---|
|61e91cb|2,119|Quattro fit, 42019, Shadow. [CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53167431817) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53167426771)|
|8d467ff|2,057|Shadow timing, export and 32 house cases. [Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53152603029) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53152599169)|
|20e4764|2,006|Batched FC03 reads, 25 Docker tests and 8 isolated beta22 runs. [Python CI](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53130079864) · [CodeQL](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/53130076719)|
|e23d7b8|1,964|Cloud and configuration checks. Grouping cut four commands to two, saving 2–4 s with restart delays.|
|e799a2c|1,913|Calibration recovered 100 W/s down and 50 W/s up at nominal 150 W/s. Beta22 confirmed 3/3.|
|630c81b|1,863|Timed ESS, 18 Dongle tests, private D-Bus and house replay with sender checks|
|97d341d|1,819|Read-only power panel and interrupted D-Bus updates|
|e3996f0|1,792|Smart Dongle latency, 23 Docker integration tests|
|209ca9f|1,757|Restart journal, AC/DC balance and 42019 replay|
|9d273f3|1,675|GX settings backup, upgrade and rollback rehearsal|
|0c1cca8|1,621|Automatic event replay and byte-identical synthetic day scan|
|db2deaf|1,595|Owner restart, client conflicts, ambiguous limits and writer replacement|
|3707c22|1,554|22 integrations, home replay and preflight|
|178e74d|1,498|22 integrations and house replay|
|5e41bd3|1,461|22 integrations, identical 40k-run summary and 12 worst traces|
|3c8ed41|1,424|22 integrations, 24 forecast pairs and 24 mixed traces matched|
|65b149a|1,374|22 integrations, 24 traces and four steps matched|
|2bd5277|1,333|1,000 load/phase cases, 22 integrations|
|f28b624|1,292|21 Dongle checks, 120 timer, 22 telemetry and 440 regression runs matched|
|99b715c|1,237|16 Dongle checks, 440 traces matched|
|6a19dfd|1,213|Two controller runs, identical timer/replay JSON|
|d5463c8|1,174|19-case sweeps matched on both versions, 754 CSV pairs|
|e77785f|1,104|754 CSV matches (700 faults, 30 frequency, 24 reconnect)|
|7540e27|995|240 events, 8 house and 16 BMS runs, 30 kW fallback at 58 s|
|9b654cd|849|Placement, stale inputs, load loss, phase margins, 2k seeds. 32 runs (14 pairs, four unloaded) hit 30 kW at 58 s|
|4683ca5|764|Load loss, stale/conflicting data, 60 s retries, 7,500 ticks, five timers. 22 fallbacks at 58 s. No limit calls in monitoring|
|18b7a9a|685|Private bus, three Quattros, PID, balance, SOC, read-only feedback, 58 s fallback|
|92d5706|674|Seven Dongle checks and [ten controller runs](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/pull/12#issue-7343137504) under “Victron solar inverter controller compatibility”|
|a592fce|658|64 CSV cases matched on both versions, identical 90-row and day JSON|
|f09a9bf|635|Seven Dongle checks, PyModbus 2.5.3, D-Bus, shell, [probe and capture](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/pull/12#issue-7343137504) under “Huawei readiness and 24-hour capture on Cerbo GX”|
|6b38a4a|598|PyModbus, D-Bus, MPPT pair, BMS, VE.Bus, 11,950 W at zero flow/50 W target, read-only paths, disconnect, one FC03/pair|
|ea8c8e4|560|PyModbus, 12 home summaries, 34,560 minute samples, both modes|
|ca07735|538|PyModbus, seven Dongle checks, D-Bus. 1,200 deadlines met, five timers, two expiry models, 1–5 s reads, 3–5 s confirmations|
|d4c6e92|489|PyModbus, D-Bus signals, zero/repeated/invalid calls, link loss, recovery, refusal. 96 baselines and three 68-point traces matched|
|ded1a35|469|90 AC coupling cases, 54 timing variants, 5k balance/charge checks|
|c7230e7|421|Watchdog, PyModbus, D-Bus, five timers, two expiry models, 80 ESS and 50 single trials. Audit, install/uninstall, Compose|
|58d5577|330|D-Bus, read-only meter, both languages, blocked reads, recovery, no controls/network|

## Additional historical checks

- [685584b](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/52743394160) CI, CodeQL, lint, diff, 331 tests. D-Bus covered six buttons, missed/late releases, repeats and invalid inputs.
- [1d793e7](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/runs/52728048557) Audit, coverage, install/uninstall, Compose, 331 tests on 3.12/3.15, lint, shell, diff. PyModbus 2.5.3 mismatches, late exceptions, reconnect. README replay at `36495a0`.
- D-Bus renewed repeated `SetValue`, verified `GetValue` and rejected invalid/unverified requests.
- 1,440 cases (8 scenarios × 2 expiry modes × 5 read delays × 3 ramps × 2 ceilings × 3 ack delays). No blind commands, ceiling breaches, duplicate releases or continuation after refusal/conflict. 18 traces matched (9 × 2 gradients).
- All 41,725 commands in 1,000 sequences respected independent ceilings and ESS deadlines.
- Docker lifecycle and D-Bus covered six periods, visibility, history, ten cards and balance. Huawei −1,050 W became +1,050 W with −250 W L3, 5,800 W PV and lifetime +555.45 kWh. `switch:101` assigned with `switch:100` reserved.
- Three meter blocks matched all 66 probe values and units. Fixtures synthetic.
- 30 kW model, 300 W step. 5,401 W requested, 5,400 W applied. Last request 50 s, capped fallback 9,000 W at 110 s.
