"""Generate one QR code and one Code 128 barcode per inventory batch.

    python generate_qr_codes.py                # mint missing tags, then write the images
    python generate_qr_codes.py --list         # show the tag registry without writing files
    python generate_qr_codes.py --scale 14     # larger modules for a big printed label
    python generate_qr_codes.py --no-barcodes  # QR codes only

Both symbols carry the same short code (``LP-0001``), so a phone camera and a
handheld laser gun resolve to the same database row. Everything else — product
text, dimensions, weight, stock — is looked up from SQLite at scan time, so a
label stays valid even after the underlying data changes.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import barcodes, qr_codes, qr_inventory  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate QR codes for the LoadPlanner inventory.")
    parser.add_argument("--out", default=str(qr_codes.QR_DIR), help="Output directory (default: qr_codes/)")
    parser.add_argument("--scale", type=int, default=10, help="Pixels per QR module (default: 10)")
    parser.add_argument("--list", action="store_true", help="List the tag registry and exit")
    parser.add_argument("--no-sync", action="store_true", help="Do not mint tags for untagged batches")
    parser.add_argument("--no-barcodes", action="store_true", help="Skip the Code 128 barcodes")
    parser.add_argument("--symbology", default="code128", choices=list(barcodes.SYMBOLOGIES),
                        help="1D symbology to render (default: code128)")
    args = parser.parse_args()

    qr_inventory.init_qr_schema()

    if not args.no_sync and not args.list:
        result = qr_inventory.sync_tags_from_inventory()
        print(f"Tag sync: {result['created_count']} created, {result['total_tags']} total")

    tags = qr_inventory.list_tags(10000)
    if not tags:
        print("No inventory batches found — import inventory first, then rerun.")
        return 1

    if args.list:
        width = max(len(t["code"]) for t in tags)
        print(f"{'CODE'.ljust(width)}  {'STOCK'.rjust(5)}  PRODUCT")
        for tag in tags:
            linked = f"  [barcode {tag['barcode']}]" if tag.get("barcode") else ""
            print(f"{tag['code'].ljust(width)}  {str(tag['stock']).rjust(5)}  {tag['label']}{linked}")
        print(f"\n{len(tags)} tag(s)")
        return 0

    available, message = qr_codes.generation_available()
    if not available:
        print(message, file=sys.stderr)
        return 2

    codes = [t["code"] for t in tags]
    out_dir = Path(args.out)
    written = qr_codes.write_qr_files(codes, out_dir=out_dir, scale=args.scale)
    print(f"Wrote {len(written)} QR image(s) to {out_dir.resolve()}")
    for path in written[:10]:
        print(f"  {path.name}")
    if len(written) > 10:
        print(f"  … and {len(written) - 10} more")

    if args.no_barcodes:
        return 0

    barcode_ok, barcode_message = barcodes.generation_available()
    if not barcode_ok:
        print(f"\nSkipping barcodes — {barcode_message}", file=sys.stderr)
        return 0

    barcode_dir = out_dir / "barcodes"
    bars = barcodes.write_barcode_files(codes, out_dir=barcode_dir, symbology=args.symbology)
    print(f"Wrote {len(bars)} {args.symbology} barcode(s) to {barcode_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
