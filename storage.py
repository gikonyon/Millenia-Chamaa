from __future__ import annotations

from typing import Any
import pandas as pd
import gspread
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaInMemoryUpload

SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
]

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


def _build_credentials(storage_cfg: dict[str, Any]) -> Credentials:
    required = ("client_id", "client_secret", "refresh_token")
    missing = [k for k in required if not storage_cfg.get(k)]
    if missing:
        raise ValueError(f"Missing [storage] secret(s): {', '.join(missing)}")

    return Credentials(
        token=None,
        refresh_token=storage_cfg["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=storage_cfg["client_id"],
        client_secret=storage_cfg["client_secret"],
        scopes=SCOPES,
    )


def _sheets_client(storage_cfg: dict[str, Any]) -> gspread.Client:
    return gspread.authorize(_build_credentials(storage_cfg))


def _drive_service(storage_cfg: dict[str, Any]):
    return build("drive", "v3", credentials=_build_credentials(storage_cfg), cache_discovery=False)


def _get_worksheet(storage_cfg: dict[str, Any], tab_name: str):
    spreadsheet_id = storage_cfg.get("spreadsheet_id")
    if not spreadsheet_id:
        raise ValueError("Missing storage.spreadsheet_id in Streamlit Secrets.")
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
    tgt_idx = headers.index(target_col) + 1  # 1-based for gspread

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
    folder_id = storage_cfg.get("folder_id")
    if not folder_id:
        raise ValueError("Missing storage.folder_id in Streamlit Secrets.")

    service = _drive_service(storage_cfg)
    metadata = {"name": file_name, "parents": [folder_id]}
    media = MediaInMemoryUpload(file_bytes, mimetype=mime_type, resumable=False)

    return (
        service.files()
        .create(body=metadata, media_body=media, fields="id, name, webViewLink")
        .execute()
    )
