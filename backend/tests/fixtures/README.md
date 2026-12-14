# Carvis acceptance evidence

Everything here and in `test_specs_v2.py` and `test_ride_height.py` is **synthetic**. The vehicle (2020
`simmotors` `qzx`; the knowledge schema reserves that make for synthetic records), the documents
(`SIM-CAPACITY-SHEET.pdf`, `SIM-CHASSIS-SHEET.pdf`), their pages, rows and SHA-256 values, and every number were
invented on 2026-12-13. They describe no real car, and the two documents do not exist. They replaced a
transcription of manuals whose usage rights are not established (`docs/architecture/12-m2-roadmap.md`,
"B7 carry-forwards"). Never ingest them into a production collection or present them as a specification.

The invented values keep the structure that the tests need:

- **Engine oil** (page 31, rows 42 and 43): cells that span both 6MT and CVT, three units in one cell, and an
  overhaul capacity as a separate operation. The US-quart number of the oil-only row (75.3) is also the litre
  number of the oil-and-filter row, so a parser that reads the wrong unit gives a plausible wrong answer.
- **Suspension height** (page 57): signed nominal values by axle and wheel size, and an asymmetric signed
  tolerance as its own record.
- Unit conversions are arithmetically correct (1 L = 1.0567 US qt = 0.8799 Imp qt; 1 in = 25.4 mm), rounded as
  printed.

Words that the product code reads stay as that code expects them: the transmissions `6MT` and `CVT`, the column
names, and phrases such as "When replacing engine oil and oil filter".

`synthetic-acceptance.json` is the acceptance suite for these records: the four oil-change variants, the five
height records, and eleven refusals. `test_specs_v2.py::test_acceptance_suite_matches_the_synthetic_records` runs it
against a local in-memory collection. Passing it says nothing about a real vehicle and does not authorize review
status or production activation: a real scope needs its own suite, bound to an original source with documented
rights and reviewed by a qualified person. Wheel-fastener and camber torque stay refusals here, because no
synthetic document supplies them.
