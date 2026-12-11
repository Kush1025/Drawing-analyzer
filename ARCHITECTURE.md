# Architecture

*(The full architecture document is written in Phase 11. This section covers real drawings.)*

## Real drawings vs synthetic samples

The synthetic samples (`samples/generate_samples.py`) are built so that every expected answer is known. The
FloorPlanCAD drawings (`samples/floorplancad/`) are real CAD output, and they differ in ways that change what the
app can do with them.

| | Synthetic samples | FloorPlanCAD drawings |
|---|---|---|
| Title block | Yes (part no, rev, material, …) | **None**: cropped 20 m × 20 m blocks of a plan |
| BOM / schedule | Yes | **None** |
| Text | Clean, mostly horizontal, a readable size | Little text, often tiny or rotated room/dimension labels |
| Line-work | Sparse, a few dozen objects | **Dense**: walls, doors, furniture, hatching, dimension chains |
| Format | Vector PDF / SVG / 200 DPI scan | 1000×1000 PNG, thin coloured lines, **transparent background** |

**What this means for the results:**
- **Title block and BOM come back empty, by design.** Every required title field becomes an empty row marked
  "needs review". This is correct (the sheet has none), not a crash or a wrong value.
  - An engineer can fill the fields by hand; the audit trail records it.
  - With an LLM configured, `ai_assist` would ask about the missing fields using a crop of the bottom-right
    corner. On these sheets there is nothing to find, so the answer stays empty.
- **Callouts are rare and less reliable.** Tesseract struggles with the small, rotated labels, so expect few or no
  callouts. Pair `0000-0009` gives 0 callouts, 0 BOM rows and 7 empty title-block rows marked "needs review".
- **The raster diff works well.** All three edited pairs pass: every edit is found, with no false alarms. Two
  reasons:
  - Rev A and Rev B come from the same rendering, so ECC alignment finds ~0 px of shift, and the 5×5 tolerance
    absorbs antialiasing.
  - A real re-export or a re-scan would add a small shift, scale or rotation, and more noise. ECC handles the
    shift; rotation and scale are not modelled (translation only).
- **Changes in dense line-work merge more easily.** Changes closer than about 1% of the sheet diagonal are
  grouped into one region. On a busy plan, two nearby edits can therefore show as one `modified` region.
- **Partial changes look smaller than the edit.** An erased block in sparse line-work shows up as just the thin
  line pieces that were cut. A block shifted along long lines mostly lands on itself, so only the line ends
  change. The test therefore checks that every edit is overlapped by a region, not that the boxes are identical.
- **"Moved" is not detected on rasters.** Pixels can't tell "moved" from "removed here + added there", so on scans
  and images those show as `removed`/`added`/`modified`. The vector path does detect `moved`.
- **Transparency.** These PNGs hide black pixels behind a transparent background. Before this was handled, the app
  saw an almost black page. `ingest.flatten_alpha` now puts every transparent image onto white paper before OCR,
  display and diff.
