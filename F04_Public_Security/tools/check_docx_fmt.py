# -*- coding: utf-8 -*-
"""核对生成 docx 的样式与 run 级格式。"""
from docx import Document
from docx.oxml.ns import qn

doc = Document(r"D:\a\Public_Security\output\公安视频智能分析系统技术方案及功能评估报告.docx")

print("=== Normal 样式 ===")
st = doc.styles["Normal"]
print("font:", st.font.name, st.font.size, st.font.color.rgb if st.font.color and st.font.color.type else None)

print("\n=== 正文段落 run 检查（找'系统采用边缘侧'段）===")
for p in doc.paragraphs:
    if "系统采用边缘侧全闭环" in p.text:
        print("style:", p.style.name)
        for r in p.runs[:3]:
            rpr = r._element.find(qn("w:rPr"))
            has_color = rpr is not None and rpr.find(qn("w:color")) is not None
            print("  run:", repr(r.text[:20]), "size:", r.font.size, "color set:", has_color,
                  "color:", r.font.color.rgb if r.font.color and r.font.color.type else None)
        break

print("\n=== bullet 段 ===")
for p in doc.paragraphs:
    if p.style.name == "List Bullet" and p.text.strip():
        r = p.runs[0]
        print("  run:", repr(r.text[:20]), "color:", r.font.color.rgb if r.font.color and r.font.color.type else None)
        break

print("\n=== H1 run ===")
for p in doc.paragraphs:
    if p.style.name == "Heading 1" and p.text.strip():
        r = p.runs[0]
        print("  run:", repr(r.text[:20]), "color:", r.font.color.rgb if r.font.color and r.font.color.type else None)
        break
