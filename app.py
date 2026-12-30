import csv
import datetime as dt
import hmac
import io
import json
import re

import pandas as pd
import streamlit as st

from storage import (append_row, has_live_reference, is_writable, normalize_storage_config,
                     push_file_to_vault, read_tab, update_by_id)

st.set_page_config(page_title="Millenia Chama", layout="wide")

try:
    missing = [k for k in ["access", "github_storage"] if k not in st.secrets]
except Exception:
    missing = ["access", "github_storage"]
if missing:
    st.error("Setup incomplete. Add these sections in Streamlit Secrets: " + ", ".join(missing))
    st.stop()

access = dict(st.secrets["access"])


def emails(key):
    value = access.get(key, [])
    if isinstance(value, str):
        value = value.split(",")
    return [str(e).strip().lower() for e in value if str(e).strip()]


officers, viewers = emails("officers"), emails("members")
officer_pin = str(access.get("officer_pin", "")).strip()
member_pin = str(access.get("member_pin", "")).strip()
if not officers or not officer_pin:
    st.error("Set `officers` and `officer_pin` under `[access]` in Streamlit Secrets.")
    st.stop()


def pin_ok(given, expected):
    return bool(expected) and hmac.compare_digest(given.strip().encode(), expected.encode())


user = st.session_state.get("session_user")
if not user:
    st.title("Millenia Chama")
    st.caption("Sign in with your approved email and chama access code.")
    with st.form("login"):
        email = st.text_input("Email address").strip().lower()
        role = st.selectbox("Role", ["Officer", "Member"])
        pin = st.text_input("Access code", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            if role == "Officer":
                ok = email in officers and pin_ok(pin, officer_pin)
            else:
                ok = email in officers + viewers and pin_ok(pin, member_pin)
            if ok:
                st.session_state["session_user"] = {"email": email, "role": role.lower()}
                st.rerun()
            st.error("Invalid email or access code.")
    st.stop()

me = user["email"]
officer = user["role"] == "officer"
cfg = normalize_storage_config(st.secrets)
can_write = is_writable(cfg)

st.sidebar.markdown(f"**Signed in:** {me}")
st.sidebar.caption(f"Role: {'Officer' if officer else 'Member'}")
if not can_write:
    st.sidebar.warning("Read-only mode: add `token` in `[github_storage]` to save edits.")
if st.sidebar.button("Sign out"):
    st.session_state["session_user"] = None
    st.rerun()
if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"))


@st.cache_data(ttl=30, show_spinner=False)
def cached(cfg_json, tab):
    return read_tab(json.loads(cfg_json), tab)


def load(tab):
    try:
        return cached(json.dumps(cfg, sort_keys=True), tab)
    except Exception as exc:
        st.error(f"Could not read '{tab}': {exc}")
        st.stop()  # never show zeros as if they were real


def save(action, message):
    try:
        action()
    except Exception as exc:
        st.error(f"Not saved: {exc}")
        return
    st.cache_data.clear()
    st.session_state["flash"] = message
    st.rerun()


def number(series):
    text = series.astype(str).str.replace(",", "").str.replace("KES", "").str.strip()
    return pd.to_numeric(text, errors="coerce").fillna(0.0)


def now(fmt="%Y%m%d_%H%M%S_%f"):
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).strftime(fmt)  # Nairobi


members, accounts, inv, tx, ver = (load(t) for t in
    ["members", "accounts", "investments", "contributions", "verifications"])
today = dt.date.fromisoformat(now("%Y-%m-%d"))

inv = inv.copy()
for col in ["principal", "current_value", "expected_rate", "wht"]:
    inv[col] = number(inv[col])
# count only the latest snapshot of each holding
latest = inv.sort_values("as_of_date", kind="stable").drop_duplicates(["name", "institution"], keep="last")
bank = latest[(latest["type"] == "Bank account") & (latest["status"] != "Closed")]
held = latest[(latest["type"] != "Bank account") & (latest["status"] != "Closed")]
income = float((held["principal"] * held["expected_rate"] / 100 * (1 - held["wht"] / 100)).sum())
bank_total = float(bank["current_value"].sum() + number(accounts["current_balance"]).sum())

tx = tx.copy()
tx["amount_num"] = number(tx["amount"])
tx["when"] = pd.to_datetime(tx["date"], errors="coerce")
live = tx[tx["void_reason"].astype(str).str.strip() == ""]
kinds = live["kind"].astype(str).str.lower()
spent = float(live.loc[(kinds == "expense") & (live["when"].dt.year == today.year), "amount_num"].sum())
contrib = live[kinds.isin(["contribution", ""])]
names = sorted({str(n).strip() for n in members["full_name"] if str(n).strip()})

tabs = st.tabs(["Dashboard", "Members"] + (["Record", "Verify", "Investments"] if officer else []))

with tabs[0]:
    a, b, c, d = st.columns(4)
    a.metric("Invested (KES)", f"{held['principal'].sum():,.0f}")
    b.metric("Current value", f"{held['current_value'].sum():,.0f}")
    c.metric("In bank accounts", f"{bank_total:,.0f}")
    d.metric(f"Expected {today.year}, after expenses", f"{income - spent:,.0f}")
    st.subheader("Where the money is")
    if latest.empty:
        st.info("No investments recorded yet.")
    else:
        if not held.empty:
            st.bar_chart(held.groupby("institution")["principal"].sum())
        st.dataframe(latest, hide_index=True, width="stretch")
    st.caption("Expected income is a full-year estimate at today's amounts and rates, not a promise.")

with tabs[1]:
    past = contrib[contrib["when"].dt.year <= today.year]
    months = (13 - past["when"].dt.month).where(past["when"].dt.year == today.year, 12)
    weights = (past["amount_num"] * months).groupby(past["member_name"].astype(str).str.strip()).sum()
    total = float(weights.sum())
    rows = []
    for name in names:
        mine = contrib[contrib["member_name"].astype(str).str.strip() == name]
        this_month = mine[(mine["when"].dt.year == today.year) & (mine["when"].dt.month == today.month)]
        share = float(weights.get(name, 0)) / total if total else 0.0
        rows.append({"Member": name, "Paid": mine["amount_num"].sum(),
                     "This month": this_month["amount_num"].sum(),
                     "Share %": round(share * 100, 1),
                     "Expected return": round(share * (income - spent))})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

if officer:
    with tabs[2]:
        with st.form("member", clear_on_submit=True):
            name = st.text_input("New member name").strip()
            mail = st.text_input("Member email (optional)").strip().lower()
            if st.form_submit_button("Add member", disabled=not can_write) and name:
                if name.lower() in [n.lower() for n in names]:
                    st.error("That member already exists.")
                else:
                    save(lambda: append_row(cfg, "members", [f"MEM-{now()}", name, mail, "Member",
                         str(today), "Active"]), f"Added {name}.")

        with st.form("tx"):
            kind = st.selectbox("Type", ["Contribution", "Expense", "Loan repayment", "Rent"])
            who = st.selectbox("Member", [""] + names)
            day = st.date_input("Date", value=today)
            amount = st.number_input("Amount (KES)", min_value=0.0, step=500.0)
            channel = st.selectbox("Channel", ["M-Pesa", "KCB", "SBM", "Stima SACCO", "Loop Paybill"])
            ref = st.text_input("M-Pesa or bank code").strip().upper()
            note = st.text_input("Comment")
            if st.form_submit_button("Save transaction", disabled=not can_write):
                if not ref or amount <= 0 or (kind == "Contribution" and not who):
                    st.error("Enter a code and amount, and select a member for contributions.")
                else:
                    def record():
                        if has_live_reference(read_tab(cfg, "contributions"), ref):
                            raise ValueError("this code is already recorded and not voided.")
                        append_row(cfg, "contributions", [f"TX-{now()}", str(day), kind, who, amount,
                                   channel, ref, day.strftime("%Y-%m"), note, "Unverified", "", me])
                    save(record, f"Saved {ref}.")

        with st.form("file"):
            src = st.selectbox("Statement from", ["M-Pesa", "KCB", "SBM", "Stima SACCO", "CIC", "APA"])
            month = st.text_input("Month (YYYY-MM)", value=today.strftime("%Y-%m")).strip()
            file = st.file_uploader("File", type=["pdf", "csv"])
            note = st.text_input("Comment on this upload").strip()
            if st.form_submit_button("Upload statement", disabled=not can_write):
                if not (file and note and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month)):
                    st.error("Choose a file, add a comment and use YYYY-MM for the month.")
                else:
                    stamp = now()
                    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{month}_{src}_{stamp}_{file.name}")
                    def upload():
                        link = push_file_to_vault(cfg, safe, file.getvalue())
                        append_row(cfg, "verifications",
                                   [f"VER-{stamp}", month, src, safe, link, me, stamp, note])
                    save(upload, f"Uploaded {safe}.")
        if not ver.empty:
            st.subheader("Uploaded statements")
            st.dataframe(ver, hide_index=True, width="stretch")

    with tabs[3]:
        bank_csv = st.file_uploader("Bank statement (CSV)", type="csv")
        if bank_csv and st.button("Check records", disabled=not can_write):
            text = bank_csv.getvalue().decode("utf-8-sig", "replace")
            lines = list(csv.reader(io.StringIO(text)))
            results = {}
            for r in live.itertuples():
                ref = str(r.reference).strip().upper()
                hits = [l for l in lines if ref and ref in re.split(r"[^A-Z0-9]+", " ".join(l).upper())]
                if hits:
                    values = number(pd.Series([x for l in hits for x in l], dtype=str)).abs()
                    match = (values - r.amount_num).abs().lt(0.01).any()
                    results[str(r.tx_id)] = "Verified" if match else "Amount mismatch"
            if results:
                save(lambda: update_by_id(cfg, "contributions", "tx_id", "verified", results),
                     f"Checked {len(results)} record(s).")
            else:
                st.info("No transaction codes in this file matched the records.")
        st.dataframe(tx.drop(columns=["amount_num", "when"]), hide_index=True, width="stretch")
        if not live.empty:
            with st.form("void"):
                pick = st.selectbox("Void a record (tx_id)", live["tx_id"].astype(str))
                why = st.text_input("Reason").strip()
                if st.form_submit_button("Void record", disabled=not can_write) and why:
                    save(lambda: update_by_id(cfg, "contributions", "tx_id", "void_reason",
                         {pick: f"{why} ({me})"}), f"Voided {pick}.")

    with tabs[4]:
        with st.form("inv", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            name = c1.text_input("Name").strip()
            typ = c2.selectbox("Type", ["Bank account", "SACCO", "Money market", "Fixed income",
                                        "Rental", "Loan", "Other"])
            place = c3.text_input("Institution").strip()
            c4, c5, c6, c7 = st.columns(4)
            principal = c4.number_input("Principal (KES)", min_value=0.0, step=1000.0)
            value = c5.number_input("Current value / balance", min_value=0.0, step=1000.0)
            rate = c6.number_input("Yearly rate %", min_value=0.0, step=0.1)
            wht = c7.number_input("Tax / WHT %", min_value=0.0, max_value=100.0, step=0.5)
            status = st.selectbox("Status", ["Active", "Matured", "Overdue", "Closed"])
            day = st.date_input("Figures as at", value=today)
            note = st.text_input("Note")
            if st.form_submit_button("Add investment snapshot", disabled=not can_write) and name:
                save(lambda: append_row(cfg, "investments", [f"INV-{now()}", name, typ, place, principal,
                     value, rate, wht, "", "", status, str(day), note]), "Investment snapshot added.")
