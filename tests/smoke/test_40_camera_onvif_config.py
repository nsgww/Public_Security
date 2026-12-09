#!/usr/bin/env python3
"""Smoke checks for camera dual streams, credentials, registry and ONVIF."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security", "F03_Public_Security")


def child(project: str) -> None:
    sys.path.insert(0, str(ROOT / project / "src"))
    from k3edge.config.cameras import CameraRegistry
    import k3edge.config.credentials as credentials_module
    from k3edge.config.credentials import (
        CredentialStore, credential_store_path, redact_uri, resolve_uri)
    from k3edge.config.loader import load_site
    from k3edge.config.sources import normalize_source, save_source_override
    from k3edge.ingestion.rtsp import RtspSource
    from k3edge.onvif.client import (
        OnvifClient, parse_device_information, parse_media_xaddr, parse_profiles,
        parse_stream_uri)
    from k3edge.onvif.discovery import build_probe, parse_probe_matches

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old = root / "old.yaml"
        old.write_text(
            "site_id: test\nconfig_version: v1\ncameras:\n"
            "  - camera_id: c1\n    source: rtsp\n"
            "    uri: rtsp://host/legacy\n    width: 640\n"
            "    height: 360\n    fps: 10\nscenarios: []\n",
            encoding="utf-8")
        camera = load_site(str(old), apply_overrides=False).cameras[0]
        assert camera.uri == "rtsp://host/legacy" and camera.width == 640

        legacy_yaml = root / "legacy.yaml"
        legacy_yaml.write_text(
            "site_id: test\ncameras:\n  - camera_id: legacy-yaml\n"
            "    source: rtsp\n"
            "    uri: rtsp://old-user:old-pass@host/live\n"
            "    width: 640\n    height: 360\n    fps: 10\n"
            "scenarios: []\n", encoding="utf-8")
        migrated_yaml = load_site(
            str(legacy_yaml), apply_overrides=False).cameras[0]
        yaml_store = CredentialStore(credential_store_path(legacy_yaml))
        assert migrated_yaml.uri == "rtsp://host/live"
        assert migrated_yaml.credential_ref.startswith("camera-")
        assert resolve_uri(
            migrated_yaml.uri, migrated_yaml.credential_ref,
            yaml_store) == "rtsp://old-user:old-pass@host/live"
        assert RtspSource(
            migrated_yaml.camera_id, migrated_yaml.uri
        ).uri == "rtsp://old-user:old-pass@host/live"
        assert "old-pass" not in json.dumps(
            migrated_yaml.__dict__, ensure_ascii=False)

        legacy_override = root / "legacy-override.yaml"
        legacy_override.write_text(
            "site_id: test\ncameras:\n  - camera_id: legacy-override\n"
            "    source: rtsp\n    uri: rtsp://host/default\n"
            "    width: 640\n    height: 360\n    fps: 10\n"
            "scenarios: []\n", encoding="utf-8")
        legacy_override.with_suffix(".sources.json").write_text(json.dumps({
            "site_id": "test",
            "sources": {"legacy-override": {
                "source": "rtsp",
                "uri": "rtsp://override-user:override-pass@host/override",
                "width": 640, "height": 360, "fps": 10,
            }},
        }), encoding="utf-8")
        migrated_override = load_site(str(legacy_override)).cameras[0]
        override_store = CredentialStore(
            credential_store_path(legacy_override))
        assert migrated_override.uri == "rtsp://host/override"
        assert resolve_uri(
            migrated_override.uri, migrated_override.credential_ref,
            override_store
        ) == "rtsp://override-user:override-pass@host/override"
        assert RtspSource(
            migrated_override.camera_id, migrated_override.uri
        ).uri == "rtsp://override-user:override-pass@host/override"
        migrated_sidecar = legacy_override.with_suffix(
            ".sources.json").read_text(encoding="utf-8")
        assert "override-pass" not in migrated_sidecar
        assert "override-user@" not in migrated_sidecar
        credentials_module._RUNTIME_CREDENTIALS.clear()
        reloaded_override = load_site(str(legacy_override)).cameras[0]
        assert RtspSource(
            reloaded_override.camera_id, reloaded_override.uri
        ).uri == "rtsp://override-user:override-pass@host/override"
        override_store.set(
            reloaded_override.credential_ref, "updated-user", "updated-pass")
        credentials_module._RUNTIME_CREDENTIALS.clear()
        reloaded_override = load_site(str(legacy_override)).cameras[0]
        assert RtspSource(
            reloaded_override.camera_id, reloaded_override.uri
        ).uri == "rtsp://updated-user:updated-pass@host/override"

        dual = normalize_source({
            "source": "rtsp", "device_id": "dev-1",
            "credential_ref": "cred-1",
            "inference_stream": {
                "uri": "rtsp://admin:secret@host/sub",
                "width": 640, "height": 360, "fps": 10},
            "record_stream": {
                "uri": "rtsp://admin:secret@host/main",
                "width": 1920, "height": 1080, "fps": 20},
        })
        assert dual["uri"] == "rtsp://host/sub"
        assert dual["record_stream"]["uri"] == "rtsp://host/main"
        dual_config = root / "dual.yaml"
        dual_config.write_text(
            "site_id: test\ncameras:\n  - camera_id: c2\n"
            "    source: rtsp\n    device_id: dev-1\n"
            "    credential_ref: cred-1\n"
            "    inference_stream:\n      uri: rtsp://host/sub\n"
            "      width: 640\n      height: 360\n      fps: 10\n"
            "    record_stream:\n      uri: rtsp://host/main\n"
            "      width: 1920\n      height: 1080\n      fps: 20\n"
            "scenarios: []\n", encoding="utf-8")
        loaded_dual = load_site(
            str(dual_config), apply_overrides=False).cameras[0]
        assert loaded_dual.device_id == "dev-1"
        assert loaded_dual.record_stream["width"] == 1920
        save_source_override(str(old), "test", "c1", dual)
        persisted = old.with_suffix(".sources.json").read_text(encoding="utf-8")
        assert "secret" not in persisted and "admin@" not in persisted

        store = CredentialStore(root / "credentials.json")
        store.set("cred-1", "admin", "secret")
        assert store.get("cred-1") == {"username": "admin", "password": "secret"}
        store.set(
            "cred-1", "admin", "", preserve_empty_password=True)
        assert store.get("cred-1") == {
            "username": "admin", "password": "secret"}
        # Windows does not expose POSIX group/other mode bits; chmod(0600)
        # is still executed by the repository for portable owner-only mode.
        if os.name == "posix":
            assert stat.S_IMODE(store.path.stat().st_mode) & 0o077 == 0
        runtime = resolve_uri(dual["uri"], "cred-1", store)
        assert runtime == "rtsp://admin:secret@host/sub"
        assert redact_uri(runtime) == dual["uri"]
        assert store.public("cred-1") == {
            "credential_ref": "cred-1", "configured": True}
        assert store.delete("cred-1") and store.get("cred-1") is None

        registry = CameraRegistry(root / "cameras.json")
        asset = {
            "installation_height": 6.5, "orientation": "north",
            "field_of_view": {"horizontal": 90}, "occlusion": "none",
            "permissions": ["operator"], "night_available": True,
            "vendor": "Acme", "model": "X1", "serial_number": "SN1",
            "maintenance": {"owner": "ops"},
        }
        registry.set("c1", asset)
        assert registry.get("c1") == asset
        try:
            registry.set("bad", {"installation_height": -1})
            raise AssertionError("invalid asset accepted")
        except ValueError:
            pass

        device_xml = b"""<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
          <s:Body><GetDeviceInformationResponse><Manufacturer>Acme</Manufacturer>
          <Model>X1</Model><SerialNumber>SN1</SerialNumber>
          </GetDeviceInformationResponse></s:Body></s:Envelope>"""
        assert parse_device_information(device_xml)["SerialNumber"] == "SN1"
        profiles_xml = b"""<Envelope><Body><Profiles token="p1">
          <Name>Main</Name></Profiles></Body></Envelope>"""
        assert parse_profiles(profiles_xml) == [{"token": "p1", "Name": "Main"}]
        assert parse_stream_uri(
            b"<Envelope><Body><MediaUri><Uri>rtsp://host/main</Uri>"
            b"</MediaUri></Body></Envelope>") == "rtsp://host/main"
        capabilities_xml = (
            b"<Envelope><Body><Capabilities><Media>"
            b"<XAddr>http://10.0.0.8/onvif/custom_media</XAddr>"
            b"</Media></Capabilities></Body></Envelope>")
        assert parse_media_xaddr(
            capabilities_xml) == "http://10.0.0.8/onvif/custom_media"
        probe = build_probe("urn:uuid:test")
        assert b"NetworkVideoTransmitter" in probe
        match = parse_probe_matches(
            b'<Envelope xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
            b"<ProbeMatch><XAddrs>http://10.0.0.1/onvif/device_service</XAddrs>"
            b"</ProbeMatch></Envelope>")
        assert match[0]["xaddrs"][0].startswith("http://10.0.0.1")

        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return self.payload

        calls = []
        replies = [
            capabilities_xml,
            profiles_xml,
            b"<Envelope><Body><MediaUri><Uri>rtsp://host/main</Uri>"
            b"</MediaUri></Body></Envelope>",
        ]

        def fake_opener(request, timeout):
            calls.append((request.full_url, request.data, timeout))
            return FakeResponse(replies.pop(0))

        routed_client = OnvifClient(
            "http://10.0.0.8/onvif/device_service", opener=fake_opener)
        assert routed_client.get_profiles() == [{"token": "p1", "Name": "Main"}]
        assert routed_client.get_stream_uri("p1") == "rtsp://host/main"
        assert calls[0][0].endswith("/device_service")
        assert b"GetCapabilities" in calls[0][1] and b"Media" in calls[0][1]
        assert calls[1][0] == "http://10.0.0.8/onvif/custom_media"
        assert calls[2][0] == "http://10.0.0.8/onvif/custom_media"

        client = OnvifClient("http://host/onvif/device_service",
                             "admin", "do-not-leak")
        request = client._envelope(
            __import__("xml.etree.ElementTree", fromlist=["Element"]).Element(
                "{http://www.onvif.org/ver10/device/wsdl}GetDeviceInformation"))
        assert b"PasswordDigest" in request
        assert b"do-not-leak" not in request
        client._opener = lambda *_args, **_kwargs: (
            _ for _ in ()).throw(RuntimeError("do-not-leak"))
        try:
            client.get_device_information()
            raise AssertionError("request error expected")
        except Exception as exc:
            assert "do-not-leak" not in str(exc)


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
        return
    for project in PROJECTS:
        subprocess.run(
            [sys.executable, __file__, "--child", project],
            cwd=ROOT, check=True, timeout=30)
    print("PASS: camera config/credentials/registry/ONVIF in F01-F03")


if __name__ == "__main__":
    main()
