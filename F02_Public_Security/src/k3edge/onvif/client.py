"""Minimal ONVIF SOAP client using only Python's standard library."""
from __future__ import annotations

import base64
import hashlib
import os
from datetime import datetime, timezone
import urllib.request
import xml.etree.ElementTree as ET

SOAP = "http://www.w3.org/2003/05/soap-envelope"
WSSE = ("http://docs.oasis-open.org/wss/2004/01/"
        "oasis-200401-wss-wssecurity-secext-1.0.xsd")
WSU = ("http://docs.oasis-open.org/wss/2004/01/"
       "oasis-200401-wss-wssecurity-utility-1.0.xsd")
TDS = "http://www.onvif.org/ver10/device/wsdl"
TRT = "http://www.onvif.org/ver10/media/wsdl"
TT = "http://www.onvif.org/ver10/schema"


class OnvifError(RuntimeError):
    pass


def build_username_token(username: str, password: str, *,
                         nonce: bytes | None = None,
                         created: str | None = None) -> ET.Element:
    nonce = nonce or os.urandom(16)
    created = created or datetime.now(
        timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    digest = base64.b64encode(hashlib.sha1(
        nonce + created.encode("utf-8") + password.encode("utf-8")
    ).digest()).decode("ascii")
    security = ET.Element(f"{{{WSSE}}}Security",
                          {f"{{{SOAP}}}mustUnderstand": "1"})
    token = ET.SubElement(security, f"{{{WSSE}}}UsernameToken")
    ET.SubElement(token, f"{{{WSSE}}}Username").text = username
    password_node = ET.SubElement(token, f"{{{WSSE}}}Password", {
        "Type": (WSSE.rsplit("/", 1)[0] + "/"
                 "oasis-200401-wss-username-token-profile-1.0#PasswordDigest")
    })
    password_node.text = digest
    nonce_node = ET.SubElement(token, f"{{{WSSE}}}Nonce", {
        "EncodingType": (WSSE.rsplit("/", 1)[0] + "/"
                         "oasis-200401-wss-soap-message-security-1.0#Base64Binary")
    })
    nonce_node.text = base64.b64encode(nonce).decode("ascii")
    ET.SubElement(token, f"{{{WSU}}}Created").text = created
    return security


def _text_map(root: ET.Element, names: tuple[str, ...]) -> dict[str, str]:
    wanted = set(names)
    return {
        node.tag.rsplit("}", 1)[-1]: (node.text or "").strip()
        for node in root.iter() if node.tag.rsplit("}", 1)[-1] in wanted
    }


def parse_device_information(payload: bytes) -> dict[str, str]:
    root = ET.fromstring(payload)
    return _text_map(root, ("Manufacturer", "Model", "FirmwareVersion",
                            "SerialNumber", "HardwareId"))


def parse_profiles(payload: bytes) -> list[dict[str, str]]:
    root = ET.fromstring(payload)
    profiles = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "Profiles":
            continue
        item = {"token": node.attrib.get("token", "")}
        item.update(_text_map(node, ("Name",)))
        profiles.append(item)
    return profiles


def parse_stream_uri(payload: bytes) -> str:
    root = ET.fromstring(payload)
    return _text_map(root, ("Uri",)).get("Uri", "")


def parse_media_xaddr(payload: bytes) -> str:
    root = ET.fromstring(payload)
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "Media":
            continue
        value = _text_map(node, ("XAddr",)).get("XAddr", "")
        if value:
            return value
    return ""


class OnvifClient:
    def __init__(self, device_service: str, username: str = "",
                 password: str = "", timeout: float = 5.0, opener=None):
        self.device_service = device_service
        self.media_service = device_service.replace(
            "/device_service", "/media_service")
        self.username = username
        self._password = password
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._capabilities_loaded = False

    def _envelope(self, action: ET.Element) -> bytes:
        envelope = ET.Element(f"{{{SOAP}}}Envelope")
        header = ET.SubElement(envelope, f"{{{SOAP}}}Header")
        if self.username:
            header.append(build_username_token(self.username, self._password))
        body = ET.SubElement(envelope, f"{{{SOAP}}}Body")
        body.append(action)
        return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)

    def _call(self, endpoint: str, action: ET.Element) -> bytes:
        payload = self._envelope(action)
        request = urllib.request.Request(
            endpoint, data=payload, method="POST",
            headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            with self._opener(request, timeout=self.timeout) as response:
                return response.read()
        except Exception as exc:
            message = str(exc)
            if self._password:
                message = message.replace(self._password, "***")
            raise OnvifError(f"ONVIF 请求失败: {message}") from exc

    def get_device_information(self) -> dict[str, str]:
        action = ET.Element(f"{{{TDS}}}GetDeviceInformation")
        return parse_device_information(self._call(self.device_service, action))

    def get_capabilities(self) -> dict[str, str]:
        action = ET.Element(f"{{{TDS}}}GetCapabilities")
        ET.SubElement(action, f"{{{TDS}}}Category").text = "Media"
        payload = self._call(self.device_service, action)
        media = parse_media_xaddr(payload)
        if media:
            self.media_service = media
        self._capabilities_loaded = True
        return {"media_xaddr": self.media_service}

    def _ensure_media_service(self) -> None:
        if not self._capabilities_loaded:
            self.get_capabilities()

    def get_profiles(self) -> list[dict[str, str]]:
        self._ensure_media_service()
        action = ET.Element(f"{{{TRT}}}GetProfiles")
        return parse_profiles(self._call(self.media_service, action))

    def get_stream_uri(self, profile_token: str) -> str:
        self._ensure_media_service()
        action = ET.Element(f"{{{TRT}}}GetStreamUri")
        setup = ET.SubElement(action, f"{{{TRT}}}StreamSetup")
        ET.SubElement(setup, f"{{{TT}}}Stream").text = "RTP-Unicast"
        transport = ET.SubElement(setup, f"{{{TT}}}Transport")
        ET.SubElement(transport, f"{{{TT}}}Protocol").text = "RTSP"
        ET.SubElement(action, f"{{{TRT}}}ProfileToken").text = profile_token
        return parse_stream_uri(self._call(self.media_service, action))

