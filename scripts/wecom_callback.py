"""企业微信自建应用「接收消息服务器」回调验证端点（独立部署，勿依赖仓库其余代码）。

只做三件事：
1. GET  握手：校验签名 -> 解密 echostr -> 原样返回明文，供管理后台保存 URL 时验证。
2. POST 事件：校验签名 -> 解密 -> 原文记日志 -> 回复 success（后续接 WorkBuddy 用）。
3. 全程打日志，方便在宝塔上排障。

用法（服务器上，零依赖：纯标准库即可运行，装了 pycryptodome 会自动优先使用）：
    python3 wecom_callback.py --token <控制台Token> --aeskey <控制台EncodingAESKey> \
        --corpid ww9acb6b4c3cadd68d --port 8101

宝塔 nginx 在站点配置里加一段（路径按需改）：
    location /wecom_callback {
        proxy_pass http://127.0.0.1:8101;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:  # 优先用 pycryptodome；没有则用内置纯 Python AES（仅解密，握手报文很小，性能足够）
    from Crypto.Cipher import AES as _PycryptoAES
except ImportError:
    _PycryptoAES = None


# ---------------------------------------------------------------- 纯 Python AES-256-CBC 解密

def _build_sbox() -> list[int]:
    exp = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        x ^= (x << 1) ^ (0x1B if x & 0x80 else 0)  # 乘生成元 3 = x ^ xtime(x)
        x &= 0xFF
    log_ = [0] * 256
    for i, v in enumerate(exp):
        log_[v] = i

    def inverse(a: int) -> int:
        return exp[(255 - log_[a]) % 255] if a else 0

    def rotl(b: int, n: int) -> int:
        return ((b << n) | (b >> (8 - n))) & 0xFF

    sbox = [0] * 256
    for a in range(256):
        b = inverse(a)
        sbox[a] = b ^ rotl(b, 1) ^ rotl(b, 2) ^ rotl(b, 3) ^ rotl(b, 4) ^ 0x63
    return sbox


_SBOX = _build_sbox()
_INV_SBOX = [_SBOX.index(i) for i in range(256)]


def _xtime(a: int) -> int:
    return ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF


def _mul(a: int, b: int) -> int:
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result


def _expand_key(key: bytes) -> list[list[int]]:
    """AES-256：60 个 4 字节字，按列组成 15 个轮密钥。"""
    if len(key) != 32:
        raise ValueError("WeCom EncodingAESKey 必须是 32 字节（AES-256）")
    words = [list(key[i * 4 : i * 4 + 4]) for i in range(8)]
    rcon = 1
    for i in range(8, 60):
        t = list(words[i - 1])
        if i % 8 == 0:
            t = t[1:] + t[:1]  # RotWord
            t = [_SBOX[b] for b in t]  # SubWord
            t[0] ^= rcon
            rcon = _xtime(rcon)
        elif i % 8 == 4:
            t = [_SBOX[b] for b in t]
        words.append([words[i - 8][j] ^ t[j] for j in range(4)])
    return [sum(words[r * 4 : r * 4 + 4], []) for r in range(15)]


def _aes256_decrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    state = [list(block[c * 4 : c * 4 + 4]) for c in range(4)]  # state[列][行]

    def add_round_key(rnd: int) -> None:
        for c in range(4):
            for r in range(4):
                state[c][r] ^= round_keys[rnd][c * 4 + r]

    def inv_shift_rows() -> None:
        for r in range(1, 4):
            row = [state[(i - r) % 4][r] for i in range(4)]  # 逆行移位：行 r 循环右移 r
            for i in range(4):
                state[i][r] = row[i]

    def inv_sub_bytes() -> None:
        for c in range(4):
            for r in range(4):
                state[c][r] = _INV_SBOX[state[c][r]]

    def inv_mix_columns() -> None:
        for c in range(4):
            a = state[c]
            state[c] = [
                _mul(a[0], 14) ^ _mul(a[1], 11) ^ _mul(a[2], 13) ^ _mul(a[3], 9),
                _mul(a[0], 9) ^ _mul(a[1], 14) ^ _mul(a[2], 11) ^ _mul(a[3], 13),
                _mul(a[0], 13) ^ _mul(a[1], 9) ^ _mul(a[2], 14) ^ _mul(a[3], 11),
                _mul(a[0], 11) ^ _mul(a[1], 13) ^ _mul(a[2], 9) ^ _mul(a[3], 14),
            ]

    add_round_key(14)
    for rnd in range(13, 0, -1):
        inv_shift_rows()
        inv_sub_bytes()
        add_round_key(rnd)
        inv_mix_columns()
    inv_shift_rows()
    inv_sub_bytes()
    add_round_key(0)
    return bytes(state[c][r] for c in range(4) for r in range(4))


def _pure_aes_cbc_decrypt(data: bytes, key: bytes) -> bytes:
    round_keys = _expand_key(key)
    if len(data) % 16:
        raise ValueError("密文长度不是 16 的倍数")
    out = bytearray()
    previous = key[:16]  # IV
    for offset in range(0, len(data), 16):
        block = data[offset : offset + 16]
        decrypted = _aes256_decrypt_block(block, round_keys)
        out.extend(bytes(d ^ p for d, p in zip(decrypted, previous)))
        previous = block
    return bytes(out)


def aes_cbc_decrypt(data: bytes, key: bytes) -> bytes:
    if _PycryptoAES is not None:
        return _PycryptoAES.new(key, _PycryptoAES.MODE_CBC, key[:16]).decrypt(data)
    return _pure_aes_cbc_decrypt(data, key)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("wecom_callback.log", encoding="utf-8")],
)
log = logging.getLogger("wecom_callback")

TOKEN = ""
AES_KEY_B64 = ""  # EncodingAESKey（43 位），补一个 '=' 后 base64 解码得 32 字节密钥
CORPID = ""


def signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
    parts = sorted([token, timestamp, nonce, encrypt])
    return hashlib.sha1("".join(parts).encode()).hexdigest()


def decrypt(encrypt_b64: str) -> tuple[str, str]:
    """返回 (明文消息, receiveid)；明文结构 = random(16) + len(4) + msg + receiveid。"""
    key = base64.b64decode(AES_KEY_B64 + "=")
    plain = aes_cbc_decrypt(base64.b64decode(encrypt_b64), key)
    plain = plain[: -plain[-1]]  # 去 PKCS7 填充
    msg_len = struct.unpack(">I", plain[16:20])[0]
    return plain[20 : 20 + msg_len].decode(), plain[20 + msg_len :].decode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802（http.server 固定命名）
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        msg_signature = query.get("msg_signature", "")
        timestamp = query.get("timestamp", "")
        nonce = query.get("nonce", "")
        echostr = query.get("echostr", "")
        log.info("GET %s signature=%s echostr=%s...", self.path, msg_signature, echostr[:16])
        if not (msg_signature and timestamp and nonce and echostr):
            return self._reply(400, b"missing params")
        expected = signature(TOKEN, timestamp, nonce, echostr)
        if expected != msg_signature:
            log.warning("GET 签名不符 expected=%s", expected)
            return self._reply(403, b"bad signature")
        try:
            message, receiveid = decrypt(echostr)
        except Exception:
            log.exception("GET echostr 解密失败")
            return self._reply(400, b"bad echostr")
        if CORPID and receiveid and receiveid != CORPID:
            log.warning("receiveid 不符：%s", receiveid)
            return self._reply(403, b"receiveid mismatch")
        log.info("握手成功 echo=%s", message)
        self._reply(200, message.encode())

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode(errors="replace")
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        encrypt = _extract_encrypt(body)
        ok = False
        if encrypt:
            expected = signature(TOKEN, query.get("timestamp", ""), query.get("nonce", ""), encrypt)
            ok = expected == query.get("msg_signature", "")
        if ok:
            try:
                message, receiveid = decrypt(encrypt)
                log.info("POST 事件 receiveid=%s body=%s", receiveid, message[:2000])
            except Exception:
                log.exception("POST 解密失败 body=%s", body[:2000])
        else:
            log.warning("POST 签名不符或无加密体 body=%s", body[:2000])
        self._reply(200, b"success")

    def _reply(self, code: int, payload: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # 静默默认访问日志，统一走 log.info
        pass


def _extract_encrypt(body: str) -> str:
    """兼容 XML（<Encrypt>…</Encrypt>）与 JSON（{"Encrypt": …}）两种回调格式。"""
    if not body:
        return ""
    if body.lstrip().startswith("{"):
        try:
            return str(json.loads(body).get("Encrypt") or "")
        except ValueError:
            return ""
    marker = "<Encrypt><![CDATA["
    start = body.find(marker)
    if start >= 0:
        start += len(marker)
        return body[start : body.find("]]>", start)]
    start = body.find("<Encrypt>")
    if start >= 0:
        start += len("<Encrypt>")
        return body[start : body.find("</Encrypt>", start)]
    return ""


def main() -> None:
    global TOKEN, AES_KEY_B64, CORPID
    parser = argparse.ArgumentParser(description="企微自建应用回调验证端点")
    parser.add_argument("--token", required=True, help="管理后台接收消息配置页的 Token")
    parser.add_argument("--aeskey", required=True, help="管理后台的 EncodingAESKey（43 位）")
    parser.add_argument("--corpid", default="", help="企业ID；提供时校验 receiveid")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机（nginx 反代）")
    parser.add_argument("--port", type=int, default=8101)
    args = parser.parse_args()
    TOKEN, AES_KEY_B64, CORPID = args.token.strip(), args.aeskey.strip(), args.corpid.strip()
    if len(AES_KEY_B64) != 43:
        raise SystemExit(f"EncodingAESKey 必须 43 位，当前 {len(AES_KEY_B64)} 位")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("监听 %s:%s（Ctrl+C 退出）", args.host, args.port)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log.info("退出")


if __name__ == "__main__":
    main()
