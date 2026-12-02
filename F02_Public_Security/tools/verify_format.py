# -*- coding: utf-8 -*-
"""版式核验：对照参考文档（K3 格式）检查渲染后 PDF 的字体/颜色/表格/页脚。"""
import fitz

PDF = r"D:\a\Public_Security\output\qa\_render_tmp.pdf"

BRAND = 0x223B52
INK = 0x20262D
MUTED = 0x53606B


def spans(page):
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for line in b["lines"]:
            for sp in line["spans"]:
                out.append(sp)
    return out


def main() -> None:
    doc = fitz.open(PDF)
    print("pages:", doc.page_count)
    issues = []

    # 1) 字体：应嵌入微软雅黑
    fonts = set()
    for pno in range(doc.page_count):
        for f in doc[pno].get_fonts():
            fonts.add(f[3])
    print("fonts:", sorted(fonts))
    if not any("YaHei" in f or "yahei" in f.lower() or "msyh" in f.lower() for f in fonts):
        issues.append("未检测到微软雅黑字体嵌入")

    # 2) 封面（p1）：Title 26pt 黑色居中
    s1 = spans(doc[0])
    big = [s for s in s1 if s["size"] > 20]
    print("cover big spans:", [(round(s["size"], 1), hex(s["color"]), s["text"][:20]) for s in big])
    if not big or any(s["color"] != 0 for s in big):
        issues.append("封面 Title 字号/颜色异常")

    # 3) 各章 H1：16pt #223B52；统计 page_break_before 生效（每章独立页）
    h1_pages = {}
    for pno in range(doc.page_count):
        for s in spans(doc[pno]):
            t = s["text"].strip()
            if s["size"] > 14.5 and t and t[0] in "1234567" and " " in t:
                h1_pages.setdefault(t[:12], (pno + 1, round(s["size"], 1), hex(s["color"])))
    print("H1 spans:", h1_pages)
    for t, (pg, sz, col) in h1_pages.items():
        if abs(sz - 16) > 0.6 or col != hex(BRAND):
            issues.append(f"H1 {t!r} 样式异常 size={sz} color={col}")

    # 4) 表格：表头应有 #223B52 填充矩形 + 白色 9.5pt 文字
    for pno in range(doc.page_count):
        page = doc[pno]
        fills = [d for d in page.get_drawings()
                 if d.get("fill") and abs(d["fill"][0] - 0x22 / 255) < 0.02
                 and abs(d["fill"][1] - 0x3B / 255) < 0.02]
        white = [s for s in spans(page) if s["color"] == 0xFFFFFF and s["size"] < 11]
        if fills or white:
            print(f"p{pno + 1}: 表头填充块={len(fills)} 白字span={len(white)}")
    if not any(
        [d for d in doc[p].get_drawings() if d.get("fill")
         and abs(d["fill"][0] - 0x22 / 255) < 0.02] for p in range(doc.page_count)
    ):
        issues.append("未检测到表头 #223B52 底纹")

    # 5) 页脚：每页右下 "V1.0 / N" 8.5pt
    miss_footer = []
    for pno in range(doc.page_count):
        ss = [s for s in spans(doc[pno]) if "V1.0" in s["text"]]
        if not ss:
            miss_footer.append(pno + 1)
        elif abs(ss[0]["size"] - 8.5) > 0.6:
            issues.append(f"p{pno + 1} 页脚字号 {ss[0]['size']}")
    if miss_footer:
        issues.append(f"缺页脚页: {miss_footer}")
    print("页脚检查: 缺失页 =", miss_footer or "无")

    # 6) 页边距溢出：文本不应超出左右 2cm（≈56.7pt）
    for pno in range(doc.page_count):
        w = doc[pno].rect.width
        for s in spans(doc[pno]):
            x0, y0, x1, y1 = s["bbox"]
            if x1 > w - 50 or x0 < 50:
                issues.append(f"p{pno + 1} 文本近边距: {s['text'][:16]!r} bbox={s['bbox']}")
                break

    print("\n=== 问题 ===" if issues else "\n=== 全部通过 ===")
    for i in issues:
        print(" -", i)
    doc.close()


if __name__ == "__main__":
    main()
