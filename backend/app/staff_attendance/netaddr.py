"""Internet addresses for the office WiFi check.
On Jio / Airtel lines every phone has its OWN IPv6 address and changes it for privacy; what the whole office shares is the
first 64 bits (the network the router hands out). So IPv4 = the address or a range (CIDR), IPv6 = the /64 unless a range is
given. IPv4 and IPv6 never match each other."""
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network

# private, loopback, link-local, carrier NAT (100.64/10), multicast ...: nobody's own address on the internet
_NOT_PUBLIC = [ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
    "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3")]
_PUBLIC_V6 = ip_network("2000::/3")


def _address(text: str | None) -> IPv4Address | IPv6Address | None:
    try:
        ip = ip_address((text or "").strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip  # "::ffff:1.2.3.4": an IPv4 visitor seen through an IPv6 socket


def parse(text: str | None) -> IPv4Network | IPv6Network | None:
    """One entry of the owner's list: an address, or a range like "203.0.113.0/24". None = not an address."""
    address, slash, prefix = (text or "").strip().partition("/")
    ip = _address(address)
    if ip is None or (slash and not prefix.isdigit()):
        return None
    try:
        return ip_network(f"{ip}/{prefix or (32 if ip.version == 4 else 64)}", strict=False)
    except ValueError:
        return None


def net_of(ip: str | None) -> str | None:
    """The office-level network of one visitor: "49.207.1.1" or "2401:4900:1c2a:5f00::/64"."""
    net = parse(ip)
    return net and str(net.network_address if net.version == 4 else net)


def matches(entries: list[str] | str | None, ip: str | None) -> bool:
    """Does any saved entry cover this visitor? entries: a list, or the comma-separated text of branches.office_ips."""
    visitor = _address(ip)
    if visitor is None:
        return False
    nets = map(parse, entries if isinstance(entries, list) else (entries or "").split(","))
    return any(net and visitor in net for net in nets)


def is_public(ip: str | None) -> bool:
    visitor = _address(ip)
    if visitor is None:
        return False
    return visitor in _PUBLIC_V6 if visitor.version == 6 else not any(visitor in net for net in _NOT_PUBLIC)
