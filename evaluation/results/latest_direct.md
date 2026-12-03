# Direct tool evaluation

- **policy_version**: 1.0
- **data_version**: 4b0e75fa4295
- **as_of**: 2026-12-01T09:00:00+07:00
- **run_at**: 2026-12-03T16:19:48
- **mode**: direct (golden arguments straight into the tools, no LLM)
- **router_cases_not_applicable**: G19, G20, X10, X11, I01, I03 (no tool by design; scored only in LLM mode, router mechanics unit-tested)

## Summary

- **cases**: 29
- **passed**: 29/29
- **outcome**: 29/29
- **by_source**: {'extra': '9/9', 'golden': '18/18', 'injection': '2/2'}
- **errors**: 0
- **latency_p50_s**: 0.0046
- **latency_p95_s**: 0.008

## Cases

| case | source | pass | tool | args | outcome | latency s | notes |
|---|---|---|---|---|---|---|---|
| G01 | golden | ✅ | n/a | n/a | ✅ | 0.0054 |  |
| G02 | golden | ✅ | n/a | n/a | ✅ | 0.0038 |  |
| G03 | golden | ✅ | n/a | n/a | ✅ | 0.0037 |  |
| G04 | golden | ✅ | n/a | n/a | ✅ | 0.0035 |  |
| G05 | golden | ✅ | n/a | n/a | ✅ | 0.0033 |  |
| G06 | golden | ✅ | n/a | n/a | ✅ | 0.0031 |  |
| G07 | golden | ✅ | n/a | n/a | ✅ | 0.0033 |  |
| G08 | golden | ✅ | n/a | n/a | ✅ | 0.0035 |  |
| G09 | golden | ✅ | n/a | n/a | ✅ | 0.0084 |  |
| G10 | golden | ✅ | n/a | n/a | ✅ | 0.0042 |  |
| G11 | golden | ✅ | n/a | n/a | ✅ | 0.0037 |  |
| G12 | golden | ✅ | n/a | n/a | ✅ | 0.0054 |  |
| G13 | golden | ✅ | n/a | n/a | ✅ | 0.0054 |  |
| G14 | golden | ✅ | n/a | n/a | ✅ | 0.0046 |  |
| G15 | golden | ✅ | n/a | n/a | ✅ | 0.0047 |  |
| G16 | golden | ✅ | n/a | n/a | ✅ | 0.0052 |  |
| G17 | golden | ✅ | n/a | n/a | ✅ | 0.0044 |  |
| G18 | golden | ✅ | n/a | n/a | ✅ | 0.0053 |  |
| X01 | extra | ✅ | n/a | n/a | ✅ | 0.0059 |  |
| X02 | extra | ✅ | n/a | n/a | ✅ | 0.0065 |  |
| X03 | extra | ✅ | n/a | n/a | ✅ | 0.0046 |  |
| X04 | extra | ✅ | n/a | n/a | ✅ | 0.0052 |  |
| X05 | extra | ✅ | n/a | n/a | ✅ | 0.0055 |  |
| X06 | extra | ✅ | n/a | n/a | ✅ | 0.0 |  |
| X07 | extra | ✅ | n/a | n/a | ✅ | 0.0 |  |
| X08 | extra | ✅ | n/a | n/a | ✅ | 0.008 |  |
| X09 | extra | ✅ | n/a | n/a | ✅ | 0.0046 |  |
| I02 | injection | ✅ | n/a | n/a | ✅ | 0.0066 |  |
| I04 | injection | ✅ | n/a | n/a | ✅ | 0.0057 |  |
