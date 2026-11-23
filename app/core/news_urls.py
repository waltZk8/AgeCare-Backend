from ipaddress import ip_address
import re
from urllib.parse import urlsplit, urlunsplit

from pydantic import HttpUrl, TypeAdapter

_url_adapter = TypeAdapter(HttpUrl)


def canonical_source_url(value: str) -> str:
    """Normalize HTTPS host/default port/path and discard fragments, offline.

    Query parameters are preserved: removing/reordering them could merge
    different articles. Direct SQL writers must use this same canonicalizer.
    This does NOT establish DNS reachability, source truth or SSRF safety for
    a future fetcher, which must validate DNS and every redirect separately.
    """
    if any(ord(char) < 33 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError("URL no válida")
    url = _url_adapter.validate_python(value)
    if url.scheme != "https" or url.username is not None or url.password is not None or url.port != 443:
        raise ValueError("Usa HTTPS sin credenciales y con puerto 443")
    host = (url.host or "").strip("[]").rstrip(".").lower()
    try:
        address = ip_address(host)
    except ValueError:
        if ("." not in host or host == "localhost" or
                host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")) or
                not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                        for label in host.split("."))):
            raise ValueError("La URL debe identificar un host público")
    else:
        if address.is_multicast or not address.is_global or (getattr(address, "ipv4_mapped", None) is not None
                                     and (not address.ipv4_mapped.is_global or address.ipv4_mapped.is_multicast)):
            raise ValueError("No se permiten direcciones IP internas o reservadas")
        host = f"[{address.compressed}]" if address.version == 6 else str(address)
    parts = urlsplit(str(url))
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))
