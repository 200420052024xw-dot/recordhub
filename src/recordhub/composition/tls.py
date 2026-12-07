"""出站 HTTPS 需要的 CA 证书包。

宝塔编译的 Python 常不带系统 CA 库，调企微/DeepSeek 接口会报
CERTIFICATE_VERIFY_FAILED。环境变量没配时退回 certifi 自带的证书包，
免得每台机器都要人手动加一行 SSL_CERT_FILE。
"""

from __future__ import annotations

import os


def ensure_ca_bundle() -> str | None:
    """确保 SSL_CERT_FILE 指向一份可用的 CA 证书包；返回实际使用的路径。"""
    existing = (os.environ.get("SSL_CERT_FILE") or "").strip()
    if existing:
        return existing
    try:
        import certifi
    except ImportError:
        return None
    path = certifi.where()
    if not os.path.exists(path):
        return None
    os.environ["SSL_CERT_FILE"] = path
    return path
