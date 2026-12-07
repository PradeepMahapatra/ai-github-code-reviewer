import ipaddress
import subprocess


def ping_host(address: str) -> bool:
    """Ping an IP address once. Raises ValueError if address is not an IP address."""
    ip = ipaddress.ip_address(address)
    completed = subprocess.run(
        ["ping", "-c", "1", str(ip)], capture_output=True, timeout=10, check=False
    )
    return completed.returncode == 0
