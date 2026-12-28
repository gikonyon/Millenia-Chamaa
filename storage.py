from __future__ import annotations

from typing import Any
import gspread
import pandas as pd
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaInMemoryUpload

SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
]

SERVICE_ACCOUNT_FIELDS = (
    "type",
    "project_id",
    "private_key_id",
    "private_key",
    "client_email",
    "client_id",
    "auth_uri",
    "token_uri",
    "auth_provider_x509_cert_url",
    "client_x509_cert_url",
)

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


def normalize_storage_config(secrets_obj: Any) -> dict[str, Any]:
    """Normalize [gcp_storage] and optional [storage] into one config dict."""
    cfg: dict[str, Any] = {}

    if "storage" in secrets_obj:
        cfg.update(dict(secrets_obj["storage"]))

    if "gcp_storage" in secrets_obj:
        gcp = dict(secrets_obj["gcp_storage"])
        for k, v in gcp.items():
            cfg[k] = v

    if "private_key" in cfg and isinstance(cfg["private_key"], str):
        cfg["private_key"] = cfg["private_key"].replace("\\n", "\n")

    return cfg


def _build_credentials(storage_cfg: dict[str, Any]) -> Credentials:
    info = {k: storage_cfg[k] for k in SERVICE_ACCOUNT_FIELDS if storage_cfg.get(k)}
    if storage_cfg.get("universe_domain"):
        info["universe_domain"] = storage_cfg["universe_domain"]

    missing = [k for k in ("type", "private_key", "client_email", "token_uri") if not info.get(k)]
    if missing:
        raise ValueError(f"Missing service account field(s) in [gcp_storage]: {', '.join(missing)}")

    return Credentials.from_service_account_info(info, scopes=SCOPES)


def _sheets_client(storage_cfg: dict[str, Any]) -> gspread.Client:
    return gspread.authorize(_build_credentials(storage_cfg))


def _drive_service(storage_cfg: dict[str, Any]):
    return build("drive", "v3", credentials=_build_credentials(storage_cfg), cache_discovery=False)


def _get_worksheet(storage_cfg: dict[str, Any], tab_name: str):
    spreadsheet_id = str(storage_cfg.get("spreadsheet_id", "")).strip()
    if not spreadsheet_id:
        raise ValueError("Missing spreadsheet_id in [gcp_storage] / [storage] secrets.")
    gc = _sheets_client(storage_cfg)
    sh = gc.open_by_key(spreadsheet_id)
    return sh.worksheet(tab_name)


def read_tab(storage_cfg: dict[str, Any], tab_name: str) -> pd.DataFrame:
    ws = _get_worksheet(storage_cfg, tab_name)
    rows = ws.get_all_values()
    headers = EXPECTED_HEADERS.get(tab_name, [])
    if not rows:
        return pd.DataFrame(columns=headers)

    sheet_headers = [h.strip() for h in rows[0]]
    data_rows = rows[1:]
    if not data_rows:
        return pd.DataFrame(columns=sheet_headers or headers)

    width = len(sheet_headers)
    normalized = [list(r[:width]) + [""] * max(0, width - len(r)) for r in data_rows]
    return pd.DataFrame(normalized, columns=sheet_headers)


def append_row(storage_cfg: dict[str, Any], tab_name: str, row_values: list[Any]) -> None:
    ws = _get_worksheet(storage_cfg, tab_name)
    ws.append_row(["" if v is None else v for v in row_values], value_input_option="USER_ENTERED")


def update_cell_by_id(
    storage_cfg: dict[str, Any],
    tab_name: str,
    id_col: str,
    id_value: str,
    target_col: str,
    new_value: Any,
) -> bool:
    ws = _get_worksheet(storage_cfg, tab_name)
    rows = ws.get_all_values()
    if not rows:
        return False
    headers = [h.strip() for h in rows[0]]
    if id_col not in headers or target_col not in headers:
        return False

    id_idx = headers.index(id_col)
    tgt_idx = headers.index(target_col) + 1

    for r_idx, row in enumerate(rows[1:], start=2):
        if len(row) > id_idx and str(row[id_idx]).strip() == str(id_value).strip():
            ws.update_cell(r_idx, tgt_idx, "" if new_value is None else new_value)
            return True
    return False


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
    folder_id = str(storage_cfg.get("folder_id", "")).strip()
    if not folder_id:
        raise ValueError("Missing folder_id in [gcp_storage] / [storage] secrets.")

    service = _drive_service(storage_cfg)
    metadata = {"name": file_name, "parents": [folder_id]}
    media = MediaInMemoryUpload(file_bytes, mimetype=mime_type, resumable=False)

    return (
        service.files()
        .create(body=metadata, media_body=media, fields="id, name, webViewLink")
        .execute()
    )
