#!/usr/bin/env python3
"""
Convert a PayPal transactions CSV download into OFX files for GnuCash.

Output is split into multiple files, each with at most N transactions
(default 20). A zero-padded counter is inserted before the extension:

    paypal.csv  ->  out.ofx  ->  out_001.ofx, out_002.ofx, ...

Usage:
    paypal_csv_to_ofx.py input.csv output.ofx
    paypal_csv_to_ofx.py input.csv output.ofx --max 20 --account-id PAYPAL-GBP
    paypal_csv_to_ofx.py input.csv output.ofx --net        # one line per sale, net of fees
    paypal_csv_to_ofx.py input.csv output.ofx --monthfirst # US style dates (MM/DD/YYYY)
    paypal_csv_to_ofx.py input.csv output.ofx --exclude-type "Bank Deposit to PP Account"
    paypal_csv_to_ofx.py input.csv output.ofx --no-exclude-types
"""

import argparse
import csv
import re
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.sax.saxutils import escape

DEFAULT_EXCLUDED_TYPES = ["General Credit Card Deposit"]

DATE_FORMATS_DAYFIRST = ["%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%m-%Y"]
DATE_FORMATS_MONTHFIRST = ["%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"]

# Header aliases (PayPal has changed column names over the years).
COLUMNS = {
    "date": ["Date"],
    "time": ["Time"],
    "name": ["Name"],
    "type": ["Type", "Description"],
    "status": ["Status"],
    "currency": ["Currency"],
    "gross": ["Gross", "Amount"],
    "fee": ["Fee", "Fees"],
    "net": ["Net", "Total"],
    "txn_id": ["Transaction ID"],
    "item": ["Item Title"],
    "subject": ["Subject"],
    "note": ["Note"],
}


def clean_header(h):
    return h.strip().lstrip("\ufeff").strip('"')


def build_column_map(fieldnames):
    lookup = {clean_header(f).lower(): f for f in fieldnames}
    cmap = {}
    for key, aliases in COLUMNS.items():
        for alias in aliases:
            if alias.lower() in lookup:
                cmap[key] = lookup[alias.lower()]
                break
    missing = [k for k in ("date", "gross", "txn_id") if k not in cmap]
    if missing:
        sys.exit(f"Error: CSV is missing required column(s): {', '.join(missing)}")
    return cmap


def parse_amount(text):
    """Parse '1,234.56', '-12.30', '(5.00)' etc. into Decimal."""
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


def parse_datetime(date_s, time_s, monthfirst):
    formats = DATE_FORMATS_MONTHFIRST if monthfirst else DATE_FORMATS_DAYFIRST
    d = None
    for fmt in formats:
        try:
            d = datetime.strptime(date_s.strip(), fmt)
            break
        except ValueError:
            continue
    if d is None:
        raise ValueError(f"Unrecognised date: {date_s!r}")
    if time_s:
        try:
            t = datetime.strptime(time_s.strip(), "%H:%M:%S")
            d = d.replace(hour=t.hour, minute=t.minute, second=t.second)
        except ValueError:
            pass
    return d


def ofx_text(s, limit=None):
    s = re.sub(r"\s+", " ", (s or "")).strip()
    if limit:
        s = s[:limit]
    return escape(s)


def read_transactions(path, monthfirst, include_all, use_net, excluded_types):
    txns = []
    skipped = 0
    excluded = 0
    excluded_lower = {t.strip().lower() for t in excluded_types}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            sys.exit("Error: input file appears to be empty.")
        cmap = build_column_map(reader.fieldnames)

        def get(row, key):
            col = cmap.get(key)
            return (row.get(col) or "").strip() if col else ""

        for lineno, row in enumerate(reader, start=2):
            if not any(row.values()):
                continue
            if get(row, "type").lower() in excluded_lower:
                excluded += 1
                continue
            status = get(row, "status")
            if not include_all and status and status.lower() != "completed":
                skipped += 1
                continue
            try:
                when = parse_datetime(get(row, "date"), get(row, "time"), monthfirst)
                gross = parse_amount(get(row, "gross"))
                if "net" in cmap and get(row, "net"):
                    net = parse_amount(get(row, "net"))
                    fee = net - gross  # robust to PayPal's fee sign conventions
                else:
                    fee = -abs(parse_amount(get(row, "fee"))) if "fee" in cmap else Decimal("0")
                    net = gross + fee
            except ValueError as e:
                sys.exit(f"Error on CSV line {lineno}: {e}")

            txn_id = get(row, "txn_id") or f"line{lineno}"
            currency = (get(row, "currency") or "GBP").upper()
            name = get(row, "name") or get(row, "type") or "PayPal"
            memo_parts = [get(row, "type"), get(row, "item"),
                          get(row, "subject"), get(row, "note")]
            memo = " | ".join(p for p in dict.fromkeys(memo_parts) if p)

            if use_net:
                if net != 0:
                    txns.append(dict(when=when, amount=net, id=txn_id,
                                     name=name, memo=memo, cur=currency,
                                     kind="CREDIT" if net > 0 else "DEBIT"))
            else:
                if gross != 0:
                    txns.append(dict(when=when, amount=gross, id=txn_id,
                                     name=name, memo=memo, cur=currency,
                                     kind="CREDIT" if gross > 0 else "DEBIT"))
                if fee != 0:
                    txns.append(dict(when=when, amount=fee, id=f"{txn_id}-FEE",
                                     name="PayPal fee", memo=f"Fee for {name}",
                                     cur=currency, kind="SRVCHG"))
    if excluded:
        print(f"Excluded {excluded} row(s) by transaction type.")
    if skipped:
        print(f"Skipped {skipped} non-completed row(s) (use --include-all to keep).")
    txns.sort(key=lambda t: (t["when"], t["id"]))
    return txns


def render_ofx(txns, currency, account_id, bank_id):
    now = datetime.now().strftime("%Y%m%d%H%M%S")
    start = txns[0]["when"].strftime("%Y%m%d%H%M%S")
    end = txns[-1]["when"].strftime("%Y%m%d%H%M%S")
    lines = [
        "OFXHEADER:100", "DATA:OFXSGML", "VERSION:102", "SECURITY:NONE",
        "ENCODING:USASCII", "CHARSET:1252", "COMPRESSION:NONE",
        "OLDFILEUID:NONE", "NEWFILEUID:NONE", "",
        "<OFX>",
        "<SIGNONMSGSRSV1><SONRS>",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        f"<DTSERVER>{now}", "<LANGUAGE>ENG",
        "</SONRS></SIGNONMSGSRSV1>",
        "<BANKMSGSRSV1><STMTTRNRS>",
        "<TRNUID>1",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        "<STMTRS>",
        f"<CURDEF>{currency}",
        f"<BANKACCTFROM><BANKID>{ofx_text(bank_id)}<ACCTID>{ofx_text(account_id)}"
        "<ACCTTYPE>CHECKING</BANKACCTFROM>",
        f"<BANKTRANLIST><DTSTART>{start}<DTEND>{end}",
    ]
    for t in txns:
        lines += [
            "<STMTTRN>",
            f"<TRNTYPE>{t['kind']}",
            f"<DTPOSTED>{t['when'].strftime('%Y%m%d%H%M%S')}",
            f"<TRNAMT>{t['amount']:.2f}",
            f"<FITID>{ofx_text(t['id'])}",
            f"<NAME>{ofx_text(t['name'], 32)}",
        ]
        if t["memo"]:
            lines.append(f"<MEMO>{ofx_text(t['memo'], 255)}")
        lines.append("</STMTTRN>")
    lines += ["</BANKTRANLIST>", "</STMTRS>", "</STMTTRNRS></BANKMSGSRSV1>", "</OFX>", ""]
    return "\n".join(lines)


def numbered_path(base, index, multi_currency_tag=None):
    p = Path(base)
    stem = p.stem + (f"_{multi_currency_tag}" if multi_currency_tag else "")
    return p.with_name(f"{stem}_{index:03d}{p.suffix or '.ofx'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="PayPal CSV transactions download")
    ap.add_argument("output", help="Output OFX file name (a number is inserted)")
    ap.add_argument("--max", type=int, default=20, dest="max_per_file",
                    help="Max transactions per output file (default 20)")
    ap.add_argument("--account-id", default="PAYPAL", help="OFX ACCTID (default PAYPAL)")
    ap.add_argument("--bank-id", default="PAYPAL", help="OFX BANKID (default PAYPAL)")
    ap.add_argument("--net", action="store_true",
                    help="Use net amount (no separate fee transactions)")
    ap.add_argument("--monthfirst", action="store_true",
                    help="Dates are MM/DD/YYYY (default is DD/MM/YYYY)")
    ap.add_argument("--exclude-type", action="append", metavar="TYPE",
                    help="Transaction type to leave out (repeatable; replaces the default "
                         f"of {DEFAULT_EXCLUDED_TYPES[0]!r})")
    ap.add_argument("--no-exclude-types", action="store_true",
                    help="Don't exclude any transaction types")
    ap.add_argument("--include-all", action="store_true",
                    help="Include non-completed transactions")
    args = ap.parse_args()

    if args.max_per_file < 1:
        sys.exit("Error: --max must be at least 1")

    if args.no_exclude_types:
        excluded_types = []
    else:
        excluded_types = args.exclude_type or DEFAULT_EXCLUDED_TYPES

    txns = read_transactions(args.input, args.monthfirst, args.include_all,
                             args.net, excluded_types)
    if not txns:
        sys.exit("No transactions to write.")

    # An OFX statement has a single currency, so group by currency first.
    by_cur = {}
    for t in txns:
        by_cur.setdefault(t["cur"], []).append(t)
    multi = len(by_cur) > 1

    written = 0
    for cur, items in by_cur.items():
        for n, i in enumerate(range(0, len(items), args.max_per_file), start=1):
            chunk = items[i:i + args.max_per_file]
            acct = f"{args.account_id}-{cur}" if multi else args.account_id
            out = numbered_path(args.output, n, cur if multi else None)
            out.write_text(render_ofx(chunk, cur, acct, args.bank_id),
                           encoding="cp1252", errors="replace", newline="\n")
            print(f"Wrote {out} ({len(chunk)} transactions)")
            written += 1
    print(f"Done: {len(txns)} transactions in {written} file(s).")


if __name__ == "__main__":
    main()
