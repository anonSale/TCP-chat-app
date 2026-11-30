import socket, threading, json, sys, os, base64, time


def parse_target(argv):
    """Accepts:  client.py            -> 127.0.0.1:5000
                 client.py host port
                 client.py host:port"""
    host, port = "127.0.0.1", 5000
    if len(argv) > 1:
        host = argv[1]
        if ":" in host:
            host, p = host.rsplit(":", 1)
            port = int(p)
        elif len(argv) > 2:
            port = int(argv[2])
    return host, port


host, port = parse_target(sys.argv)
username = input("Username: ").strip()

try:
    sock = socket.create_connection((host, port), timeout=10)
except OSError as e:
    print(f"Could not connect to {host}:{port} -> {e}")
    sys.exit(1)
sock.settimeout(None)
print(f"Connected to {host}:{port}")


def send(obj):
    sock.sendall((json.dumps(obj) + "\n").encode("utf-8"))


EXT = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a",
       "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav"}
MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
        ".opus": "audio/ogg", ".webm": "audio/webm", ".m4a": "audio/mp4"}
MAX_VOICE_BYTES = 300_000


def save_voice(m):
    """Decode a received voice note and save it under ./voicenotes/."""
    try:
        os.makedirs("voicenotes", exist_ok=True)
        mime = str(m.get("mime", "")).split(";")[0].strip().lower()
        who = "".join(ch for ch in str(m.get("from", "user")) if ch.isalnum() or ch in "-_")[:20] or "user"
        path = os.path.join("voicenotes", f"{who}-{int(time.time() * 1000)}{EXT.get(mime, '.bin')}")
        with open(path, "wb") as f:
            f.write(base64.b64decode(m.get("data", "")))
        return path
    except (OSError, ValueError):
        return "(could not save)"


def send_voice(path, to=None):
    """Read an audio file, base64-encode it and send it as one JSON line."""
    path = path.strip().strip('"')
    mime = MIME.get(os.path.splitext(path)[1].lower())
    if not mime:
        print("Unsupported file type. Use .wav .mp3 .ogg .opus .webm or .m4a")
        return
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        print(f"Cannot read file: {e}")
        return
    if len(raw) > MAX_VOICE_BYTES:
        print(f"File too large ({len(raw)} bytes, max {MAX_VOICE_BYTES}).")
        return
    obj = {"type": "voice", "mime": mime, "duration": 0,
           "data": base64.b64encode(raw).decode("ascii")}
    if to:
        obj["to"] = to
    send(obj)
    print(f"Sent voice note: {len(raw)} bytes ({len(obj['data'])} base64 characters)")


def receive():
    try:
        for line in sock.makefile("r", encoding="utf-8"):
            try:
                m = json.loads(line)
            except ValueError:
                continue
            t = m.get("type")
            if t == "msg":
                print(f"\n[{m.get('from')}] {m.get('text')}")
            elif t == "dm":
                print(f"\n[DM from {m.get('from')}] {m.get('text')}")
            elif t == "dm_sent":
                print(f"\n[DM to {m.get('to')}] {m.get('text')}")
            elif t == "voice":
                kind = "private voice note" if m.get("private") else "voice note"
                print(f"\n[{kind} from {m.get('from')}, {m.get('duration', 0)}s] saved to {save_voice(m)}")
            elif t == "voice_sent":
                print(f"\n[voice note delivered to {m.get('to')}]")
            elif t == "users":
                print("\nOnline:", ", ".join(m.get("users", [])))
            elif t == "error":
                print(f"\n! {m.get('text')}")
            else:
                print(f"\n* {m.get('text')}")
    except OSError:
        pass
    print("\nDisconnected from server.")
    os._exit(0)          # sys.exit() in a thread would not stop the main thread


threading.Thread(target=receive, daemon=True).start()
send({"type": "join", "username": username})
print("Commands: /dm <user> <text>, /voice <file>, /dmvoice <user> <file>, /users, /quit")

try:
    while True:
        line = input().strip()
        if not line:
            continue
        if line == "/quit":
            break
        elif line == "/users":
            send({"type": "users"})
        elif line.startswith("/voice "):
            send_voice(line[7:])
        elif line.startswith("/dmvoice "):
            parts = line.split(" ", 2)
            if len(parts) < 3:
                print("Usage: /dmvoice <user> <file>")
            else:
                send_voice(parts[2], to=parts[1])
        elif line == "/dm" or line.startswith("/dm "):
            parts = line.split(" ", 2)
            if len(parts) < 3:
                print("Usage: /dm <user> <text>")
            else:
                send({"type": "dm", "to": parts[1], "text": parts[2]})
        else:
            send({"type": "msg", "text": line})
except (KeyboardInterrupt, EOFError):
    pass
except OSError:
    print("Connection lost.")
finally:
    sock.close()