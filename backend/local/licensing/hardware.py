"""Hardware fingerprinting for DENTIX Local Edition (Windows 2-of-3 matching).

Uses ONLY:
1. Windows Registry HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid
2. SMBIOS UUID via PowerShell Get-CimInstance Win32_ComputerSystemProduct
3. System disk serial via PowerShell Get-CimInstance Win32_DiskDrive

Never uses wmic, never uses MAC addresses.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import platform
import subprocess
import threading
from typing import Protocol


_SENTINEL_VALUES = {
    "",
    "none",
    "null",
    "to be filled by o.e.m.",
    "default string",
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
}


@dataclass(frozen=True)
class HardwareComponents:
    machine_guid: str
    smbios_uuid: str
    disk_serial: str


class HardwareFingerprintProvider(Protocol):
    def collect(self) -> HardwareComponents: ...


_WINDOWS_HW_CACHE_LOCK = threading.Lock()
_WINDOWS_HW_CACHE: HardwareComponents | None = None


def clear_hardware_fingerprint_cache() -> None:
    """Clear the process-level cached Windows hardware fingerprint."""
    global _WINDOWS_HW_CACHE
    with _WINDOWS_HW_CACHE_LOCK:
        _WINDOWS_HW_CACHE = None


def _clean_hw_value(val: str | None, fallback: str) -> str:
    cleaned = (val or "").strip()
    if cleaned.lower() in _SENTINEL_VALUES:
        return fallback
    return cleaned


class WindowsHardwareFingerprintProvider:
    """Collects MachineGuid + SMBIOS UUID + system disk serial on Windows."""

    def _read_machine_guid(self) -> str:
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                value, _ = winreg.QueryValueEx(key, "MachineGuid")
                return _clean_hw_value(str(value), "MISSING-GUID")
        except Exception:
            return "MISSING-GUID"

    def _run_powershell(self, script: str) -> str:
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
        except Exception:
            pass
        return ""

    def _read_smbios_uuid(self) -> str:
        out = self._run_powershell(
            "(Get-CimInstance -ClassName Win32_ComputerSystemProduct).UUID"
        )
        return _clean_hw_value(out, "MISSING-SMBIOS")

    def _read_system_disk_serial(self) -> str:
        out = self._run_powershell(
            "$sys = (Get-CimInstance -ClassName Win32_OperatingSystem).SystemDrive; "
            "$part = Get-CimInstance -ClassName Win32_LogicalDiskToPartition | "
            "Where-Object { $_.Dependent.DeviceID -eq $sys } | Select-Object -First 1; "
            "if ($part) { "
            "  $diskIdx = ($part.Antecedent.DeviceID -split ',')[0] -replace '[^0-9]',''; "
            "  (Get-CimInstance -ClassName Win32_DiskDrive | Where-Object { $_.Index -eq [int]$diskIdx } | Select-Object -First 1).SerialNumber "
            "} else { "
            "  (Get-CimInstance -ClassName Win32_DiskDrive | Sort-Object Index | Select-Object -First 1).SerialNumber "
            "}"
        )
        return _clean_hw_value(out, "MISSING-DISK")

    def collect(self, *, use_cache: bool = True) -> HardwareComponents:
        if platform.system() != "Windows":
            raise RuntimeError("WindowsHardwareFingerprintProvider requires Windows")
        global _WINDOWS_HW_CACHE
        if use_cache:
            with _WINDOWS_HW_CACHE_LOCK:
                if _WINDOWS_HW_CACHE is not None:
                    return _WINDOWS_HW_CACHE
        collected = HardwareComponents(
            machine_guid=self._read_machine_guid(),
            smbios_uuid=self._read_smbios_uuid(),
            disk_serial=self._read_system_disk_serial(),
        )
        if use_cache:
            with _WINDOWS_HW_CACHE_LOCK:
                _WINDOWS_HW_CACHE = collected
        return collected


class FakeHardwareFingerprintProvider:
    """Deterministic fingerprint provider for Linux tests and non-Windows dev."""

    def __init__(
        self,
        machine_guid: str = "dev-machine-guid-001",
        smbios_uuid: str = "11111111-2222-3333-4444-555555555555",
        disk_serial: str = "DEV-DISK-SERIAL-001",
    ) -> None:
        self._components = HardwareComponents(
            machine_guid=machine_guid,
            smbios_uuid=smbios_uuid,
            disk_serial=disk_serial,
        )

    def collect(self) -> HardwareComponents:
        return self._components


def get_default_fingerprint_provider() -> HardwareFingerprintProvider:
    if platform.system() == "Windows":
        return WindowsHardwareFingerprintProvider()
    return FakeHardwareFingerprintProvider()


def compute_hw_hashes(
    components: HardwareComponents,
    installation_id: str,
) -> list[str]:
    """Return 3 salted truncated (12-hex-char / 6-byte) SHA-256 component hashes."""
    salt = installation_id.strip().lower()
    slots = (
        ("guid", components.machine_guid),
        ("smbios", components.smbios_uuid),
        ("disk", components.disk_serial),
    )
    hashes: list[str] = []
    for label, value in slots:
        digest = hashlib.sha256(
            f"dentix-hw-v1:{salt}:{label}:{value.strip().lower()}".encode("utf-8")
        ).hexdigest()[:12]
        hashes.append(digest)
    return hashes


def count_hardware_matches(expected_hw: list[str], actual_hw: list[str]) -> int:
    """Count exact per-slot matches across the 3 hardware slots (0..3)."""
    if len(expected_hw) != 3 or len(actual_hw) != 3:
        return 0
    return sum(1 for a, b in zip(expected_hw, actual_hw) if a.lower() == b.lower())
