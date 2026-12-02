import re
import sys

from docx import Document

P = r"C:\Users\LGAMX_12\xwechat_files\wxid_r4vo95rgain122_2cf8\msg\file\2026-11\K3公安场景一期试点开发需求-V2(1).docx"

doc = Document(P)

print("=== TOC / 分页结构 (段 0-8 的 XML 特征) ===")
for i, para in enumerate(doc.paragraphs[:8]):
    xml = para._p.xml
    flags = []
    if "fldChar" in xml or "instrText" in xml:
        flags.append("FIELD")
    if 'w:br w:type="page"' in xml or "pageBreakBefore" in xml:
        flags.append("PAGEBREAK")
    if "sectPr" in xml:
        flags.append("SECTPR")
    m = re.search(r'instrText[^>]*>([^<]+)<', xml)
    instr = m.group(1).strip() if m else ""
    print(f"  {i}: [{para.style.name}] flags={flags} instr={instr!r} text={para.text[:30]!r}")

print()
print("=== Normal/Heading 段落格式(样式级) ===")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
for name in ("Normal", "Heading 1", "Heading 2", "Title", "Subtitle", "K3 Metadata"):
    st = doc.styles[name]
    pf = getattr(st, "paragraph_format", None)
    if pf is None:
        continue
    print(f"  {name}: space_before={pf.space_before} space_after={pf.space_after} "
          f"line={pf.line_spacing} rule={pf.line_spacing_rule} align={pf.alignment}")

print()
print("=== 标题实例 pPr(前2个H1/H2) ===")
n1 = n2 = 0
for para in doc.paragraphs:
    sn = para.style.name
    if sn == "Heading 1" and n1 < 2:
        n1 += 1
    elif sn == "Heading 2" and n2 < 2:
        n2 += 1
    else:
        continue
    ppr = para._p.find(f"{W}pPr")
    print(f"  [{sn}] {para.text[:30]!r}")
    if ppr is not None:
        print("   ", re.sub(r"\s+", " ", ppr.xml)[:400])

print()
print("=== 表格格式 ===")
for i, tbl in enumerate(doc.tables[:2]):
    tblpr = tbl._tbl.find(f"{W}tblPr")
    print(f"table{i}: rows={len(tbl.rows)} cols={len(tbl.columns)}")
    if tblpr is not None:
        print("  tblPr:", re.sub(r"\s+", " ", tblpr.xml)[:600])
    # 首行首格: 底纹 + 段落样式
    c0 = tbl.rows[0].cells[0]
    shd = re.findall(r'w:fill="([0-9A-Fa-f]{6})"', c0._tc.xml)
    print(f"  header cell fill={shd} para_style={[p.style.name for p in c0.paragraphs]}")
    if len(tbl.rows) > 1:
        c1 = tbl.rows[1].cells[0]
        shd1 = re.findall(r'w:fill="([0-9A-Fa-f]{6})"', c1._tc.xml)
        print(f"  body cell fill={shd1} para_style={[p.style.name for p in c1.paragraphs]}")
    # 列宽
    grid = re.findall(r'<w:gridCol w:w="(\d+)"', tbl._tbl.xml)
    print("  gridCols:", grid)

print()
print("=== 页眉页脚 ===")
sec = doc.sections[0]
for label, part in (("header", sec.header), ("footer", sec.footer)):
    for para in part.paragraphs:
        xml = para._p.xml
        has_field = "instrText" in xml
        m = re.search(r'instrText[^>]*>([^<]+)<', xml)
        print(f"  {label}: [{para.style.name}] field={m.group(1).strip() if m else None} text={para.text.strip()[:40]!r}")
print("sections:", len(doc.sections))

print()
print("=== K3 Metadata / Source / Caption 使用实例 ===")
for name in ("K3 Metadata", "K3 Source", "K3 Caption", "K3 Furniture"):
    for para in doc.paragraphs:
        if para.style.name == name and para.text.strip():
            print(f"  [{name}] {para.text.strip()[:60]!r}")
            break
for part_name, part in (("header", sec.header), ("footer", sec.footer)):
    for para in part.paragraphs:
        if para.style.name == "K3 Furniture":
            print(f"  [K3 Furniture in {part_name}] {para.text.strip()[:60]!r}")

print()
print("=== 表格 tblPr / 边框 / 目录段 XML ===")
tbl = doc.tables[0]
xml = tbl._tbl.find(f"{W}tblPr").xml
xml = re.sub(r' xmlns:\w+="[^"]*"', "", xml)
print("tblPr:", xml)
borders = re.findall(
    r'<w:(top|left|bottom|right|insideH|insideV) w:val="(\w+)" w:sz="(\d+)"[^>]*w:color="(\w+)"',
    xml)
print("borders:", borders)
m = re.search(r'<w:tblW w:w="(\d+)" w:type="(\w+)"', xml)
print("tblW:", m.groups() if m else None)
# 单元格边距
mar = re.search(r"<w:tblCellMar>.*?</w:tblCellMar>", xml, re.S)
print("cellMar:", re.sub(r"\s+", " ", mar.group(0)) if mar else None)
x4 = doc.paragraphs[4]._p.xml
x4 = re.sub(r' xmlns:\w+="[^"]*"', "", x4)
print("目录 para:", re.sub(r"\s+", " ", x4)[:500])
x5 = doc.paragraphs[5]._p.xml
x5 = re.sub(r' xmlns:\w+="[^"]*"', "", x5)
print("H1 para:", re.sub(r"\s+", " ", x5)[:500])
# 页脚 XML（页码域 + 分隔符）
fxml = sec.footer.paragraphs[0]._p.xml
fxml = re.sub(r' xmlns:\w+="[^"]*"', "", fxml)
print("footer para:", re.sub(r"\s+", " ", fxml)[:600])

print()
print("=== 封面 Title/Subtitle 对齐 ===")
for i in (0, 1, 2, 3):
    para = doc.paragraphs[i]
    ppr = para._p.find(f"{W}pPr")
    jc = re.search(r'w:jc w:val="(\w+)"', ppr.xml) if ppr is not None else None
    print(" ", i, para.style.name, "jc=", jc.group(1) if jc else None)
for sn in ("Title", "Subtitle", "K3 Metadata"):
    st = doc.styles[sn]
    ppr = st.element.find(f"{W}pPr")
    jc = re.search(r'w:jc w:val="(\w+)"', ppr.xml) if ppr is not None else None
    print(" style", sn, "jc=", jc.group(1) if jc else None)
