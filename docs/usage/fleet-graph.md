# ErrORR fleet footprint

Point-in-time snapshot (`errorr-footprint/v1`, observed 2026-11-24). Regenerate with
`python3 -S scripts/usage_graph.py from-checkout` from the repository root.
The diagram is ONTO `knowledgegraph.graph_mermaid` output. It is not a live counter.

```mermaid
flowchart TD
  n0["corpus harvest"]
  n1["digest"]
  n2["sentinel"]
  n3["triage"]
  n4["partial"]
  n5["well_handled"]
  n6["Aoi"]
  n7["BlueProbe"]
  n8["BrowserTestKit"]
  n9["DRAgoWing"]
  n10["Err-o-RoadRunner"]
  n11["FluidFullSpeedSimulation"]
  n12["Ironmate"]
  n13["MAKIMONO"]
  n14["NagoyAction"]
  n15["ONTO"]
  n16["OnTautoLogy"]
  n17["OneLaunchNumerousModules"]
  n18["PySaiyanWeBoo"]
  n19["PythDRagoras"]
  n20["QueRyu"]
  n21["SakAnalytics"]
  n22["SciSeqInfSuites"]
  n23["TalkCompress"]
  n24["TaxOntOy"]
  n25["TopOntoLogy"]
  n26["ascii_artist"]
  n27["browser-test-kit"]
  n28["cli_args"]
  n29["flutter_navigation_basic"]
  n30["gh_identity"]
  n31["markdown"]
  n32["mcp-toolcall-lab"]
  n33["myon-bioinformatics"]
  n34["myon-bioinformatics.github.io"]
  n35["nvd_nist_known_vulns"]
  n36["web-ui"]
  n37["xprobe"]
  n38["yourself"]
  n39["Err-o-RoadRunner"]
  n0 -->|"harvests #40;source-list#41;"| n6
  n0 -->|"harvests #40;source-list#41;"| n7
  n0 -->|"harvests #40;source-list#41;"| n8
  n0 -->|"harvests #40;source-list#41;"| n9
  n0 -->|"harvests #40;source-list#41;"| n10
  n0 -->|"harvests #40;source-list#41;"| n11
  n0 -->|"harvests #40;source-list#41;"| n12
  n0 -->|"harvests #40;source-list#41;"| n13
  n0 -->|"harvests #40;source-list#41;"| n14
  n0 -->|"harvests #40;source-list#41;"| n15
  n0 -->|"harvests #40;source-list#41;"| n16
  n0 -->|"harvests #40;source-list#41;"| n17
  n0 -->|"harvests #40;source-list#41;"| n18
  n0 -->|"harvests #40;source-list#41;"| n19
  n0 -->|"harvests #40;source-list#41;"| n20
  n0 -->|"harvests #40;source-list#41;"| n21
  n0 -->|"harvests #40;source-list#41;"| n22
  n0 -->|"harvests #40;source-list#41;"| n23
  n0 -->|"harvests #40;source-list#41;"| n24
  n0 -->|"harvests #40;source-list#41;"| n25
  n0 -->|"harvests #40;source-list#41;"| n26
  n0 -->|"harvests #40;source-list#41;"| n28
  n0 -->|"harvests #40;source-list#41;"| n29
  n0 -->|"harvests #40;source-list#41;"| n30
  n0 -->|"harvests #40;source-list#41;"| n31
  n0 -->|"harvests #40;source-list#41;"| n33
  n0 -->|"harvests #40;source-list#41;"| n34
  n0 -->|"harvests #40;source-list#41;"| n35
  n0 -->|"harvests #40;source-list#41;"| n37
  n0 -->|"harvests #40;source-list#41;"| n38
  n6 -->|"triaged #40;103#41;"| n5
  n7 -->|"triaged #40;19#41;"| n5
  n8 -->|"observed_use #40;documented#41;"| n1
  n8 -->|"observed_use #40;documented#41;"| n2
  n8 -->|"triaged #40;16#41;"| n5
  n9 -->|"triaged #40;52#41;"| n5
  n10 -->|"observed_use #40;harvest-step#41;"| n3
  n10 -->|"observed_use #40;workflow#41;"| n0
  n10 -->|"triaged #40;32#41;"| n5
  n11 -->|"triaged #40;3#41;"| n5
  n12 -->|"triaged #40;81#41;"| n5
  n13 -->|"triaged #40;39#41;"| n5
  n14 -->|"triaged #40;33#41;"| n5
  n18 -->|"triaged #40;54#41;"| n5
  n19 -->|"triaged #40;44#41;"| n5
  n20 -->|"triaged #40;11#41;"| n5
  n21 -->|"triaged #40;23#41;"| n5
  n22 -->|"triaged #40;2#41;"| n5
  n26 -->|"triaged #40;64#41;"| n5
  n27 -->|"same_as #40;renamed#41;"| n8
  n27 -->|"triaged #40;33#41;"| n5
  n28 -->|"triaged #40;19#41;"| n5
  n29 -->|"triaged #40;37#41;"| n5
  n29 -->|"triaged #40;5#41;"| n4
  n30 -->|"triaged #40;49#41;"| n5
  n31 -->|"triaged #40;34#41;"| n5
  n32 -->|"same_as #40;renamed#41;"| n13
  n33 -->|"observed_use #40;documented#41;"| n1
  n33 -->|"triaged #40;118#41;"| n5
  n34 -->|"observed_use #40;catalog#41;"| n3
  n34 -->|"triaged #40;30#41;"| n5
  n35 -->|"triaged #40;27#41;"| n5
  n36 -->|"same_as #40;renamed#41;"| n18
  n36 -->|"triaged #40;41#41;"| n5
  n37 -->|"triaged #40;14#41;"| n5
  n38 -->|"triaged #40;26#41;"| n5
  n39 -->|"exposes"| n0
  n39 -->|"exposes"| n1
  n39 -->|"exposes"| n2
  n39 -->|"exposes"| n3
```

## Triage of harvested JUnit goldens

| | |
| --- | --- |
| manifest rows | 1009 |
| duplicate rows collapsed | 0 |
| colliding rows not in the surviving file | 0 |
| historical rows with unavailable evidence | 7 |
| cases | 1009 |
| well_handled | 1004 |
| partial | 5 |
| unknown | 0 |
| classification.json rows | 628 |

Exception types named on `FOUND: junit pytest exception type` or the first Dart error line:

- AssertionError: 811
- ModuleNotFoundError: 39
- ValueError: 29
- ImportError: 28
- Failed: 14
- TypeError: 10
- research_digest.DigestError: 10
- subprocess.CalledProcessError: 7
- FileNotFoundError: 6
- AttributeError: 4
- KeyError: 4
- SetupError: 4
- StopIteration: 4
- lib/shared/catalog/catalog_search.dart:7:6: Error: Type 'ScreenData' not found.: 4
- NameError: 3
- SyntaxError: 3
- RuntimeError: 2
- UnicodeDecodeError: 2
- urllib.error.HTTPError: 1

## Repositories in the diagram

| Repository | Harvest source | Cases | Uses |
| --- | --- | --- | --- |
| `myon-bioinformatics/Aoi` | yes | 103 | — |
| `myon-bioinformatics/ascii_artist` | yes | 64 | — |
| `myon-bioinformatics/BlueProbe` | yes | 19 | — |
| `myon-bioinformatics/BrowserTestKit` | yes | 16 | digest (documented), sentinel (documented) |
| `myon-bioinformatics/cli_args` | yes | 19 | — |
| `myon-bioinformatics/DRAgoWing` | yes | 52 | — |
| `myon-bioinformatics/Err-o-RoadRunner` | yes | 32 | triage (harvest-step), corpus-harvest (workflow) |
| `myon-bioinformatics/FluidFullSpeedSimulation` | yes | 3 | — |
| `myon-bioinformatics/flutter_navigation_basic` | yes | 42 | — |
| `myon-bioinformatics/gh_identity` | yes | 49 | — |
| `myon-bioinformatics/Ironmate` | yes | 81 | — |
| `myon-bioinformatics/MAKIMONO` | yes | 39 | — |
| `myon-bioinformatics/markdown` | yes | 34 | — |
| `myon-bioinformatics/myon-bioinformatics` | yes | 118 | digest (documented) |
| `myon-bioinformatics/myon-bioinformatics.github.io` | yes | 30 | triage (catalog) |
| `myon-bioinformatics/NagoyAction` | yes | 33 | — |
| `myon-bioinformatics/nvd_nist_known_vulns` | yes | 27 | — |
| `myon-bioinformatics/OneLaunchNumerousModules` | yes | 0 | — |
| `myon-bioinformatics/ONTO` | yes | 0 | — |
| `myon-bioinformatics/OnTautoLogy` | yes | 0 | — |
| `myon-bioinformatics/PySaiyanWeBoo` | yes | 54 | — |
| `myon-bioinformatics/PythDRagoras` | yes | 44 | — |
| `myon-bioinformatics/QueRyu` | yes | 11 | — |
| `myon-bioinformatics/SakAnalytics` | yes | 23 | — |
| `myon-bioinformatics/SciSeqInfSuites` | yes | 2 | — |
| `myon-bioinformatics/TalkCompress` | yes | 0 | — |
| `myon-bioinformatics/TaxOntOy` | yes | 0 | — |
| `myon-bioinformatics/TopOntoLogy` | yes | 0 | — |
| `myon-bioinformatics/xprobe` | yes | 14 | — |
| `myon-bioinformatics/yourself` | yes | 26 | — |
| `myon-bioinformatics/browser-test-kit` | no | 33 | — |
| `myon-bioinformatics/web-ui` | no | 41 | — |

## Public inventory with no harvest edge and no triage cases

- `myon-bioinformatics/mcp-toolcall-lab`

## Renames recorded on older corpus rows

- `myon-bioinformatics/browser-test-kit` → `myon-bioinformatics/BrowserTestKit`
- `myon-bioinformatics/web-ui` → `myon-bioinformatics/PySaiyanWeBoo`
- `myon-bioinformatics/mcp-toolcall-lab` → `myon-bioinformatics/MAKIMONO`
