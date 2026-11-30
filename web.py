"""Web gateway: serves index.html over HTTP and bridges each browser's
WebSocket to a plain TCP connection to the existing chat server.

Browser <--WebSocket--> web.py <--TCP (JSON lines)--> server.py

Standard library only. The WebSocket handshake and framing (RFC 6455) are
implemented by hand on top of ordinary TCP sockets.
"""
import base64, hashlib, os, socket, struct, threading
import server                                   # the existing TCP chat server

HTTP_PORT = int(os.environ.get("PORT", 8080))   # Railway's public HTTP port
CHAT_PORT = server.PORT                         # internal TCP chat port (5000)
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"   # constant defined by RFC 6455
MAX_PAYLOAD = 2 * 1024 * 1024

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), "rb") as f:
    INDEX = f.read()


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def make_sender(sock):
    lock = threading.Lock()                     # two threads write to this socket

    def send_frame(op, payload=b""):
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | op, n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | op, 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | op, 127, n)
        with lock:
            sock.sendall(head + payload)        # server frames are never masked
    return send_frame


def read_message(sock, send_frame):
    """Return (opcode, payload) for the next complete message."""
    op0, parts = None, []
    while True:
        b1, b2 = recv_exact(sock, 2)
        fin, op = b1 & 0x80, b1 & 0x0F
        masked, ln = b2 & 0x80, b2 & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", recv_exact(sock, 2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", recv_exact(sock, 8))[0]
        if ln > MAX_PAYLOAD:
            raise ConnectionError("frame too large")
        mask = recv_exact(sock, 4) if masked else b""
        data = recv_exact(sock, ln)
        if masked:                              # browsers always mask
            key = (mask * (ln // 4 + 1))[:ln]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(ln, "big")
        if op == 9:                             # ping -> pong
            send_frame(10, data)
            continue
        if op == 10:                            # pong
            continue
        if op == 8:                             # close
            return 8, data
        if op in (1, 2):
            op0, parts = op, [data]
        elif op == 0 and op0 is not None:       # continuation fragment
            parts.append(data)
        if fin and op0 is not None:
            return op0, b"".join(parts)


def bridge(ws, send_frame):
    """Relay between one browser (WebSocket) and one TCP connection to the chat server."""
    tcp = socket.create_connection(("127.0.0.1", CHAT_PORT), timeout=5)
    tcp.settimeout(None)

    def tcp_to_ws():
        try:
            for line in tcp.makefile("r", encoding="utf-8"):
                send_frame(1, line.strip().encode("utf-8"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                send_frame(8, b"")              # tell the browser we are closing
                ws.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    threading.Thread(target=tcp_to_ws, daemon=True).start()
    try:
        while True:
            op, data = read_message(ws, send_frame)
            if op == 8:
                break
            text = data.decode("utf-8", "replace").replace("\r", "").replace("\n", "")
            tcp.sendall(text.encode("utf-8") + b"\n")     # re-add the newline framing
    except (OSError, ConnectionError):
        pass
    finally:
        try:
            tcp.shutdown(socket.SHUT_RDWR)      # sends FIN so the chat server cleans up
        except OSError:
            pass
        tcp.close()


def respond(conn, status, body, ctype="text/plain; charset=utf-8"):
    head = (f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-cache\r\nConnection: close\r\n\r\n")
    conn.sendall(head.encode() + body)


def handle(conn, addr):
    try:
        conn.settimeout(15)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk or len(data) > 16384:
                return
            data += chunk
        lines = data.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
        path = lines[0].split(" ")[1]
        headers = {k.strip().lower(): v.strip()
                   for k, v in (l.split(":", 1) for l in lines[1:] if ":" in l)}

        if headers.get("upgrade", "").lower() == "websocket" and "sec-websocket-key" in headers:
            accept = base64.b64encode(
                hashlib.sha1((headers["sec-websocket-key"] + GUID).encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
            conn.settimeout(None)
            print(f"websocket opened {addr}", flush=True)
            bridge(conn, make_sender(conn))
            print(f"websocket closed {addr}", flush=True)
        elif path.split("?")[0] in ("/", "/index.html"):
            respond(conn, "200 OK", INDEX, "text/html; charset=utf-8")
        else:
            respond(conn, "404 Not Found", b"not found")
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def main():
    http_port = HTTP_PORT
    if http_port == CHAT_PORT:
        # Don't crash: keep the raw TCP chat server alive and move the web page.
        http_port = 8080
        print(f"WARNING: PORT is {CHAT_PORT}, the same as the TCP chat port. "
              f"Using {http_port} for the web page. Set the PORT variable to {http_port} "
              f"and point the Railway domain at port {http_port}.", flush=True)
    threading.Thread(target=server.main, daemon=True).start()     # raw TCP chat server
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", http_port))
    srv.listen()
    print(f"web gateway on :{http_port} -> TCP chat on :{CHAT_PORT}", flush=True)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    main()