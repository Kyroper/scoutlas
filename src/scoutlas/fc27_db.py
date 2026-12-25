"""EA DB directory reader: tables -> fixed-stride rows. Every table's own header supplies stride,
row count, deleted count and field offsets, so nothing is guessed or hard-coded per save."""
from .fc27_container import DBMAGIC

def _u(d, p, n=4): return int.from_bytes(d[p:p + n], 'little')

class Table:
    def __init__(self, data, name, h):
        self.data, self.name, self.header = data, name, h
        self.stride = _u(data, h + 4); self.capacity = _u(data, h + 16, 2)
        self.count = _u(data, h + 18, 2); self.deleted_header = _u(data, h + 20, 2)
        fc = data[h + 24]; self.fields = {}
        for k in range(fc):
            f = h + 36 + 16 * k
            self.fields[data[f + 8:f + 12].decode('latin1')] = (_u(data, f + 4), _u(data, f + 12))
        self.start = h + 36 + 16 * fc
    def row(self, i): s = self.start + i * self.stride; return self.data[s:s + self.stride]
    def rows(self):
        for i in range(self.count): yield i, self.row(i)
    @staticmethod
    def is_deleted(r): return bool(r[-1] & 0x80)          # bit (stride*8-1) = deleted flag
    def get(self, r, name):
        o, w = self.fields[name]
        return (int.from_bytes(r, 'little') >> o) & ((1 << w) - 1)
    def active(self):
        for i, r in self.rows():
            if not self.is_deleted(r): yield i, r

def parse_dbs(data):
    dbs, p = [], 0
    while True:
        p = data.find(DBMAGIC, p)
        if p < 0: break
        size = _u(data, p + 8); n = _u(data, p + 16); base = p + 28 + 8 * n
        tabs = {}
        for j in range(n):
            e = p + 24 + 8 * j
            name = data[e:e + 4].decode('latin1'); tabs[name] = Table(data, name, base + _u(data, e + 4))
        dbs.append(tabs); p += size
    return dbs

def find_table(dbs, name):
    for d in dbs:
        if name in d: return d[name]
    return None
