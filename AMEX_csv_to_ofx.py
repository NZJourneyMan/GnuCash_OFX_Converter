#!/usr/bin/env python3
"""
Convert an American Express (UK) CSV statement download into OFX files for GnuCash.

Output is split into multiple files, each with at most N transactions
(default 20). A zero-padded counter is inserted before the extension:

    out.ofx  ->  out_001.ofx, out_002.ofx, ...

Amex shows purchases as positive amounts and payments/refunds as negative.
GnuCash expects the opposite for a credit card account (purchases negative),
so amounts are sign-flipped on the way out.

Usage:
    amex_csv_to_ofx.py input.csv output.ofx
    amex_csv_to_ofx.py input.csv output.ofx --max 20 --account-id AMEX
    amex_csv_to_ofx.py input.csv output.ofx --monthfirst   # MM/DD/YYYY dates
"""

import argparse
import csv
import hashlib
import re
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.sax.saxutils import escape

DATE_FORMATS_DAYFIRST = ["%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%m-%Y"]
DATE_FORMATS_MONTHFIRST = ["%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"]

COLUMNS = {
    "date": ["Date"],
    "desc": ["Description"],
    "member": ["Card Member"],
    "amount": ["Amount"],
    "reference": ["Reference"],
    "category": ["Category"],
    "statement_as": ["Appears On Your Statement As"],
}


def clean_header(h):
    return (h or "").strip().lstrip("\ufeff").strip('"')


def build_column_map(fieldnames):
    lookup = {clean_header(f).lower(): f for f in fieldnames}
    cmap = {}
    for key, aliases in COLUMNS.items():
        for alias in aliases:
            if alias.lower() in lookup:
                cmap[key] = lookup[alias.lower()]
                break
    missing = [k for k in ("date", "amount") if k not in cmap]
    if missing:
        sys.exit(f"Error: CSV is missing required column(s): {', '.join(missing)}")
    return cmap


def parse_amount(text):
    t = (text or "").strip().replace(",", "").replace("\u00a0", "")
    if not t:
        return Decimal("0")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"Bad amount: {text!r}")
    return -d if neg else d


def parse_date(text, monthfirst):
    formats = DATE_FORMATS_MONTHFIRST if monthfirst else DATE_FORMATS_DAYFIRST
    for fmt in formats:
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {text!r}")


def squash(s):
    """Collapse whitespace/newlines (Amex fields can contain line breaks)."""
    return re.sub(r"\s+", " ", (s or "")).strip()


def ofx_text(s, limit=None):
    s = squash(s)
    if limit:
        s = s[:limit]
    return escape(s)


def read_transactions(path, monthfirst):
    txns = []
    seen_ids = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            sys.exit("Error: input file appears to be empty.")
        cmap = build_column_map(reader.fieldnames)

        def get(row, key):
            col = cmap.get(key)
            return squash(row.get(col)) if col else ""

        for rownum, row in enumerate(reader, start=1):
            if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
                continue
            try:
                when = parse_date(get(row, "date"), monthfirst)
                amex_amount = parse_amount(get(row, "amount"))
            except ValueError as e:
                sys.exit(f"Error on data row {rownum}: {e}")

            amount = -amex_amount  # flip sign for a GnuCash liability account
            if amount == 0:
                continue

            desc = get(row, "desc") or get(row, "statement_as") or "AMEX"
            member = get(row, "member")
            category = get(row, "category")

            # Reference looks like 'AT262050049000010116871' (with quotes).
            ref = get(row, "reference").strip("'\" ")
            if not ref:
                key = f"{when:%Y%m%d}|{desc}|{amex_amount}|{member}|{rownum}"
                ref = "H" + hashlib.sha1(key.encode()).hexdigest()[:20].upper()
            # Guard against duplicate references inside one download.
            n = seen_ids.get(ref, 0)
            seen_ids[ref] = n + 1
            fitid = ref if n == 0 else f"{ref}-{n + 1}"

            memo = " | ".join(p for p in (desc, member, category) if p)
            txns.append(dict(when=when, amount=amount, id=fitid, name=desc,
                             memo=memo, kind="CREDIT" if amount > 0 else "DEBIT"))

    txns.sort(key=lambda t: t["when"])  # stable: keeps file order within a day
    return txns


def render_ofx(txns, currency, account_id):
    now = datetime.now().strftime("%Y%m%d%H%M%S")
    # Noon avoids date shifts if an importer applies a timezone offset.
    start = txns[0]["when"].strftime("%Y%m%d120000")
    end = txns[-1]["when"].strftime("%Y%m%d120000")
    lines = [
        "OFXHEADER:100", "DATA:OFXSGML", "VERSION:102", "SECURITY:NONE",
        "ENCODING:USASCII", "CHARSET:1252", "COMPRESSION:NONE",
        "OLDFILEUID:NONE", "NEWFILEUID:NONE", "",
        "<OFX>",
        "<SIGNONMSGSRSV1><SONRS>",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        f"<DTSERVER>{now}", "<LANGUAGE>ENG",
        "</SONRS></SIGNONMSGSRSV1>",
        "<CREDITCARDMSGSRSV1><CCSTMTTRNRS>",
        "<TRNUID>1",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        "<CCSTMTRS>",
        f"<CURDEF>{currency}",
        f"<CCACCTFROM><ACCTID>{ofx_text(account_id)}</CCACCTFROM>",
        f"<BANKTRANLIST><DTSTART>{start}<DTEND>{end}",
    ]
    for t in txns:
        lines += [
            "<STMTTRN>",
            f"<TRNTYPE>{t['kind']}",
            f"<DTPOSTED>{t['when'].strftime('%Y%m%d120000')}",
            f"<TRNAMT>{t['amount']:.2f}",
            f"<FITID>{ofx_text(t['id'])}",
            f"<NAME>{ofx_text(t['name'], 32)}",
        ]
        if t["memo"]:
            lines.append(f"<MEMO>{ofx_text(t['memo'], 255)}")
        lines.append("</STMTTRN>")
    lines += ["</BANKTRANLIST>", "</CCSTMTRS>", "</CCSTMTTRNRS></CREDITCARDMSGSRSV1>",
              "</OFX>", ""]
    return "\n".join(lines)


def numbered_path(base, index):
    p = Path(base)
    return p.with_name(f"{p.stem}_{index:03d}{p.suffix or '.ofx'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Amex CSV statement download")
    ap.add_argument("output", help="Output OFX file name (a number is inserted)")
    ap.add_argument("--max", type=int, default=20, dest="max_per_file",
                    help="Max transactions per output file (default 20)")
    ap.add_argument("--account-id", default="AMEX", help="OFX ACCTID (default AMEX)")
    ap.add_argument("--currency", default="GBP", help="OFX CURDEF (default GBP)")
    ap.add_argument("--monthfirst", action="store_true",
                    help="Dates are MM/DD/YYYY (default is DD/MM/YYYY)")
    args = ap.parse_args()

    if args.max_per_file < 1:
        sys.exit("Error: --max must be at least 1")

    txns = read_transactions(args.input, args.monthfirst)
    if not txns:
        sys.exit("No transactions to write.")

    files = 0
    for n, i in enumerate(range(0, len(txns), args.max_per_file), start=1):
        chunk = txns[i:i + args.max_per_file]
        out = numbered_path(args.output, n)
        out.write_text(render_ofx(chunk, args.currency.upper(), args.account_id),
                       encoding="cp1252", errors="replace", newline="\n")
        print(f"Wrote {out} ({len(chunk)} transactions)")
        files += 1
    print(f"Done: {len(txns)} transactions in {files} file(s).")


if __name__ == "__main__":
    main()
