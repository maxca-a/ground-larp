"""Command line: python -m newsdesk <command>

  init    create the database and load sources.yaml / datasets.yaml
  fetch   fetch every feed once and print feed health
  data    refresh the official-statistics series in datasets.yaml
  prune   remove what is past its retention (see retention.py) and compact the database
  serve   run the web UI on http://127.0.0.1:8765 and fetch in the background
          --host 0.0.0.0 --server   how the home server runs it (see deploy/README.md)
"""
import argparse
import os

from . import data, fetcher, journalists, registry, retention
from .db import connect

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # project folder


def main():
    p = argparse.ArgumentParser(prog="newsdesk", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["init", "fetch", "data", "prune", "serve"])
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (0.0.0.0: every interface)")
    p.add_argument("--server", action="store_true",
                   help="home-server mode: no Stop button, no Claude (script versions instead)")
    p.add_argument("--no-background", action="store_true", help="serve without scheduled fetching")
    p.add_argument("--compact", action="store_true", help="prune: always compact the database file")
    args = p.parse_args()

    cfg = registry.load_config(BASE)
    conn = connect(cfg["database"])
    n_src = registry.sync_sources(conn, BASE, cfg)
    n_ds = registry.sync_datasets(conn, BASE)

    if args.command == "init":
        print(f"Database: {cfg['database']}\nLoaded {n_src} sources and {n_ds} dataset series.")
    elif args.command == "fetch":
        print(f"\n{fetcher.fetch_all(conn, cfg)} new articles")
        journalists.sync(conn, BASE)
        print(f"{journalists.fetch_posts(conn, cfg)} new posts from journalists")
    elif args.command == "data":
        data.refresh_datasets(conn, cfg)
    elif args.command == "prune":
        before = os.path.getsize(cfg["database"])
        res = retention.prune(conn, cfg, vacuum_ratio=0.0 if args.compact else 0.2)
        print(f"{retention.describe(res)}; database {before / 1e6:.1f} MB -> "
              f"{os.path.getsize(cfg['database']) / 1e6:.1f} MB")
    elif args.command == "serve":
        conn.close()
        from .app import create_app
        app = create_app(BASE, server_mode=args.server)
        if not args.no_background:
            app.start_scheduler()
        mode = " in server mode" if args.server else ""
        print(f"newsdesk running{mode} at http://{args.host}:{args.port}  (Ctrl+C to stop)", flush=True)
        app.run(host=args.host, port=args.port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
