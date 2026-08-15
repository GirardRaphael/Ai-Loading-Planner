# Smart Inventory QR & Barcode

Camera-driven inventory identification for the operator (employee) side of
LoadPlanner Pro.

```
QR code / barcode  →  camera  →  SQLite lookup  →  product sheet
                                        ↓
                              stock IN / OUT  →  transaction history  →  dashboard
```

---

## 1. Where it lives

| Surface | Path | Who |
|---|---|---|
| Scanner, camera settings, stock moves, history, dashboard | `/operator` → **Scan QR** | Operator (PIN) |
| Pick-list verification by scan | `/operator` → plan view → **Scan to Verify** | Operator (PIN) |
| Printable label sheet | `/qr-labels` | Admin / dispatcher |
| Offline label generation | `python generate_qr_codes.py` | Anyone with the repo |

The scanner opens as a full-screen overlay from the operator header, so it is
reachable both before a container is chosen and while a load is in progress.

---

## 2. What a label carries

A label carries **only its short code** — `LP-0001` — printed twice:

* as a **QR code**, for a phone or webcam;
* as a **Code 128 barcode** with the identical value, for a handheld laser gun.

Price, dimensions, weight and stock live in SQLite. That is why a label never
has to be reprinted when the data behind it changes.

A tag can also carry a **linked barcode**: the supplier's existing EAN-13 or
Code 128 already stuck on the roll. Scanning it resolves to the same product.

---

## 3. Data model

`qr_tags` — the registry. One row per inventory batch, keyed on the business
key `(roll_id, lot, order_no)` rather than an `inventory_records.id`, because a
full inventory re-import deletes and recreates those rows. Tags survive.

| Column | Meaning |
|---|---|
| `code` | Primary key, the QR/Code 128 payload — `LP-0001` |
| `roll_id`, `lot`, `order_no` | Business key into `inventory_records` |
| `label`, `category` | Human-readable product text |
| `diameter_cm`, `width_cm`, `weight_kg_per_roll`, `weight_unit` | Spec snapshot, used to rebuild a batch that was drained to zero |
| `received_date` | First receipt |
| `barcode` | Optional linked supplier barcode (unique when non-empty) |

`stock_transactions` — the journal. One row per accepted movement.

| Column | Meaning |
|---|---|
| `code`, `roll_id`, `lot`, `order_no` | What moved |
| `type` | `IN` or `OUT` (enforced by a CHECK constraint) |
| `quantity` | Strictly positive (CHECK constraint) |
| `qty_before`, `qty_after` | Stock either side of the move |
| `operator_name`, `note`, `created_at` | Who, why, when (UTC) |

Stock itself is never duplicated — it stays in `inventory_records`, so the QR
feature and the loading planner always agree on what is on the floor.

---

## 4. Business rules

Enforced in `core/qr_inventory.apply_movement`, inside a single
`BEGIN IMMEDIATE` transaction — never in the UI alone:

* quantity must be a whole number greater than zero;
* an `OUT` can never drive the stock below zero;
* an `OUT` consumes the oldest batch first (FIFO);
* an `IN` on a batch that was drained to zero rebuilds it from the tag snapshot;
* every accepted movement writes exactly one transaction row;
* a refused movement changes nothing at all.

**Scanning never moves stock.** A scan performs a read-only lookup; only an
explicit *Stock In* / *Stock Out* press writes. That, plus the client-side
duplicate lock, is why a label left sitting in front of the camera cannot
produce repeated transactions.

---

## 5. Decoding

| Layer | Engine | Formats |
|---|---|---|
| Browser (preferred) | `BarcodeDetector` | Whatever the browser supports, filtered to the chosen symbology set |
| Server fallback | `zxing-cpp` | QR + Code 128, Code 39, EAN-13/8, UPC-A/E, ITF, Codabar, Data Matrix |
| Server fallback (thin install) | OpenCV `QRCodeDetector` | QR only |

`BarcodeDetector` is absent on desktop Chrome/Edge for Windows, so the server
path is the one that normally runs there: the page posts a JPEG frame to
`POST /qr/decode` and gets back the payload plus its symbology. The server tries
the raw frame, then a histogram-equalised copy, then a 2× upscale, stopping at
the first pass that reads.

A USB or Bluetooth barcode gun needs none of this — it types into the manual
entry box and presses Enter.

---

## 6. Camera settings

Persisted per browser in `localStorage` under `lp_qr_camera_settings`.

| Setting | Effect |
|---|---|
| Camera | Pick a specific `deviceId`, or Automatic |
| Preferred lens | `environment` / `user`, used when the camera is Automatic |
| Resolution | 640×480, 1280×720 or 1920×1080 (ideal, not exact) |
| Symbologies | QR only · QR + barcodes · barcodes only |
| Decoder | Automatic · browser · server |
| Scan rate | 100–1000 ms between decode attempts |
| Duplicate lock | 0.5–10 s before the same payload can fire again |
| Zoom / Torch | Shown only when the live track reports the capability |
| Beep · Vibrate · Mirror | Feedback and preview preferences |
| Auto look-up | Resolve immediately, or wait for a confirmation press |

Device, lens, resolution, symbology and decoder changes reopen the camera
(debounced); everything else applies to the live track without interruption.

---

## 7. Error handling

| Situation | Behaviour |
|---|---|
| Unknown code | "Product not found", HTTP 200 — plus an offer to link it to a product |
| Insufficient stock | Movement refused, HTTP 400, stock untouched |
| Quantity ≤ 0 or not whole | Refused client-side and server-side |
| Camera permission denied | Explicit message naming the address-bar permission |
| No camera / camera in use / not HTTPS | Distinct message per `getUserMedia` error |
| Unreadable frame | Ignored; the loop keeps scanning |
| Pinned camera disappeared | Falls back to Automatic and retries once |
| Missing Python dependency | HTTP 503 with the exact `pip install` command |

---

## 8. API

| Method | Path | Auth |
|---|---|---|
| `GET` | `/qr/capabilities` | — |
| `GET` | `/qr/tags?limit=` | — |
| `POST` | `/qr/tags/sync` | Operator PIN or admin |
| `POST` | `/qr/tags` | Admin |
| `DELETE` | `/qr/tags/{code}` | Admin |
| `POST` | `/qr/tags/{code}/barcode` | Operator PIN or admin |
| `DELETE` | `/qr/tags/{code}/barcode?operator_pin=` | Operator PIN or admin |
| `GET` | `/qr/lookup?code=` | — |
| `POST` | `/qr/stock` | Operator PIN or admin |
| `GET` | `/qr/transactions?limit=&code=` | — |
| `GET` | `/qr/metrics` | — |
| `GET` | `/qr/image/{code}.png?scale=&border=` | — |
| `GET` | `/qr/barcode/{code}.png?symbology=&scale=` | — |
| `POST` | `/qr/decode?one_d=` | — |
| `POST` | `/qr/export` | Operator PIN or admin |

Writes answer **403**, not 401, on a bad PIN: the shared fetch client treats 401
as an expired dashboard session and redirects to `/login`, which would throw an
operator out of a half-finished load.

---

## 9. Dashboard indicators

Computed straight from SQLite by `core/qr_inventory.metrics()`:

tagged products · units in stock · tags at zero · total weight (stock × weight
per roll) · movements today (with units in/out) · movements all-time · last
movement · inventory batches still without a tag.

---

## 10. Running it

```bash
pip install -r requirements.txt
python -m uvicorn app.main:app --reload      # http://localhost:8000
```

The camera needs a secure context: `http://localhost` counts, a bare LAN IP over
plain HTTP does not.

Then:

1. Import inventory (Inventory page).
2. Open **/qr-labels** → *Generate Missing Codes* → *Print Sheet*
   (or `python generate_qr_codes.py` to write `qr_codes/*.png` and
   `qr_codes/barcodes/*.png`).
3. Tape a label on each roll — or just show it on a second screen.
4. Open **/operator**, enter a PIN, press **Scan QR**, allow the camera.
5. Present a label → product sheet appears → record a movement.
6. Check the **History** and **Dashboard** tabs.

---

## 11. Tests

```bash
python -m pytest tests/test_qr_inventory.py -v
```

Covers the mandatory scenarios and then some: valid scan, unknown code, stock
in, stock out, oversized out, non-positive quantity, repeated scans producing no
transaction, two distinct products, on-disk persistence across a restart,
dashboard consistency, drain-to-zero-and-restock, payload normalisation,
reservations, history ordering and filtering, QR and barcode image round trips,
and every linked-barcode rule.

---

## 12. Known limits

* The QR payload is not signed — anyone can print an `LP-0001` label. Fine for a
  closed warehouse floor, not for anything adversarial.
* Two operators moving the same batch at the same instant serialise on SQLite's
  write lock; the second write sees the first one's result, but neither operator
  is told the other was there.
* `qr_tags.received_date` is a snapshot taken when the tag was minted, so a
  batch rebuilt by a later `IN` inherits the original receipt date.
* The stock a `Finish Load` consumes is *not* journalled in
  `stock_transactions` — it flows through the existing loading-completion path.
  Scan verification during a load is therefore read-only on purpose, so a roll
  is never counted out twice.
