from __future__ import annotations

import os
from typing import List


class SheetsClient:
    def __init__(self) -> None:
        self.credentials_file = os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE", "keys/google_sheets_creds.json")
        self.spreadsheet_id = os.getenv("GOOGLE_SHEETS_SPREADSHEET_ID", "")

    async def append_row(self, sheet_name: str, values: List[str]) -> None:
        # Заглушка для async-совместимости; можно заменить на Google Sheets API.
        _ = (sheet_name, values, self.credentials_file, self.spreadsheet_id)
