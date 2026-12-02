#!/usr/bin/env python3
"""冒烟测试运行器：顺序执行 tests/smoke/test_*.py，全绿退出码 0。

用法:
    python3 scripts/run_smoke.py            # 全部
    python3 scripts/run_smoke.py f01        # 按文件名关键字过滤
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(errors="replace")  # Windows GBK 控制台容错

ROOT = Path(__file__).resolve().parents[1]
SMOKE_DIR = ROOT / "tests" / "smoke"


def main() -> int:
    keyword = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    tests = sorted(p for p in SMOKE_DIR.glob("test_*.py")
                   if keyword in p.name.lower())
    if not tests:
        print(f"没有匹配的冒烟用例（关键字 {keyword!r}）")
        return 1
    results = []
    t_all = time.monotonic()
    for path in tests:
        t0 = time.monotonic()
        env = dict(**__import__("os").environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [sys.executable, str(path)], cwd=str(ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env)
        dt = time.monotonic() - t0
        ok = proc.returncode == 0
        results.append((path.name, ok, dt))
        print(f"{'PASS' if ok else 'FAIL'}  {path.name}  ({dt:.1f}s)")
        if not ok:
            out = (proc.stdout + proc.stderr).strip()
            if out:
                print("  ---- 输出 ----")
                for line in out.splitlines()[-30:]:
                    print(f"  {line}")
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n冒烟汇总: {passed}/{len(results)} 通过，"
          f"总耗时 {time.monotonic() - t_all:.1f}s")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
