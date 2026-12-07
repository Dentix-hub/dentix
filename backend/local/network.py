"""Clinic LAN IPv4 discovery, offline QR generation, and IP change tracking."""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any

import psutil

from backend.local.qr import make_qr_svg_data_uri
from backend.local.state import get_local_setting_sync, set_local_setting_sync

_VIRTUAL_IFACE_HINTS = (
    "docker",
    "br-",
    "veth",
    "virbr",
    "vmnet",
    "vmware",
    "vbox",
    "virtualbox",
    "vethernet",
    "wsl",
    "hyper-v",
    "tailscale",
    "zerotier",
    "wireguard",
    "openvpn",
    "tap-windows",
    "bluetooth",
    "loopback",
)


def _is_virtual_interface(iface_name: str) -> bool:
    lowered = (iface_name or "").lower()
    return any(hint in lowered for hint in _VIRTUAL_IFACE_HINTS)


def discover_lan_ipv4(interfaces: dict[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Return usable IPv4 LAN addresses sorted cleanly (RFC1918 physical interfaces first)."""
    if_map = interfaces if interfaces is not None else psutil.net_if_addrs()
    found: list[dict[str, Any]] = []
    seen_ips: set[str] = set()

    for iface_name, addrs in if_map.items():
        for entry in addrs:
            family = getattr(entry, "family", None)
            is_ipv4 = family == socket.AF_INET or getattr(family, "name", "") == "AF_INET"
            if not is_ipv4:
                continue

            raw_addr = str(getattr(entry, "address", "") or "").split("/", 1)[0].strip()
            if not raw_addr:
                continue
            try:
                ip_obj = ipaddress.IPv4Address(raw_addr)
            except ipaddress.AddressValueError:
                continue

            if (
                ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_unspecified
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                continue

            ip_str = str(ip_obj)
            if ip_str in seen_ips:
                continue
            seen_ips.add(ip_str)
            found.append(
                {
                    "ip": ip_str,
                    "interface": iface_name,
                    "is_private": bool(ip_obj.is_private),
                    "is_virtual": _is_virtual_interface(iface_name),
                }
            )

    found.sort(
        key=lambda item: (
            0 if not item["is_virtual"] else 1,
            0 if item["is_private"] else 1,
            0 if item["ip"].startswith("192.168.") else 1,
            item["interface"].lower(),
            item["ip"],
        )
    )
    return found


def get_connect_devices_info(
    *,
    interfaces: dict[str, list[Any]] | None = None,
    port: int | None = None,
    hostname: str | None = None,
) -> dict[str, Any]:
    """Return live clinic HTTP URLs, offline SVG QRs, hostname, port, and IP-change state."""
    listen_port = port if port is not None else int(os.getenv("LOCAL_PORT", "8080"))
    pc_hostname = (hostname or socket.gethostname()).strip()
    lan_items = discover_lan_ipv4(interfaces=interfaces)

    urls = []
    for item in lan_items:
        url = f"http://{item['ip']}:{listen_port}"
        urls.append(
            {
                "ip": item["ip"],
                "interface": item["interface"],
                "is_private": item["is_private"],
                "url": url,
                "qr_svg": make_qr_svg_data_uri(url),
            }
        )

    primary_ip = urls[0]["ip"] if urls else None
    primary_url = urls[0]["url"] if urls else None
    hostname_url = f"http://{pc_hostname}:{listen_port}" if pc_hostname else None
    active_ips = {u["ip"] for u in urls}

    stored_ip = (get_local_setting_sync("local.last_lan_ip") or "").strip() or None
    ip_changed = False
    previous_ip = None

    if primary_ip:
        if stored_ip is None:
            try:
                set_local_setting_sync(
                    "local.last_lan_ip",
                    primary_ip,
                    "Primary clinic LAN IPv4 address",
                )
            except Exception:
                pass
        elif stored_ip not in active_ips:
            ip_changed = True
            previous_ip = stored_ip

    return {
        "hostname": pc_hostname,
        "port": listen_port,
        "primary_ip": primary_ip,
        "primary_url": primary_url,
        "hostname_url": hostname_url,
        "urls": urls,
        "ip_changed": ip_changed,
        "previous_ip": previous_ip,
        "current_ip": primary_ip,
    }


def acknowledge_lan_ip_change(
    new_ip: str | None = None,
    *,
    interfaces: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    """Update `local.last_lan_ip` to the current primary LAN IP and return refreshed status."""
    info = get_connect_devices_info(interfaces=interfaces)
    chosen = (new_ip or info.get("primary_ip") or "").strip()
    if chosen:
        set_local_setting_sync(
            "local.last_lan_ip",
            chosen,
            "Primary clinic LAN IPv4 address",
        )
    return get_connect_devices_info(interfaces=interfaces)
