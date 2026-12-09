#!/usr/bin/env python3
"""Apply the K3_CONFIG_UI_ENABLED gate across the shipped WebUI/API copies."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PAGES = (
    "src/k3edge/api/web/index.html",
    "F01_Public_Security/src/k3edge/api/web/index.html",
    "F02_Public_Security/src/k3edge/api/web/index.html",
    "F03_Public_Security/src/k3edge/api/web/index.html",
    "F04_Public_Security/src/k3edge/api/web/index.html",
)
SERVERS = (
    "src/k3edge/api/server.py",
    "F01_Public_Security/src/k3edge/api/server.py",
    "F02_Public_Security/src/k3edge/api/server.py",
    "F03_Public_Security/src/k3edge/api/server.py",
    "F04_Public_Security/src/k3edge/api/server.py",
)


def patch_page(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    marker = '<button id="config-toggle" class="h2-btn" type="button">系统配置</button>'
    if marker in text:
        text = text.replace(marker, marker.rstrip(">") + " hidden>", 1)

    old = """  function toggleConfigPanel() {
    configPanel.hidden = !configPanel.hidden;
    configToggle.classList.toggle("active", !configPanel.hidden);
    if (!configPanel.hidden) {
      configPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  configToggle.addEventListener("click", toggleConfigPanel);
"""
    new = """  var configUiEnabled = new URLSearchParams(location.search).get("config") === "1";
  if (!configUiEnabled) {
    configToggle.hidden = true;
    configPanel.hidden = true;
  }

  function toggleConfigPanel() {
    if (!configUiEnabled) return;
    configPanel.hidden = !configPanel.hidden;
    configToggle.classList.toggle("active", !configPanel.hidden);
    if (!configPanel.hidden) {
      configPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  configToggle.addEventListener("click", toggleConfigPanel);
"""
    if old in text:
        text = text.replace(old, new, 1)

    text = text.replace(
        'if (new URLSearchParams(location.search).get("panel") === "config") {',
        'if (configUiEnabled && new URLSearchParams(location.search).get("panel") === "config") {',
        1,
    )
    path.write_text(text, encoding="utf-8")


def patch_server(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    helper = '''_UI_PATH = Path(__file__).resolve().parent / "web" / "index.html"
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _config_ui_enabled() -> bool:
    return os.environ.get(
        "K3_CONFIG_UI_ENABLED", "1").lower() in ("1", "true", "yes", "on")


def _config_ui_disabled(handler) -> bool:
    if _config_ui_enabled():
        return False
    handler._err("E_NOT_FOUND", "route_not_found", 404)
    return True

'''
    old_header = '''_UI_PATH = Path(__file__).resolve().parent / "web" / "index.html"
MAX_IMAGE_BYTES = 20 * 1024 * 1024


'''
    if old_header in text and "_config_ui_enabled" not in text:
        text = text.replace(old_header, helper, 1)

    guards = (
        ('        if path == "/api/config":\n'
         '            if self._require_any_role()',
         '        if path == "/api/config":\n'
         '            if _config_ui_disabled(self):\n'
         '                return\n'
         '            if self._require_any_role()'),
        ('        if path == "/api/config/draft":\n'
         '            self._config_get_draft()',
         '        if path == "/api/config/draft":\n'
         '            if _config_ui_disabled(self):\n'
         '                return\n'
         '            self._config_get_draft()'),
        ('        if path == "/api/config/versions":\n'
         '            self._config_get_versions()',
         '        if path == "/api/config/versions":\n'
         '            if _config_ui_disabled(self):\n'
         '                return\n'
         '            self._config_get_versions()'),
        ('    def _config_get_draft(self) -> None:\n'
         '        if self._require_any_role()',
         '    def _config_get_draft(self) -> None:\n'
         '        if _config_ui_disabled(self):\n'
         '            return\n'
         '        if self._require_any_role()'),
        ('    def _config_get_versions(self) -> None:\n'
         '        if self._require_any_role()',
         '    def _config_get_versions(self) -> None:\n'
         '        if _config_ui_disabled(self):\n'
         '            return\n'
         '        if self._require_any_role()'),
        ('    def _config_put_draft(self) -> None:\n'
         '        role =',
         '    def _config_put_draft(self) -> None:\n'
         '        if _config_ui_disabled(self):\n'
         '            return\n'
         '        role ='),
        ('    def _config_action(self, action: str) -> None:\n'
         '        role =',
         '    def _config_action(self, action: str) -> None:\n'
         '        if _config_ui_disabled(self):\n'
         '            return\n'
         '        role ='),
        ('        if path == "/api/config/draft":\n'
         '            self._config_put_draft()',
         '        if path == "/api/config/draft":\n'
         '            if _config_ui_disabled(self):\n'
         '                return\n'
         '            self._config_put_draft()'),
        ('        if path in ("/api/config/publish", "/api/config/rollback"):\n'
         '            self._config_action(',
         '        if path in ("/api/config/publish", "/api/config/rollback"):\n'
         '            if _config_ui_disabled(self):\n'
         '                return\n'
         '            self._config_action('),
    )
    for old, new in guards:
        if old in text and new not in text:
            text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")


def main() -> None:
    for rel in PAGES:
        patch_page(ROOT / rel)
    for rel in SERVERS:
        patch_server(ROOT / rel)
    print("config ui gate patched")


if __name__ == "__main__":
    main()
