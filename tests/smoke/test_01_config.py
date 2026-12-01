"""冒烟 01：配置加载与校验。"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import ConfigError, load_site  # noqa: E402

DEMO = ROOT / "config" / "site.demo.yaml"


def _expect_reject(yaml_text: str, needle: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as f:
        f.write(yaml_text)
        path = f.name
    try:
        load_site(path)
    except ConfigError as e:
        assert needle in str(e), f"期望错误包含 {needle!r}，实际: {e}"
        return
    raise AssertionError(f"非法配置未被拒绝（期望 {needle!r}）")


def main() -> None:
    site = load_site(str(DEMO), apply_overrides=False)
    assert site.site_id == "demo-site-01"
    assert site.config_version == "site.demo-v1"
    assert len(site.cameras) == 4, f"摄像机数 {len(site.cameras)} != 4"
    assert {s.scenario for s in site.scenarios} == {"F01", "F02", "F03", "F04"}
    f01 = next(s for s in site.scenarios if s.scenario == "F01")
    assert f01.camera_id == "cam-square"
    assert f01.zone("人员聚集区") is not None
    assert len(f01.zones_by_kind("polygon")) == 2  # watch + exclude
    assert f01.params["warn_n"] == 6
    assert site.signal["mode"] == "sim"
    assert "jct-demo" in site.signal["junctions"]
    assert site.tokens["duty"] == "demo-duty-token"
    assert site.notify.get("webhook_url", None) == ""

    head = 'site_id: t1\nconfig_version: v1\ncameras:\n  - {camera_id: c1, source: synthetic, scene: f01_gathering}\n'
    # 坐标越界
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F01, camera_id: c1, rule_version: r1, zones: [{zone_id: z, kind: polygon, points: [[0, 0], [1.5, 0], [0, 1]]}]}\n',
        "坐标非法")
    # 多边形点数不足
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F01, camera_id: c1, rule_version: r1, zones: [{zone_id: z, kind: polygon, points: [[0, 0], [1, 1]]}]}\n',
        "点数")
    # 未知场景
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F99, camera_id: c1, rule_version: r1}\n',
        "未知场景")
    # 绑定不存在的摄像机
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F01, camera_id: ghost, rule_version: r1}\n',
        "摄像机不存在")
    # 负门限
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F01, camera_id: c1, rule_version: r1, params: {warn_n: -1}}\n',
        "不能为负")
    # 缺 rule_version
    _expect_reject(
        head + 'scenarios:\n  - {scenario: F01, camera_id: c1}\n',
        "rule_version")


if __name__ == "__main__":
    main()
