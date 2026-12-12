"""Data sources for the dashboard: owner upload, private store, local file (synthetic data only)."""
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError

from src import datasource, ingest
from tests.workbooks import make_workbook

HEADER = "source_date,source_hour,source_value,workbook_sha256\r\n"
VALID = HEADER + "".join(f"2025-06-14,{h},{1600 + h},abc\r\n" for h in range(1, 25))


class FakeResponse(io.BytesIO):
    def __init__(self, data, modified=""):
        super().__init__(data)
        self.headers = {"Last-Modified": modified} if modified else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, data=b"", status=None):
        self.data, self.status, self.requests = data, status, []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.status:
            raise HTTPError(request.full_url, self.status, "denied", {}, None)
        return FakeResponse(self.data, "Wed, 10 Dec 2026 12:00:00 GMT")


S3 = {"kind": "s3", "endpoint": "https://acct.r2.cloudflarestorage.com", "bucket": "demandcast",
      "key": "archive/demand.csv", "access_key_id": "AKIDEXAMPLE", "secret_access_key": "SECRETEXAMPLE"}


class Signing(unittest.TestCase):
    def test_signature_matches_the_aws_documented_example(self):
        # AWS Signature V4 documentation, "GET Bucket Lifecycle" example
        headers = datasource.sigv4_headers(
            "GET", "https://examplebucket.s3.amazonaws.com/?lifecycle", "AKIAIOSFODNN7EXAMPLE",
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1", now=datetime(2013, 5, 24, tzinfo=timezone.utc))
        self.assertTrue(headers["Authorization"].endswith(
            "Signature=fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"))
        self.assertIn("SignedHeaders=host;x-amz-content-sha256;x-amz-date", headers["Authorization"])

    def test_store_labels_never_carry_credentials(self):
        label = datasource.describe_store(S3)
        self.assertNotIn("SECRETEXAMPLE", label)
        self.assertNotIn("AKIDEXAMPLE", label)
        https = {"kind": "https", "url": "https://files.example/demand.csv", "header_name": "Authorization",
                 "header_value": "Bearer TOKENEXAMPLE"}
        self.assertNotIn("TOKENEXAMPLE", datasource.describe_store(https))


class PrivateStore(unittest.TestCase):
    def test_s3_read_is_signed_validated_and_labelled(self):
        opener = FakeOpener(VALID.encode())
        archive, problems = datasource.resolve({"private_store": S3}, env={"DEMANDCAST_ARCHIVE": "/none"}, opener=opener)
        self.assertEqual((archive.origin, len(archive.frame), problems), ("private_store", 24, []))
        self.assertEqual(archive.text, VALID)  # byte for byte
        request = opener.requests[0]
        self.assertEqual(request.full_url, "https://acct.r2.cloudflarestorage.com/demandcast/archive/demand.csv")
        self.assertTrue(request.get_header("Authorization").startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/"))
        self.assertEqual(archive.source_time, "Wed, 10 Dec 2026 12:00:00 GMT")

    def test_pinned_hash_mismatch_is_refused(self):
        config = dict(S3, sha256=hashlib.sha256(b"other").hexdigest())
        archive, problems = datasource.resolve({"private_store": config}, env={"DEMANDCAST_ARCHIVE": "/none"},
                                               opener=FakeOpener(VALID.encode()))
        self.assertIsNone(archive)
        self.assertEqual(problems[0][:2], ("private_store", "hash_mismatch"))

    def test_pinned_mismatch_never_falls_back_to_a_local_copy(self):
        # Documented policy (docs/Private-Deployment.md): a pinned store serving other content is an
        # integrity alarm; the app stops instead of showing a local or older copy.
        config = dict(S3, sha256=hashlib.sha256(b"other").hexdigest())
        with TemporaryDirectory() as folder:
            local = Path(folder) / "demand.csv"
            local.write_text(VALID, encoding="utf-8")
            archive, problems = datasource.resolve({"private_store": config}, env={"DEMANDCAST_ARCHIVE": str(local)},
                                                   opener=FakeOpener(VALID.encode()))
        self.assertIsNone(archive)
        self.assertEqual([p[:2] for p in problems], [("private_store", "hash_mismatch")])

    def test_unreachable_store_falls_back_to_local_without_leaking_the_url(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "demand.csv"
            path.write_text(VALID, newline="")
            archive, problems = datasource.resolve({"private_store": S3}, env={"DEMANDCAST_ARCHIVE": str(path)},
                                                   opener=FakeOpener(status=403))
        self.assertEqual(archive.origin, "local")
        self.assertEqual(problems, [("private_store", "store_unreachable", "HTTP 403")])

    def test_bad_configuration_is_reported(self):
        for config in ({"kind": "s3", "endpoint": "https://x"}, {"kind": "s3", **{**S3, "endpoint": "http://x"}},
                       {"kind": "https", "url": "http://plain"}, {"kind": "ftp"}):
            _, problems = datasource.resolve({"private_store": config}, env={"DEMANDCAST_ARCHIVE": "/none"},
                                             opener=FakeOpener(VALID.encode()))
            self.assertEqual(problems[0][1], "store_config", config)

    def test_nothing_configured_means_missing(self):
        archive, problems = datasource.resolve({}, env={"DEMANDCAST_ARCHIVE": "/none"})
        self.assertIsNone(archive)
        self.assertEqual(problems, [("local", "missing", "")])
        self.assertIn("not connected", datasource.message("missing", ka=False))


class OwnerUpload(unittest.TestCase):
    def test_passphrase_is_required_and_compared_by_hash(self):
        secrets = {"owner_upload": {"passphrase_sha256": hashlib.sha256(b"correct horse").hexdigest()}}
        self.assertTrue(datasource.upload_allowed(secrets))
        self.assertTrue(datasource.check_passphrase(secrets, "correct horse"))
        self.assertFalse(datasource.check_passphrase(secrets, "wrong"))
        self.assertFalse(datasource.check_passphrase(secrets, ""))
        self.assertFalse(datasource.upload_allowed({}))
        self.assertFalse(datasource.check_passphrase({}, "anything"))

    def test_uploaded_workbooks_give_the_same_bytes_as_ingest_build(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "raw/gse").mkdir(parents=True)
            for year in (2023, 2024):
                make_workbook(root / f"raw/gse/{year}.xlsx", year)
            ingest.build(root)
            expected = (root / "processed/demand.csv").read_bytes().decode()
            files = [(f"{y}.xlsx", (root / f"raw/gse/{y}.xlsx").read_bytes()) for y in (2024, 2023)]
            before = set(os.listdir(folder))
            text = datasource.archive_from_workbooks(files)
            self.assertEqual(set(os.listdir(folder)), before)  # nothing written next to the inputs
        self.assertEqual(text, expected)
        archive = datasource.from_text(text, "upload", "x")
        self.assertEqual(len(archive.frame), (365 + 366) * 24)

    def test_upload_errors_have_stable_reasons(self):
        def reason(files):
            with self.assertRaises(datasource.SourceError) as caught:
                datasource.archive_from_workbooks(files)
            return caught.exception.reason
        self.assertEqual(reason([]), "no_files")
        self.assertEqual(reason([("demand.xlsx", b"x")]), "bad_name")
        self.assertEqual(reason([("2024.xlsx", b"x"), ("2024.xlsx", b"y")]), "duplicate_year")
        self.assertEqual(reason([("2024.xlsx", b"not a workbook")]), "unreadable_workbook")
        with TemporaryDirectory() as folder:
            path = make_workbook(Path(folder) / "2024.xlsx", 2024,
                                 edit=lambda sheet, month: month == 3 and sheet.cell(5, 4, -1))
            self.assertEqual(reason([("2024.xlsx", path.read_bytes())]), "invalid_workbook")

    def test_year_text_is_byte_exact(self):
        text = VALID + "2026-01-01,1,1700.10000000000002,abc\r\n"
        self.assertEqual(datasource.year_text(text, 2025), VALID)
        self.assertEqual(datasource.year_text(text, 2026), HEADER + "2026-01-01,1,1700.10000000000002,abc\r\n")


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    """Independent QA on #9 (2026-12-11): redirects, bounded uploads, viewer gate."""
    def test_redirect_is_refused_and_credentials_never_follow(self):
        import http.server, threading
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.handle_request, daemon=True).start()
        try:
            request = datasource.Request(f"http://127.0.0.1:{server.server_port}/a", headers={"Authorization": "secret"})
            with self.assertRaises(HTTPError) as caught:
                datasource.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 302)
        finally:
            server.server_close()
        self.assertEqual([path for path, _ in seen], ["/a"], "the redirect target must never be requested")

    def test_too_many_files_is_refused(self):
        files = [(f"{2000 + i}.xlsx", b"x") for i in range(datasource.MAX_FILES + 1)]
        with self.assertRaises(datasource.SourceError) as caught:
            datasource.archive_from_workbooks(files)
        self.assertEqual(caught.exception.reason, "too_many_files")

    def test_oversized_workbook_is_refused_before_parsing(self):
        with self.assertRaises(datasource.SourceError) as caught:
            datasource.archive_from_workbooks([("2025.xlsx", b"\0" * (datasource.MAX_WORKBOOK_BYTES + 1))])
        self.assertEqual(caught.exception.reason, "too_large")

    def test_zip_bomb_is_refused_without_expanding_it(self):
        import zipfile
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/worksheets/sheet1.xml", b"\0" * (50 * 1024 * 1024))
        with self.assertRaises(datasource.SourceError) as caught:
            datasource.archive_from_workbooks([("2025.xlsx", buffer.getvalue())])
        self.assertEqual(caught.exception.reason, "too_large")

    def test_not_a_zip_is_unreadable(self):
        with self.assertRaises(datasource.SourceError) as caught:
            datasource.check_zip("2025.xlsx", b"not a zip")
        self.assertEqual(caught.exception.reason, "unreadable_workbook")

    def test_viewer_gate(self):
        self.assertFalse(datasource.viewer_gate_configured({}))
        secrets = {"viewer_access": {"allowed_emails": ["A@x.ge"], "passphrase_sha256": datasource.digest(b"p")}}
        self.assertTrue(datasource.viewer_gate_configured(secrets))
        self.assertTrue(datasource.viewer_allowed(secrets, email="a@x.ge"))
        self.assertFalse(datasource.viewer_allowed(secrets, email="b@x.ge"))
        self.assertTrue(datasource.viewer_allowed(secrets, passphrase="p"))
        self.assertFalse(datasource.viewer_allowed(secrets, passphrase="q"))
        self.assertFalse(datasource.viewer_allowed(secrets))
