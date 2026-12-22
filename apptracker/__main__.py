"""python -m apptracker [--port N] [--no-browser] [--data-folder P]

Starts the local tracker (TRACKER_SPEC 4, 9): binds 127.0.0.1 only, on port
8766 or the next free one, makes a new random token for this launch, starts
Uvicorn, prints the URL and opens the browser. Ctrl+C or the page's Quit
button (POST /api/quit) stop it cleanly.

--data-folder P uses P for this run only; it is not saved (it is only written
to the settings when you save Settings while running without a settings file).
On the first run without settings, the page shows the setup screen.
"""
from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser

DEFAULT_PORT = 8766
PORT_TRIES = 20
HOST = "127.0.0.1"


def bind_port(start: int, tries: int = PORT_TRIES, host: str = HOST) -> tuple[socket.socket, int]:
    """A listening socket on host:start, or the next free port. Raises OSError if none."""
    last: OSError | None = None
    for port in range(start, min(start + tries, 65536)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                # Without this another program could bind the same port on Windows.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            sock.listen(128)
            return sock, port
        except OSError as e:
            last = e
            sock.close()
    raise OSError(f"no free port from {start} to {start + tries - 1}: {last}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m apptracker",
                                description="Local, private job application tracker.")
    p.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help=f"first port to try (default {DEFAULT_PORT}; the next free one is used)")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--data-folder", metavar="PATH",
                   help="use this data folder for this run (not saved)")
    args = p.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        p.error("--port must be between 1024 and 65535")
    return args


def _open_browser(server, url: str) -> None:
    for _ in range(300):                       # up to 15 s for the startup sync
        if getattr(server, "started", False):
            webbrowser.open(url)
            return
        if getattr(server, "should_exit", False):
            return
        time.sleep(0.05)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")       # non-ASCII paths on a cp1252 console
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.data_folder:
        from apptracker.storage import DataFolderError, check_data_folder
        try:
            check_data_folder(args.data_folder)
        except DataFolderError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2

    import uvicorn

    from apptracker.api import create_app

    try:
        sock, port = bind_port(args.port)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    token = secrets.token_urlsafe(32)
    holder: dict = {}

    def quit_server() -> None:
        server = holder.get("server")
        if server is not None:
            server.should_exit = True

    app = create_app(port=port, token=token, data_folder=args.data_folder, on_quit=quit_server)
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on",
                            ws="none", server_header=False, timeout_graceful_shutdown=5)
    server = uvicorn.Server(config)
    holder["server"] = server
    url = f"http://{HOST}:{port}/"
    print(f"Job application tracker: {url}", flush=True)
    print("Stop it with Ctrl+C here, or Quit in the page.", flush=True)
    if not args.no_browser:
        threading.Thread(target=_open_browser, args=(server, url), daemon=True).start()
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    print("Tracker stopped.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
