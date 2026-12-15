import io
import os
import sqlite3

import pandas as pd
import streamlit as st

DB = "form4.db"

CODE_LABELS = {
    "P": "P - Open-market purchase",
    "S": "S - Open-market sale",
    "A": "A - Grant/award",
    "M": "M - Option exercise",
    "F": "F - Shares withheld for taxes",
    "G": "G - Gift",
    "D": "D - Disposed to issuer",
    "C": "C - Conversion",
    "X": "X - Option exercise (in-the-money)",
    "J": "J - Other",
}

st.set_page_config(page_title="Form 4 Insider Trades", layout="wide")
st.title("SEC Form 4 Insider Transactions")


@st.cache_data(ttl=600)  # re-read the database at most every 10 minutes
def load_data():
    if not os.path.exists(DB):
        return pd.DataFrame()
    con = sqlite3.connect(DB)
    try:
        df = pd.read_sql("SELECT * FROM transactions", con)
    except Exception:
        df = pd.DataFrame()
    finally:
        con.close()
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["filing_date"] = pd.to_datetime(df["filing_date"], errors="coerce")
    return df


df = load_data()

if df.empty:
    st.info("No data yet. Run `python ingest.py` (or the GitHub Action) to populate the database.")
    st.stop()

# ---------------- Sidebar filters ----------------
st.sidebar.header("Filters")

tickers = st.sidebar.multiselect("Ticker", sorted(df["ticker"].dropna().unique()))

available_codes = sorted(df["code"].dropna().unique())
default_codes = [c for c in ("P", "S") if c in available_codes]
codes = st.sidebar.multiselect(
    "Transaction code",
    available_codes,
    default=default_codes,
    format_func=lambda c: CODE_LABELS.get(c, c),
)

kind = st.sidebar.radio(
    "Security type",
    ["All", "Common stock only", "Derivatives only (options/RSUs)"],
)

valid_dates = df["date"].dropna()
min_date, max_date = valid_dates.min().date(), valid_dates.max().date()
date_range = st.sidebar.date_input(
    "Transaction date range", (min_date, max_date), min_value=min_date, max_value=max_date
)

min_value = st.sidebar.number_input("Minimum value (USD)", min_value=0, value=0, step=10000)
insider = st.sidebar.text_input("Insider name contains")
role = st.sidebar.text_input("Title/role contains (e.g. CEO, Director)")

# ---------------- Apply filters ----------------
f = df.copy()

if tickers:
    f = f[f["ticker"].isin(tickers)]
if codes:
    f = f[f["code"].isin(codes)]
if kind == "Common stock only":
    f = f[f["is_derivative"] == 0]
elif kind == "Derivatives only (options/RSUs)":
    f = f[f["is_derivative"] == 1]
if isinstance(date_range, (tuple, list)) and len(date_range) == 2:
    f = f[(f["date"].dt.date >= date_range[0]) & (f["date"].dt.date <= date_range[1])]
if min_value > 0:
    f = f[f["value_usd"].fillna(0) >= min_value]
if insider:
    f = f[f["insider"].str.contains(insider, case=False, na=False)]
if role:
    f = f[f["title"].str.contains(role, case=False, na=False)]

f = f.sort_values("date", ascending=False)

# Columns shown and exported (drops internal keys)
columns = [
    "date", "ticker", "issuer", "insider", "title", "security", "code",
    "acq_disp", "shares", "price", "value_usd", "owned_after",
    "filing_date", "filing_url",
]
view = f[columns]

# ---------------- Summary ----------------
buys = f[f["code"] == "P"]["value_usd"].sum()
sells = f[f["code"] == "S"]["value_usd"].sum()

c1, c2, c3, c4 = st.columns(4)
c1.metric("Transactions", f"{len(view):,}")
c2.metric("Companies", f["ticker"].nunique())
c3.metric("Open-market buys", f"${buys:,.0f}")
c4.metric("Open-market sells", f"${sells:,.0f}")

st.caption(f"Data through filing date: {df['filing_date'].max():%Y-%m-%d}")

# ---------------- Table ----------------
st.dataframe(
    view,
    use_container_width=True,
    hide_index=True,
    height=600,
    column_config={
        "date": st.column_config.DateColumn("Trade date"),
        "ticker": "Ticker",
        "issuer": "Company",
        "insider": "Insider",
        "title": "Role",
        "security": "Security",
        "code": "Code",
        "acq_disp": "A/D",
        "shares": st.column_config.NumberColumn("Shares", format="%,.0f"),
        "price": st.column_config.NumberColumn("Price", format="$%.2f"),
        "value_usd": st.column_config.NumberColumn("Value (USD)", format="$%,.0f"),
        "owned_after": st.column_config.NumberColumn("Owned after", format="%,.0f"),
        "filing_date": st.column_config.DateColumn("Filed"),
        "filing_url": st.column_config.LinkColumn("Filing", display_text="View"),
    },
)

# ---------------- Export (matches current filters) ----------------
st.subheader("Export")

csv_bytes = view.to_csv(index=False).encode("utf-8")

xlsx_buf = io.BytesIO()
with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
    view.to_excel(writer, index=False, sheet_name="Form4")
xlsx_bytes = xlsx_buf.getvalue()

b1, b2, _ = st.columns([1, 1, 3])
b1.download_button(
    "⬇️ Download CSV", csv_bytes, "form4_filtered.csv", "text/csv"
)
b2.download_button(
    "⬇️ Download Excel",
    xlsx_bytes,
    "form4_filtered.xlsx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)