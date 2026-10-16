#!/usr/bin/env python3

import sys
import json
import hashlib
import re
from datetime import datetime
import xml.etree.ElementTree as ET
from argparse import ArgumentParser

def generate_ofx(json_filepath, ofx_filepath, account_type):
    # Constants
    BANK = "FIRSTDIRECT"
    # Account ID is the account type: "Current" or "Savings"
    ACCT_ID = account_type
    # OFX account type: Current -> CHECKING, Savings -> SAVINGS
    ACCT_TYPE = {"Current": "CHECKING", "Savings": "SAVINGS"}[account_type]

    # Core OFX structural headers required by GnuCash
    ofx_header = f"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII
CHARSET:1252
COMPRESSION:NONE
OLDFILEUID:NONE
NEWFILEUID:NONE

<OFX>
<SIGNONMSGSRSV1>
<SONRS>
<STATUS><CODE>0<SEVERITY>INFO</STATUS>
<DTSERVER>20261004120000</DTSERVER>
<LANGUAGE>ENG</LANGUAGE>
</SONRS>
</SIGNONMSGSRSV1>
<BANKMSGSRSV1>
<STMTTRNRS>
<TRNUID>1</TRNUID>
<STATUS><CODE>0<SEVERITY>INFO</STATUS>
<STMTRS>
<CURDEF>GBP</CURDEF>
<BANKACCTFROM>
<BANKID>{BANK}</BANKID>
<ACCTID>{ACCT_ID}</ACCTID>
<ACCTTYPE>{ACCT_TYPE}</ACCTTYPE>
</BANKACCTFROM>
<BANKTRANLIST>
"""

    ofx_footer = """</BANKTRANLIST>
</STMTRS>
</STMTTRNRS>
</BANKMSGSRSV1>
</OFX>
"""

    # Load First Direct JSON Data
    with open(json_filepath, 'r') as f:
        transactions = json.load(f)

    # Split up file name to save suffix
    ofx_file_prefix = re.match(r'(.*?)(\.ofx$)?$', ofx_filepath).group(1)
    ofx_file_suffix = ".ofx"
    
    ofx_body = ""
    tx_cnt = 0
    file_cnt = 0
    
    for tx in transactions:
        tx_cnt += 1
        # ⚠️ ADVISEMENT: Change these dictionary keys to match your exact JSON structure
        # (e.g., if First Direct uses 'date', 'narrative', 'value')
        raw_date = tx.get('date', '')         # Expected: YYYY-MM-DD or DD/MM/YYYY
        payee = tx.get('description', '')     # e.g., "Tesco Stores"
        amount = str(tx.get('amount', '0.00')) # e.g., "-14.50" or "250.00"
        
        # 1. Standardise Date formatting for OFX (YYYYMMDD)
        try:
            # Try ISO format (YYYY-MM-DD)
            dt = datetime.strptime(raw_date.split("T")[0], "%Y-%m-%d")
        except ValueError:
            # Fallback for UK layout (DD/MM/YYYY)
            dt = datetime.strptime(raw_date, "%d/%m/%Y")
        ofx_date = dt.strftime("%Y%m%d120000")

        # 2. THE CRITICAL STEP: Create a deterministic hash to act as the missing Transaction ID
        unique_string = f"{ofx_date}_{payee}_{amount}"
        synthetic_id = hashlib.sha256(unique_string.encode('utf-8')).hexdigest()[:22]

        # 3. Determine transaction type flag
        trn_type = "DEBIT" if float(amount) < 0 else "CREDIT"

        # 4. Append transaction block
        ofx_body += f"""<STMTTRN>
<TRNTYPE>{trn_type}</TRNTYPE>
<DTPOSTED>{ofx_date}</DTPOSTED>
<TRNAMT>{amount}</TRNAMT>
<FITID>{synthetic_id}</FITID>
<NAME>{payee}</NAME>
</STMTTRN>
"""

        # Write a sequential file for every 20 transactions
        if tx_cnt >= 20:
            file_cnt += 1
            # Combine everything and output the valid ledger format
            outfile = f"{ofx_file_prefix}-{str(file_cnt)}{ofx_file_suffix}"
            print(f"Writing {outfile}")
            with open(outfile, 'w') as f:
                f.write(ofx_header + ofx_body + ofx_footer)
            ofx_body = ""
            tx_cnt = 0

    # Write out the remaining transactions
    file_cnt += 1
    outfile = f"{ofx_file_prefix}-{str(file_cnt)}{ofx_file_suffix}"
    print(f"Writing {outfile}")
    with open(outfile, 'w') as f:
        f.write(ofx_header + ofx_body + ofx_footer)
    # # Combine everything and output the valid ledger format
    # with open(ofx_filepath, 'w') as f:
    #     f.write(ofx_header + ofx_body + ofx_footer)
        
    # print(f"Success! Generated clean OFX file at: {ofx_filepath}")

def main():
    parser = ArgumentParser()
    parser.add_argument("json_infile", help="Input JSON file")
    parser.add_argument("ofx_outfile", help="Output OFX file")
    parser.add_argument("account_type", type=str.capitalize,
                        choices=["Current", "Savings"],
                        help="Account type: Current or Savings (case-insensitive)")
    args = parser.parse_args()
    # Execute the transformation
    generate_ofx(args.json_infile, args.ofx_outfile, args.account_type)
    return 0


sys.exit(main())