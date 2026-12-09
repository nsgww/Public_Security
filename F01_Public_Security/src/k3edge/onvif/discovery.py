"""WS-Discovery UDP Probe for ONVIF network video transmitters."""
from __future__ import annotations

import socket
import time
import uuid
import xml.etree.ElementTree as ET

MULTICAST = ("239.255.255.250", 3702)


def build_probe(message_id: str | None = None) -> bytes:
    mid = message_id or f"urn:uuid:{uuid.uuid4()}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        '<e:Header><w:MessageID>' + mid + '</w:MessageID>'
        '<w:To e:mustUnderstand="true">'
        'urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
        '<w:Action e:mustUnderstand="true">'
        'http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe'
        '</w:Action></e:Header><e:Body><d:Probe>'
        '<d:Types>dn:NetworkVideoTransmitter</d:Types>'
        '</d:Probe></e:Body></e:Envelope>'
    ).encode("utf-8")


def parse_probe_matches(payload: bytes) -> list[dict]:
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return []
    results = []
    for match in root.iter():
        if match.tag.rsplit("}", 1)[-1] != "ProbeMatch":
            continue
        item: dict[str, object] = {"xaddrs": [], "types": [], "scopes": []}
        for node in match.iter():
            name = node.tag.rsplit("}", 1)[-1]
            text = (node.text or "").strip()
            if name == "Address":
                item["endpoint"] = text
            elif name == "XAddrs":
                item["xaddrs"] = text.split()
            elif name == "Types":
                item["types"] = text.split()
            elif name == "Scopes":
                item["scopes"] = text.split()
        results.append(item)
    return results


def discover(timeout: float = 2.0, interface: str = "0.0.0.0") -> list[dict]:
    """Broadcast one Probe and collect unique ProbeMatch responses."""
    found: dict[str, dict] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        if interface != "0.0.0.0":
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                            socket.inet_aton(interface))
        sock.bind((interface, 0))
        sock.sendto(build_probe(), MULTICAST)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                payload, address = sock.recvfrom(65535)
            except socket.timeout:
                break
            for item in parse_probe_matches(payload):
                item["address"] = address[0]
                key = str(item.get("endpoint") or item.get("xaddrs") or address)
                found[key] = item
    return list(found.values())

