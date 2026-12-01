import socket, threading, json, os, base64, traceback

HOST = "0.0.0.0"
PORT = int(os.environ.get("CHAT_PORT", 5000))
MAX_LINE = 600_000               # longest accepted message line, in characters
MAX_VOICE_BYTES = 300_000        # largest voice note, in raw (decoded) bytes
clients = {}                     # username -> socket
lock = threading.Lock()
client_send_locks = {}


def send(sock, obj):
    """Send one complete JSON line safely."""

    with lock:
        send_lock = client_send_locks.setdefault(
            sock, threading.Lock()
        )

    try:
        data = (json.dumps(obj) + "\n").encode("utf-8")

        with send_lock:
            sock.sendall(data)

        return True

    except OSError as e:
        print(f"Send failed: {e}", flush=True)
        return False


def remove_user(name, sock):
    with lock:
        if clients.get(name) is sock:
            del clients[name]


def broadcast(obj, exclude=None):
    with lock:
        targets = [(u, s) for u, s in clients.items() if u != exclude]
    for name, s in targets:
        if not send(s, obj):
            remove_user(name, s)      # drop users whose connection is dead


def handle(conn, addr):
    username = None
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    reader = conn.makefile("r", encoding="utf-8")
    try:
        while True:
            line = reader.readline(MAX_LINE)
            if not line:                       # b"" from recv: client closed (FIN)
                break
            if len(line) >= MAX_LINE and not line.endswith("\n"):
                # message longer than the limit: discard the rest of that line
                while True:
                    rest = reader.readline(MAX_LINE)
                    if not rest or rest.endswith("\n"):
                        break
                send(conn, {"type": "error", "text": "message too large"})
                continue
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    raise ValueError
            except ValueError:
                send(conn, {"type": "error", "text": "invalid JSON"})
                continue

            t = msg.get("type")

            # --- must join first ---
            if username is None:
                name = str(msg.get("username", "")).strip()
                if t != "join" or not name or len(name) > 20:
                    send(conn, {"type": "error", "text": "join with a username (1-20 characters)"})
                    continue
                with lock:
                    taken = name in clients
                    if not taken:
                        clients[name] = conn
                if taken:
                    send(conn, {"type": "error", "text": "username taken"})
                    continue
                username = name
                print(f"{username} joined from {addr}", flush=True)
                send(conn, {"type": "system", "text": f"welcome {username}"})
                broadcast({"type": "system", "text": f"{username} joined"}, exclude=username)
                continue

            # --- normal messages ---
            if t == "msg":
                text = str(msg.get("text", "")).strip()
                if text:
                    broadcast({"type": "msg", "from": username, "text": text}, exclude=username)

            elif t == "dm":
                to = msg.get("to")
                print(
                    f"DM request: sender={username}, recipient={to}",
                    flush=True
                )
                text = str(msg.get("text", "")).strip()
                if not text:
                    continue
                with lock:
                    target = clients.get(to)
                if target is None:
                    send(conn, {"type": "error", "text": f"user '{to}' not found"})
                elif send(target, {"type": "dm", "from": username, "text": text}):
                    send(conn, {"type": "dm_sent", "to": to, "text": text})   # confirmation
                    print(
                        f"DM delivered: {username} -> {to}",
                        flush=True
                    )
                else:
                    remove_user(to, target)
                    send(conn, {"type": "error", "text": f"user '{to}' not found"})

            elif t == "voice":
                mime = str(msg.get("mime", ""))
                data = msg.get("data", "")
                to = msg.get("to")
                if not (mime.startswith("audio/") and len(mime) <= 60):
                    send(conn, {"type": "error", "text": "voice note needs an audio/* mime type"})
                    continue
                try:
                    raw = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
                except ValueError:
                    raw = b""
                if not raw:
                    send(conn, {"type": "error", "text": "invalid voice data"})
                    continue
                if len(raw) > MAX_VOICE_BYTES:
                    send(conn, {"type": "error", "text": f"voice note too large (max {MAX_VOICE_BYTES // 1000} KB)"})
                    continue
                try:
                    duration = round(float(msg.get("duration", 0)), 1)
                except (TypeError, ValueError):
                    duration = 0
                if not (0 <= duration <= 600):
                    duration = 0
                out = {"type": "voice", "from": username, "mime": mime, "duration": duration, "data": data}
                print(f"voice note from {username}: {len(raw)} bytes", flush=True)
                if to is None:
                    broadcast(out, exclude=username)
                else:
                    with lock:
                        target = clients.get(to)
                    if target is None:
                        send(conn, {"type": "error", "text": f"user '{to}' not found"})
                    elif send(target, {**out, "private": True}):
                        send(conn, {"type": "voice_sent", "to": to, "duration": duration})
                    else:
                        remove_user(to, target)
                        send(conn, {"type": "error", "text": f"user '{to}' not found"})

            elif t == "users":
                with lock:
                    names = list(clients)
                send(conn, {"type": "users", "users": names})
            # unknown types are ignored
    except Exception as e:
        print(
            f"ERROR handling client {addr} ({username}): {e}",
            flush=True
        )

        traceback.print_exc()                                   # reset / abrupt disconnect / bad bytes
    finally:
        if username:
            remove_user(username, conn)
            broadcast({"type": "system", "text": f"{username} left"})
            print(f"{username} left", flush=True)
        try:
            conn.close()
        except OSError:
            pass
        print(f"closed {addr}", flush=True)


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen()
    print(f"listening on {HOST}:{PORT}", flush=True)
    while True:
        conn, addr = srv.accept()              # new socket per client
        print(f"connected {addr}", flush=True)
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    main()