# SET_1 Hostalen HDPE Golden Fixture

This fixture captures the expected broker-style outcome for the SET_1 customs pack without storing the source PDFs or requiring live OCR, LLM, TARIC, or customs API calls.

The motivating document pack contains Hostalen CRP 100 Black described commercially as `PE - HDPE PIPE - HOSTALEN CRP100 BLACK`. In context, `PIPE` is not enough to classify the goods as finished plastic pipe: the decisive evidence shows HDPE/polyethylene material in bags on pallets, with 935 bags, 17 pallets, net weight 23,375 kg, gross weight 23,923 kg, density about 0.959 g/cm3, and document-supplied HS/CN evidence `39012090`.

Expected broker outcome:

- Classification: `3901209000`.
- Rejected alternative: `3917211010`, because the pack lacks finished pipe dimensions, piece counts, coils, bundles, lengths, or diameters.
- Origin country: Germany, normalized to `DE`.
- Valuation: `25712.50 EUR` under Method A / transaction value.
- Incoterm: DAP Sofia, with a non-blocking warning that no separable post-border deduction is evidenced.

The A.TR documents are included as movement/free-circulation evidence only. They must not be treated as proof that the product origin is Turkey.
