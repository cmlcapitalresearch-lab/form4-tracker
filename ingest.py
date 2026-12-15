import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests

DB = "form4.db"
UA = os.environ.get("SEC_USER_AGENT", "").strip()
if not UA:
    raise SystemExit("SEC_USER_AGENT is empty - check the repository secret.")
print(f"User-Agent length: {len(UA)}")
HEADERS = {
    "User-Agent": UA,
    "Accept-Encoding": "gzip, deflate",
}
FIRST_RUN_DAYS = 5          # how far back to look when the DB is empty
RESCAN_DAYS = 5             # days re-checked on every later run
MAX_FILINGS_PER_RUN = 2500  # keeps each run well under the Actions timeout


def get(url):
    """Polite GET: ~6 requests/sec, retries on throttling/server errors."""
    for attempt in range(4):
        time.sleep(0.15)
        r = requests.get(url, headers=HEADERS, timeout=30)
        if r.status_code == 404:
            return None
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** attempt * 2)
            continue
        r.raise_for_status()
        return r.text
    return None


def init_db(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS filings (
        accession TEXT PRIMARY KEY, filing_date TEXT);
    CREATE TABLE IF NOT EXISTS transactions (
        accession TEXT, line INTEGER, ticker TEXT, issuer TEXT,
        insider TEXT, title TEXT, security TEXT, is_derivative INTEGER,
        date TEXT, code TEXT, shares REAL, price REAL, value_usd REAL,
        acq_disp TEXT, owned_after REAL, filing_date TEXT, filing_url TEXT,
        PRIMARY KEY (accession, line));
    CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date);
    CREATE INDEX IF NOT EXISTS idx_tx_ticker ON transactions(ticker);
    """)


def list_form4(day):
    """Return {accession: (cik, filed_date)} for Form 4 / 4/A filed on `day`."""
    qtr = (day.month - 1) // 3 + 1
    url = (f"https://www.sec.gov/Archives/edgar/daily-index/"
           f"{day.year}/QTR{qtr}/master.{day:%Y%m%d}.idx")
    text = get(url)
    out = {}
    if not text:                      # weekend, holiday, or not published yet
        return out
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) == 5 and parts[2] in ("4", "4/A"):
            cik, _, _, filed, fname = parts
            acc = fname.split("/")[-1].replace(".txt", "")
            out[acc] = (cik, filed)   # same filing is listed per filer; dedupe
    return out


def txt(node, path):
    el = node.find(path)
    return el.text.strip() if el is not None and el.text else None


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def owner_info(root):
    names, roles = [], []
    for o in root.findall("reportingOwner"):
        names.append(txt(o, "reportingOwnerId/rptOwnerName") or "")
        rel = o.find("reportingOwnerRelationship")
        if rel is None:
            continue
        if txt(rel, "officerTitle"):
            roles.append(txt(rel, "officerTitle"))
        elif txt(rel, "isOfficer") in ("1", "true"):
            roles.append("Officer")
        if txt(rel, "isDirector") in ("1", "true"):
            roles.append("Director")
        if txt(rel, "isTenPercentOwner") in ("1", "true"):
            roles.append("10% Owner")
    return "; ".join(n for n in names if n), ", ".join(dict.fromkeys(roles))


def parse_filing(text, acc, cik, filed):
    m = re.search(r"<ownershipDocument>.*?</ownershipDocument>", text, re.S)
    if not m:
        return []
    root = ET.fromstring(m.group(0))
    ticker = txt(root, "issuer/issuerTradingSymbol")
    issuer = txt(root, "issuer/issuerName")
    insider, title = owner_info(root)
    url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/"
           f"{acc.replace('-', '')}/{acc}-index.htm")

    rows, line = [], 0
    for table, tag, derivative in (
        ("nonDerivativeTable", "nonDerivativeTransaction", 0),
        ("derivativeTable", "derivativeTransaction", 1),
    ):
        for t in root.findall(f"{table}/{tag}"):
            line += 1
            shares = num(txt(t, "transactionAmounts/transactionShares/value"))
            price = num(txt(t, "transactionAmounts/transactionPricePerShare/value"))
            value = shares * price if shares is not None and price else None
            rows.append((
                acc, line, ticker, issuer, insider, title,
                txt(t, "securityTitle/value"), derivative,
                (txt(t, "transactionDate/value") or "")[:10],
                txt(t, "transactionCoding/transactionCode"),
                shares, price, value,
                txt(t, "transactionAmounts/transactionAcquiredDisposedCode/value"),
                num(txt(t, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
                filed, url,
            ))
    return rows


def main():
    con = sqlite3.connect(DB)
    init_db(con)
    seen = {r[0] for r in con.execute("SELECT accession FROM filings")}
    days_back = RESCAN_DAYS if seen else FIRST_RUN_DAYS

    todo = {}
    for i in range(days_back, -1, -1):          # oldest day first
        todo.update({a: v for a, v in list_form4(date.today() - timedelta(days=i)).items()
                     if a not in seen})
    print(f"{len(todo)} new filings found")

    done = 0
    for acc, (cik, filed) in list(todo.items())[:MAX_FILINGS_PER_RUN]:
        text = get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}.txt")
        if text is None:
            continue                            # retry on a later run
        try:
            rows = parse_filing(text, acc, cik, filed)
        except ET.ParseError:
            rows = []
        con.executemany(
            "INSERT OR IGNORE INTO transactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        con.execute("INSERT OR IGNORE INTO filings VALUES (?,?)", (acc, filed))
        con.commit()
        done += 1
    print(f"Processed {done} filings")
    con.close()


if __name__ == "__main__":
    main()