"""services/export_crypto.py — keys, request signatures and the encrypted stream
for the client-files export to the firm's Mac (docs/CLIENT_EXPORT_MAC.md).

Standalone on purpose: it imports only `cryptography`, so the Mac-side script
(scripts/client_export_mac.py) uses it without loading the app or its settings.

Keys (NIST P-384 throughout). The Mac holds a signing key (ECDSA, SHA-384:
proves a request is from it) and a separate key-agreement key (ECDH: only it
can read an export). The server holds only the two public halves, as one
setting: CLIENT_EXPORT_PUBLIC_KEY = "<signing>.<agreement>" (urlsafe base64 of
each compressed point).

Stream. Header MAGIC + the sender's one-time P-384 public key (49 bytes,
compressed) + an 8-byte nonce prefix. The shared secret goes through HKDF-SHA384 to an
AES-256-GCM key. Then chunks: 4-byte big-endian length + ciphertext; nonce =
prefix + 4-byte counter; the associated data says whether it is the last
chunk, so a stream cut short (or reordered) fails to decrypt.
"""

import base64
import json
import os
import struct

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"MTLEXP2\n"
CURVE = ec.SECP384R1
PUB_LEN = 49                       # compressed P-384 point
CHUNK = 1 << 20                    # 1 MiB of plaintext per chunk
MAX_CHUNK = CHUNK + 16             # plus the GCM tag
SIGN_CONTEXT = "mtl-export-v2"
_INFO = b"mtl-client-export-v2"
_AAD_MORE, _AAD_LAST = b"more", b"last"


class ExportCryptoError(Exception):
    """A key, signature or stream that doesn't check out."""


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def _raw_public(key) -> bytes:
    return key.public_bytes(serialization.Encoding.X962,
                            serialization.PublicFormat.CompressedPoint)


def _load_public(raw: bytes) -> ec.EllipticCurvePublicKey:
    return ec.EllipticCurvePublicKey.from_encoded_point(CURVE(), raw)


def _raw_private(key) -> bytes:
    return key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _load_private(text: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_der_private_key(_unb64(text), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, CURVE):
        raise ExportCryptoError("Not a P-384 key.")
    return key


def _new_private() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(CURVE())


# ── Keys ─────────────────────────────────────────────────────────────────────

def new_key_file() -> dict:
    """A fresh Mac key file's contents (keep it private: mode 600)."""
    return {"version": 2,
            "sign": _b64(_raw_private(_new_private())),
            "box":  _b64(_raw_private(_new_private()))}


def public_setting(key_file: dict) -> str:
    """The CLIENT_EXPORT_PUBLIC_KEY value for a key file."""
    sign = _load_private(key_file["sign"])
    box  = _load_private(key_file["box"])
    return f"{_b64(_raw_public(sign.public_key()))}.{_b64(_raw_public(box.public_key()))}"


def parse_public_setting(value: str):
    """(signing public key, agreement public key) from the setting; ExportCryptoError if malformed."""
    try:
        sign_b64, box_b64 = (value or "").strip().split(".")
        return _load_public(_unb64(sign_b64)), _load_public(_unb64(box_b64))
    except Exception as exc:
        raise ExportCryptoError("CLIENT_EXPORT_PUBLIC_KEY is not a valid export key.") from exc


def load_key_file(text: str) -> dict:
    data = json.loads(text)
    if not isinstance(data, dict) or not data.get("sign") or not data.get("box"):
        raise ExportCryptoError("Not an export key file.")
    public_setting(data)            # raises if either key is damaged
    return data


# ── Request signatures ───────────────────────────────────────────────────────

def signed_message(timestamp: str, nonce: str) -> bytes:
    return f"{SIGN_CONTEXT}\n{timestamp}\n{nonce}".encode("utf-8")


def sign_request(key_file: dict, timestamp: str, nonce: str) -> str:
    key = _load_private(key_file["sign"])
    return _b64(key.sign(signed_message(timestamp, nonce), ec.ECDSA(hashes.SHA384())))


def verify_request(public_key, timestamp: str, nonce: str, signature: str) -> bool:
    try:
        public_key.verify(_unb64(signature or ""), signed_message(timestamp, nonce),
                          ec.ECDSA(hashes.SHA384()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ── Stream ───────────────────────────────────────────────────────────────────

def _derive(shared_secret: bytes, eph_public: bytes, recipient_public: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA384(), length=32, salt=eph_public + recipient_public,
                info=_INFO).derive(shared_secret)


def _nonce(prefix: bytes, counter: int) -> bytes:
    return prefix + struct.pack(">I", counter)


class EncryptingWriter:
    """A write-only file object that encrypts to `recipient` as it goes and
    writes the stream to `out`. Not seekable, so zipfile writes through it in
    streaming mode. close() writes the last chunk; it does not close `out`."""

    def __init__(self, out, recipient, chunk_size: int = CHUNK):
        eph = _new_private()
        eph_pub, rcpt_pub = _raw_public(eph.public_key()), _raw_public(recipient)
        self._aead = AESGCM(_derive(eph.exchange(ec.ECDH(), recipient), eph_pub, rcpt_pub))
        self._prefix = os.urandom(8)
        self._out, self._size = out, chunk_size
        self._buf, self._counter, self.closed = bytearray(), 0, False
        out.write(MAGIC + eph_pub + self._prefix)

    def _emit(self, data: bytes, last: bool) -> None:
        if self._counter >= 2 ** 32:
            raise ExportCryptoError("Export too large.")
        ct = self._aead.encrypt(_nonce(self._prefix, self._counter), bytes(data),
                                _AAD_LAST if last else _AAD_MORE)
        self._out.write(struct.pack(">I", len(ct)) + ct)
        self._counter += 1

    def write(self, data) -> int:
        if self.closed:
            raise ValueError("write to a closed EncryptingWriter")
        self._buf += data
        # Keep at least one byte back, so the final chunk is never empty
        # unless the whole stream is.
        while len(self._buf) > self._size:
            self._emit(self._buf[:self._size], False)
            del self._buf[:self._size]
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if not self.closed:
            self._emit(self._buf, True)
            self._buf = bytearray()
            self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _read_exact(read, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        part = read(n - len(buf))
        if not part:
            raise ExportCryptoError("The export ended early.")
        buf += part
    return buf


def decrypt_stream(read, key_file: dict, out) -> int:
    """Decrypt from `read(n)` into the binary file `out`. Returns plaintext bytes.
    Raises ExportCryptoError on a wrong key, tampering or a cut-short stream."""
    box = _load_private(key_file["box"])
    head = _read_exact(read, len(MAGIC) + PUB_LEN + 8)
    if not head.startswith(MAGIC):
        raise ExportCryptoError("Not an MT Legal export.")
    eph_pub, prefix = head[len(MAGIC):len(MAGIC) + PUB_LEN], head[len(MAGIC) + PUB_LEN:]
    try:
        shared_secret = box.exchange(ec.ECDH(), _load_public(eph_pub))
    except ValueError as exc:
        raise ExportCryptoError("Damaged export header.") from exc
    aead = AESGCM(_derive(shared_secret, eph_pub, _raw_public(box.public_key())))
    return decrypt_chunks(read, aead, prefix, out)


def decrypt_chunks(read, aead, prefix: bytes, out) -> int:
    """The chunks after the header (also used by services/backup.py)."""
    total, counter = 0, 0
    while True:
        (length,) = struct.unpack(">I", _read_exact(read, 4))
        if not 16 <= length <= MAX_CHUNK:
            raise ExportCryptoError("Damaged export (bad chunk length).")
        ct = _read_exact(read, length)
        for aad in (_AAD_MORE, _AAD_LAST):
            try:
                pt = aead.decrypt(_nonce(prefix, counter), ct, aad)
                break
            except InvalidTag:
                continue
        else:
            raise ExportCryptoError("The export could not be decrypted (wrong key or damaged).")
        out.write(pt)
        total += len(pt)
        if aad == _AAD_LAST:
            if read(1):
                raise ExportCryptoError("Unexpected data after the end of the export.")
            return total
        counter += 1
