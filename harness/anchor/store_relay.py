#!/usr/bin/env python3
"""TCP relay for the anchor store (freeze-regression harness).

anchor_store.py binds 127.0.0.1 only. It runs in a container that
shares the app container's network namespace, so the app reaches it
directly on 127.0.0.1:<ANCHOR_STORE_PORT>. A docker-published port,
however, lands on the namespace's eth0 address, where a loopback-only
listener refuses the connection. This relay listens on all
interfaces at ANCHOR_STORE_PORT + 100 inside the same namespace and
forwards byte-transparently to the store; the compose file publishes
that relay port on the host loopback as ANCHOR_STORE_PORT, so
host-side consumers (suites, the runner's liveness proof) reach the
same store. The relay lives in the anchorstore container, so the
suites' docker pause/unpause outage simulation still takes the store
(and only the store) down.
"""

import os
import socket
import threading

STORE_PORT = int(os.environ.get("ANCHOR_STORE_PORT", "19531"))
RELAY_PORT = STORE_PORT + 100


def pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def handle(client):
    try:
        upstream = socket.create_connection(("127.0.0.1", STORE_PORT))
    except OSError:
        client.close()
        return
    threading.Thread(target=pump, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pump, args=(upstream, client), daemon=True).start()


def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", RELAY_PORT))
    server.listen(64)
    print(f"store relay 0.0.0.0:{RELAY_PORT} -> 127.0.0.1:{STORE_PORT}",
          flush=True)
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
