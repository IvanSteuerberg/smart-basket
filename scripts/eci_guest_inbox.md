# ECI online guest inbox

Use Python 3.10 or later on the computer with the project browser. Run from the repository root. This helper uses the standard library only. It never navigates ECI, calls a model or writes to the database.

```powershell
python scripts/eci_guest_inbox.py
```

Open the printed loopback address in the project browser. The default is `http://127.0.0.1:48270/`. If that port is in use, run with `--port 0` for an unused one or choose a free port with `--port 48271`. Use the printed numeric address exactly. The receiver checks the Host and the origin of the submitted form.

1. Use the authorized public supermarket listings in guest mode for 24001 or 28224. Keep the actual source label on every fragment. A single import must use one consistent postcode. Send only the public catalog fragment. Never paste cookies, network requests, browser exports, headers, account or cart information.
2. Paste the fragment in **Productos del listado** and select **Guardar copia local**. Check for **Guardado**. Use **Ctrl+C** in the terminal to stop the receiver.
3. Keep the original values and capture timestamp. The JSON object contains exactly `zone` (string `24001` or `28224`), `section` (visible heading), `total` (advertised listing count), `count` (row count), `rows`, `url` (public listing URL) and `at` (ISO timestamp with seconds and UTC offset or Z). Each row has exactly eight columns in order, `[url, name, packaging, prices, measure, titles, photo, available]`. Titles are an array of strings and availability is a JSON boolean read from the listing. Do not infer missing stock information or pad historical seven-column rows.
4. Captures under six hours old from the current Madrid day are saved in `data/eci-inbox/YYYY-MM-DD/`. Use `--root PATH` to change the parent folder. Do not submit a previous day's fragment under a new date. Identical submissions reuse the same file. Different submissions stay separate. Each form body is limited to 8,000,000 bytes including encoding. The helper uses Europe/Madrid when available, with modern EU daylight saving rules as a fallback on Windows without timezone data.

## Collecting a section

Use the eleven supermarket departments listed by the site. Check the delivery heading on every page, including after a reload. Stop on an access refusal or if the destination cannot be confirmed. Read the grid, excluding unrelated recommendations. The public listing on 29 December used these elements.

| Field | Visible source |
| --- | --- |
| Destination, section, total | “Envío a 24001” or “Envío a 28224”, the main heading and its parenthesized positive count |
| Product link and name | `ul.food-plp-main-content-grid a.food-product-preview-responsive__description` |
| Packaging, prices, unit price | Within the same list item, `.food-product-preview-responsive__sale_type`, `.food-prices` and `.food-prices__measurement-unit`. Preserve the two lines of a discounted price. |
| Offers and photo | Text of each `.food-promotional-actions__content__title` and the public SGFM image on the ECI CDN, if present. Strip query strings from public links and images. |
| Availability | An enabled “Añadir” button with no status means available. “Agotado temporalmente” in `.food-product-preview-responsive__status_flow` without an enabled add button means unavailable. Stop on ambiguous or unknown states. |

Scroll to load further rows. Save a fragment before refreshing a large grid. Resume at the last observed listing link and check that its first products overlap with the saved rows. Verify that the destination, heading and advertised total still match. If an empty count appears while rows remain on screen, discard that incomplete fragment. If the total changes, collect the affected section again in a separate directory. Never fabricate a missing page, replace a timestamp or mix incompatible fragments.

## Checking the capture

Check a single directory without starting a server. Replace the example date with the day of capture.

```powershell
python scripts/eci_guest_inbox.py --check data/eci-inbox/2026-12-29
```

The check also works on previously extracted eight-column JSON files. It groups by the Madrid date stated in each file and counts each SKU once per section, including out-of-stock cards. `agotados` counts SKUs marked unavailable at least once within the section, following the worker's conservative stock rule. `stock_discrepante` counts the subset marked both ways. `total` lists all advertised totals in ascending order and `faltan` gives the corresponding gaps. A question mark means no listing was captured. A gap of zero alone cannot prove completeness when totals or availability disagree.

Exit code 0 means every section has a single matching total and no stock conflict. Code 1 means missing sections, gaps, excess cards or disagreements. Code 2 means invalid input, unreadable files or mixed or mismatched dates. File numbers refer to alphabetical order of the JSON filenames. Inspect any inconsistencies and collect a fresh coherent listing if needed. Keep the originals and avoid editing counts or timestamps. The worker performs the final product and price validation before publication. This helper does not publish.

The final line deduplicates across departments. If repeated cards disagree on availability, run the check with `--exclude-conflicts` to use the worker's stock rule. It still reports every disagreement and fails on any count or validation error. An item with either status marked unavailable cannot be recommended. Price disagreements are always rejected by the worker. Follow the [staging and dry-run instructions](../README.md) to check prices before importing.

Run the tests with `python -B -m unittest -v scripts.test_eci_guest_inbox`. The HTTP integration test binds only to an ephemeral loopback port and writes to a temporary directory.
