import datetime as dt, re, csv, io
import pandas as pd, sqlalchemy as sa, streamlit as st
from google.cloud.sql.connector import Connector
from google.oauth2 import service_account

st.set_page_config(page_title="Millenia Chama", layout="wide")
try:
    missing = [k for k in ["auth", "access", "db", "gcp"] if k not in st.secrets]
except Exception:
    missing = ["auth", "access", "db", "gcp"]
if missing:
    st.error("Setup incomplete. Add these sections in the app's Secrets: " + ", ".join(missing))
    st.stop()
if not st.user.is_logged_in:
    st.title("Millenia Chama")
    st.button("Sign in with Google", on_click=st.login)
    st.stop()
email = str(st.user.email).lower()
officers = [e.lower() for e in st.secrets["access"]["officers"]]
viewers = [e.lower() for e in st.secrets["access"]["members"]]
st.sidebar.write(email)
st.sidebar.button("Sign out", on_click=st.logout)
if email not in officers + viewers or not st.user.get("email_verified"):
    st.error("This account has no access. Ask a chama official to add it.")
    st.stop()
officer = email in officers

@st.cache_resource
def engine():
    creds = service_account.Credentials.from_service_account_info(
        dict(st.secrets["gcp"]), scopes=["https://www.googleapis.com/auth/cloud-platform"])
    conn, c = Connector(credentials=creds, refresh_strategy="lazy"), st.secrets["db"]
    return sa.create_engine("postgresql+pg8000://", pool_pre_ping=True, creator=lambda: conn.connect(
        c["instance"], "pg8000", user=c["user"], password=c["password"], db=c["name"]))

def q(sql, **p):
    with engine().connect() as c:
        return pd.DataFrame(c.execute(sa.text(sql), p).mappings().all())

def run(sql, **p):
    with engine().begin() as c:
        c.execute(sa.text(sql), p)

inv = q("select * from investments order by type,name")
for col in ["invested", "current_value", "rate", "wht"]:
    inv[col] = inv[col].astype(float)
members = q("select * from members order by name")
names = dict(zip(members.get("id", []), members.get("name", [])))
tx = q("select * from tx order by tx_date desc,id desc")
if not tx.empty:
    tx["amount"] = tx["amount"].astype(float)
live = tx[tx.void_reason.isna()] if not tx.empty else tx
year = dt.date.today().year

tabs = st.tabs(["Dashboard", "Members"] + (["Record", "Verify", "Investments"] if officer else []))
with tabs[0]:
    bank = inv[inv.type == "Bank account"]
    held = inv[(inv.type != "Bank account") & (inv.status != "Closed")]
    income = (held.invested * held.rate / 100 * (1 - held.wht / 100)).sum()
    spent = sum(r.amount for r in live.itertuples() if r.kind == "Expense" and r.tx_date.year == year)
    a, b, c, d = st.columns(4)
    a.metric("Invested (KES)", f"{held.invested.sum():,.0f}")
    b.metric("Current value", f"{held.current_value.sum():,.0f}")
    c.metric("In bank accounts", f"{bank.current_value.sum():,.0f}")
    d.metric(f"Expected {year}, after expenses", f"{income - spent:,.0f}")
    st.subheader("Where the money is")
    st.bar_chart(held.groupby("institution").invested.sum())
    st.dataframe(inv[["name","type","institution","invested","current_value","rate","status","as_at","note"]],
                 hide_index=True, use_container_width=True)
    st.caption("Expected income is a full-year estimate at today's amounts and rates, not a promise.")

with tabs[1]:
    rows, weights = [], {}
    for r in live.itertuples():
        if r.kind == "Contribution" and r.tx_date.year <= year:
            months = 12 if r.tx_date.year < year else 13 - r.tx_date.month
            weights[r.member_id] = weights.get(r.member_id, 0) + r.amount * months
    total = sum(weights.values())
    for i, n in names.items():
        mine = [r for r in live.itertuples() if r.kind == "Contribution" and r.member_id == i]
        share = weights.get(i, 0) / total if total else 0
        rows.append({"Member": n, "Paid": sum(r.amount for r in mine),
            "This month": sum(r.amount for r in mine if (r.tx_date.year, r.tx_date.month) == (year, dt.date.today().month)),
            "Share %": round(share * 100, 1), "Expected return": round(share * (income - spent))})
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)

if officer:
    with tabs[2]:
        with st.form("member", clear_on_submit=True):
            n = st.text_input("New member name")
            if st.form_submit_button("Add member") and n.strip():
                run("insert into members(name) values(:n) on conflict do nothing", n=n.strip()); st.rerun()
        with st.form("tx", clear_on_submit=True):
            kind = st.selectbox("Type", ["Contribution", "Expense", "Loan repayment", "Rent"])
            who = st.selectbox("Member", [None] + list(names), format_func=lambda i: names.get(i, "None"))
            day, amt = st.date_input("Date"), st.number_input("Amount (KES)", min_value=0.0)
            ref, note = st.text_input("M-Pesa or bank code").strip().upper(), st.text_input("Comment")
            if st.form_submit_button("Save transaction"):
                if not ref or amt <= 0 or (kind == "Contribution" and who is None):
                    st.error("Enter a code and amount, and a member for contributions.")
                else:
                    try:
                        run("insert into tx(kind,member_id,tx_date,amount,ref,comment,created_by) values(:k,:m,:d,:a,:r,:c,:e)",
                            k=kind, m=who, d=day, a=amt, r=ref, c=note, e=email)
                        st.rerun()
                    except sa.exc.DBAPIError:
                        st.error("Not saved. Check that this code isn't already recorded.")
        with st.form("file", clear_on_submit=True):
            src = st.selectbox("Statement from", ["M-Pesa","KCB","SBM","Stima SACCO","CIC","APA"])
            month = st.text_input("Month (YYYY-MM)")
            f, note = st.file_uploader("File", type=["pdf","csv"]), st.text_input("Comment on this upload")
            if st.form_submit_button("Upload statement") and f and month and note:
                run("insert into statements(source,month,filename,data,comment,uploaded_by) values(:s,:m,:f,:d,:c,:e)",
                    s=src, m=month, f=f.name, d=f.getvalue(), c=note, e=email); st.rerun()
        files = q("select id,month,source,filename,comment,uploaded_by from statements order by month desc")
        if not files.empty:
            st.dataframe(files, hide_index=True)
            pick = st.selectbox("Open a statement", files.id, format_func=lambda i: files.set_index("id").filename[i])
            got = q("select filename,data from statements where id=:i", i=int(pick)).iloc[0]
            st.download_button("Download", bytes(got.data), got.filename)

    with tabs[3]:
        bankcsv = st.file_uploader("Bank statement (CSV)", type="csv")
        if bankcsv and st.button("Check records"):
            lines = list(csv.reader(io.StringIO(bankcsv.getvalue().decode("utf-8-sig", "replace"))))
            def num(x):
                try: return float(x.replace(",", "").replace("KES", "").strip())
                except ValueError: return None
            for r in live.itertuples():
                hits = [l for l in lines if r.ref in re.split(r"[^A-Z0-9]+", " ".join(l).upper())]
                if hits:
                    ok = any(num(x) == r.amount for l in hits for x in l)
                    run("update tx set status=:s where id=:i", s="Verified" if ok else "Amount mismatch", i=r.id)
            st.rerun()
        st.dataframe(tx, hide_index=True)
        if not live.empty:
            with st.form("void", clear_on_submit=True):
                i = st.selectbox("Void a record (id)", live.id)
                why = st.text_input("Reason")
                if st.form_submit_button("Void record") and why:
                    run("update tx set void_reason=:w where id=:i", w=f"{why} ({email})", i=int(i)); st.rerun()

    with tabs[4]:
        pick = st.selectbox("Investment", ["New"] + inv.name.tolist())
        old = inv[inv.name == pick].iloc[0] if pick != "New" else {}
        types = ["Bank account","SACCO","Money market","Fixed income","Rental","Loan","Other"]
        states = ["Active","Matured","Overdue","Closed"]
        with st.form("inv"):
            name = st.text_input("Name", "" if pick == "New" else pick, disabled=pick != "New", key="n"+pick)
            typ = st.selectbox("Type", types, types.index(old.get("type", "Other")), key="t"+pick)
            place = st.text_input("Institution", old.get("institution") or "", key="p"+pick)
            vals = [st.number_input(l, value=float(old.get(k, 0)), min_value=0.0, key=k+pick) for k, l in
                    [("invested","Invested"),("current_value","Current value or balance"),("rate","Yearly rate %"),("wht","Tax %")]]
            status = st.selectbox("Status", states, states.index(old.get("status", "Active")), key="s"+pick)
            day = st.date_input("Figures as at", key="d"+pick)
            note = st.text_input("Note", old.get("note") or "", key="o"+pick)
            if st.form_submit_button("Save investment") and name:
                run("""insert into investments values(:n,:t,:p,:a,:b,:r,:w,:s,:d,:o)
                  on conflict(name) do update set type=:t,institution=:p,invested=:a,current_value=:b,
                  rate=:r,wht=:w,status=:s,as_at=:d,note=:o""",
                  n=name,t=typ,p=place,a=vals[0],b=vals[1],r=vals[2],w=vals[3],s=status,d=day,o=note); st.rerun()
