"""Where the dashboard gets the private hourly archive, in this order:

1. workbooks the owner uploaded in this browser session (owner passphrase required;
   parsed in memory with src/ingest.py rules; never written to the repository or kept
   after the session);
2. a private store configured in Streamlit secrets (`[private_store]`), read over HTTPS:
   - kind = "s3": any S3-compatible bucket (Cloudflare R2, Backblaze B2, ...), signed
     with AWS Signature V4 using a read-only key;
   - kind = "https": a private URL, optionally with one auth header;
   an optional `sha256` pins the exact archive bytes;
2b. PostgreSQL (`[postgres] dsn_readonly`, the read-only demandcast_app login): only datasets the
   owner published with a recorded approval (view public_observations);
3. a local file: DEMANDCAST_ARCHIVE, else data/processed/demand.csv (ignored by Git).

Nothing is configured by default, so a public deployment shows only the bilingual
"no data" state. No external store is activated here: that needs the owner's decision.
Values are never rounded or re-formatted: the archive text is kept byte for byte.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import csv
import hashlib
import hmac
import io
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, quote, urlparse
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

from src.archive import ArchiveError, load
from src import ingest

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DEFAULT = ROOT / "data/processed/demand.csv"
MAX_BYTES = 64 * 1024 * 1024  # the 2021-2025 archive is about 4 MB
MAX_FILES = 10                       # workbooks per upload (one per year)
MAX_WORKBOOK_BYTES = 20 * 1024 * 1024  # one year is well under 1 MB
MAX_UNZIPPED_BYTES = 100 * 1024 * 1024  # an .xlsx is a ZIP: bound what openpyxl would expand
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_RATIO = 200                   # per entry; real worksheets compress far less


class _NoRedirect(HTTPRedirectHandler):
    """A redirect could carry the Authorization header to another host or downgrade to
    HTTP: the private store must answer the exact URL, so every 3xx is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirect refused", headers, fp)


def urlopen(request, timeout=None):
    return build_opener(_NoRedirect).open(request, timeout=timeout)
TIMEOUT = 30
HEADER = ["source_date", "source_hour", "source_value", "workbook_sha256"]


class SourceError(ValueError):
    """A source is configured but cannot be used; .reason is a stable code for the UI."""

    def __init__(self, reason, detail=""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


@dataclass
class Archive:
    text: str            # the CSV exactly as stored
    origin: str          # "upload", "private_store" or "local"
    label: str           # human-readable origin, without secrets
    sha256: str
    loaded_utc: str
    source_time: str = ""  # Last-Modified of the remote object or the local file time, if known
    frame: object = field(default=None, repr=False)


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def from_text(text, origin, label, source_time=""):
    """Validate an archive text with the dashboard's own loader."""
    frame = load(io.StringIO(text))
    return Archive(text, origin, label, digest(text.encode("utf-8")), now_utc(), source_time, frame)


# ---------- 1. owner upload ----------

def upload_allowed(secrets):
    """Upload is possible only if the owner set a passphrase hash in secrets."""
    return bool(_section(secrets, "owner_upload").get("passphrase_sha256"))


def check_passphrase(secrets, passphrase):
    expected = str(_section(secrets, "owner_upload").get("passphrase_sha256", "")).lower()
    if not expected or not passphrase:
        return False
    return hmac.compare_digest(digest(passphrase.encode("utf-8")), expected)


def archive_from_workbooks(files):
    """files: [(name, bytes)], each named YYYY.xlsx. Parsed with src/ingest.py rules in a
    temporary folder that is deleted at once. Returns the CSV text ingest.build would write."""
    if not files:
        raise SourceError("no_files")
    if len(files) > MAX_FILES:
        raise SourceError("too_many_files", str(len(files)))
    names = [name for name, _ in files]
    if len(set(names)) != len(names):
        raise SourceError("duplicate_year")
    for name, data in files:
        stem = Path(name).stem
        if Path(name).suffix.lower() != ".xlsx" or not (len(stem) == 4 and stem.isdigit()):
            raise SourceError("bad_name", name)
        if len(data) > MAX_WORKBOOK_BYTES:
            raise SourceError("too_large", name)
        check_zip(name, data)
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(HEADER)
    with TemporaryDirectory() as folder:
        for name, data in sorted(files):
            path = Path(folder) / f"{Path(name).stem}.xlsx"
            path.write_bytes(data)
            try:
                writer.writerows(ingest.workbook_observations(path))
            except (ValueError, KeyError) as exc:  # ingest's own validation messages
                raise SourceError("invalid_workbook", str(exc)) from None
            except Exception:  # not a readable xlsx
                raise SourceError("unreadable_workbook", name) from None
    return out.getvalue()


def check_zip(name, data):
    """Bound an .xlsx before it is opened: a valid ZIP, few entries, limited expanded size
    and no extreme compression ratio (a ZIP bomb would exhaust memory)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile:
        raise SourceError("unreadable_workbook", name) from None
    if len(entries) > MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > MAX_UNZIPPED_BYTES:
        raise SourceError("too_large", name)
    for e in entries:
        if e.file_size > MAX_ZIP_RATIO * max(e.compress_size, 1) and e.file_size > 1024 * 1024:
            raise SourceError("too_large", name)


# ---------- viewer access (before any real data is loaded) ----------

def viewer_gate_configured(secrets):
    section = _section(secrets, "viewer_access")
    return bool(section.get("allowed_emails") or section.get("passphrase_sha256"))


def viewer_allowed(secrets, email=None, passphrase=None):
    """True only for an invited e-mail (from the platform's login) or the viewer passphrase."""
    section = _section(secrets, "viewer_access")
    allowed = {str(e).strip().lower() for e in section.get("allowed_emails", []) if str(e).strip()}
    if email and str(email).strip().lower() in allowed:
        return True
    expected = str(section.get("passphrase_sha256", "")).lower()
    return bool(expected and passphrase) and hmac.compare_digest(digest(passphrase.encode("utf-8")), expected)


# ---------- 2. private store ----------

def _section(secrets, name):
    try:
        value = secrets.get(name, {}) if secrets is not None else {}
    except Exception:  # st.secrets raises when no secrets file exists
        return {}
    return dict(value) if value else {}


def store_config(secrets):
    return _section(secrets, "private_store")


def describe_store(config):
    """A label that never contains credentials."""
    if config.get("kind") == "s3":
        host = urlparse(config.get("endpoint", "")).netloc
        return f"s3://{config.get('bucket', '?')}/{config.get('key', '?')} @ {host}"
    if config.get("kind") == "https":
        url = urlparse(config.get("url", ""))
        return f"{url.scheme}://{url.netloc}{url.path}"
    return "unconfigured"


def sigv4_headers(method, url, access_key, secret_key, region="auto", service="s3", now=None, payload=b""):
    """AWS Signature Version 4 headers for one request (S3-compatible stores, e.g. R2)."""
    now = now or datetime.now(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    parts = urlparse(url)
    payload_hash = digest(payload)
    headers = {"host": parts.netloc, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
                     for k, v in sorted(parse_qsl(parts.query, keep_blank_values=True)))
    canonical = "\n".join([method, quote(parts.path or "/", safe="/-_.~"), query,
                           "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)), signed, payload_hash])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, digest(canonical.encode())])

    def mac(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()
    key = mac(mac(mac(mac(("AWS4" + secret_key).encode(), day), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    return headers


def store_request(config, now=None):
    """(url, headers) for the configured store; raises SourceError on a bad configuration."""
    kind = config.get("kind")
    if kind == "s3":
        missing = [k for k in ("endpoint", "bucket", "key", "access_key_id", "secret_access_key") if not config.get(k)]
        if missing:
            raise SourceError("store_config", "missing " + ", ".join(missing))
        endpoint = config["endpoint"].rstrip("/")
        if not endpoint.startswith("https://"):
            raise SourceError("store_config", "endpoint must use https")
        url = f"{endpoint}/{quote(config['bucket'])}/{quote(config['key'], safe='/')}"
        return url, sigv4_headers("GET", url, config["access_key_id"], config["secret_access_key"],
                                  config.get("region", "auto"), now=now)
    if kind == "https":
        url = config.get("url", "")
        if not url.startswith("https://"):
            raise SourceError("store_config", "url must use https")
        headers = {}
        if config.get("header_name") and config.get("header_value"):
            headers[config["header_name"]] = config["header_value"]
        return url, headers
    raise SourceError("store_config", "kind must be 's3' or 'https'")


def fetch_store(config, opener=urlopen, now=None):
    url, headers = store_request(config, now)
    try:
        with opener(Request(url, headers=headers), timeout=TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            modified = resp.headers.get("Last-Modified", "") if getattr(resp, "headers", None) else ""
    except Exception as exc:  # never echo the request: it can carry credentials
        status = getattr(exc, "code", None)
        detail = f"HTTP {status}" + (" (redirect refused)" if status and 300 <= status < 400 else "") if status \
            else type(exc).__name__
        raise SourceError("store_unreachable", detail) from None
    if len(data) > MAX_BYTES:
        raise SourceError("too_large", describe_store(config))
    pinned = str(config.get("sha256", "")).lower()
    if pinned and digest(data) != pinned:
        raise SourceError("hash_mismatch", describe_store(config))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SourceError("schema") from None
    return text, modified


# ---------- 3. local file ----------

def local_path(env=None):
    env = environ if env is None else env
    return Path(env.get("DEMANDCAST_ARCHIVE", LOCAL_DEFAULT))


# ---------- resolution ----------

def resolve(secrets=None, env=None, uploaded=None, opener=urlopen):
    """Return (Archive or None, [(origin, reason, detail)]) trying each source in order.
    `uploaded` is an archive text already parsed from the owner's upload in this session."""
    problems = []
    if uploaded:
        try:
            return from_text(uploaded, "upload", "owner upload (this session only)"), problems
        except ArchiveError as exc:
            problems.append(("upload", exc.reason, ""))
    config = store_config(secrets)
    if config:
        try:
            text, modified = fetch_store(config, opener)
            return from_text(text, "private_store", describe_store(config), modified), problems
        except SourceError as exc:
            problems.append(("private_store", exc.reason, exc.detail))
            if exc.reason == "hash_mismatch":
                # Pinning policy: a pinned store that serves other content is an integrity alarm,
                # not an outage. Stop; never fall back to another copy that could mask it.
                return None, problems
        except ArchiveError as exc:
            problems.append(("private_store", exc.reason, ""))
    pg = _section(secrets, "postgres")
    if pg.get("dsn_readonly"):
        try:
            from src import pgstore
            conn = pgstore.connect(pg["dsn_readonly"])
            try:
                text = pgstore.public_archive_text(conn, pg.get("dataset", "historical"))
            finally:
                conn.close()
            if text:
                return from_text(text, "postgres", f"PostgreSQL ({pg.get('dataset', 'historical')}, published)"), problems
            problems.append(("postgres", "missing", ""))
        except ArchiveError as exc:
            problems.append(("postgres", exc.reason, ""))
        except Exception as exc:  # never echo the DSN: it carries the password
            problems.append(("postgres", "store_unreachable", type(exc).__name__))
    path = local_path(env)
    if path.exists():
        try:
            text = path.read_bytes().decode("utf-8")
            stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return from_text(text, "local", f"local file {path.name}", stamp), problems
        except UnicodeDecodeError:
            problems.append(("local", "schema", ""))
        except ArchiveError as exc:
            problems.append(("local", exc.reason, ""))
    else:
        problems.append(("local", "missing", ""))
    return None, problems


def year_text(text, year):
    """The archive's header and its lines for one year, byte for byte."""
    lines = text.splitlines(keepends=True)
    return lines[0] + "".join(line for line in lines[1:] if line.startswith(f"{year}-"))


MESSAGES = {
    "missing": ("ისტორიული მონაცემები ჯერ დაკავშირებული არ არის. მფლობელს შეუძლია ატვირთოს Excel ფაილები ან დააკონფიგურიროს კერძო საცავი.",
                "Historical data is not connected yet. The owner can upload the Excel workbooks or configure a private store."),
    "empty": ("არქივი ცარიელია: დაკვირვებები არ მოიძებნა.", "The archive is empty: no observations found."),
    "schema": ("არქივის სტრუქტურა არასწორია.", "The archive has an unexpected structure."),
    "store_config": ("კერძო საცავის კონფიგურაცია არასრულია.", "The private store configuration is incomplete."),
    "store_unreachable": ("კერძო საცავი მიუწვდომელია.", "The private store cannot be reached."),
    "hash_mismatch": ("კერძო საცავის ფაილი არ ემთხვევა დადასტურებულ SHA-256-ს; მონაცემები არ გამოჩნდება.",
                      "The private store file does not match the pinned SHA-256; it is not shown."),
    "too_large": ("ფაილი ზედმეტად დიდია.", "The file is too large."),
    "too_many_files": ("ზედმეტად ბევრი ფაილია (მაქსიმუმ 10).", "Too many files (at most 10)."),
    "access_required": ("მონაცემები ხელმისაწვდომია მხოლოდ მოწვეული მომხმარებლებისთვის. შედი სისტემაში ან შეიყვანე წვდომის ფრაზა.",
                        "Data is available to invited viewers only. Sign in or enter the access passphrase."),
    "gate_not_configured": ("მონაცემები არ ჩაიტვირთება: წვდომის კონტროლი (viewer_access) არ არის დაყენებული.",
                            "Data is not loaded: viewer access control (viewer_access) is not configured."),
    "no_files": ("ფაილები არ არის არჩეული.", "No files selected."),
    "duplicate_year": ("ერთი წელი ორჯერ არის ატვირთული.", "The same year was uploaded twice."),
    "bad_name": ("ფაილის სახელი უნდა იყოს წელი, მაგ. 2024.xlsx.", "File names must be the year, e.g. 2024.xlsx."),
    "invalid_workbook": ("Excel ფაილმა ვალიდაცია ვერ გაიარა.", "A workbook failed validation."),
    "unreadable_workbook": ("Excel ფაილი ვერ წაიკითხა.", "A workbook could not be read."),
}


def message(reason, ka=True):
    pair = MESSAGES.get(reason, ("მონაცემები მიუწვდომელია.", "Data unavailable."))
    return pair[0] if ka else pair[1]
