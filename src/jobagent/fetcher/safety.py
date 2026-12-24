"""URL and IP safety checks to prevent SSRF and access to private networks."""

import ipaddress
import socket
import urllib.parse


def is_safe_url(url: str) -> tuple[bool, str]:
    """Check whether a URL is safe to fetch.

    Enforces:
    1. Scheme must be http or https
    2. Hostname must be present and not localhost or loopback
    3. Resolved IP address must not be private, loopback, link-local, multicast, or reserved.

    Returns:
        (is_safe, reason)
    """
    if not url:
        return False, "Empty URL"

    try:
        parsed = urllib.parse.urlparse(url)
    except Exception as exc:
        return False, f"Invalid URL parse: {exc}"

    if parsed.scheme.lower() not in ("http", "https"):
        return False, f"Disallowed scheme: {parsed.scheme}"

    hostname = parsed.hostname
    if not hostname:
        return False, "Missing hostname"

    host_lower = hostname.lower()
    if (
        host_lower in ("localhost", "localhost.localdomain")
        or host_lower.endswith(".local")
        or host_lower.endswith(".internal")
    ):
        return False, f"Disallowed local hostname: {hostname}"

    # Try parsing hostname directly as IP address
    try:
        ip_obj = ipaddress.ip_address(host_lower)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False, f"Disallowed IP address: {ip_obj}"
        return True, "Safe IP"
    except ValueError:
        pass

    # Resolve hostname via DNS
    try:
        addr_infos = socket.getaddrinfo(hostname, None)
    except (socket.gaierror, socket.herror) as exc:
        return False, f"DNS resolution failed: {exc}"
    except Exception as exc:
        return False, f"DNS error: {exc}"

    if not addr_infos:
        return False, "No DNS records found"

    for info in addr_infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                return False, f"Resolved to disallowed IP address: {ip_str}"
        except ValueError:
            return False, f"Invalid resolved IP address: {ip_str}"

    return True, "Safe URL"
