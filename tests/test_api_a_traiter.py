import json
import os
import sqlite3
import tempfile
import unittest
from datetime import timedelta

import app as cnaps_app


class ApiATraiterTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")

        cnaps_app.app.config["TESTING"] = True
        cnaps_app.DB_NAME = self.db_path
        cnaps_app.CNAPSV3_API_TOKEN = "expected-token"
        cnaps_app.init_db()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dossiers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nom TEXT NOT NULL,
                    prenom TEXT NOT NULL,
                    statut_cnaps TEXT,
                    commentaire TEXT
                )
                """
            )

        self.client = cnaps_app.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _auth_headers(self, token="expected-token"):
        return {"Authorization": f"Bearer {token}"}

    def _insert_request(self):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO public_requests (nom, prenom, email, date_naissance, formation, session_date)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("Dupont", "Jean", "jean@example.com", "1990-01-01", "APS", "Session test"),
            )
            return cur.lastrowid

    def test_api_a_traiter_returns_401_without_redirect_when_token_missing_or_invalid(self):
        missing = self.client.get("/api/a-traiter")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.location, None)
        self.assertEqual(missing.get_json(), {"success": False, "error": "UNAUTHORIZED"})

        invalid = self.client.get("/api/a-traiter", headers=self._auth_headers("bad-token"))
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(invalid.location, None)
        self.assertEqual(invalid.get_json(), {"success": False, "error": "UNAUTHORIZED"})

    def test_api_a_traiter_returns_current_a_traiter_dataset_as_json(self):
        request_id = self._insert_request()

        response = self.client.get("/api/a-traiter", headers=self._auth_headers())

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["success"], True)
        self.assertEqual(len(body["requests"]), 1)
        self.assertEqual(body["requests"][0]["id"], request_id)
        self.assertEqual(body["requests"][0]["nom"], "Dupont")
        self.assertEqual(body["requests"][0]["prenom"], "Jean")
        self.assertEqual(body["requests"][0]["email"], "jean@example.com")
        self.assertIn("cnaps_is_expired", body["requests"][0])

    def test_api_a_traiter_serializes_timedelta_fields_as_seconds(self):
        self._insert_request()
        original_compute = cnaps_app._compute_cnaps_timing

        try:
            cnaps_app._compute_cnaps_timing = lambda row: {
                "cnaps_remaining": timedelta(hours=1, minutes=2, seconds=3),
                "cnaps_is_expired": False,
            }

            response = self.client.get("/api/a-traiter", headers=self._auth_headers())
        finally:
            cnaps_app._compute_cnaps_timing = original_compute

        self.assertEqual(response.status_code, 200)
        json.loads(response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body["requests"][0]["cnaps_remaining"], 3723)

    def test_api_a_traiter_does_not_return_sensitive_fields(self):
        request_id = self._insert_request()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE public_requests
                SET dracar_password = ?, espace_cnaps_validation_token = ?
                WHERE id = ?
                """,
                ("secret-password", "secret-token", request_id),
            )

        response = self.client.get("/api/a-traiter", headers=self._auth_headers())

        self.assertEqual(response.status_code, 200)
        request_payload = response.get_json()["requests"][0]
        self.assertNotIn("dracar_password", request_payload)
        self.assertNotIn("espace_cnaps_validation_token", request_payload)

    def test_html_a_traiter_still_requires_user_login(self):
        response = self.client.get("/a-traiter")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)

    def test_candidate_review_returns_dated_changes_and_only_active_document_states(self):
        request_id = self._insert_request()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("INSERT INTO dossiers (id, nom, prenom, statut_cnaps) VALUES (19, 'Dupont', 'Jean', 'ACCEPTÉ')")
            conn.execute("UPDATE public_requests SET dossier_id = 19, missing_doc_types = ? WHERE id = ?",
                         (json.dumps(["proof_address"]), request_id))
            conn.executemany("INSERT INTO statut_cnaps_history (dossier_id, statut_cnaps, changed_at) VALUES (?, ?, ?)", [
                (19, "ACCEPTÉ", "2026-12-01 09:00:00"), (19, "TRANSMIS", "2026-11-25 23:40:00"),
                (88, "REFUSÉ", "2026-11-23 23:40:00"),
            ])
            for kind, conform, status, active in [
                ("identity", 1, "conforme", 1), ("identity_photo", 0, "notified_expected", 1),
                ("host_identity", None, "pending", 1), ("hosting_certificate", 0, "non_conforme", 1),
                ("identity", 0, "non_conforme", 0),
            ]:
                conn.execute("""INSERT INTO request_documents
                    (request_id, doc_type, original_name, stored_name, storage_path, is_conforme, review_status, is_active)
                    VALUES (?, ?, 'private-name', 'private-file', 'private-path', ?, ?, ?)""",
                    (request_id, kind, conform, status, active))
        query = {"nom": "Dupont", "prenom": "Jean", "include": "review"}
        self.assertEqual(self.client.get("/api/cnaps-tracking", query_string=query).status_code, 401)
        reply = self.client.get("/api/cnaps-tracking", query_string=query, headers=self._auth_headers())
        self.assertEqual(reply.status_code, 200)
        review = reply.json["requests"][0]["review"]
        self.assertEqual(review["status_history"], [
            {"status": "TRANSMIS", "date": "2026-11-25"}, {"status": "ACCEPTÉ", "date": "2026-12-01"},
        ])
        self.assertCountEqual([doc["status"] for doc in review["documents"]],
                              ["conforme", "notified_expected", "non_conforme", "pending", "missing"])
        self.assertNotIn("private-", reply.get_data(as_text=True))
        with self.client.session_transaction() as sess:
            sess["user"] = "admin@example.test"
        listing = self.client.get("/a-traiter").get_data(as_text=True)
        for label in ["1 / 4 pièces reçues conformes", "2 non conformes", "1 en attente de remplacement",
                      "1 à vérifier", "1 pièce manquante"]:
            self.assertIn(label, listing)

    def test_old_request_keeps_unknown_status_date_and_empty_document_review(self):
        self._insert_request()
        result = self.client.get("/api/cnaps-tracking", query_string={
            "nom": "Dupont", "prenom": "Jean Pierre", "include": "review",
        }, headers=self._auth_headers())
        self.assertEqual(result.json["requests"][0]["review"], {"status_history": [], "documents": []})


if __name__ == "__main__":
    unittest.main()
