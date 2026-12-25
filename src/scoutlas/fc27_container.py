"""Save container access (read-only). Career saves wrap the EA DB in one Zstandard frame;
the game reference file (Squads*) holds the DB uncompressed. Works on both, no offsets hard-coded."""
import os
import zstandard as zstd
ZMAGIC = b'\x28\xb5\x2f\xfd'
DBMAGIC = b'DB\0\x08\0\0\0\0'

# Limits. Real FC27 career saves are ~16 MB on disk and ~17.6 MB decoded (Zstd window 512 KB); the caps below leave a
# wide margin while turning a 10 KB "compression bomb" into a fast, clean rejection instead of gigabytes of RAM.
MAX_SAVE_FILE_BYTES = 128 * 1024 * 1024
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
MAX_ZSTD_WINDOW_BYTES = 128 * 1024 * 1024
_CONTENT_SIZE_UNKNOWN = 2 ** 64 - 1


def decode_zstd_frame(buf, pos=0, limit=MAX_PAYLOAD_BYTES):
    """Decode the single Zstd frame at buf[pos:]. Returns bytes, or None when it is not a complete, valid frame
    that stays within the size limits. Never allocates more than ``limit`` bytes.

    Uses the one-shot API (``decompressobj`` is ~100x slower on the same data and has no output cap).
    """
    view = memoryview(buf)[pos:]
    try:
        params = zstd.get_frame_parameters(bytes(view[:32]))
        if params.window_size > MAX_ZSTD_WINDOW_BYTES:
            return None
        declared = params.content_size
        if declared != _CONTENT_SIZE_UNKNOWN and declared > limit:
            return None
        return zstd.ZstdDecompressor(max_window_size=MAX_ZSTD_WINDOW_BYTES).decompress(view, max_output_size=limit)
    except zstd.ZstdError:
        return None

def load_payload(path):
    """Return (payload_bytes, info). Finds the first complete Zstd frame >1 MB; else raw file."""
    if os.path.getsize(path) > MAX_SAVE_FILE_BYTES:
        raise ValueError('File is too large to be a career save.')
    raw = open(path, 'rb').read()
    p = raw.find(ZMAGIC)
    while p >= 0:
        out = decode_zstd_frame(raw, p)
        if out is not None and len(out) > 1_000_000:
            return out, dict(compressed=True, frame_offset=p, size=len(out))
        p = raw.find(ZMAGIC, p + 4)
    return raw, dict(compressed=False, frame_offset=None, size=len(raw))
