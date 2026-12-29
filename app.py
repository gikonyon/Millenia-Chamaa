import csv
import datetime as dt
import hashlib
import io
import json
import re
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from storage import (
    append_row,
    has_live_reference,
    normalize_storage_config,
    push_file_to_drive,
    read_tab,
    update_cell_by_id,
)

st.set_page_config(page_title="Millenia Chama", layout="wide")

try:
    secret_keys = set(st.secrets.keys())
except Exception:
    secret_keys = set()

missing = [k for k in ["auth", "access", "github_storage"] if k not in secret_keys]
if missing:
    st.error("Setup incomplete. Add these sections in Streamlit Secrets: " + ", ".join(missing))
    st.stop()

auth_cfg = dict(st.secrets["auth"])
access_cfg = dict(st.secrets["access"])
officers = [str(e).strip().lower() for e in access_cfg.get("officers", [])]
viewers = [str(e).strip().lower() for e in access_cfg.get("members", [])]

qp = st.query_params
if "error" in qp:
    st.error(f"Google sign-in failed ({qp.get('error')}): {qp.get('error_description', '')}")
    if st.button("Clear OAuth error"):
        st.query_params.clear()
        st.rerun()
    st.stop()

oauth_logged_in = hasattr(st, "user") and bool(getattr(st.user, "is_logged_in", False))
oauth_email = str(getattr(st.user, "email", "")).strip().lower() if oauth_logged_in else ""
oauth_verified = bool(getattr(st.user, "email_verified", True)) if oauth_logged_in else False

# Optional fallback unlock if Google OAuth keeps bouncing back on /oauth2callback.
fallback_code = str(access_cfg.get("fallback_officer_code", "")).strip()
fallback_email = str(access_cfg.get("fallback_officer_email", officers[0] if officers else "gikonyo82@gmail.com")).strip().lower()

if "manual_auth_email" not in st.session_state:
    st.session_state["manual_auth_email"] = ""

if oauth_logged_in and oauth_email:
    active_email = oauth_email
    email_verified = oauth_verified
    auth_mode = "google"
elif st.session_state["manual_auth_email"]:
    active_email = st.session_state["manual_auth_email"]
    email_verified = True
    auth_mode = "fallback"
else:
    active_email = ""
    email_verified = False
    auth_mode = "none"

if not active_email:
    st.title("Millenia Chama")
    st.caption("Sign in with your approved Google account to view the chama ledger.")
    st.button("Sign in with Google", on_click=st.login, type="primary")

    if "code" in qp or "state" in qp:
        st.warning(
            "Google returned to the app, but no session cookie was created. "
            "Check that `redirect_uri` in Secrets matches Google Cloud Console "
            "(`.../oauth2callback`), `client_secret` is active, and `Authlib` is installed."
        )
        with st.expander("Auth config check (non-secret)"):
            st.write(
                {
                    "redirect_uri": auth_cfg.get("redirect_uri", ""),
                    "client_id_present": bool(str(auth_cfg.get("client_id", "")).strip()),
                    "client_secret_present": bool(str(auth_cfg.get("client_secret", "")).strip()),
                    "cookie_secret_present": bool(str(auth_cfg.get("cookie_secret", "")).strip()),
                    "query_params_present": list(qp.keys()),
                }
            )

    if fallback_code:
        with st.expander("Temporary officer access (while OAuth callback is fixed)"):
            entered_code = st.text_input("Officer access code", type="password")
            if st.button("Unlock ledger"):
                if hashlib.sha256(entered_code.encode()).hexdigest() == hashlib.sha256(fallback_code.encode()).hexdigest() and entered_code == fallback_code:
                    st.session_state["manual_auth_email"] = fallback_email
                    st.rerun()
                else:
                    st.error("Invalid access code.")
    st.stop()

st.sidebar.markdown(f"**Signed in:** {active_email}")
st.sidebar.caption(f"Auth mode: {auth_mode}")
if auth_mode == "google":
    st.sidebar.button("Sign out", on_click=st.logout)
else:
    if st.sidebar.button("Sign out"):
        st.session_state["manual_auth_email"] = ""
        st.rerun()

if active_email not in officers + viewers or not email_verified:
    st.error("This account has no access. Ask a chama official to add it.")
    st.stop()

officer = active_email in officers
storage_cfg = normalize_storage_config(st.secrets)


@st.cache_data(ttl=30, show_spinner=False)
def _load_tab_cached(storage_json: str, tab_name: str) -> pd.DataFrame:
    cfg = json.loads(storage_json)
    return read_tab(cfg, tab_name)


def load_safe(tab: str) -> pd.DataFrame:
    try:
        payload = json.dumps(storage_cfg, sort_keys=True)
        return _load_tab_cached(payload, tab)
    except Exception as exc:
        st.warning(f"Could not read '{tab}' tab: {exc}")
        return pd.DataFrame()


def to_float_series(df: pd.DataFrame, col: str) -> pd.Series:
    if df.empty or col not in df.columns:
        return pd.Series(dtype=float)
    cleaned = (
        df[col]
        .astype(str)
        .str.replace(",", "", regex=False)
        .str.replace("KES", "", regex=False)
        .str.strip()
    )
    return pd.to_numeric(cleaned, errors="coerce").fillna(0.0)


df_members = load_safe("members")
df_accounts = load_safe("accounts")
df_inv = load_safe("investments")
df_tx = load_safe("contributions")
df_ver = load_safe("verifications")

year = dt.date.today().year
month_now = dt.date.today().month

if not df_inv.empty:
    df_inv = df_inv.copy()
    for col in ["principal", "current_value", "expected_rate", "wht"]:
        df_inv[col] = to_float_series(df_inv, col)
    inv_type = df_inv["type"].astype(str) if "type" in df_inv.columns else pd.Series("", index=df_inv.index)
    inv_status = df_inv["status"].astype(str) if "status" in df_inv.columns else pd.Series("Active", index=df_inv.index)
    bank_df = df_inv[inv_type == "Bank account"]
    held_df = df_inv[(inv_type != "Bank account") & (inv_status != "Closed")]
    income = float(
        (held_df["principal"] * held_df["expected_rate"] / 100.0 * (1.0 - held_df["wht"] / 100.0)).sum()
    )
    invested_total = float(held_df["principal"].sum())
    held_val_total = float(held_df["current_value"].sum())
    bank_total = float(bank_df["current_value"].sum())
else:
    bank_df = pd.DataFrame()
    held_df = pd.DataFrame()
    income = invested_total = held_val_total = bank_total = 0.0

if not df_accounts.empty:
    bank_total += float(to_float_series(df_accounts, "current_balance").sum())

if not df_tx.empty:
    df_tx = df_tx.copy()
    df_tx["amount_num"] = to_float_series(df_tx, "amount")
    df_tx["date_parsed"] = pd.to_datetime(df_tx.get("date", ""), errors="coerce")
    if "void_reason" in df_tx.columns:
        live = df_tx[df_tx["void_reason"].astype(str).str.strip() == ""]
    else:
        live = df_tx
    if "kind" in live.columns:
        exp_mask = live["kind"].astype(str).str.lower() == "expense"
        year_mask = live["date_parsed"].dt.year == year
        spent = float(live.loc[exp_mask & year_mask, "amount_num"].sum())
    else:
        spent = 0.0
else:
    live = pd.DataFrame()
    spent = 0.0

tabs = st.tabs(["Dashboard", "Members"] + (["Record", "Verify", "Investments"] if officer else []))

with tabs[0]:
    a, b, c, d = st.columns(4)
    a.metric("Invested (KES)", f"{invested_total:,.0f}")
    b.metric("Current value", f"{held_val_total:,.0f}")
    c.metric("In bank accounts", f"{bank_total:,.0f}")
    d.metric(f"Expected {year}, after expenses", f"{income - spent:,.0f}")

    st.subheader("Where the money is")
    if not held_df.empty and "institution" in held_df.columns:
        st.bar_chart(held_df.groupby("institution")["principal"].sum())
    if not df_inv.empty:
        st.dataframe(df_inv, hide_index=True, width="stretch")
    else:
        st.info("No investments seeded yet. Add rows in the Investments tab or in data/millenia_ledger.json.")
    st.caption("Expected income is a full-year estimate at today's amounts and rates, not a promise.")

with tabs[1]:
    member_names = (
        sorted(df_members["full_name"].astype(str).unique().tolist())
        if (not df_members.empty and "full_name" in df_members.columns)
        else []
    )
    rows, weights = [], {}
    if not live.empty and "kind" in live.columns:
        contrib_live = live[live["kind"].astype(str).str.lower().isin(["contribution", ""])]
        for r in contrib_live.itertuples():
            dt_val = getattr(r, "date_parsed", pd.NaT)
            if pd.notna(dt_val) and dt_val.year <= year:
                months_w = 12 if dt_val.year < year else 13 - dt_val.month
                m_name = str(getattr(r, "member_name", "")).strip()
                weights[m_name] = weights.get(m_name, 0.0) + float(getattr(r, "amount_num", 0.0)) * months_w
    total_w = sum(weights.values())
    for m_name in member_names:
        if not live.empty and "member_name" in live.columns:
            mine = live[live["member_name"].astype(str).str.strip() == m_name]
            paid = float(mine["amount_num"].sum())
            this_mo = float(
                mine.loc[
                    (mine["date_parsed"].dt.year == year) & (mine["date_parsed"].dt.month == month_now),
                    "amount_num",
                ].sum()
            )
        else:
            paid = this_mo = 0.0
        share = weights.get(m_name, 0.0) / total_w if total_w else 0.0
        rows.append(
            {
                "Member": m_name,
                "Paid": paid,
                "This month": this_mo,
                "Share %": round(share * 100, 1),
                "Expected return": round(share * (income - spent)),
            }
        )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

if officer:
    with tabs[2]:
        with st.form("add_member_form", clear_on_submit=True):
            n = st.text_input("New member name")
            m_email = st.text_input("Member email (optional)")
            if st.form_submit_button("Add member") and n.strip():
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
                append_row(
                    storage_cfg,
                    "members",
                    [
                        f"MEM-{stamp}",
                        n.strip(),
                        m_email.strip().lower(),
                        "Member",
                        datetime.now().strftime("%Y-%m-%d"),
                        "Active",
                    ],
                )
                st.cache_data.clear()
                st.success(f"Added {n.strip()}.")
                st.rerun()

        member_choices = (
            sorted(df_members["full_name"].astype(str).unique().tolist())
            if (not df_members.empty and "full_name" in df_members.columns)
            else []
        )
        with st.form("tx_form", clear_on_submit=True):
            kind = st.selectbox("Type", ["Contribution", "Expense", "Loan repayment", "Rent"])
            who = st.selectbox("Member", [""] + member_choices)
            day = st.date_input("Date")
            amt = st.number_input("Amount (KES)", min_value=0.0, step=500.0)
            channel = st.selectbox("Channel", ["M-Pesa", "KCB", "SBM", "Stima SACCO", "Loop Paybill"])
            ref = st.text_input("M-Pesa or bank code").strip().upper()
            note = st.text_input("Comment")
            if st.form_submit_button("Save transaction"):
                if not ref or amt <= 0 or (kind == "Contribution" and not who):
                    st.error("Enter a code and amount, and select a member for contributions.")
                elif has_live_reference(df_tx, ref):
                    st.error("Not saved. This transaction code is already recorded and not voided.")
                else:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                    append_row(
                        storage_cfg,
                        "contributions",
                        [
                            f"TX-{stamp}",
                            day.strftime("%Y-%m-%d"),
                            kind,
                            who,
                            amt,
                            channel,
                            ref,
                            day.strftime("%Y-%m"),
                            note,
                            "Unverified",
                            "",
                            active_email,
                        ],
                    )
                    st.cache_data.clear()
                    st.success("Transaction saved to GitHub.")
                    st.rerun()

        with st.form("file_form", clear_on_submit=True):
            src = st.selectbox("Statement from", ["M-Pesa", "KCB", "SBM", "Stima SACCO", "CIC", "APA"])
            month = st.text_input("Month (YYYY-MM)", value=datetime.now().strftime("%Y-%m"))
            f = st.file_uploader("File", type=["pdf", "csv"])
            note = st.text_input("Comment on this upload")
            if st.form_submit_button("Upload statement") and f and month and note:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                safe_name = f"{month}_{src.replace(' ', '_')}_{stamp}_{f.name}"
                mime = "text/csv" if f.name.lower().endswith(".csv") else "application/pdf"
                created = push_file_to_drive(storage_cfg, safe_name, f.getvalue(), mime)
                append_row(
                    storage_cfg,
                    "verifications",
                    [f"VER-{stamp}", month, src, safe_name, created.get("webViewLink", ""), active_email, stamp, note],
                )
                st.cache_data.clear()
                st.success(f"Uploaded to GitHub Vault: {created.get('name')}")
                st.rerun()

        if not df_ver.empty:
            st.subheader("Uploaded Statements")
            st.dataframe(df_ver, hide_index=True, width="stretch")

    with tabs[3]:
        bankcsv = st.file_uploader("Bank statement (CSV)", type="csv")
        if bankcsv and st.button("Check records"):
            lines = list(csv.reader(io.StringIO(bankcsv.getvalue().decode("utf-8-sig", "replace"))))

            def _num(x):
                try:
                    return float(str(x).replace(",", "").replace("KES", "").strip())
                except ValueError:
                    return None

            updated_count = 0
            for r in live.itertuples():
                ref_val = str(getattr(r, "reference", "")).strip().upper()
                amt_val = float(getattr(r, "amount_num", 0.0))
                tx_id = str(getattr(r, "tx_id", "")).strip()
                if not ref_val or not tx_id:
                    continue
                hits = [l for l in lines if ref_val in re.split(r"[^A-Z0-9]+", " ".join(l).upper())]
                if hits:
                    ok = any(_num(x) == amt_val for l in hits for x in l)
                    status_val = "Verified" if ok else "Amount mismatch"
                    if update_cell_by_id(storage_cfg, "contributions", "tx_id", tx_id, "verified", status_val):
                        updated_count += 1
            st.cache_data.clear()
            st.success(f"Checked records. Updated {updated_count} row(s).")
            st.rerun()

        st.dataframe(df_tx, hide_index=True, width="stretch")

        if not live.empty and "tx_id" in live.columns:
            with st.form("void_form", clear_on_submit=True):
                tx_pick = st.selectbox("Void a record (tx_id)", live["tx_id"].astype(str).tolist())
                why = st.text_input("Reason")
                if st.form_submit_button("Void record") and why.strip():
                    update_cell_by_id(
                        storage_cfg,
                        "contributions",
                        "tx_id",
                        tx_pick,
                        "void_reason",
                        f"{why.strip()} ({active_email})",
                    )
                    st.cache_data.clear()
                    st.success(f"Voided {tx_pick}.")
                    st.rerun()

    with tabs[4]:
        with st.form("inv_form", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            name = c1.text_input("Name")
            typ = c2.selectbox(
                "Type",
                ["Bank account", "SACCO", "Money market", "Fixed income", "Rental", "Loan", "Other"],
            )
            place = c3.text_input("Institution")
            c4, c5, c6, c7 = st.columns(4)
            principal = c4.number_input("Invested / Principal (KES)", min_value=0.0, step=1000.0)
            curr_val = c5.number_input("Current value / balance", min_value=0.0, step=1000.0)
            rate = c6.number_input("Yearly rate %", min_value=0.0, step=0.1)
            wht = c7.number_input("Tax / WHT %", min_value=0.0, step=0.5)
            status = st.selectbox("Status", ["Active", "Matured", "Overdue", "Closed"])
            day = st.date_input("Figures as at")
            note = st.text_input("Note")
            if st.form_submit_button("Add investment snapshot") and name.strip():
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                append_row(
                    storage_cfg,
                    "investments",
                    [
                        f"INV-{stamp}",
                        name.strip(),
                        typ,
                        place.strip(),
                        principal,
                        curr_val,
                        rate,
                        wht,
                        "",
                        "",
                        status,
                        day.strftime("%Y-%m-%d"),
                        note,
                    ],
                )
                st.cache_data.clear()
                st.success("Investment snapshot added.")
                st.rerun()
