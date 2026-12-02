# -*- coding: utf-8 -*-
import fitz

doc = fitz.open(r"D:\a\Public_Security\output\qa\_render_tmp.pdf")


def dump(pno, pred, label, limit=12):
    print(f"--- {label} (p{pno + 1}) ---")
    n = 0
    for b in doc[pno].get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for line in b["lines"]:
            for sp in line["spans"]:
                t = sp["text"].strip()
                if t and pred(sp, t):
                    print("  size=%.1f color=%#08x %r" % (sp["size"], sp["color"], t[:30]))
                    n += 1
                    if n >= limit:
                        return


# H1/H2/正文（p4 = 第2章起始页）
dump(3, lambda s, t: s["size"] > 14, "H1")
dump(3, lambda s, t: 11.5 < s["size"] <= 13, "H2")
dump(3, lambda s, t: 10 <= s["size"] <= 11, "正文", limit=4)
# 表头白字（p3 = 1.2 范围表）
dump(2, lambda s, t: s["color"] == 0xFFFFFF, "表头白字")
# 目录页（p2）
dump(1, lambda s, t: True, "目录", limit=6)
doc.close()
