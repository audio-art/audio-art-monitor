"""
Ember+ en Python puro (sin dependencias): trama S101 + BER + Glow DTD.

Implementa un "consumer" que recorre el árbol completo de un proveedor Ember+
(getDirectory en cada nodo), se suscribe a los parámetros con stream y
notifica cada valor nuevo. Incluye también un codificador para el simulador.

Referencia: Ember+ Documentation (Lawo), Glow DTD 2.x.
"""
import math
import socket
import struct
import threading
import time

# ----------------------------------------------------------------------------
# S101
# ----------------------------------------------------------------------------
BOF, EOF, CE = 0xFE, 0xFF, 0xFD
MSG_EMBER = 0x0E
CMD_EMBER, CMD_KEEPALIVE_REQ, CMD_KEEPALIVE_RESP = 0x00, 0x01, 0x02
FLAG_FIRST, FLAG_LAST, FLAG_EMPTY = 0x80, 0x40, 0x20
DTD_GLOW = 0x01
APP_BYTES = bytes([0x1F, 0x02])          # versión Glow DTD 2.31

_CRC_TABLE = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0x8408 if _c & 1 else _c >> 1
    _CRC_TABLE.append(_c)


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ b) & 0xFF]
    return (~crc) & 0xFFFF


def s101_frame(payload):
    crc = crc16(payload)
    body = payload + bytes([crc & 0xFF, crc >> 8])
    out = bytearray([BOF])
    for b in body:
        if b >= 0xF8:
            out += bytes([CE, b ^ 0x20])
        else:
            out.append(b)
    out.append(EOF)
    return bytes(out)


def s101_ember(ber, flags=FLAG_FIRST | FLAG_LAST):
    return s101_frame(bytes([0x00, MSG_EMBER, CMD_EMBER, 0x01, flags, DTD_GLOW, len(APP_BYTES)])
                      + APP_BYTES + ber)


def s101_keepalive(response=False):
    return s101_frame(bytes([0x00, MSG_EMBER, CMD_KEEPALIVE_RESP if response else CMD_KEEPALIVE_REQ, 0x01]))


class S101Reader(object):
    """Acumula bytes de TCP y devuelve tramas S101 completas (sin escapar)."""

    def __init__(self):
        self.buf = bytearray()
        self.inframe = False
        self.esc = False

    def feed(self, data):
        frames = []
        for b in data:
            if b == BOF:
                self.buf = bytearray()
                self.inframe, self.esc = True, False
            elif not self.inframe:
                continue
            elif b == EOF:
                self.inframe = False
                if len(self.buf) >= 2:
                    body, rx_crc = bytes(self.buf[:-2]), self.buf[-2] | (self.buf[-1] << 8)
                    if crc16(body) == rx_crc:
                        frames.append(body)
            elif b == CE:
                self.esc = True
            else:
                if self.esc:
                    b ^= 0x20
                    self.esc = False
                self.buf.append(b)
        return frames


# ----------------------------------------------------------------------------
# BER
# ----------------------------------------------------------------------------
UNIV, APP, CTX = 0x00, 0x40, 0x80


class TLV(object):
    __slots__ = ("cls", "cons", "num", "raw", "children")

    def __init__(self, cls, cons, num, raw=b"", children=None):
        self.cls, self.cons, self.num, self.raw = cls, cons, num, raw
        self.children = children or []

    def child(self, cls, num):
        for c in self.children:
            if c.cls == cls and c.num == num:
                return c
        return None

    def ctx(self, num):
        """Valor dentro de una etiqueta de contexto explícita [num]."""
        c = self.child(CTX, num)
        if c is None or not c.children:
            return None
        return c.children[0]

    def __repr__(self):
        return "TLV(%s%d%s)" % ({0: "U", 0x40: "A", 0x80: "C", 0xC0: "P"}[self.cls], self.num,
                                 "+" if self.cons else "")


def ber_decode(data, pos=0, end=None):
    """Devuelve (lista de TLV, posición final). Admite longitudes indefinidas."""
    if end is None:
        end = len(data)
    out = []
    while pos < end:
        if pos + 1 < end and data[pos] == 0 and data[pos + 1] == 0:
            return out, pos + 2                          # fin de contenido (indefinida)
        b = data[pos]
        pos += 1
        cls, cons, num = b & 0xC0, bool(b & 0x20), b & 0x1F
        if num == 0x1F:
            num = 0
            while True:
                b = data[pos]
                pos += 1
                num = (num << 7) | (b & 0x7F)
                if not b & 0x80:
                    break
        lb = data[pos]
        pos += 1
        if lb == 0x80:                                   # longitud indefinida
            children, pos = ber_decode(data, pos, end)
            out.append(TLV(cls, True, num, b"", children))
            continue
        if lb & 0x80:
            n = lb & 0x7F
            length = int.from_bytes(data[pos:pos + n], "big")
            pos += n
        else:
            length = lb
        val = data[pos:pos + length]
        if cons:
            children, _ = ber_decode(data, pos, pos + length)
            out.append(TLV(cls, True, num, b"", children))
        else:
            out.append(TLV(cls, False, num, bytes(val)))
        pos += length
    return out, pos


def dec_int(raw):
    return int.from_bytes(raw, "big", signed=True) if raw else 0


def dec_real(raw):
    if not raw:
        return 0.0
    b = raw[0]
    if b & 0x80:
        sign = -1 if b & 0x40 else 1
        base = {0: 2, 1: 8, 2: 16}.get((b >> 4) & 3, 2)
        f = (b >> 2) & 3
        el = b & 3
        p = 1
        if el == 3:
            el = raw[1]
            p = 2
        else:
            el += 1
        e = int.from_bytes(raw[p:p + el], "big", signed=True)
        n = int.from_bytes(raw[p + el:], "big")
        if not n:
            return 0.0
        # Ember+ (libember, la librería de referencia que usan Lawo, Wisycom...) guarda la mantisa
        # NORMALIZADA: 1.xxx con los ceros de la derecha quitados, y el exponente sin corregir.
        # Valor = n / 2^(bits(n)-1) * 2^e.  (Ej.: 36.0 -> n=9 (1001b), e=5.)
        return sign * (n / float(1 << (n.bit_length() - 1))) * (2 ** f) * float(base) ** e
    if b == 0x40:
        return float("inf")
    if b == 0x41:
        return float("-inf")
    if b == 0x42:
        return float("nan")
    if b == 0x43:
        return -0.0
    try:
        return float(raw[1:].decode("ascii").replace(",", "."))
    except ValueError:
        return float("nan")


def dec_oid(raw):
    arcs, v = [], 0
    for b in raw:
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            arcs.append(v)
            v = 0
    return tuple(arcs)


def dec_value(t):
    """Valor universal BER -> Python."""
    if t is None:
        return None
    if t.cls != UNIV:
        return None
    if t.num == 1:
        return bool(t.raw and t.raw[0])
    if t.num == 2:
        return dec_int(t.raw)
    if t.num == 9:
        return dec_real(t.raw)
    if t.num == 12:
        return t.raw.decode("utf-8", "replace")
    if t.num == 4:
        return bytes(t.raw)
    if t.num == 5:
        return None
    if t.num == 13:
        return dec_oid(t.raw)
    return t.raw


# ---- codificación -------------------------------------------------------------
def _len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(cls, cons, num, content):
    return bytes([cls | (0x20 if cons else 0) | num]) + _len(len(content)) + content


def enc_int(v):
    v = int(v)
    n = max(1, (v + (v < 0)).bit_length() // 8 + 1)
    return tlv(UNIV, False, 2, v.to_bytes(n, "big", signed=True))


def enc_bool(v):
    return tlv(UNIV, False, 1, b"\xff" if v else b"\x00")


def enc_str(s):
    return tlv(UNIV, False, 12, s.encode("utf-8"))


def enc_real(v):
    """REAL como libember: mantisa normalizada (1.xxx, sin ceros a la derecha) y exponente."""
    if v == 0:
        return tlv(UNIV, False, 9, b"" if math.copysign(1, v) > 0 else b"\x43")
    if v != v:
        return tlv(UNIV, False, 9, b"\x42")
    if v in (float("inf"), float("-inf")):
        return tlv(UNIV, False, 9, b"\x40" if v > 0 else b"\x41")
    sign = 0x40 if v < 0 else 0
    m, e = math.frexp(abs(v))          # abs(v) = m * 2^e, 0.5 <= m < 1
    e -= 1                             # -> 1.xxx * 2^e
    mant = int(m * 2 * (1 << 52))
    while mant and not mant & 1:
        mant >>= 1
    eb = e.to_bytes(max(1, (e + (e < 0)).bit_length() // 8 + 1), "big", signed=True)
    mb = mant.to_bytes(max(1, (mant.bit_length() + 7) // 8), "big")
    first = 0x80 | sign | (len(eb) - 1 if len(eb) <= 3 else 3)
    body = bytes([first]) + (bytes([len(eb)]) if len(eb) > 3 else b"") + eb + mb
    return tlv(UNIV, False, 9, body)


def enc_oid(arcs):
    out = bytearray()
    for a in arcs:
        chunk = [a & 0x7F]
        a >>= 7
        while a:
            chunk.append(0x80 | (a & 0x7F))
            a >>= 7
        out += bytes(reversed(chunk))
    return tlv(UNIV, False, 13, bytes(out))


def enc_value(v):
    if isinstance(v, bool):
        return enc_bool(v)
    if isinstance(v, int):
        return enc_int(v)
    if isinstance(v, float):
        return enc_real(v)
    if isinstance(v, (bytes, bytearray)):
        return tlv(UNIV, False, 4, bytes(v))
    if v is None:
        return tlv(UNIV, False, 5, b"")
    return enc_str(str(v))


def ctx(n, *inner):
    return tlv(CTX, True, n, b"".join(inner))


def app(n, *inner):
    return tlv(APP, True, n, b"".join(inner))


def seq(*inner):
    return tlv(UNIV, True, 16, b"".join(inner))


def set_(*inner):
    return tlv(UNIV, True, 17, b"".join(inner))


# ----------------------------------------------------------------------------
# Glow
# ----------------------------------------------------------------------------
G_ROOT, G_PARAM, G_COMMAND, G_NODE, G_ELEMCOLL = 0, 1, 2, 3, 4
G_STREAMENTRY, G_STREAMCOLL = 5, 6
G_QPARAM, G_QNODE, G_ROOTCOLL, G_STREAMDESC = 9, 10, 11, 12
G_MATRIX, G_QMATRIX, G_FUNCTION, G_QFUNCTION = 13, 17, 19, 20
CMD_SUBSCRIBE, CMD_UNSUBSCRIBE, CMD_GETDIR = 30, 31, 32

PARAM_FIELDS = {0: "identifier", 1: "description", 2: "value", 3: "minimum", 4: "maximum",
                5: "access", 6: "format", 8: "factor", 9: "isOnline", 10: "formula",
                11: "step", 12: "default", 13: "type", 14: "streamIdentifier"}
NODE_FIELDS = {0: "identifier", 1: "description", 2: "isRoot", 3: "isOnline"}
PARAM_TYPES = {0: "null", 1: "integer", 2: "real", 3: "string", 4: "boolean",
               5: "trigger", 6: "enum", 7: "octets"}
# StreamFormat -> (struct, tamaño)
STREAM_FORMATS = {0: ">B", 2: ">H", 3: "<H", 4: ">I", 5: "<I", 6: ">Q", 7: "<Q",
                  8: ">b", 10: ">h", 11: "<h", 12: ">i", 13: "<i", 14: ">q", 15: "<q",
                  20: ">f", 21: "<f", 22: ">d", 23: "<d"}


def glow_command(cmd):
    return app(G_COMMAND, ctx(0, enc_int(cmd)))


def glow_root_getdir():
    return app(G_ROOT, app(G_ROOTCOLL, ctx(0, glow_command(CMD_GETDIR))))


def glow_qualified_cmd(path, cmd, is_param=False):
    tag = G_QPARAM if is_param else G_QNODE
    return app(G_ROOT, app(G_ROOTCOLL, ctx(0, app(tag, ctx(0, enc_oid(path)),
                                                   ctx(2, app(G_ELEMCOLL, ctx(0, glow_command(cmd))))))))


class Element(object):
    def __init__(self, path, kind):
        self.path = path
        self.kind = kind            # "node" | "param" | "matrix" | "function"
        self.f = {}                 # campos (identifier, value, ...)
        self.enum = None
        self.stream_desc = None     # (format, offset)
        self.walked = False
        self.subscribed = False

    @property
    def identifier(self):
        return self.f.get("identifier") or str(self.path[-1])


class EmberConsumer(object):
    """
    Cliente Ember+. on_param(element) se llama cada vez que cambia un parámetro.
    on_tree() se llama cuando el recorrido inicial termina.
    """

    def __init__(self, host, port=9000, on_param=None, on_tree=None, log=None,
                 max_elements=20000, subscribe_streams=True):
        self.host, self.port = host, port
        self.on_param, self.on_tree = on_param, on_tree
        self.log = log
        self.max_elements = max_elements
        self.subscribe_streams = subscribe_streams
        self.elements = {}                 # path(tuple) -> Element
        self.streams = {}                  # streamIdentifier -> [Element]
        self.pending = []                  # nodos por recorrer
        self.inflight = 0
        self.last_rx = 0
        self.sock = None
        self.lock = threading.Lock()
        self._multi = bytearray()
        self.tree_done = False

    # -- red -----------------------------------------------------------------
    def connect(self, timeout=5):
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        self.sock.settimeout(0.5)
        self.reader = S101Reader()
        self.last_rx = time.time()
        self.send(glow_root_getdir())
        self.inflight = 1

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def send(self, ber):
        with self.lock:
            self.sock.sendall(s101_ember(ber))

    def poll(self):
        """Lee lo que haya en el socket (bloquea máx. 0.5 s). Devuelve False si se cerró."""
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            if self.inflight and time.time() - self.last_rx > 1.5:
                self.inflight = 0          # el proveedor no contestó a algún getDirectory
            self._walk_more()
            return True
        if not data:
            return False
        self.last_rx = time.time()
        for frame in self.reader.feed(data):
            self._on_frame(frame)
        self._walk_more()
        return True

    def keepalive(self):
        with self.lock:
            self.sock.sendall(s101_keepalive())

    # -- tramas --------------------------------------------------------------
    def _on_frame(self, f):
        if len(f) < 4 or f[1] != MSG_EMBER:
            return
        cmd = f[2]
        if cmd == CMD_KEEPALIVE_REQ:
            with self.lock:
                self.sock.sendall(s101_keepalive(response=True))
            return
        if cmd != CMD_EMBER or len(f) < 7:
            return
        flags = f[4]
        napp = f[6]
        ber = f[7 + napp:]
        if flags & FLAG_EMPTY:
            return
        if flags & FLAG_FIRST:
            self._multi = bytearray()
        self._multi += ber
        if flags & FLAG_LAST:
            data, self._multi = bytes(self._multi), bytearray()
            try:
                tlvs, _ = ber_decode(data)
            except (IndexError, ValueError) as e:
                if self.log:
                    self.log.debug("BER inválido: %s", e)
                return
            for t in tlvs:
                self._on_root(t)

    def _on_root(self, t):
        if t.cls != APP or t.num != G_ROOT:
            return
        for c in t.children:
            if c.cls == APP and c.num == G_ROOTCOLL:
                self.inflight = max(0, self.inflight - 1)
                for item in c.children:
                    for el in item.children:
                        self._on_element(el, ())
            elif c.cls == APP and c.num == G_STREAMCOLL:
                for item in c.children:
                    for se in item.children:
                        if se.cls == APP and se.num == G_STREAMENTRY:
                            sid = dec_value(se.ctx(0))
                            val = dec_value(se.ctx(1))
                            self._on_stream(sid, val)

    def _on_element(self, t, base):
        if t.cls != APP:
            return
        if t.num in (G_NODE, G_PARAM, G_MATRIX, G_FUNCTION):
            num = dec_value(t.ctx(0))
            if num is None:
                return
            path = base + (num,)
        elif t.num in (G_QNODE, G_QPARAM, G_QMATRIX, G_QFUNCTION):
            path = dec_value(t.ctx(0))
            if not isinstance(path, tuple):
                return
        else:
            return
        kind = {G_NODE: "node", G_QNODE: "node", G_PARAM: "param", G_QPARAM: "param",
                G_MATRIX: "matrix", G_QMATRIX: "matrix"}.get(t.num, "function")
        el = self.elements.get(path)
        if el is None:
            if len(self.elements) >= self.max_elements:
                return
            el = self.elements[path] = Element(path, kind)
            if kind == "node":
                self.pending.append(path)
        contents = t.child(CTX, 1)
        changed_value = False
        if contents is not None and contents.children:
            s = contents.children[0]                # SET
            fields = PARAM_FIELDS if kind == "param" else NODE_FIELDS
            for c in s.children:
                if c.cls != CTX:
                    continue
                if kind == "param" and c.num == 15 and c.children:       # enumMap
                    self._enum_map(el, c.children[0])
                elif kind == "param" and c.num == 7 and c.children:      # enumeration "a\nb"
                    v = dec_value(c.children[0])
                    if isinstance(v, str) and el.enum is None:
                        el.enum = {i: s_ for i, s_ in enumerate(v.split("\n"))}
                elif kind == "param" and c.num == 16 and c.children:     # streamDescriptor
                    sd = c.children[0]
                    el.stream_desc = (dec_value(sd.ctx(0)), dec_value(sd.ctx(1)))
                elif c.num in fields and c.children:
                    name = fields[c.num]
                    v = dec_value(c.children[0])
                    if name == "value":
                        changed_value = True
                    el.f[name] = v
            sid = el.f.get("streamIdentifier")
            if kind == "param" and sid is not None:
                lst = self.streams.setdefault(sid, [])
                if el not in lst:
                    lst.append(el)
                if self.subscribe_streams and not el.subscribed:
                    el.subscribed = True
                    self.send(glow_qualified_cmd(path, CMD_SUBSCRIBE, is_param=True))
        children = t.child(CTX, 2)
        if children is not None and children.children:
            coll = children.children[0]
            for item in coll.children:
                for sub in item.children:
                    self._on_element(sub, path)
        if kind == "param" and changed_value and self.on_param:
            self.on_param(el)

    def _enum_map(self, el, coll):
        m = {}
        for item in coll.children:
            for pair in item.children:
                k, v = dec_value(pair.ctx(1)), dec_value(pair.ctx(0))
                if k is not None:
                    m[k] = v
        el.enum = m

    def _on_stream(self, sid, val):
        for el in self.streams.get(sid, []):
            v = val
            if el.stream_desc and isinstance(val, (bytes, bytearray)):
                fmt, off = el.stream_desc
                st = STREAM_FORMATS.get(fmt)
                if st:
                    size = struct.calcsize(st)
                    off = off or 0
                    if len(val) >= off + size:
                        v = struct.unpack(st, val[off:off + size])[0]
            el.f["value"] = v
            if self.on_param:
                self.on_param(el)

    def _walk_more(self):
        # Pedimos los nodos de 8 en 8 para no saturar al proveedor
        while self.pending and self.inflight < 8:
            path = self.pending.pop(0)
            el = self.elements.get(path)
            if el is None or el.walked or el.f.get("isOnline") is False:
                continue
            el.walked = True
            self.inflight += 1
            self.send(glow_qualified_cmd(path, CMD_GETDIR))
        if not self.pending and self.inflight == 0 and not self.tree_done:
            self.tree_done = True
            if self.on_tree:
                self.on_tree()

    # -- utilidades ----------------------------------------------------------
    def id_path(self, path):
        parts = []
        for i in range(1, len(path) + 1):
            el = self.elements.get(path[:i])
            parts.append(el.identifier if el else str(path[i - 1]))
        return "/".join(parts)

    def display_value(self, el):
        v = el.f.get("value")
        fac = el.f.get("factor")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and fac:
            v = v / float(fac)
        if el.enum and isinstance(v, int) and v in el.enum:
            return v, el.enum[v]
        return v, None
