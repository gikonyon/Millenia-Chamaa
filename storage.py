from __future__ import annotations

import base64
import json
from typing import Any
from urllib import error, request
import pandas as pd

EXPECTED_HEADERS: dict[str, list[str]] = {
    "members": ["member_id", "full_name", "email", "role", "join_date", "status"],
    "accounts": ["account_id", "account_name", "institution", "current_balance", "as_of_date", "notes"],
    "investments": [
        "investment_id",
        "name",
        "type",
        "institution",
        "principal",
        "current_value",
        "expected_rate",
        "wht",
        "start_date",
        "maturity_date",
        "status",
        "as_of_date",
        "note",
    ],
    "contributions": [
        "tx_id",
        "date",
        "kind",
        "member_name",
        "amount",
        "channel",
        "reference",
        "month",
        "comments",
        "verified",
        "void_reason",
        "created_by",
    ],
    "verifications": [
        "verification_id",
        "month",
        "source",
        "file_name",
        "drive_link",
        "uploaded_by",
        "timestamp_utc",
        "comments",
    ],
}

EMPTY_DB: dict[str, list[dict[str, Any]]] = {k: [] for k in EXPECTED_HEADERS}


def normalize_storage_config(secrets_obj: Any) -> dict[str, Any]:
    if secrets_obj is None:
        return {}
    if "github_storage" in secrets_obj:
        cfg = dict(secrets_obj["github_storage"])
        for key in ("repo", "branch", "path", "token"):
            if key in cfg and cfg[key] is not None:
                cfg[key] = str(cfg[key]).strip()
        return cfg
    return {}


def is_writable(cfg: dict[str, Any]) -> bool:
    return bool(str(cfg.get("repo", "")).strip() and str(cfg.get("token", "")).strip())


def _api_request(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "millenia-chama-app",
    }
    clean_token = str(token or "").strip()
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = request.Request(url, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub storage {exc.code}: {body}") from exc


def _load_db(cfg: dict[str, Any]) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    repo = str(cfg.get("repo", "")).strip()
    path = str(cfg.get("path", "data/millenia_ledger.json")).strip().lstrip("/")
    branch = str(cfg.get("branch", "main")).strip() or "main"
    token = str(cfg.get("token", "")).strip()
    if not repo:
        raise ValueError("Missing repo in [github_storage].")
    if not token:
        raise ValueError("Missing token in [github_storage].")

    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={branch}"
    try:
        doc = _api_request("GET", url, token)
    except RuntimeError as exc:
        if "404" in str(exc):
            return {k: list(v) for k, v in EMPTY_DB.items()}, None
        raise

    raw = base64.b64decode(doc.get("content", "")).decode("utf-8")
    parsed = json.loads(raw) if raw.strip() else {}
    db = {k: list(parsed.get(k, [])) for k in EXPECTED_HEADERS}
    return db, doc.get("sha")


def _save_db(
    cfg: dict[str, Any],
    db: dict[str, list[dict[str, Any]]],
    sha: str | None,
    message: str,
) -> None:
    repo = str(cfg.get("repo", "")).strip()
    path = str(cfg.get("path", "data/millenia_ledger.json")).strip().lstrip("/")
    branch = str(cfg.get("branch", "main")).strip() or "main"
    token = str(cfg.get("token", "")).strip()
    if not (repo and token):
        raise PermissionError("GitHub write token missing in [github_storage].")

    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    encoded = base64.b64encode(json.dumps(db, indent=2).encode("utf-8")).decode("ascii")
    payload: dict[str, Any] = {"message": message, "content": encoded, "branch": branch}
    if sha:
        payload["sha"] = sha
    _api_request("PUT", url, token, payload)


def read_tab(storage_cfg: dict[str, Any], tab_name: str) -> pd.DataFrame:
    db, _ = _load_db(storage_cfg)
    headers = EXPECTED_HEADERS.get(tab_name, [])
    rows = db.get(tab_name, [])
    if not rows:
        return pd.DataFrame(columns=headers)
    return pd.DataFrame(rows).reindex(columns=headers, fill_value="")


def append_row(storage_cfg: dict[str, Any], tab_name: str, row_values: list[Any]) -> None:
    headers = EXPECTED_HEADERS[tab_name]
    record = {
        h: ("" if i >= len(row_values) or row_values[i] is None else row_values[i])
        for i, h in enumerate(headers)
    }
    db, sha = _load_db(storage_cfg)
    db.setdefault(tab_name, []).append(record)
    _save_db(storage_cfg, db, sha, f"Append {tab_name} record")


def update_cell_by_id(
    storage_cfg: dict[str, Any],
    tab_name: str,
    id_col: str,
    id_value: str,
    target_col: str,
    new_value: Any,
) -> bool:
    db, sha = _load_db(storage_cfg)
    rows = db.get(tab_name, [])
    changed = False
    for row in rows:
        if str(row.get(id_col, "")).strip() == str(id_value).strip():
            row[target_col] = "" if new_value is None else new_value
            changed = True
            break
    if changed:
        _save_db(storage_cfg, db, sha, f"Update {tab_name}.{target_col} for {id_value}")
    return changed


def has_live_reference(df_contributions: pd.DataFrame, ref: str) -> bool:
    if df_contributions.empty or "reference" not in df_contributions.columns:
        return False
    target = ref.strip().upper()
    if not target:
        return False
    refs = df_contributions["reference"].astype(str).str.strip().str.upper()
    if "void_reason" in df_contributions.columns:
        voids = df_contributions["void_reason"].astype(str).str.strip()
        live_mask = (refs == target) & (voids == "")
    else:
        live_mask = refs == target
    return bool(live_mask.any())


def push_file_to_drive(
    storage_cfg: dict[str, Any],
    file_name: str,
    file_bytes: bytes,
    mime_type: str,
) -> dict[str, Any]:
    repo = str(storage_cfg.get("repo", "")).strip()
    branch = str(storage_cfg.get("branch", "main")).strip() or "main"
    token = str(storage_cfg.get("token", "")).strip()
    if not (repo and token):
        raise PermissionError("GitHub write token missing in [github_storage].")

    vault_path = f"vault/{file_name}"
    url = f"https://api.github.com/repos/{repo}/contents/{vault_path}"
    encoded = base64.b64encode(file_bytes).decode("ascii")
    res = _api_request(
        "PUT",
        url,
        token,
        {"message": f"Upload statement {file_name}", "content": encoded, "branch": branch},
    )
    content = res.get("content", {})
    return {
        "id": content.get("sha", ""),
        "name": file_name,
        "webViewLink": content.get("html_url", ""),
    }
