"""Start StockControl on a free port and open it in the browser:  python -m backend"""
import socket
import threading
import time
import webbrowser

import uvicorn

PORTS = (8000, 8765, 8123, 8899, 0)      # 0 = any free port chosen by the system


def free_port():
    for port in PORTS:
        with socket.socket() as s:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):       # Windows: detect shared ports too
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise SystemExit("No free port found.")


def open_when_ready(server, url):
    while not server.started:
        if server.should_exit:
            return
        time.sleep(0.2)
    print(f"\n  StockControl is running: {url}\n  Press Ctrl+C to stop.\n", flush=True)
    webbrowser.open(url)


if __name__ == "__main__":
    print("Starting StockControl...", flush=True)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config("backend.main:app", host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=open_when_ready, args=(server, f"http://127.0.0.1:{port}"), daemon=True).start()
    server.run()
