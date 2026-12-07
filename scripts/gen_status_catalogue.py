"""重產 `contracts/status_catalogue.json`（V3.1-T9／#428）：前後端共用的統一狀態目錄。

    PYTHONPATH=. .venv/bin/python scripts/gen_status_catalogue.py

後端測試逐欄比對；前端 vitest 載入同一份，確認每個代碼都有文案、文案與後端一致、互不重複。
"""
import json
from pathlib import Path

from api_app import status_catalogue

OUT = Path("contracts/status_catalogue.json")


def main() -> None:
    OUT.write_text(json.dumps(status_catalogue.as_json(), ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
