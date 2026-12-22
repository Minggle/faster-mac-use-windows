# Protocol 1 · local desktop results

See the [run notes and limitations](README.md) before comparing routes. Each task/phase/tool row in the first table starts with 10 scheduled jobs. Unavailable jobs never entered timing. The completion and clean-pass denominators count attempts. Parentheses show Wilson 95% intervals for clean passes. Latency and token columns include completed jobs only. All quantiles use nearest rank.

| Task | Job | Tool | Unavailable | Done | Clean | p50 ms | p95 ms | Calls p50 | Returned tokens p50 | Input tokens p50 |
|---|---|---|---|---|---|---|---|---|---|---|
| form | cold | fmu | 0 | 10/10 | 10/10 (72–100%) | 81.27 | 134.08 | 2 | 213 | 212 |
| form | cold | driver | 3 | 7/7 | 7/7 (65–100%) | 783.88 | 916.98 | 6 | 1929 | 5345 |
| form | warm | fmu | 0 | 10/10 | 10/10 (72–100%) | 73.12 | 147.93 | 2 | 213 | 212 |
| form | warm | driver | 3 | 7/7 | 7/7 (65–100%) | 762.23 | 829.54 | 6 | 1929 | 5345 |
| edit | cold | fmu | 0 | 10/10 | 10/10 (72–100%) | 159.12 | 308.36 | 1 | 61 | 34 |
| edit | cold | driver | 0 | 10/10 | 10/10 (72–100%) | 1271.59 | 1306.46 | 4 | 1033 | 1999 |
| edit | warm | fmu | 0 | 10/10 | 10/10 (72–100%) | 161.49 | 177.55 | 1 | 61 | 34 |
| edit | warm | driver | 0 | 10/10 | 10/10 (72–100%) | 1116.35 | 1180.57 | 4 | 1044 | 2032 |
| export | cold | fmu | 0 | 10/10 | 10/10 (72–100%) | 299.27 | 411.59 | 3 | 274 | 507 |
| export | cold | driver | 7 | 3/3 | 3/3 (44–100%) | 2028.75 | 2070.31 | 10 | 2964 | 16876 |
| export | warm | fmu | 0 | 10/10 | 10/10 (72–100%) | 238.53 | 307.67 | 3 | 274 | 507 |
| export | warm | driver | 7 | 3/3 | 3/3 (44–100%) | 1898.25 | 1989.5 | 10 | 2975 | 16909 |

## Matched differences

FMU minus Driver, median of individual differences. Negative numbers mean less time or fewer tokens for FMU in these scripts. Only complete pairs enter.

| Task | Job | Pairs | Δ ms | Δ returned | Δ input |
|---|---|---|---|---|---|
| form | cold | 7 | -702.39 | -1716 | -5133 |
| form | warm | 7 | -685.13 | -1716 | -5133 |
| edit | cold | 10 | -1112.03 | -972 | -1965 |
| edit | warm | 10 | -994.05 | -983 | -1998 |
| export | cold | 3 | -1729.48 | -2690 | -16369 |
| export | warm | 3 | -1651.86 | -2701 | -16402 |

## Disturbances during attempts

Cells show detected / unknown counts. Setup inputs count events between jobs, including prior teardown. A restore means the foreground window needed reactivation before timing.

| Tool | Timed | pointer | key_focus | raise | input | clipboard | space | dialog | activation | Setup inputs | Restores |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fmu | 60 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 7 | 0 |
| driver | 40 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 13 | 0 |
| repeat | 20 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0 | 0 |

## Separate learned HTTP lane

Twenty independent CLI processes after tab closure. Wall time includes launch, token counting and JSON validation. The engine timer comes from the site result. No Driver comparison.

| Unavailable | Done | Clean | p50 ms | p95 ms | Calls p50 | Returned tokens p50 | Input tokens p50 | Engine p50 ms | Engine p95 ms |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 20/20 | 20/20 (84–100%) | 262.87 | 270.55 | 1 | 92 | 16 | 31.54 | 35.94 |
