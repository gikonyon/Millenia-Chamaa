from __future__ import annotations

import base64
import json
from urllib import error, request

import pandas as pd

EXPECTED_HEADERS = {k: v.split() for k, v in {
    "members": "member_id full_name email role join_date status",
    "accounts": "account_id account_name institution current_balance as_of_date notes",
    "investments": "investment_id name type institution principal current_value expected_rate wht start_date maturity_date status as_of_date note",
    "contributions": "tx_id date kind member_name amount channel reference month comments verified void_reason created_by",
    "verifications": "verification_id month source file_name drive_link uploaded_by timestamp_utc comments",
}.items()}


def normalize_storage_config(secrets_obj):
    if secrets_obj is None or "github_storage" not in secrets_obj:
        return {}
    return dict(secrets_obj["github_storage"])


def _get(cfg, key, default=""):
    return str(cfg.get(key, default)).strip()


def is_writable(cfg):
    return bool(_get(cfg, "repo") and _get(cfg, "token"))


def _api(cfg, method, path, payload=None, query=""):
    repo, token = _get(cfg, "repo"), _get(cfg, "token")
    if not repo:
        raise ValueError("Missing repo in [github_storage].")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "millenia-chama-app",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    url = f"https://api.github.com/repos/{repo}/contents/{path}{query}"
    req = request.Request(url, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub storage {exc.code}: {body}") from exc


def _ledger_path(cfg):
    return _get(cfg, "path", "data/millenia_ledger.json").lstrip("/")


def _load_db(cfg):
    try:
        doc = _api(cfg, "GET", _ledger_path(cfg), query=f"?ref={_get(cfg, 'branch', 'main')}")
    except RuntimeError as exc:
        if str(exc).startswith("GitHub storage 404"):
            return {k: [] for k in EXPECTED_HEADERS}, None
        raise
    # GitHub omits content for files over 1 MB: stop rather than overwrite the ledger
    if doc.get("size", 0) and not doc.get("content"):
        raise RuntimeError("Ledger is too large to read this way. Nothing was changed.")
    raw = base64.b64decode(doc.get("content", "")).decode("utf-8")
    parsed = json.loads(raw) if raw.strip() else {}
    return {**parsed, **{k: list(parsed.get(k, [])) for k in EXPECTED_HEADERS}}, doc.get("sha")


def _put(cfg, path, content, message, sha=None):
    if not is_writable(cfg):
        raise PermissionError("GitHub write token missing in [github_storage].")
    payload = {
        "message": message,
        "content": base64.b64encode(content).decode("ascii"),
        "branch": _get(cfg, "branch", "main"),
    }
    if sha:
        payload["sha"] = sha
    return _api(cfg, "PUT", path, payload)


def _save_db(cfg, db, sha, message):
    _put(cfg, _ledger_path(cfg), json.dumps(db, indent=2).encode(), message, sha)


def read_tab(cfg, tab):
    db, _ = _load_db(cfg)
    headers = EXPECTED_HEADERS[tab]
    if not db[tab]:
        return pd.DataFrame(columns=headers)
    return pd.DataFrame(db[tab]).reindex(columns=headers).fillna("")


def append_row(cfg, tab, values):
    db, sha = _load_db(cfg)
    db[tab].append(dict(zip(EXPECTED_HEADERS[tab], values)))
    _save_db(cfg, db, sha, f"Append {tab} record")


def update_by_id(cfg, tab, id_col, target_col, new_values):
    """new_values is {id: value}. All changes are saved in one commit."""
    db, sha = _load_db(cfg)
    changed = 0
    for row in db[tab]:
        key = str(row.get(id_col, "")).strip()
        if key in new_values:
            row[target_col] = new_values[key]
            changed += 1
    if changed:
        _save_db(cfg, db, sha, f"Update {tab}.{target_col}")
    return changed


def has_live_reference(df, ref):
    if df.empty:
        return False
    same = df["reference"].astype(str).str.strip().str.upper() == ref.strip().upper()
    live = df["void_reason"].astype(str).str.strip() == ""
    return bool((same & live).any())


def push_file_to_vault(cfg, file_name, file_bytes):
    res = _put(cfg, f"vault/{file_name}", file_bytes, f"Upload statement {file_name}")
    return res.get("content", {}).get("html_url", "")
