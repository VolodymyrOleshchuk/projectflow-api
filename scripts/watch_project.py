"""Receive project events; run from an environment with project dependencies."""

import argparse
import json
from getpass import getpass
from urllib.parse import urlsplit
from uuid import UUID

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("project_id", type=UUID)
    parser.add_argument("--url", default="ws://127.0.0.1:8000")
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme not in {"ws", "wss"} or url.query or url.fragment or url.username:
        parser.error("Use a ws/wss base URL without credentials, query, or fragment")
    endpoint = (
        f"{args.url.rstrip('/')}/api/v1/workspaces/{args.workspace_id}"
        f"/projects/{args.project_id}/ws"
    )
    access_token = getpass("Access token (hidden): ")
    try:
        with connect(endpoint, open_timeout=5, max_size=8192, max_queue=4) as socket:
            socket.send(json.dumps({"type": "auth", "access_token": access_token}))
            access_token = ""
            print(socket.recv(timeout=5))
            print("Perform a task/comment REST operation in another terminal.")
            for message in socket:
                print(message)
    except ConnectionClosed as exc:
        print(f"Connection closed: {exc.rcvd.code if exc.rcvd else 1006}")
    except (OSError, TimeoutError):
        print("Connection unavailable; retry with backoff and reload REST state.")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
