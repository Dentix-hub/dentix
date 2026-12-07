"""L5 tests: clinic LAN IPv4 discovery, filtering, offline QR, IP change alerts, and SaaS 404."""

from __future__ import annotations

from types import SimpleNamespace
import socket

from fastapi.testclient import TestClient

import backend.main as main_module
from backend.local import network as net_mod
from backend.local.network import (
    acknowledge_lan_ip_change,
    discover_lan_ipv4,
    get_connect_devices_info,
)


def _addr(ip: str, family=socket.AF_INET):
    return SimpleNamespace(family=family, address=ip)


def test_discover_lan_ipv4_filters_and_prioritizes():
    fake_ifaces = {
        "lo": [_addr("127.0.0.1"), _addr("::1", family=socket.AF_INET6)],
        "apipa": [_addr("169.254.10.20")],
        "zero": [_addr("0.0.0.0")],
        "mcast": [_addr("224.0.0.1")],
        "vEthernet (WSL)": [_addr("172.25.16.1")],
        "VirtualBox Host-Only Network": [_addr("192.168.56.1")],
        "Ethernet": [_addr("192.168.1.50")],
        "eth1": [_addr("10.0.0.12")],
    }
    found = discover_lan_ipv4(interfaces=fake_ifaces)
    ips = [item["ip"] for item in found]
    assert "127.0.0.1" not in ips
    assert "169.254.10.20" not in ips
    assert "0.0.0.0" not in ips
    assert "224.0.0.1" not in ips
    assert "::1" not in ips
    # Non-virtual private interfaces come before virtual adapters (WSL / VirtualBox)
    assert ips[0] == "192.168.1.50"
    assert set(ips) == {"192.168.1.50", "10.0.0.12", "172.25.16.1", "192.168.56.1"}


def test_ip_change_detection_and_acknowledge(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(
        net_mod,
        "get_local_setting_sync",
        lambda k, default=None: store.get(k, default),
    )
    monkeypatch.setattr(
        net_mod,
        "set_local_setting_sync",
        lambda k, v, description=None: store.__setitem__(k, str(v)),
    )
    monkeypatch.setenv("LOCAL_PORT", "8080")

    ifaces_v1 = {"Ethernet": [_addr("192.168.1.50")]}
    info1 = get_connect_devices_info(interfaces=ifaces_v1, hostname="CLINIC-PC")
    assert info1["primary_url"] == "http://192.168.1.50:8080"
    assert info1["hostname"] == "CLINIC-PC"
    assert info1["port"] == 8080
    assert info1["ip_changed"] is False
    assert store["local.last_lan_ip"] == "192.168.1.50"
    assert info1["urls"][0]["qr_svg"].startswith("data:image/svg+xml;base64,")

    # DHCP changes IP to 192.168.1.77
    ifaces_v2 = {"Ethernet": [_addr("192.168.1.77")]}
    info2 = get_connect_devices_info(interfaces=ifaces_v2, hostname="CLINIC-PC")
    assert info2["ip_changed"] is True
    assert info2["previous_ip"] == "192.168.1.50"
    assert info2["current_ip"] == "192.168.1.77"

    # Admin acknowledges new IP
    info3 = acknowledge_lan_ip_change(interfaces=ifaces_v2)
    assert info3["ip_changed"] is False
    assert info3["primary_ip"] == "192.168.1.77"
    assert store["local.last_lan_ip"] == "192.168.1.77"


def test_network_routes_absent_in_saas_mode(monkeypatch):
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    with TestClient(main_module.app) as client:
        res = client.get("/api/v1/local/network/devices")
        assert res.status_code == 404
