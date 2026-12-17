# Recorded parser responses (synthetic)

`llamaparse-sim-one.json` has the shape of `LlamaParse.aget_json` (llama-parse 0.6.94: a list of results, each with
`pages` of `page`, `md` and `success`). It was **written by hand for CARVIS on 2026-12-17**, not recorded from the
service: no source was sent anywhere and no account or key was used. The SimMotors Sim One, its manual, its pages and every
value are invented (the reserved fictional make `simmotors`). The adapter's tests replay it through an injected client;
it proves the adapter's handling of that shape, not the live service's behaviour, which still needs an approved live run.
