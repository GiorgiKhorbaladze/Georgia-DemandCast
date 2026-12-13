"""Streamlit glue for src/datasource.py: owner upload panel, cached store reads, bilingual states."""
import os

import streamlit as st

from src import datasource

STORE_TTL = 3600  # seconds; the archive changes rarely


def _secrets():
    try:
        return st.secrets
    except Exception:
        return {}


@st.cache_data(ttl=STORE_TTL, show_spinner=False)
def _cached_resolve(config_items, local_marker, pg_items=()):
    # config_items / pg_items: the private-store and [postgres] configs as sorted tuples (hashable);
    # secrets stay in memory. [postgres] carries only the read-only app login (demandcast_app).
    secrets = {}
    if config_items:
        secrets["private_store"] = dict(config_items)
    if pg_items:
        secrets["postgres"] = dict(pg_items)
    archive, problems = datasource.resolve(secrets)
    return archive, problems


def process_upload(files):
    """The upload path: workbooks -> archive CSV text through ingest.workbook_observations (the
    same dispatcher as the CLI build, legacy and headed 2026 layouts), validated before keeping."""
    text = datasource.archive_from_workbooks(files)
    datasource.from_text(text, "upload", "check")
    return text


def upload_panel(ka, gate):
    """Owner-only upload in the sidebar, shown only after the viewer gate has passed ('ok').
    Parsed in memory; kept in this session only."""
    if gate != "ok":
        return
    secrets = _secrets()
    with st.sidebar.expander("მონაცემების ატვირთვა (მფლობელი)" if ka else "Upload data (owner)"):
        if not datasource.upload_allowed(secrets):
            st.caption("ატვირთვა გამორთულია: მფლობელის საიდუმლო ფრაზა არ არის დაყენებული."
                       if ka else "Upload is off: no owner passphrase is configured.")
            return
        passphrase = st.text_input("საიდუმლო ფრაზა" if ka else "Passphrase", type="password", key="owner_passphrase")
        if not datasource.check_passphrase(secrets, passphrase):
            if passphrase:
                st.error("ფრაზა არასწორია." if ka else "Wrong passphrase.")
            return
        files = st.file_uploader("Excel (YYYY.xlsx)", type=["xlsx"], accept_multiple_files=True, key="owner_files")
        if files and st.button("დამუშავება" if ka else "Process", key="owner_process"):
            try:
                text = process_upload([(f.name, f.getvalue()) for f in files])
            except (datasource.SourceError, datasource.ArchiveError) as exc:
                st.error(datasource.message(exc.reason, ka) + (f" ({exc.detail})" if getattr(exc, "detail", "") else ""))
                return
            st.session_state["uploaded_archive"] = text
            st.success("მონაცემები დამუშავდა. ისინი ინახება მხოლოდ ამ სესიაში." if ka
                       else "Processed. The data is kept in this session only.")
        if st.session_state.get("uploaded_archive"):
            st.download_button("demand.csv", st.session_state["uploaded_archive"], file_name="demand.csv",
                               mime="text/csv", key="owner_csv",
                               help="შეინახე კერძო საცავში; GitHub-ში არ ატვირთო." if ka
                               else "Keep it in private storage; never commit it to GitHub.")
            if st.button("სესიიდან წაშლა" if ka else "Remove from session", key="owner_clear"):
                st.session_state.pop("uploaded_archive", None)
                st.rerun()


def _viewer_email():
    try:
        user = st.user
        return user.get("email") if user.get("is_logged_in") else None
    except Exception:  # no platform login configured
        return None


def viewer_gate(ka):
    """'ok', 'public', 'local_only', 'gate_not_configured' or 'access_required'. Real data is loaded
    only after 'ok'; without a configured gate nothing but a local development file is read, and only
    when DEMANDCAST_ALLOW_LOCAL_UNGATED=1. In public mode an anonymous visitor gets 'public': the
    read-only projection of approved datasets (src/public.py); the owner signs in for 'ok'."""
    from src import public
    secrets = _secrets()
    if public.enabled(secrets):
        if datasource.viewer_gate_configured(secrets):
            if datasource.viewer_allowed(secrets, email=_viewer_email()):
                return "ok"
            with st.sidebar.expander("მფლობელის შესვლა" if ka else "Owner sign-in"):
                passphrase = st.text_input("წვდომის ფრაზა" if ka else "Access passphrase", type="password",
                                           key="viewer_passphrase")
            if datasource.viewer_allowed(secrets, passphrase=passphrase):
                return "ok"
        return "public"
    if not datasource.viewer_gate_configured(secrets):
        return "local_only" if os.environ.get("DEMANDCAST_ALLOW_LOCAL_UNGATED") == "1" else "gate_not_configured"
    if datasource.viewer_allowed(secrets, email=_viewer_email()):
        return "ok"
    passphrase = st.sidebar.text_input("წვდომის ფრაზა" if ka else "Access passphrase", type="password",
                                       key="viewer_passphrase")
    return "ok" if datasource.viewer_allowed(secrets, passphrase=passphrase) else "access_required"


def require_viewer(ka):
    """Run the viewer gate before anything else touches data. On denial (missing gate, wrong or
    revoked access) any archive already held in this session is dropped and nothing is read."""
    gate = viewer_gate(ka)
    if gate == "public":  # anonymous: nothing owner-held may stay in the session
        st.session_state.pop("uploaded_archive", None)
        st.session_state.pop("_derived_upload", None)
        return gate
    if gate in ("ok", "local_only"):
        return gate
    st.session_state.pop("uploaded_archive", None)
    st.session_state.pop("_derived_upload", None)
    st.info(datasource.message(gate, ka))
    return None


def get_archive(ka, gate):
    """The archive for this session, or None after showing a bilingual state.
    `gate` must come from require_viewer(); without it nothing is read."""
    if gate == "public":
        return public_archive(ka)
    if gate not in ("ok", "local_only"):
        return None
    uploaded = st.session_state.get("uploaded_archive") if gate == "ok" else None
    if uploaded:  # the owner's own upload, kept in this session only; never in the shared cache
        archive, problems = datasource.resolve(uploaded=uploaded, secrets={}, env={"DEMANDCAST_ARCHIVE": "/nonexistent"})
    else:
        config = datasource.store_config(_secrets()) if gate == "ok" else {}
        path = datasource.local_path()
        marker = (str(path), path.stat().st_mtime if path.exists() else 0)
        pg = datasource._section(_secrets(), "postgres") if gate == "ok" else {}
        archive, problems = _cached_resolve(tuple(sorted(config.items())), marker, tuple(sorted(pg.items())))
    if archive is None:
        reasons = [reason for _, reason, _ in problems]
        shown = next((r for r in reasons if r != "missing"), "missing")
        (st.info if shown == "missing" else st.error)(datasource.message(shown, ka))
        return None
    return archive


@st.cache_data(ttl=STORE_TTL, show_spinner=False)
def _synthetic():
    from src import public
    return datasource.from_text(public.synthetic_text(), "synthetic", "synthetic demo")


def public_archive(ka):
    """The archive an anonymous visitor may see: the private-store archive only when its exact
    SHA-256 is approved in config/public_datasets.json, otherwise the SYNTHETIC demo."""
    from src import public
    config = datasource.store_config(_secrets())
    pg = datasource._section(_secrets(), "postgres")
    if public.approved("operational_views") and not public.manifest()["datasets"]["historical_archive"].get("sha256"):
        pg = {}
    if config or pg:
        archive, _ = _cached_resolve(tuple(sorted(config.items())), ("public", 0), tuple(sorted(pg.items())))
        if archive is not None and archive.origin in ("private_store", "postgres") \
                and public.approved("historical_archive", archive.sha256):
            return archive
    if "hourly_release" in public.manifest()["datasets"]:
        from src import published
        try:
            archive = published.archive()
        except (OSError, EOFError, ValueError):
            archive = None
        if archive is None:
            st.error("საათობრივი არქივი მიუწვდომელია." if ka else "Hourly archive unavailable.")
        return archive
    return _synthetic() if public.approved("synthetic_demo") else None


def source_caption(archive, ka):
    origin = {"published": ("საათობრივი მოხმარების არქივი", "Hourly demand archive"), "synthetic": ("სინთეზური სადემონსტრაციო მონაცემები", "synthetic demo data"),"upload": ("ატვირთული (მხოლოდ ეს სესია)", "uploaded (this session only)"),
              "private_store": ("კერძო საცავი", "private store"), "local": ("ლოკალური ფაილი", "local file"),
              "postgres": ("PostgreSQL (გამოქვეყნებული)", "PostgreSQL (published)")}
    name = origin[archive.origin][0 if ka else 1]
    stamp = f" · {archive.source_time}" if archive.source_time else ""
    return (f"წყარო: {name}{stamp} · SHA-256 {archive.sha256[:12]}" if ka
            else f"Source: {name}{stamp} · SHA-256 {archive.sha256[:12]}")


@st.cache_data(ttl=STORE_TTL, show_spinner=False)
def _cached_results(config_items, local_marker):
    from src import results
    return results.load({"private_store": dict(config_items)} if config_items else {})


def get_results(gate):
    """Aggregate results (tournament metrics, backtest forecasts, weather sensitivity), if any.
    Derived results are private like the archive: nothing is read unless the viewer gate passed;
    the private store is used only after a full pass ('ok'), the local folder also in 'local_only'."""
    if gate == "public":
        return public_results()
    if gate not in ("ok", "local_only"):
        return None
    from src import results
    config = datasource.store_config(_secrets()) if gate == "ok" else {}
    folder = results.local_dir()
    marker = (str(folder), max((p.stat().st_mtime for p in folder.glob("*")), default=0) if folder.exists() else 0)
    loaded, _ = _cached_results(tuple(sorted(config.items())), marker)
    return loaded


def public_results():
    """Derived results for anonymous visitors: only an approved bundle (its bundle.json SHA-256)."""
    from src import public, results
    config = datasource.store_config(_secrets())
    if not config:
        return None
    loaded, _ = _cached_results(tuple(sorted(config.items())), ("public", 0))
    digest = (loaded or {}).get("_sha256")
    return loaded if digest and public.approved("results_bundle", digest) else None
