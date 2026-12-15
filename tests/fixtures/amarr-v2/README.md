# Amarr v2 pricing regression

This fixture preserves the reference batch from the original Multisell design. Public ESI order data comes from Amarr on 2026-12-14 around 23:41 UTC. The regional history windows end on 2026-12-13. Three listed quantities were reconciled manually and are stored as counts without order or character identifiers.

`inventory.tsv` contains the exact input. `market.json` contains the best external bid, total external sell volume, and every ask level through the depth anchor. The test puts sell volume omitted from the price levels above the anchor so it contributes to the depth probe without affecting the candidate queue. The history fields provide the medians, median absolute deviation, and recent volume that the price selector needs. The fixture has no daily trade records.

`expected.txt` contains the exact import including the final newline. The 13 rows total 410,268,500 ISK gross. This test isolates candidate selection with the historical settings. It supplies no importer ceiling or added economic floors and explicitly enables the optimistic fallback for PPD Fullerene Fibers. The test checks that PPD exceeds the balanced horizon without that option. Separate tests cover the current guards and CLI export policy.
