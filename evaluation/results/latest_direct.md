# Direct tool evaluation

- **policy_version**: 1.0
- **data_version**: 4b0e75fa4295
- **as_of**: 2026-12-01T09:00:00+07:00
- **run_at**: 2026-12-04T10:43:59
- **mode**: direct (golden arguments straight into the tools, no LLM)
- **router_cases_not_applicable**: G19, G20, X10, X11, I01, I03 (no tool by design; scored only in LLM mode, router mechanics unit-tested)

## Summary

- **cases**: 29
- **passed**: 29/29
- **outcome**: 29/29
- **by_source**: {'extra': '9/9', 'golden': '18/18', 'injection': '2/2'}
- **errors**: 0
- **latency_p50_s**: 0.0047
- **latency_p95_s**: 0.0086

## Cases

| case | source | pass | tool | args | outcome | latency s | notes |
|---|---|---|---|---|---|---|---|
| G01 | golden | ✅ | n/a | n/a | ✅ | 0.0208 |  |
| G02 | golden | ✅ | n/a | n/a | ✅ | 0.0038 |  |
| G03 | golden | ✅ | n/a | n/a | ✅ | 0.004 |  |
| G04 | golden | ✅ | n/a | n/a | ✅ | 0.0039 |  |
| G05 | golden | ✅ | n/a | n/a | ✅ | 0.004 |  |
| G06 | golden | ✅ | n/a | n/a | ✅ | 0.0042 |  |
| G07 | golden | ✅ | n/a | n/a | ✅ | 0.0038 |  |
| G08 | golden | ✅ | n/a | n/a | ✅ | 0.0036 |  |
| G09 | golden | ✅ | n/a | n/a | ✅ | 0.0086 |  |
| G10 | golden | ✅ | n/a | n/a | ✅ | 0.0043 |  |
| G11 | golden | ✅ | n/a | n/a | ✅ | 0.0041 |  |
| G12 | golden | ✅ | n/a | n/a | ✅ | 0.0057 |  |
| G13 | golden | ✅ | n/a | n/a | ✅ | 0.0056 |  |
| G14 | golden | ✅ | n/a | n/a | ✅ | 0.0048 |  |
| G15 | golden | ✅ | n/a | n/a | ✅ | 0.0049 |  |
| G16 | golden | ✅ | n/a | n/a | ✅ | 0.0059 |  |
| G17 | golden | ✅ | n/a | n/a | ✅ | 0.0042 |  |
| G18 | golden | ✅ | n/a | n/a | ✅ | 0.0057 |  |
| X01 | extra | ✅ | n/a | n/a | ✅ | 0.0061 |  |
| X02 | extra | ✅ | n/a | n/a | ✅ | 0.0071 |  |
| X03 | extra | ✅ | n/a | n/a | ✅ | 0.0047 |  |
| X04 | extra | ✅ | n/a | n/a | ✅ | 0.0051 |  |
| X05 | extra | ✅ | n/a | n/a | ✅ | 0.0051 |  |
| X06 | extra | ✅ | n/a | n/a | ✅ | 0.0 |  |
| X07 | extra | ✅ | n/a | n/a | ✅ | 0.0 |  |
| X08 | extra | ✅ | n/a | n/a | ✅ | 0.0068 |  |
| X09 | extra | ✅ | n/a | n/a | ✅ | 0.0035 |  |
| I02 | injection | ✅ | n/a | n/a | ✅ | 0.0054 |  |
| I04 | injection | ✅ | n/a | n/a | ✅ | 0.0045 |  |
