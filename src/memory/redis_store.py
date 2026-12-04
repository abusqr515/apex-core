"""Redis المحلي داخل الحاوية: طابور مهام (Streams) + أقفال موزعة + حالة. عميل RESP بـstdlib فقط."""
import socket
import time
import uuid


class RedisError(Exception):
    pass


class Redis:
    def __init__(self, host="127.0.0.1", port=6379, db=0, timeout=5.0):
        self._buf = b""
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        if db:
            self.cmd("SELECT", db)

    @staticmethod
    def _encode(args):
        out = [b"*%d\r\n" % len(args)]
        for a in args:
            b = a if isinstance(a, bytes) else str(a).encode("utf-8")
            out += [b"$%d\r\n" % len(b), b, b"\r\n"]
        return b"".join(out)

    def _readline(self):
        while b"\r\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise RedisError("connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\r\n", 1)
        return line

    def _read_exact(self, n):
        while len(self._buf) < n + 2:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise RedisError("connection closed")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n + 2:]
        return data

    def _reply(self):
        line = self._readline()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RedisError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            return None if n == -1 else self._read_exact(n).decode("utf-8", "replace")
        if kind == b"*":
            n = int(rest)
            return None if n == -1 else [self._reply() for _ in range(n)]
        raise RedisError("bad reply")

    def cmd(self, *args):
        self._sock.sendall(self._encode(args))
        return self._reply()

    def close(self):
        try:
            self._sock.close()
        except OSError:
            pass

    # ===== أوامر =====
    def ping(self):
        return self.cmd("PING") == "PONG"

    def set(self, k, v, ex=None, px=None, nx=False):
        args = ["SET", k, v]
        if ex is not None:
            args += ["EX", int(ex)]
        if px is not None:
            args += ["PX", int(px)]
        if nx:
            args.append("NX")
        return self.cmd(*args)

    def get(self, k):
        return self.cmd("GET", k)

    def delete(self, *k):
        return self.cmd("DEL", *k)

    def exists(self, k):
        return self.cmd("EXISTS", k) == 1

    def ttl(self, k):
        return self.cmd("TTL", k)

    def xadd(self, stream, fields, maxlen=None):
        args = ["XADD", stream]
        if maxlen:
            args += ["MAXLEN", "~", int(maxlen)]
        args.append("*")
        for k, v in fields.items():
            args += [k, v]
        return self.cmd(*args)

    def xlen(self, s):
        return self.cmd("XLEN", s)

    def xgroup_create(self, s, g, start="0", mkstream=True):
        args = ["XGROUP", "CREATE", s, g, start] + (["MKSTREAM"] if mkstream else [])
        try:
            return self.cmd(*args)
        except RedisError as e:
            if "BUSYGROUP" in str(e):
                return "exists"
            raise

    def xreadgroup(self, g, c, streams, count=1):
        args = ["XREADGROUP", "GROUP", g, c, "COUNT", int(count), "STREAMS"]
        args += list(streams.keys()) + list(streams.values())
        return self.cmd(*args) or []

    def xack(self, s, g, mid):
        return self.cmd("XACK", s, g, mid) == 1

    def xpending(self, s, g):
        return self.cmd("XPENDING", s, g)


class TaskQueue:
    def __init__(self, redis, stream="apex:tasks", group="apex-agents"):
        self.r = redis
        self.stream = stream
        self.group = group
        self.r.xgroup_create(stream, group)

    def push(self, task, maxlen=10000):
        import json
        return self.r.xadd(self.stream, {"task": json.dumps(task, ensure_ascii=False)}, maxlen=maxlen)

    def depth(self):
        return self.r.xlen(self.stream)

    def claim(self, consumer, count=1):
        import json
        res = self.r.xreadgroup(self.group, consumer, {self.stream: ">"}, count=count)
        out = []
        for entry in res or []:
            for mid, fields in (entry[1] or []):
                flat = {}
                if isinstance(fields, list):
                    for i in range(0, len(fields) - 1, 2):
                        flat[fields[i]] = fields[i + 1]
                raw = flat.get("task")
                out.append((mid, json.loads(raw) if raw else None))
        return out

    def ack(self, mid):
        return self.r.xack(self.stream, self.group, mid)


class RedisLock:
    def __init__(self, redis, name, ttl_ms=30000, token=None):
        self.r = redis
        self.name = "apex:lock:" + name
        self.ttl_ms = int(ttl_ms)
        self.token = token or uuid.uuid4().hex

    def acquire(self, wait_ms=0):
        deadline = time.time() + wait_ms / 1000.0
        while True:
            if self.r.set(self.name, self.token, px=self.ttl_ms, nx=True) is not None:
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.05)

    def release(self):
        if self.r.get(self.name) != self.token:
            return False
        return self.r.delete(self.name) == 1


def file_lock_name(path):
    p = str(path).strip().replace("\\", "/")
    while "//" in p:
        p = p.replace("//", "/")
    return "file:" + p.strip("/")
