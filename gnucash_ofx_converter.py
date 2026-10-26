#!/usr/bin/env python3
# pyright: strict
"""
Combined GnuCash OFX converter for Amex, PayPal and First Direct (Current and Savings).

Requires Python 3.9 or later and PyYAML (pip install pyyaml).

=====================================================================
FIRST-TIME SETUP
=====================================================================
1. Put this script somewhere permanent, e.g. C:/Tools/gnucash_ofx_converter.py
2. Run it once with no arguments:

       python gnucash_ofx_converter.py

   It creates a default, fully commented config file, gnucash_ofx_config.yaml,
   in the same folder as the script, then stops. (Use --config to keep it elsewhere.)
3. Edit the config file (see CONFIG FILE below). At minimum set input_dir to
   the folder your browser downloads into, and check the account IDs.
4. Run the script again. The first time an account is processed there is no
   history, so it needs a starting point:
     - If start_date is set in the config (e.g. 01/11/2025) it uses that for
       every account. For Amex the first statement requested is the one that
       contains the start date (statements run from about the 24th to the 23rd/24th), so it may include
       a few days before the start date.
     - If start_date is blank it asks for each account instead: for First
       Direct and PayPal, the date of the last transaction already imported into
       GnuCash (DD/MM/YYYY); for Amex, the closing month of the last statement
       already imported (MM/YYYY). Press Enter to skip an account.
   The starting point is then saved in the state file.

=====================================================================================================================================
CONFIG FILE (gnucash_ofx_config.yaml)
=====================================================================
The generated file carries comments explaining every setting; this is the
summary. Any setting you leave out takes the default. Relative paths are
relative to the folder holding the config file.

  transactions_per_file       Maximum transactions in each OFX file (default 20).
  input_dir                   Folder where you save the downloads (default ".").
  output_dir                  Folder the OFX files are written to (default "ofx_output").
  state_file                  Where progress is remembered (default "gnucash_ofx_state.json").
  archive_processed_inputs    true: move processed downloads into input_dir/processed/
                              after a successful run. false: leave them where they are.
  start_date                  Where to start the first time an account is processed, as
                              DD/MM/YYYY (e.g. 01/11/2025). Blank: ask instead. Only used for
                              accounts with no history in the state file.
  accounts                    One block per account, with these keys:
      amex                    account_id
      paypal                  bank_id, account_id, exclude_types
      firstdirect_current     bank_id, account_id, file_code
      firstdirect_savings     bank_id, account_id, file_code

  account_id / bank_id        Written into the OFX file. GnuCash uses them to match each
                              import to the right account, so DON'T change them once you
                              have imported, or GnuCash will treat the account as new.
  exclude_types               PayPal "Type" values to leave out, e.g.
                              ["Bank Deposit to PP Account"]. An empty list [] means
                              include everything (default).
  file_code                   The last four digits in the First Direct file name
                              (DDMMYYYY_1170.json -> "1170"). This is how the script tells
                              the Current download from the Savings one.

YAML tips: indent with spaces (never tabs); in Windows paths use forward
slashes (C:/Users/mark/Downloads) or single quotes ('C:\\Users\\mark').
An old JSON config still loads, because JSON is valid YAML.

Example (only the settings you want to change are needed):

  transactions_per_file: 20
  start_date: 01/11/2025
  input_dir: C:/Users/mark/Downloads
  output_dir: C:/Users/mark/Documents/ofx
  accounts:
    amex:
      account_id: AMEX
    paypal:
      bank_id: PAYPAL
      account_id: PAYPAL
      exclude_types: []

=====================================================================
REGULAR WORKFLOW (e.g. once a month)
=====================================================================
1. Run:   python gnucash_ofx_converter.py
2. Read the "Downloads needed" list it prints. It covers each account, from the
   last processed point up to today:
     AMEX          One CSV per monthly statement. Statements run from about the
                   24th to the 23rd, though some end on the 24th, so the exact dates
                   vary; each is named after the month it closes in. Tick "include
                   extra details". Saved as activity.csv, activity (1).csv, ...
     PAYPAL        CSV, "Balance Affecting" transactions only. Saved as Download.CSV
     FIRST DIRECT  JSON for each account, for the date range shown. Saved as
                   DDMMYYYY_1170.json (Current) and DDMMYYYY_1189.json (Savings)
3. Do the downloads and save them in input_dir. File names matter: the script
   works out what each file is from its name.
4. Back in the script, press Enter. It then reads and checks every file.
     - Any problem (missing columns, wrong statement month, bad dates, non-GBP
       rows, duplicate or stale files) is listed and NOTHING is written.
     - Fix the problem and run again. Nothing was changed.
     - If an account's file is simply missing, it asks whether to carry on
       with the others.
5. On success it writes the OFX files to output_dir, saves the state file, and
   (if archive_processed_inputs is true) moves the downloads to input_dir/processed/.
6. In GnuCash use File > Import > Import OFX/QFX and import the files in
   number order. Each account has its own numbered set, e.g. amex_001.ofx,
   paypal_001.ofx, firstdirect_current_001.ofx. Numbering carries on from run to run.
   If several Amex statements are processed together, they are combined into one
   list first, so every Amex file is full (transactions_per_file) except the last.

Re-importing overlapping data is safe: every transaction has a stable ID, so
GnuCash recognises ones it has already seen.

Use --dry-run (or -n) to run all the checks without writing anything or changing the state.

=====================================================================
FILES AND WHAT THEY CONTAIN
=====================================================================
  First Direct Current   DDMMYYYY_1170.json
  First Direct Savings   DDMMYYYY_1189.json
  PayPal                 Download.CSV
  Amex                   activity.csv, activity (1).csv, activity (2).csv, ...
                         (the month of each is worked out from its transaction dates)

Output files (in output_dir): amex_001.ofx, paypal_001.ofx,
firstdirect_current_001.ofx, firstdirect_savings_001.ofx, and so on.

State file: remembers, per account, the last statement month (Amex) or last
transaction date (others), the IDs seen on that last date, and the next output
file number. If you ever need to redo a period, edit the state file's date
back, or delete an account's entry to be asked for a start point again.

Options
-------
  --config FILE         Use a different config file
  --input-dir DIR       Override input_dir from the config for this run
  -n, --dry-run         Check inputs, write nothing
  --today DD/MM/YYYY    Pretend today is this date (for testing)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence, Union, cast
from xml.sax.saxutils import escape

try:
    import yaml
except ImportError:  # give a clear message rather than a traceback
    sys.exit("This utility needs PyYAML. Install it with:  pip install pyyaml")

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

AMEX, PAYPAL, FD_CURRENT, FD_SAVINGS = "amex", "paypal", "firstdirect_current", "firstdirect_savings"
ALL_ACCOUNTS = [AMEX, PAYPAL, FD_CURRENT, FD_SAVINGS]

LABEL = {
    AMEX: "Amex",
    PAYPAL: "PayPal",
    FD_CURRENT: "First Direct Current",
    FD_SAVINGS: "First Direct Savings",
}
OUTPUT_PREFIX = {
    AMEX: "amex",
    PAYPAL: "paypal",
    FD_CURRENT: "firstdirect_current",
    FD_SAVINGS: "firstdirect_savings",
}

Config = dict[str, Any]
State = dict[str, Any]

# Defaults used for anything missing from the config file; also what gets written when the
# config file is first created. See the module docstring for what each setting means.
DEFAULT_CONFIG: Config = {
    "transactions_per_file": 20,
    "input_dir": ".",
    "output_dir": "ofx_output",
    "state_file": "gnucash_ofx_state.json",
    "archive_processed_inputs": True,
    "start_date": None,
    "accounts": {
        AMEX: {"account_id": "AMEX"},
        PAYPAL: {
            "bank_id": "PAYPAL",
            "account_id": "PAYPAL",
            "exclude_types": [],
        },
        FD_CURRENT: {"bank_id": "FIRSTDIRECT", "account_id": "Current", "file_code": "1170"},
        FD_SAVINGS: {"bank_id": "FIRSTDIRECT", "account_id": "Savings", "file_code": "1189"},
    },
}

CURRENCY = "GBP"
CONFIG_NAME = "gnucash_ofx_config.yaml"

# Written when no config file exists. Must stay equivalent to DEFAULT_CONFIG above.
DEFAULT_CONFIG_YAML = """\
# GnuCash OFX converter settings.
# Relative paths are relative to the folder this file is in.
# Use forward slashes in Windows paths (C:/Users/mark/Downloads), and indent with spaces.

# Maximum number of transactions in each OFX file.
transactions_per_file: 20

# Where you save the downloads from Amex, PayPal and First Direct.
input_dir: .

# Where the OFX files are written.
output_dir: ofx_output

# Remembers what has been processed (last dates, next file numbers).
state_file: gnucash_ofx_state.json

# true: move processed downloads to <input_dir>/processed/ after a successful run.
archive_processed_inputs: true

# Where to start the first time an account is processed (no history in the state file yet).
# Format DD/MM/YYYY, e.g. 01/11/2025. Leave blank to be asked for each account instead.
# For Amex the first statement requested is the one containing this date (statements run
# from about the 24th to the 23rd/24th), so it can include a few days before the start date.
start_date:

# IDs are written into the OFX files and used by GnuCash to match each import to an account.
# Don't change them once you have imported, or GnuCash will see a new account.
accounts:
  amex:
    account_id: AMEX

  paypal:
    bank_id: PAYPAL
    account_id: PAYPAL
    # PayPal "Type" values to leave out, e.g. ["Bank Deposit to PP Account"]. [] = include all.
    exclude_types: []

  firstdirect_current:
    bank_id: FIRSTDIRECT
    account_id: Current
    # Last four digits in the download name DDMMYYYY_1170.json; identifies this account.
    file_code: "1170"

  firstdirect_savings:
    bank_id: FIRSTDIRECT
    account_id: Savings
    file_code: "1189"
"""


class InputError(Exception):
    """A problem with an input file, config or state that the user must fix."""


def load_config(path: Path) -> Config:
    """Load the YAML config, filling in defaults. Relative paths are relative to the config file."""
    cfg: Config = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    try:
        loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as e:
        raise InputError(f"Config file {path} is not valid YAML: {e}")
    if loaded is None:  # empty file: use all defaults
        loaded = {}
    if not isinstance(loaded, dict):
        raise InputError(f"Config file {path} must contain settings as 'name: value' lines.")
    user = cast("Config", loaded)
    for k, v in user.items():
        if k == "accounts":
            if not isinstance(v, dict):
                raise InputError("Config: 'accounts' must contain one block per account.")
            for acct, vals in cast("dict[str, Any]", v).items():
                if acct not in cfg["accounts"]:
                    raise InputError(f"Config: unknown account '{acct}' (expected one of {ALL_ACCOUNTS})")
                if not isinstance(vals, dict):
                    raise InputError(f"Config: accounts.{acct} must contain 'name: value' lines.")
                cfg["accounts"][acct].update(cast("dict[str, Any]", vals))
        else:
            cfg[k] = v
    sd: Any = cfg.get("start_date")
    if sd is None or sd == "":
        cfg["start_date"] = None
    elif isinstance(sd, datetime):  # check before date: datetime is a subclass of date
        cfg["start_date"] = sd.date()
    elif isinstance(sd, date):
        cfg["start_date"] = sd
    elif isinstance(sd, str):
        try:
            cfg["start_date"] = parse_uk_date(sd, allow_iso=True).date()
        except ValueError as e:
            raise InputError(f"Config: start_date: {e}")
    else:
        raise InputError("Config: start_date must be a date such as 01/11/2025")
    n: Any = cfg["transactions_per_file"]
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise InputError("Config: transactions_per_file must be a whole number of at least 1")
    for acct, vals in cfg["accounts"].items():
        if not str(vals.get("account_id", "")).strip():
            raise InputError(f"Config: accounts.{acct}.account_id must not be empty")
    base = path.resolve().parent
    for k in ("input_dir", "output_dir", "state_file"):
        p = Path(cfg[k]).expanduser()
        cfg[k] = p if p.is_absolute() else base / p
    return cfg


# --------------------------------------------------------------------------- #
# State (what has already been processed)
# --------------------------------------------------------------------------- #

def load_state(path: Path) -> State:
    if not path.exists():
        return {}
    try:
        state: State = json.loads(path.read_text(encoding="utf-8"))
        return state
    except json.JSONDecodeError as e:
        raise InputError(f"State file {path} is not valid JSON ({e}). Fix or delete it.")


def save_state(path: Path, state: State) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

@dataclass
class Txn:
    when: datetime
    amount: Decimal
    fitid: str
    name: str
    memo: str

    @property
    def kind(self) -> str:
        return "CREDIT" if self.amount > 0 else "DEBIT"


def clean_header(h: str | None) -> str:
    return (h or "").strip().lstrip("\ufeff").strip('"').strip()


def squash(s: object) -> str:
    return re.sub(r"\s+", " ", s if isinstance(s, str) else "").strip()


def ofx_text(s: str, limit: int | None = None) -> str:
    s = squash(s)
    if limit:
        s = s[:limit]
    return escape(s)


def parse_amount(text: str) -> Decimal:
    t = text.strip().replace(",", "").replace("\u00a0", "")
    if not t:
        raise ValueError("blank amount")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"bad amount {text!r}")
    return -d if neg else d


def parse_uk_date(text: str, allow_iso: bool = False) -> datetime:
    t = text.strip()
    if allow_iso:
        t = t.split("T")[0]
    formats = ["%d/%m/%Y"] + (["%Y-%m-%d"] if allow_iso else [])
    for fmt in formats:
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            pass
    raise ValueError(f"unrecognised date {text!r} (expected DD/MM/YYYY)")


def fmt_date(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def balance_chain_breaks(rows: list[tuple[Decimal, Decimal | None]]) -> tuple[int, int]:
    """rows: list of (amount, balance_after) in file order. The file may be newest-first or
    oldest-first; return (breaks, links) for whichever direction fits best."""
    pairs = [(a, b) for a, b in rows if b is not None]
    links = len(pairs) - 1
    if links < 1:
        return 0, 0
    newest_first = sum(1 for i in range(links) if pairs[i][1] - pairs[i][0] != pairs[i + 1][1])
    oldest_first = sum(1 for i in range(links) if pairs[i + 1][1] - pairs[i + 1][0] != pairs[i][1])
    return min(newest_first, oldest_first), links


def check_columns(fieldnames: Sequence[str] | None, required: list[str], label: str,
                  hint: str = "") -> dict[str, str]:
    if not fieldnames:
        raise InputError(f"{label}: file is empty.")
    have = {clean_header(f).lower() for f in fieldnames}
    missing = [c for c in required if c.lower() not in have]
    if missing:
        raise InputError(f"{label}: missing expected column(s): {', '.join(missing)}. {hint}".strip())
    lookup = {clean_header(f).lower(): f for f in fieldnames}
    return {c: lookup[c.lower()] for c in required}


def cell(row: Mapping[str, Any], col: str) -> str:
    """A CSV cell as stripped text (blank if missing)."""
    v = row.get(col)
    return v.strip() if isinstance(v, str) else ""


# --------------------------------------------------------------------------- #
# Amex
# --------------------------------------------------------------------------- #

AMEX_REQUIRED = ["Date", "Description", "Card Member", "Account #", "Amount",
                 "Extended Details", "Appears On Your Statement As", "Reference", "Category"]


def closing_month(d: date) -> str:
    """Closing month ('YYYY-MM') of the statement a date most likely falls in.

    Amex statements run from about the 24th to the 23rd, but some end on the 24th, so the
    24th can belong to either neighbouring statement. This treats the 24th as the end of the
    statement closing that month (the earlier one), which is the safe choice for choosing where
    to start downloading. For identifying a downloaded file use statement_candidates() instead.
    """
    y, m = d.year, d.month
    if d.day >= 25:
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return f"{y:04d}-{m:02d}"


def statement_candidates(d: date) -> set[str]:
    """Every statement (closing month) a transaction on this date could belong to.

    1st-23rd: that month's statement. 25th-end: next month's. The 24th is ambiguous, because
    Amex sometimes ends a statement on the 24th and sometimes starts the next one then.
    """
    this = f"{d.year:04d}-{d.month:02d}"
    if d.day <= 23:
        return {this}
    nxt = next_month(this)
    return {this, nxt} if d.day == 24 else {nxt}


def next_month(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:])
    m += 1
    if m == 13:
        y, m = y + 1, 1
    return f"{y:04d}-{m:02d}"


def previous_month(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:])
    y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return f"{y:04d}-{m:02d}"


def period_range(ym: str) -> tuple[date, date]:
    """Approximate (first day, last day) of the statement closing in month ym, for display only.
    Real statements start on the 24th (sometimes the 25th) and end on the 23rd (sometimes the 24th)."""
    y, m = int(ym[:4]), int(ym[5:])
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    return date(py, pm, 24), date(y, m, 24)


def month_label(ym: str) -> str:
    return datetime.strptime(ym, "%Y-%m").strftime("%B %Y")


def latest_closed_statement(today: date) -> str:
    """Statements close on the 23rd or 24th; treat one as available from the 25th."""
    y, m = today.year, today.month
    if today.day < 25:
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return f"{y:04d}-{m:02d}"


@dataclass
class AmexFile:
    path: Path
    period: str
    txns: list[Txn]


def read_amex(path: Path) -> AmexFile:
    label = f"Amex {path.name}"
    txns: list[Txn] = []
    candidates: set[str] | None = None  # statements consistent with every transaction date so far
    dates: list[date] = []
    seen_ids: dict[str, int] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = check_columns(reader.fieldnames, AMEX_REQUIRED, label,
                             "Download again as CSV with 'include extra details' ticked.")
        for rownum, row in enumerate(reader, start=1):
            if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
                continue
            def g(c: str) -> str:
                return squash(cell(row, cols[c]))

            try:
                when = parse_uk_date(g("Date"))
                amex_amount = parse_amount(g("Amount"))
            except ValueError as e:
                raise InputError(f"{label}, data row {rownum}: {e}")
            cand = statement_candidates(when.date())
            candidates = cand if candidates is None else candidates & cand
            dates.append(when.date())
            amount = -amex_amount  # Amex purchases are positive; GnuCash liability wants them negative
            if amount == 0:
                continue
            desc = g("Description") or g("Appears On Your Statement As") or "AMEX"
            member, category = g("Card Member"), g("Category")
            ref = g("Reference").strip("'\" ")
            if not ref:
                key = f"{when:%Y%m%d}|{desc}|{amex_amount}|{member}|{rownum}"
                ref = "H" + hashlib.sha1(key.encode()).hexdigest()[:20].upper()
            n = seen_ids.get(ref, 0)
            seen_ids[ref] = n + 1
            fitid = ref if n == 0 else f"{ref}-{n + 1}"
            memo = " | ".join(p for p in (desc, member, category) if p)
            txns.append(Txn(when.replace(hour=12), amount, fitid, desc, memo))
    if candidates is None:
        raise InputError(f"{label}: no transactions found, so the statement month can't be determined.")
    if not candidates:
        raise InputError(f"{label}: transaction dates ({fmt_date(min(dates))} to {fmt_date(max(dates))}) span "
                         "more than one statement. Download one statement month per file.")
    if len(candidates) > 1:
        raise InputError(f"{label}: every transaction is dated the 24th, so the statement month can't be "
                         "determined.")
    period = next(iter(candidates))
    txns.sort(key=lambda t: t.when)
    return AmexFile(path, period, txns)


# --------------------------------------------------------------------------- #
# PayPal
# --------------------------------------------------------------------------- #

PAYPAL_REQUIRED = ["Date", "Time", "Name", "Type", "Status", "Currency", "Amount", "Fees",
                   "Total", "Balance", "Transaction ID"]


def read_paypal(path: Path, exclude_types: list[str]) -> tuple[list[Txn], list[str]]:
    """Returns (txns, messages). Every status is included and fees are folded into the amount
    (the Total column), so each PayPal row becomes exactly one transaction."""
    label = f"PayPal {path.name}"
    excluded_lower = {t.strip().lower() for t in exclude_types}
    txns: list[Txn] = []
    msgs: list[str] = []
    bal_rows: list[tuple[Decimal, Decimal | None]] = []
    excluded = zero = 0
    bad_currency: set[str] = set()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = check_columns(reader.fieldnames, PAYPAL_REQUIRED, label,
                             "Download again as CSV including all columns.")
        item_col = next((f for f in reader.fieldnames or [] if clean_header(f).lower() == "item title"), None)
        for lineno, row in enumerate(reader, start=2):
            if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
                continue
            def g(c: str) -> str:
                return cell(row, cols[c])

            cur = g("Currency").upper()
            if cur and cur != CURRENCY:
                bad_currency.add(cur)
                continue
            try:
                when = parse_uk_date(g("Date"))
                if g("Time"):
                    try:
                        t = datetime.strptime(g("Time"), "%H:%M:%S")
                        when = when.replace(hour=t.hour, minute=t.minute, second=t.second)
                    except ValueError:
                        pass
                amount = parse_amount(g("Total"))
                gross = parse_amount(g("Amount"))
                balance = parse_amount(g("Balance")) if g("Balance") else None
            except ValueError as e:
                raise InputError(f"{label}, line {lineno}: {e}")
            typ = g("Type")
            bal_rows.append((amount, balance))  # before exclusion, so the balance chain stays intact
            if typ.lower() in excluded_lower:
                excluded += 1
                continue
            if amount == 0:
                zero += 1
                continue
            fee = amount - gross
            name = g("Name") or typ or "PayPal"
            txn_id = g("Transaction ID")
            if not txn_id:
                key = f"{when:%Y%m%d%H%M%S}|{name}|{amount}"
                txn_id = "H" + hashlib.sha1(key.encode()).hexdigest()[:20].upper()
            status = g("Status")
            parts = [typ, cell(row, item_col) if item_col else ""]
            memo = " | ".join(p for p in dict.fromkeys(parts) if p)
            if fee != 0:
                memo += f" | fee {abs(fee):.2f} included"
            if status and status.lower() != "completed":
                memo += f" | status: {status}"
            txns.append(Txn(when, amount, txn_id, name, memo))
    if bad_currency:
        raise InputError(f"{label}: contains non-{CURRENCY} rows ({', '.join(sorted(bad_currency))}); "
                         f"only {CURRENCY} is supported.")
    if excluded:
        msgs.append(f"{label}: excluded {excluded} row(s) by transaction type.")
    if zero:
        msgs.append(f"{label}: skipped {zero} zero-value row(s).")
    breaks, links = balance_chain_breaks(bal_rows)
    if breaks:
        msgs.append(f"WARNING {label}: running balance doesn't add up on {breaks} of {links} rows. "
                    "Was the download restricted to 'Balance affecting' transactions?")
    txns.sort(key=lambda t: (t.when, t.fitid))
    return txns, msgs


# --------------------------------------------------------------------------- #
# First Direct
# --------------------------------------------------------------------------- #

FD_FILE_RE = re.compile(r"^(\d{6,8})_(\d{4})\.json$", re.I)


def read_firstdirect(path: Path) -> tuple[list[Txn], list[str]]:
    """Returns (txns, messages). FITIDs are a hash of date/description/amount (First Direct gives no
    IDs); identical same-day transactions get a repeat counter so none are dropped as duplicates."""
    label = f"First Direct {path.name}"
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise InputError(f"{label}: not valid JSON ({e}).")
    if not isinstance(raw, list):
        raise InputError(f"{label}: expected a JSON list of transactions.")
    data: list[Any] = raw  # pyright: ignore[reportUnknownVariableType]  # narrowed from Any
    txns: list[Txn] = []
    msgs: list[str] = []
    bal_rows: list[tuple[Decimal, Decimal | None]] = []
    seen: dict[str, int] = {}
    for i, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise InputError(f"{label}, item {i}: expected an object.")
        tx = cast("dict[str, Any]", item)
        missing = [k for k in ("date", "description", "amount") if k not in tx]
        if missing:
            raise InputError(f"{label}, item {i}: missing field(s) {', '.join(missing)}.")
        try:
            when = parse_uk_date(str(tx["date"]), allow_iso=True).replace(hour=12)
            amount = Decimal(str(tx["amount"]))
            balance = Decimal(str(tx["balance"])) if tx.get("balance") is not None else None
        except (ValueError, InvalidOperation) as e:
            raise InputError(f"{label}, item {i}: {e}")
        payee = tx.get("description") or ""
        bal_rows.append((amount, balance))
        # Same recipe as the original script, so already-imported transactions still match.
        unique = f"{when:%Y%m%d120000}_{payee}_{tx['amount']}"
        n = seen.get(unique, 0)
        seen[unique] = n + 1
        if n:
            unique += f"_{n + 1}"
        fitid = hashlib.sha256(unique.encode("utf-8")).hexdigest()[:22]
        memo = squash(payee) if len(squash(payee)) > 32 else ""
        txns.append(Txn(when, amount, fitid, payee or "First Direct", memo))
    breaks, links = balance_chain_breaks(bal_rows)
    if breaks:
        msgs.append(f"WARNING {label}: running balance doesn't add up on {breaks} of {links} rows "
                    "(a same-day ordering quirk, or a missing/edited transaction).")
    txns.sort(key=lambda t: t.when)  # stable
    return txns, msgs


# --------------------------------------------------------------------------- #
# OFX output
# --------------------------------------------------------------------------- #

def render_ofx(txns: list[Txn], account_id: str, bank_id: str | None = None,
               acct_type: str | None = None, credit_card: bool = False) -> str:
    now = datetime.now().strftime("%Y%m%d%H%M%S")
    start = txns[0].when.strftime("%Y%m%d%H%M%S")
    end = txns[-1].when.strftime("%Y%m%d%H%M%S")
    if credit_card:
        wrapper, stmt = "CREDITCARDMSGSRSV1", "CCSTMTTRNRS"
        rs = "CCSTMTRS"
        acct = f"<CCACCTFROM><ACCTID>{ofx_text(account_id)}</CCACCTFROM>"
    else:
        wrapper, stmt = "BANKMSGSRSV1", "STMTTRNRS"
        rs = "STMTRS"
        acct = (f"<BANKACCTFROM><BANKID>{ofx_text(bank_id or '')}<ACCTID>{ofx_text(account_id)}"
                f"<ACCTTYPE>{acct_type or 'CHECKING'}</BANKACCTFROM>")
    lines = [
        "OFXHEADER:100", "DATA:OFXSGML", "VERSION:102", "SECURITY:NONE",
        "ENCODING:USASCII", "CHARSET:1252", "COMPRESSION:NONE",
        "OLDFILEUID:NONE", "NEWFILEUID:NONE", "",
        "<OFX>",
        "<SIGNONMSGSRSV1><SONRS>",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        f"<DTSERVER>{now}", "<LANGUAGE>ENG",
        "</SONRS></SIGNONMSGSRSV1>",
        f"<{wrapper}><{stmt}>",
        "<TRNUID>1",
        "<STATUS><CODE>0<SEVERITY>INFO</STATUS>",
        f"<{rs}>",
        f"<CURDEF>{CURRENCY}",
        acct,
        f"<BANKTRANLIST><DTSTART>{start}<DTEND>{end}",
    ]
    for t in txns:
        lines += [
            "<STMTTRN>",
            f"<TRNTYPE>{t.kind}",
            f"<DTPOSTED>{t.when.strftime('%Y%m%d%H%M%S')}",
            f"<TRNAMT>{t.amount:.2f}",
            f"<FITID>{ofx_text(t.fitid)}",
            f"<NAME>{ofx_text(t.name, 32)}",
        ]
        if t.memo:
            lines.append(f"<MEMO>{ofx_text(t.memo, 255)}")
        lines.append("</STMTTRN>")
    lines += ["</BANKTRANLIST>", f"</{rs}>", f"</{stmt}></{wrapper}>", "</OFX>", ""]
    return "\n".join(lines)


def plan_output(key: str, txns: list[Txn], cfg: Config, out_dir: Path,
                start_number: int) -> tuple[list[tuple[Path, list[Txn]]], int]:
    """Split txns into chunks and return [(path, chunk)] plus the next free file number."""
    size = cfg["transactions_per_file"]
    plan: list[tuple[Path, list[Txn]]] = []
    n = start_number
    for i in range(0, len(txns), size):
        plan.append((out_dir / f"{OUTPUT_PREFIX[key]}_{n:03d}.ofx", txns[i:i + size]))
        n += 1
    return plan, n


def render_for(key: str, chunk: list[Txn], cfg: Config) -> str:
    a = cfg["accounts"][key]
    if key == AMEX:
        return render_ofx(chunk, a["account_id"], credit_card=True)
    acct_type = {"firstdirect_savings": "SAVINGS"}.get(key, "CHECKING")
    return render_ofx(chunk, a["account_id"], bank_id=a["bank_id"], acct_type=acct_type)


# --------------------------------------------------------------------------- #
# Interaction
# --------------------------------------------------------------------------- #

def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        raise InputError("No input available (this utility is interactive).")


def confirm(prompt: str) -> bool:
    return ask(prompt + " [y/N] ").lower() in ("y", "yes")


def ask_baseline(key: str) -> dict[str, Any] | None:
    """First run for an account: ask where to start from. Returns a state dict, or None to skip."""
    label = LABEL[key]
    if key == AMEX:
        prompt = (f"No history for {label}. Last statement already imported, as MM/YYYY "
                  f"(closing month), or Enter to skip {label} this time: ")
        while True:
            s = ask(prompt)
            if not s:
                return None
            try:
                d = datetime.strptime(s, "%m/%Y")
                return {"last_statement": f"{d.year:04d}-{d.month:02d}", "next_output_number": 1}
            except ValueError:
                print("  Please use MM/YYYY, e.g. 09/2026.")
    prompt = (f"No history for {label}. Last transaction date already imported (DD/MM/YYYY), "
              f"or Enter to skip {label} this time: ")
    while True:
        s = ask(prompt)
        if not s:
            return None
        try:
            d = parse_uk_date(s)
            return {"last_date": d.date().isoformat(), "ids_on_last_date": [], "next_output_number": 1}
        except ValueError as e:
            print(f"  {e}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def discover(input_dir: Path, cfg: Config) -> tuple[dict[str, list[Path]], list[str]]:
    found: dict[str, list[Path]] = {k: [] for k in ALL_ACCOUNTS}
    warnings: list[str] = []
    code_to_key = {str(cfg["accounts"][k]["file_code"]): k for k in (FD_CURRENT, FD_SAVINGS)}  # str(): YAML may read 1170 as a number
    amex_re = re.compile(r"^activity(?: \((\d+)\))?\.csv$", re.I)
    paypal_re = re.compile(r"^download(?: \(\d+\))?\.csv$", re.I)
    amex_files: list[tuple[int, Path]] = []
    for p in sorted(input_dir.iterdir()) if input_dir.is_dir() else []:
        if not p.is_file():
            continue
        m = amex_re.match(p.name)
        if m:
            amex_files.append((int(m.group(1) or 0), p))
            continue
        if paypal_re.match(p.name):
            found[PAYPAL].append(p)
            continue
        m = FD_FILE_RE.match(p.name)
        if m:
            key = code_to_key.get(m.group(2))
            if key:
                found[key].append(p)
            else:
                warnings.append(f"Ignoring {p.name}: account code {m.group(2)} isn't in the config.")
    found[AMEX] = [p for _, p in sorted(amex_files)]
    return found, warnings


@dataclass
class AmexNeed:
    months: list[str]


@dataclass
class RangeNeed:
    start: date
    end: date


Need = Union[AmexNeed, RangeNeed]


@dataclass
class Parsed:
    path: Path
    txns: list[Txn]
    period: str | None = None  # Amex statement month


def build_needs(state: State, today: date, start_date: date | None) -> dict[str, Need]:
    """Work out what to download for each account that is due."""
    needs: dict[str, Need] = {}
    for key in ALL_ACCOUNTS:
        st: dict[str, Any] | None = state.get(key)
        if st is None and start_date is not None:
            # First time for this account: start from the date given in the config.
            print(f"{LABEL[key]}: no history yet, starting from {fmt_date(start_date)} (config start_date).")
            if key == AMEX:  # first statement wanted = the one containing start_date
                st = {"last_statement": previous_month(closing_month(start_date)), "next_output_number": 1}
            else:
                st = {"last_date": start_date.isoformat(), "ids_on_last_date": [], "next_output_number": 1}
            state[key] = st
        elif st is None:
            st = ask_baseline(key)
            if st is None:
                continue
            state[key] = st
        if key == AMEX:
            months: list[str] = []
            ym, latest = next_month(st["last_statement"]), latest_closed_statement(today)
            while ym <= latest:
                months.append(ym)
                ym = next_month(ym)
            if months:
                needs[key] = AmexNeed(months)
        else:
            needs[key] = RangeNeed(date.fromisoformat(st["last_date"]), today)
    return needs


def print_instructions(needs: dict[str, Need], cfg: Config, input_dir: Path) -> None:
    print("\n=== Downloads needed ===\n")
    if not needs:
        print("Nothing to download: everything is up to date.")
        return
    for key in ALL_ACCOUNTS:
        need = needs.get(key)
        if need is None:
            continue
        if isinstance(need, AmexNeed):
            print("AMEX - download each monthly statement as CSV and tick 'include extra details':")
            for ym in need.months:
                first, last = period_range(ym)
                print(f"   {month_label(ym)} statement  (about {fmt_date(first)} to {fmt_date(last)})")
            print("   Saved files should be named activity.csv, activity (1).csv, ... (any order).\n")
        elif key == PAYPAL:
            print(f"PAYPAL - download CSV, 'Balance Affecting' transactions only, "
                  f"{fmt_date(need.start)} to {fmt_date(need.end)}.")
            print("   Saved file should be named Download.CSV.\n")
        else:
            code = cfg["accounts"][key]["file_code"]
            print(f"FIRST DIRECT {key.split('_')[1].upper()} (account ending {code}) - download as JSON, "
                  f"{fmt_date(need.start)} to {fmt_date(need.end)}.")
            print(f"   Saved file should be named DDMMYYYY_{code}.json.\n")
    print(f"Put the files in: {input_dir}")


def parse_inputs(needs: dict[str, Need], found: dict[str, list[Path]], cfg: Config
                 ) -> tuple[dict[str, list[Parsed]], list[str], list[str], list[str]]:
    """Read and check every input file. Returns (results, errors, messages, missing account keys)."""
    errors: list[str] = []
    messages: list[str] = []
    missing: list[str] = []
    results: dict[str, list[Parsed]] = {}
    for key, need in needs.items():
        files = found[key]
        if not files:
            missing.append(key)
            continue
        try:
            if isinstance(need, AmexNeed):
                parsed = [read_amex(p) for p in files]
                periods = [f.period for f in parsed]
                dupes = sorted({p for p in periods if periods.count(p) > 1})
                if dupes:
                    raise InputError("Amex: more than one file for " + ", ".join(month_label(d) for d in dupes)
                                     + ". Remove the extra file(s).")
                lacking = [m for m in need.months if m not in periods]
                extra = [m for m in periods if m not in need.months]
                if extra:
                    raise InputError("Amex: unexpected statement(s) " + ", ".join(month_label(m) for m in extra)
                                     + " (already processed, or not closed yet). Remove those file(s).")
                if lacking:
                    raise InputError("Amex: statement(s) not found: " + ", ".join(month_label(m) for m in lacking)
                                     + ". Download them, or remove the others and do those in a later run.")
                results[key] = [Parsed(f.path, f.txns, f.period) for f in sorted(parsed, key=lambda f: f.period)]
            else:
                if len(files) > 1:
                    raise InputError(f"{LABEL[key]}: more than one candidate file ("
                                     f"{', '.join(p.name for p in files)}). Remove the stale one(s).")
                if key == PAYPAL:
                    txns, msgs = read_paypal(files[0], cfg["accounts"][PAYPAL].get("exclude_types", []))
                else:
                    txns, msgs = read_firstdirect(files[0])
                messages += msgs
                results[key] = [Parsed(files[0], txns)]
        except InputError as e:
            errors.append(str(e))
    return results, errors, messages, missing


def process(args: argparse.Namespace) -> int:
    config_arg: str | None = args.config
    input_dir_arg: str | None = args.input_dir
    today_arg: str | None = args.today
    dry_run: bool = args.dry_run

    cfg_path = Path(config_arg) if config_arg else Path(__file__).resolve().parent / CONFIG_NAME
    if not cfg_path.exists():
        cfg_path.write_text(DEFAULT_CONFIG_YAML, encoding="utf-8")
        print(f"Created a default config at {cfg_path}\nCheck the account IDs and folders, then run again.")
        return 0
    cfg = load_config(cfg_path)
    input_dir: Path = Path(input_dir_arg).expanduser() if input_dir_arg else cfg["input_dir"]
    out_dir: Path = cfg["output_dir"]
    state_path: Path = cfg["state_file"]
    today = parse_uk_date(today_arg).date() if today_arg else date.today()

    state = load_state(state_path)
    start_date: date | None = cfg["start_date"]
    needs = build_needs(state, today, start_date)
    if not dry_run:
        save_state(state_path, state)  # keeps any baselines just entered
    print_instructions(needs, cfg, input_dir)
    if not needs:
        return 0
    ask("\nPress Enter when the files are in place (Ctrl-C to quit)... ")

    found, warnings = discover(input_dir, cfg)
    for k in ALL_ACCOUNTS:
        if k not in needs and found[k]:
            warnings.append(f"Ignoring {', '.join(p.name for p in found[k])}: "
                            f"{LABEL[k]} isn't due for processing.")
            found[k] = []

    results, errors, messages, missing = parse_inputs(needs, found, cfg)

    for w in warnings + messages:
        print(w)
    if errors:
        print("\nProblems found - nothing has been written:")
        for e in errors:
            print(f"  - {e}")
        return 1
    if missing:
        print("\nNo input file found for: " + ", ".join(LABEL[k] for k in missing))
        if not results:
            return 1
        if not confirm("Carry on with the rest?"):
            return 1

    # Work out every output file first, so a clash is caught before anything is written.
    writes: list[tuple[str, str, list[tuple[Path, list[Txn]]]]] = []  # (account, source label, files)
    new_state: State = json.loads(json.dumps(state))
    for key, items in results.items():
        st: dict[str, Any] = new_state[key]
        number = int(st.get("next_output_number", 1))
        # Each group is written as one numbered set of files: (source label, transactions).
        groups: list[tuple[str, list[Txn]]] = []
        if key == AMEX:
            # Combine every statement first, so only the last file is short of a full set.
            periods = [i.period for i in items if i.period is not None]
            st["last_statement"] = max([str(st["last_statement"])] + periods)
            merged = sorted((t for i in items for t in i.txns), key=lambda t: t.when)  # stable
            groups.append((", ".join(i.path.name for i in items), merged))
        else:
            last_date = date.fromisoformat(st["last_date"]) if "last_date" in st else None
            seen_ids = set(cast("list[str]", st.get("ids_on_last_date", [])))
            for item in items:
                txns = item.txns
                fresh = [t for t in txns if not (t.when.date() == last_date and t.fitid in seen_ids)]
                if len(fresh) != len(txns):
                    print(f"{item.path.name}: {len(txns) - len(fresh)} transaction(s) "
                          "already processed - left out.")
                if txns:  # advance the high-water mark from the full file
                    newest = max(t.when.date() for t in txns)
                    newest_ids = {t.fitid for t in txns if t.when.date() == newest}
                    if last_date is None or newest > last_date:
                        st["last_date"] = newest.isoformat()
                        st["ids_on_last_date"] = sorted(newest_ids)
                    elif newest == last_date:
                        st["ids_on_last_date"] = sorted(seen_ids | newest_ids)
                groups.append((item.path.name, fresh))
        for label, txns in groups:
            if not txns:
                print(f"{label}: no new transactions - no OFX written.")
                continue
            plan, number = plan_output(key, txns, cfg, out_dir, number)
            writes.append((key, label, plan))
        st["next_output_number"] = number

    clashes = [p for _, _, plan in writes for p, _ in plan if p.exists()]
    if clashes:
        print("\nThese output files already exist, so nothing has been written:")
        for p in clashes:
            print(f"  - {p}")
        print("Move them away, or correct next_output_number in the state file.")
        return 1

    print()
    if dry_run:
        print("Dry run - all checks passed. Would write:")
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
    total_files = 0
    for key, label, plan in writes:
        names: list[str] = []
        for p, chunk in plan:
            if not dry_run:
                p.write_text(render_for(key, chunk, cfg), encoding="cp1252", errors="replace", newline="\n")
            names.append(f"{p.name} ({len(chunk)})")
            total_files += 1
        print(f"  {label} -> {', '.join(names)}")

    if dry_run:
        return 0
    save_state(state_path, new_state)
    print(f"\nDone: {total_files} OFX file(s) in {out_dir}. State saved to {state_path}.")

    if cfg.get("archive_processed_inputs", True):
        archive = input_dir / "processed"
        archive.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        for key, items in results.items():
            for item in items:
                # Amex files are all called activity*.csv, so name them by statement month.
                base = (f"amex_statement_{item.period}_{stamp}{item.path.suffix}" if key == AMEX
                        else f"{stamp}_{item.path.name}")
                target, n = archive / base, 1
                while target.exists():  # never overwrite anything already archived
                    n += 1
                    target = archive / f"{Path(base).stem}_{n}{Path(base).suffix}"
                try:
                    shutil.move(str(item.path), str(target))
                except OSError as e:
                    print(f"Could not archive {item.path.name}: {e}")
        print(f"Input files moved to {archive}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help=f"Config file (default: {CONFIG_NAME} beside this script; created if missing)")
    ap.add_argument("--input-dir", help="Override the input folder from the config")
    ap.add_argument("-n", "--dry-run", action="store_true", help="Check the inputs but write nothing")
    ap.add_argument("--today", metavar="DD/MM/YYYY", help="Pretend today is this date (for testing)")
    args = ap.parse_args()
    try:
        return process(args)
    except InputError as e:
        print(f"Error: {e}")
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
