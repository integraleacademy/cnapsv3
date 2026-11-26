import io
import sqlite3

import pytest

import app as cnaps


@pytest.fixture
def dossier(tmp_path, monkeypatch):
    path = str(tmp_path / "source.db")
    monkeypatch.setattr(cnaps, "DB_NAME", path)
    monkeypatch.setattr(cnaps, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(cnaps, "CNAPSV3_API_TOKEN", "test-token")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE dossiers (id INTEGER PRIMARY KEY, nom TEXT, prenom TEXT,
                       formation TEXT, session TEXT, lien TEXT, statut TEXT, commentaire TEXT, statut_cnaps TEXT)""")
        conn.executemany("INSERT INTO dossiers (id,nom,prenom,commentaire) VALUES (?, 'Test', 'Camille', ?)", [
            (1, "NUB : 012 3456"), (2, "Dossier reçu via formulaire public"), (3, "Tél. 06 12 34 56 78"),
        ])
    cnaps.init_db()
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO public_requests (dossier_id,nom,prenom,email,date_naissance)
                        VALUES (2, 'Test', 'Camille', 'test@example.invalid', '1990-01-01')""")
    client = cnaps.app.test_client()
    with client.session_transaction() as session:
        session["user"] = "test"
    return client, path


def test_migration_preserves_numbers_and_comments_and_never_reverts_an_edit(dossier):
    client, path = dossier
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT nub FROM dossiers ORDER BY id").fetchall() == [("0123456",), ("",), ("",)]
    assert client.post("/nub/1", json={"nub": "7654321"}).status_code == 204
    assert client.post("/commentaire/1", json={"commentaire": "À rappeler"}).status_code == 204
    assert client.post("/nub/2", json={"nub": "0012345"}).status_code == 204
    assert client.post("/nub/2", json={"nub": "Tél. 0612345678"}).status_code == 400
    cnaps.init_db()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT commentaire,nub FROM dossiers WHERE id<=2 ORDER BY id").fetchall() == [
            ("À rappeler", "7654321"), ("Dossier reçu via formulaire public", "0012345"),
        ]
    headers = {"Authorization": "Bearer test-token"}
    for url in ("/api/a-traiter", "/api/cnaps-tracking?nom=Test&prenom=Camille"):
        assert client.get(url, headers=headers).get_json()["requests"][0]["nub"] == "0012345"


def test_csv_round_trip_and_legacy_import_preserve_leading_zeroes(dossier):
    client, path = dossier
    assert client.post("/nub/1", json={"nub": ""}).status_code == 204
    assert client.post("/nub/2", json={"nub": "0012345"}).status_code == 204
    backup = client.get("/export").data
    assert client.post("/import", data={"file": (io.BytesIO(backup), "backup.csv")}).status_code == 302
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT nub FROM dossiers WHERE id<=2 ORDER BY id").fetchall() == [("",), ("0012345",)]
    legacy = b"id,nom,prenom,commentaire\n1,Test,Camille,NUB 0012345\n"
    assert client.post("/import", data={"file": (io.BytesIO(legacy), "legacy.csv")}).status_code == 302
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT nub FROM dossiers").fetchone() == ("0012345",)
