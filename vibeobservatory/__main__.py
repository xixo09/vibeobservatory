"""CLI: `vibeobservatory serve` (collector + web UI), `vibeobservatory import` (one-shot) and helpers."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time

LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _ensure_std_streams() -> None:
    """Windowless launchers (pythonw.exe) set sys.stdout/stderr to None; logging and uvicorn need a stream."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 - lives for the process


def main() -> None:
    _ensure_std_streams()
    early = argparse.ArgumentParser(add_help=False)
    early.add_argument("--data-dir")
    data_args, _ = early.parse_known_args()
    if data_args.data_dir:
        os.environ["OBSERVATORY_DATA_DIR"] = data_args.data_dir
    from .config import load_dotenv, resolve_data_dir
    load_dotenv(resolve_data_dir(data_args.data_dir))

    parser = argparse.ArgumentParser(prog="vibeobservatory")
    parser.add_argument("--data-dir", help="data directory (default: OBSERVATORY_DATA_DIR, ./data or the OS user dir)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("import", help="import history once and exit")
    sub.add_parser("backfill-hooks", help="add hook runs from transcripts already imported")
    sub.add_parser("backfill-codex-window", help="fill max_context_tokens on already-imported Codex sessions")
    sub.add_parser("agents", help="print the discovered agent homes and exit")
    sp = sub.add_parser("serve", help="run collector and web UI")
    sp.add_argument("--host", default=os.environ.get("OBSERVATORY_HOST", "127.0.0.1"))
    sp.add_argument("--port", type=int, default=int(os.environ.get("OBSERVATORY_PORT", "8765")))
    sp.add_argument("--allow-unauthenticated", action="store_true",
                    default=os.environ.get("OBSERVATORY_ALLOW_UNAUTHENTICATED", "").lower() in ("1", "true"),
                    help="explicitly allow a non-loopback bind without a token (unsafe; proxies still require a token)")
    args = parser.parse_args()
    level = os.environ.get("OBSERVATORY_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.data_dir:
        os.environ["OBSERVATORY_DATA_DIR"] = args.data_dir
    from .config import CONFIG, reload_config
    if args.data_dir:
        reload_config(args.data_dir)

    if args.cmd == "import":
        from .collector import Collector
        c = Collector()
        t0 = time.time()
        c.initial_import()
        print({**c.status, "seconds": round(time.time() - t0, 1)})
    elif args.cmd == "agents":
        from .discovery import discover_agents
        for a in discover_agents(CONFIG):
            print(f"{a.id:24} {a.driver:7} {a.source:10} {'on ' if a.enabled else 'off'} {a.label} | {a.home}")
        from .t3_backends import status_view
        for b in status_view(CONFIG.t3_dir):
            mark = "*" if b["selected"] else " "
            db = "db" if b["has_db"] else "--"
            print(f"{mark} t3 {b['kind']:8} {db} {b['distro'] or '':10} {b['dir']}")
    elif args.cmd == "backfill-hooks":
        from . import ingest_claude
        from .db import init_db
        from .store import Store
        con = init_db(CONFIG.db_path)
        st = Store(con)
        added = ingest_claude.backfill_hooks(st)
        touched = st.pop_touched()
        if touched:
            st.refresh_stats(touched)
            con.commit()
        print({"hook_runs_added": added})
    elif args.cmd == "backfill-codex-window":
        from . import ingest_codex
        from .db import init_db
        con = init_db(CONFIG.db_path)
        print({"codex_windows_updated": ingest_codex.backfill_context_windows(con)})
    else:
        from logging.handlers import RotatingFileHandler

        import uvicorn
        # The Host allowlist includes the bind address: set it before the app (and its middlewares) is built.
        os.environ["OBSERVATORY_HOST"] = args.host
        from .security import MIN_TOKEN_LENGTH, access_token
        token = access_token()
        log = logging.getLogger("observatory")
        if args.host not in LOOPBACK and not token:
            if not args.allow_unauthenticated:
                parser.error("non-loopback binding requires OBSERVATORY_ACCESS_TOKEN; use --allow-unauthenticated only on a trusted network")
            log.warning(
                "listening on %s without OBSERVATORY_ACCESS_TOKEN: anyone who can reach this port can read the "
                "dashboard (add the public name to OBSERVATORY_ALLOWED_HOSTS and put it behind a proxy or tunnel)",
                args.host)
        if token and len(token) < MIN_TOKEN_LENGTH:
            log.warning("OBSERVATORY_ACCESS_TOKEN is shorter than %d characters: use a long random value, e.g. "
                        "python -c \"import secrets; print(secrets.token_urlsafe(32))\"", MIN_TOKEN_LENGTH)
        from .server import FRONTEND, app
        if FRONTEND is None:
            log.warning("no compiled web UI found (frontend/dist or the packaged copy): only the API is served")
        # Logs always go to stderr; the rotating file in the data dir can be turned off.
        if os.environ.get("OBSERVATORY_LOG_FILE", "1").lower() not in ("0", "false", "no", "off"):
            CONFIG.db_path.parent.mkdir(parents=True, exist_ok=True)  # first run: the data dir may not exist yet
            fh = RotatingFileHandler(CONFIG.db_path.parent / "server.log", maxBytes=1_000_000, backupCount=2,
                                     encoding="utf-8")
            fh.setLevel(logging.WARNING)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            logging.getLogger().addHandler(fh)
        log.info("vibeobservatory listening on http://%s:%d (data dir: %s)", args.host, args.port, CONFIG.data_dir)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
