#!/usr/bin/env python3
"""
Backup online seguro do SQLite (sem corromper escrita concorrente) para Amazon S3 privado.
Usa exclusivamente a IAM Instance Profile da EC2 (zero chaves fixas em disco).
"""
from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    db_path = Path(os.environ.get("FINANCE_DB_PATH", "/opt/app-financeiro/data/financeiro.db"))
    bucket = os.environ.get("S3_BACKUP_BUCKET", "").strip()
    if not bucket:
        raise SystemExit("S3_BACKUP_BUCKET não definido.")
    if not db_path.exists():
        print(f"[backup] Banco ainda não existe em {db_path}; pulando.")
        return

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_db = Path(tmp) / f"financeiro_{stamp}.db"
        tmp_gz = Path(tmp) / f"financeiro_{stamp}.db.gz"

        # Backup online atômico nativo do SQLite
        src_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(tmp_db)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        with tmp_db.open("rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)

        s3_uri = f"s3://{bucket}/backups/sqlite/{tmp_gz.name}"
        subprocess.run(
            ["aws", "s3", "cp", str(tmp_gz), s3_uri, "--sse", "AES256", "--only-show-errors"],
            check=True,
        )
        print(f"[backup] OK -> {s3_uri}")


if __name__ == "__main__":
    main()
