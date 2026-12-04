import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import headers_for


def test_sqlite_online_backup_and_restore(test_env, seeded_data):
    client = TestClient(test_env["app"])
    v1 = seeded_data["v1"]
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "55.00", "liters": "30.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    db_path: Path = test_env["db_path"]
    backup_path = test_env["data_dir"] / "backups" / "test_backup.db"
    backup_path.parent.mkdir(parents=True, exist_ok=True)

    # Backup coerente online tramite API sqlite3.Connection.backup (equivalente a .backup)
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    # Verifica PRAGMA integrity_check sul backup
    chk = sqlite3.connect(str(backup_path))
    res = chk.execute("PRAGMA integrity_check;").fetchone()[0]
    refuel_count = chk.execute("SELECT COUNT(*) FROM refuels;").fetchone()[0]
    chk.close()
    assert res == "ok"
    assert refuel_count == 1

    # Modifico il DB principale (simulo perdita dati) e ripristino dal backup
    test_env["engine"].dispose()
    corrupted = sqlite3.connect(str(db_path))
    corrupted.execute("DELETE FROM refuels;")
    corrupted.commit()
    corrupted.close()

    src_bk = sqlite3.connect(str(backup_path))
    dst_live = sqlite3.connect(str(db_path))
    try:
        src_bk.backup(dst_live)
    finally:
        dst_live.close()
        src_bk.close()

    verify = sqlite3.connect(str(db_path))
    restored_count = verify.execute("SELECT COUNT(*) FROM refuels;").fetchone()[0]
    verify.close()
    assert restored_count == 1


def test_backup_scripts_present_and_well_formed():
    backup_sh = Path("backup/backup.sh").read_text(encoding="utf-8")
    restore_sh = Path("backup/restore.sh").read_text(encoding="utf-8")
    assert ".backup" in backup_sh
    assert "PRAGMA integrity_check" in backup_sh
    assert "sha256sum" in backup_sh
    assert "pre_restore_snapshot" in restore_sh
    assert "RIPRISTINA" in restore_sh
