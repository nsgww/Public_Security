# -*- coding: utf-8 -*-
"""生成《公安视频智能分析系统技术方案及功能评估报告》docx。

版式基线：与《K3公安场景一期试点开发需求-V2》一致（K3 系列文档格式）：
- 页面: A4，四边距 2.0cm，页眉/页脚距 1.0cm，内容宽 9630 DXA
- 字体: 全文微软雅黑；正文 10.5pt #20262D，固定行距 17pt，段后 6pt
- 标题: H1 16pt 粗 #223B52（每章另起一页）/ H2 12pt 粗 #223B52 / H3 10.5pt 粗 #4F81BD
- 封面: Title 26pt 粗居中 + Subtitle 15.5pt 居中 + K3 Metadata 元信息
- 表格: 固定布局，表头 #223B52 白字 9.5pt 粗，正文 9.5pt，边框 0.5pt #D9D9D9，
  单元格边距 91/115，表后 K3 Table Spacer
- 页眉: 空；页脚: 右对齐 "V1.0 / 页码"（K3 Furniture 8.5pt）
"""
from __future__ import annotations

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

REPORT_TITLE = "公安视频智能分析系统"
REPORT_SUB = "技术方案及功能评估报告（一期试点）"
REPORT_VER = "V1.0"
CONTENT_DXA = 9630  # A4 21cm - 四边距 2.0cm*2 = 17cm ≈ 9638，取与参考文档一致的 9630

FONT = "微软雅黑"
INK = "20262D"      # 正文色
BRAND = "223B52"    # 标题/表头主色
MUTED = "53606B"    # 元信息色
H3BLUE = "4F81BD"   # H3 强调色
LINE = "D9D9D9"     # 表格边框色


# ---------------- 基础工具 ----------------

def set_run_font(run, ascii_font: str, east_asia: str, size_pt: float,
                 bold: bool = False, color: str = INK):
    run.font.name = ascii_font
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), ascii_font)
    rfonts.set(qn("w:hAnsi"), ascii_font)
    rfonts.set(qn("w:eastAsia"), east_asia)


def style_font(style, ascii_font: str, east_asia: str, size_pt: float,
               bold: bool = False, color: str = "000000"):
    style.font.name = ascii_font
    style.font.size = Pt(size_pt)
    style.font.bold = bold
    style.font.color.rgb = RGBColor.from_string(color)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), ascii_font)
    rfonts.set(qn("w:hAnsi"), ascii_font)
    rfonts.set(qn("w:eastAsia"), east_asia)


def _new_para_style(doc: Document, name: str, base: str = "Normal"):
    try:
        return doc.styles[name]
    except KeyError:
        st = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        st.base_style = doc.styles[base]
        st.quick_style = True
        return st


def _exact_line(pf, pts: float) -> None:
    pf.line_spacing = Pt(pts)
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY


def setup_styles(doc: Document) -> None:
    # 正文：微软雅黑 10.5pt #20262D，固定行距 17pt，段后 6pt
    normal = doc.styles["Normal"]
    style_font(normal, FONT, FONT, 10.5, color=INK)
    pf = normal.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(6)
    _exact_line(pf, 17)

    # 标题：H1 16 / H2 12 / H3 10.5，粗体，品牌色
    for name, size, color, before, after, line in (
            ("Heading 1", 16, BRAND, 18, 10, 29),
            ("Heading 2", 12, BRAND, 12, 6, 19),
            ("Heading 3", 10.5, H3BLUE, 8, 4, 17)):
        st = doc.styles[name]
        style_font(st, FONT, FONT, size, bold=True, color=color)
        stpf = st.paragraph_format
        stpf.space_before = Pt(before)
        stpf.space_after = Pt(after)
        _exact_line(stpf, line)

    # 封面：Title 26 粗 / Subtitle 15.5，居中
    title = doc.styles["Title"]
    style_font(title, FONT, FONT, 26, bold=True, color="000000")
    tpf = title.paragraph_format
    tpf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tpf.space_before = Pt(7)
    tpf.space_after = Pt(9)
    _exact_line(tpf, 39)

    sub = doc.styles["Subtitle"]
    style_font(sub, FONT, FONT, 15.5, color="000000")
    spf = sub.paragraph_format
    spf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    spf.space_before = Pt(0)
    spf.space_after = Pt(14)
    _exact_line(spf, 23)

    # 列表
    lb = doc.styles["List Bullet"]
    style_font(lb, FONT, FONT, 10.5, color=INK)
    lb.paragraph_format.space_after = Pt(3)
    _exact_line(lb.paragraph_format, 17)

    # K3 系列样式（与参考文档同名同参数）
    meta = _new_para_style(doc, "K3 Metadata")
    style_font(meta, FONT, FONT, 9, color=MUTED)
    mpf = meta.paragraph_format
    mpf.space_before = Pt(0)
    mpf.space_after = Pt(6)
    _exact_line(mpf, 14)

    cap = _new_para_style(doc, "K3 Caption")
    style_font(cap, FONT, FONT, 9, color=MUTED)

    th = _new_para_style(doc, "K3 Table Header")
    style_font(th, FONT, FONT, 9.5, bold=True, color="FFFFFF")
    tpf2 = th.paragraph_format
    tpf2.space_before = Pt(0)
    tpf2.space_after = Pt(0)

    tt = _new_para_style(doc, "K3 Table Text")
    style_font(tt, FONT, FONT, 9.5, color=INK)
    ttf = tt.paragraph_format
    ttf.space_before = Pt(0)
    ttf.space_after = Pt(0)

    tsp = _new_para_style(doc, "K3 Table Spacer")
    style_font(tsp, FONT, FONT, 3, color=INK)
    tsp.paragraph_format.space_after = Pt(0)
    _exact_line(tsp.paragraph_format, 3)

    fur = _new_para_style(doc, "K3 Furniture")
    style_font(fur, FONT, FONT, 8.5, color="000000")

    # 目录条目：雅黑小字，避免回落到 Calibri
    for name, sz in (("toc 1", 10.5), ("toc 2", 10)):
        toc = _new_para_style(doc, name)
        style_font(toc, FONT, FONT, sz, color=INK)
        tpf3 = toc.paragraph_format
        tpf3.space_before = Pt(0)
        tpf3.space_after = Pt(2)


def setup_page(doc: Document) -> None:
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.0)
    sec.bottom_margin = Cm(2.0)
    sec.left_margin = Cm(2.0)
    sec.right_margin = Cm(2.0)
    sec.header_distance = Cm(1.0)
    sec.footer_distance = Cm(1.0)


def setup_header_footer(doc: Document) -> None:
    sec = doc.sections[0]
    # 页眉：空（与参考文档一致）
    sec.header.paragraphs[0].text = ""

    # 页脚：右对齐 "V1.0 / {PAGE}"，K3 Furniture 8.5pt
    fp = sec.footer.paragraphs[0]
    fp.style = doc.styles["K3 Furniture"]
    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r1 = fp.add_run(f"{REPORT_VER}   / ")
    set_run_font(r1, FONT, FONT, 8.5, color="000000")
    for kind, payload in (("begin", None), (None, "PAGE"), ("separate", None), ("end", None)):
        r = fp.add_run()
        set_run_font(r, FONT, FONT, 8.5, color="000000")
        if kind is not None:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), kind)
            r._r.append(fld)
        else:
            instr = OxmlElement("w:instrText")
            instr.set(qn("xml:space"), "preserve")
            instr.text = payload
            r._r.append(instr)


def add_toc(doc: Document) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.page_break_before = True  # 目录另起一页（参考文档版式）
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(12)
    r = p.add_run("目  录")
    set_run_font(r, FONT, FONT, 16, bold=True, color=BRAND)

    para = doc.add_paragraph()
    run = para.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = r'TOC \o "1-2" \h \z \u'
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    t = OxmlElement("w:t")
    t.text = "（目录将在打开文档时自动更新）"
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    for el in (fld_begin, instr, fld_sep, t, fld_end):
        run._r.append(el)

    # 打开文档时自动更新域（目录页码）
    settings = doc.settings.element
    upd = OxmlElement("w:updateFields")
    upd.set(qn("w:val"), "true")
    settings.append(upd)


def para(doc, text: str = "", bold_prefix: str = "", style: str | None = None,
         align=None, size: float = 10.5, east: str = FONT, ascii_f: str = FONT):
    p = doc.add_paragraph(style=style)
    if align is not None:
        p.alignment = align
    if bold_prefix:
        r = p.add_run(bold_prefix)
        set_run_font(r, ascii_f, east, size, bold=True)
    if text:
        r = p.add_run(text)
        set_run_font(r, ascii_f, east, size)
    return p


def heading(doc, text: str, level: int):
    h = doc.add_heading(text, level=level)
    if level == 1:
        h.paragraph_format.page_break_before = True  # 每章另起一页（参考文档版式）
    sizes = {1: 16, 2: 12, 3: 10.5}
    colors = {1: BRAND, 2: BRAND, 3: H3BLUE}
    for r in h.runs:
        set_run_font(r, FONT, FONT, sizes.get(level, 10.5),
                     bold=True, color=colors.get(level, INK))
    return h


def bullet(doc, text: str):
    p = doc.add_paragraph(style="List Bullet")
    r = p.add_run(text)
    set_run_font(r, FONT, FONT, 10.5, color=INK)
    return p


# ---------------- 表格 ----------------

def _set_cell_width(cell, dxa: int) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    tcw = tcpr.find(qn("w:tcW"))
    if tcw is None:
        tcw = OxmlElement("w:tcW")
        tcpr.append(tcw)
    tcw.set(qn("w:w"), str(dxa))
    tcw.set(qn("w:type"), "dxa")


def _set_cell_fill(cell, hexcolor: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), hexcolor)
    tcpr.append(shd)


def _table_fixed_layout(table, widths: list[int]) -> None:
    tbl = table._tbl
    tblpr = tbl.tblPr
    # 固定布局
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblpr.append(layout)
    # 表宽
    tblw = tblpr.find(qn("w:tblW"))
    if tblw is None:
        tblw = OxmlElement("w:tblW")
        tblpr.append(tblw)
    tblw.set(qn("w:w"), str(sum(widths)))
    tblw.set(qn("w:type"), "dxa")
    # 边框：0.5pt #D9D9D9 全网格（参考文档）
    borders = OxmlElement("w:tblBorders")
    for tag in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{tag}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), LINE)
        borders.append(el)
    tblpr.append(borders)
    # 单元格边距
    cellmar = OxmlElement("w:tblCellMar")
    for tag, val in (("top", 91), ("left", 115), ("bottom", 91), ("right", 115)):
        el = OxmlElement(f"w:{tag}")
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")
        cellmar.append(el)
    tblpr.append(cellmar)
    # 网格列宽
    grid = tbl.find(qn("w:tblGrid"))
    for gc in list(grid):
        grid.remove(gc)
    for w in widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(w))
        grid.append(gc)
    # 行级单元格宽度
    for row in table.rows:
        for idx, cell in enumerate(row.cells):
            _set_cell_width(cell, widths[idx])


def _cell_text(cell, text: str, bold: bool = False, size: float = 9.5,
               align=WD_ALIGN_PARAGRAPH.LEFT, color: str = INK):
    cell.paragraphs[0].text = ""
    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.line_spacing = 1.15
    for i, line in enumerate(text.split("\n")):
        r = p.add_run(line) if i == 0 else None
        if i > 0:
            p = cell.add_paragraph()
            p.alignment = align
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.line_spacing = 1.15
            r = p.add_run(line)
        set_run_font(r, FONT, FONT, size, bold=bold, color=color)


def add_table(doc, headers: list[str], rows: list[list[str]], widths: list[int]):
    # 宽度按比例归一到内容宽 9630 DXA（调用方沿用旧比例即可）
    total = sum(widths)
    widths = [max(1, round(w * CONTENT_DXA / total)) for w in widths]
    widths[-1] += CONTENT_DXA - sum(widths)
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    _table_fixed_layout(table, widths)
    # 表头跨页重复
    trpr = table.rows[0]._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    trpr.append(tbl_header)
    for j, h in enumerate(headers):
        c = table.rows[0].cells[j]
        _set_cell_fill(c, BRAND)
        _cell_text(c, h, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, color="FFFFFF")
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            c = table.rows[i + 1].cells[j]
            _set_cell_fill(c, "FFFFFF")
            _cell_text(c, val)
    # 表后 K3 Table Spacer（3pt 间隔段）
    sp = doc.add_paragraph(style="K3 Table Spacer")
    sp.add_run("")
    return table


# ---------------- 封面 ----------------

def add_cover(doc) -> None:
    # 封面结构对齐参考文档：Title / Subtitle 居中，元信息用 K3 Metadata
    doc.add_paragraph(style="Title")
    p = doc.add_paragraph(style="Title")
    r = p.add_run(REPORT_TITLE)
    set_run_font(r, FONT, FONT, 26, bold=True, color="000000")
    doc.add_paragraph(style="Subtitle")
    p = doc.add_paragraph(style="Subtitle")
    r = p.add_run(REPORT_SUB)
    set_run_font(r, FONT, FONT, 15.5, color="000000")

    doc.add_paragraph()
    for label, val in (("文档版本", REPORT_VER),
                       ("编制日期", "2026 年 11 月 27 日"),
                       ("编制单位", "（待填写）"),
                       ("审    核", "（待填写）")):
        p = doc.add_paragraph(style="K3 Metadata")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(f"{label}：{val}")
        set_run_font(r, FONT, FONT, 10.5, color=MUTED)


# ---------------- 正文内容 ----------------

def build_body(doc) -> None:
    # 1 项目概述
    heading(doc, "1  项目概述", 1)
    heading(doc, "1.1  建设背景与目标", 2)
    para(doc, "本项目面向公安视频巡逻与交通秩序管理业务，将现场既有监控视频接入边缘智能分析设备"
              "（SpacemiT K3 Pico，RISC-V 架构），在本地完成视频分析、事件生成与处置闭环，"
              "上级平台或公网中断时本地分析、回放与审计仍可运行。一期覆盖四类场景："
              "公共区域人员聚集预警（F01）、主干道翻越护栏预警（F02）、校门护学与车辆让行检测（F03）、"
              "农村路口临时信号控制（F04）。")
    para(doc, "建设目标：单设备 2 路 1080p 实时分析（每路业务推理不低于 8 FPS），事件全流程闭环管理，"
              "信控需求安全对接，支持图形化配置、录像回放验证与离线部署运维。")

    heading(doc, "1.2  一期建设范围", 2)
    add_table(doc,
              ["编号", "场景", "核心需求", "主要输出"],
              [["F01", "公共区域人员聚集预警",
                "区域人数统计（脚点进区），按人数与持续时间分级告警，支持推送与人工复核",
                "分级告警事件、峰值与起止记录、预览图"],
               ["F02", "主干道翻越护栏预警",
                "疑似/确认两级判定，保存事件前后录像，证据可导出",
                "确认/疑似事件、事件短片、SHA-256 证据"],
               ["F03", "校门护学与车辆让行检测",
                "过街请求检测与放学警示时段，疑似未让行事件供人工复核（不做自动处罚）",
                "过街需求上报、疑似未让行事件"],
               ["F04", "农村路口临时信号控制",
                "按进口检测交通需求，向临时信号机提交限时需求并支持接管",
                "相位需求、回执处理、异常抑制记录"]],
              [900, 2100, 3300, 2012])

    heading(doc, "1.3  编制依据", 2)
    bullet(doc, "《K3 公安场景一期试点开发需求及验收规格（V2）》")
    bullet(doc, "GB/T 28181-2022《公共安全视频监控联网系统信息传输、交换、控制技术要求》")
    bullet(doc, "GB/T 20999-2017《交通信号机与上位机间的数据通信协议》")
    bullet(doc, "《公共安全视频图像信息系统管理条例》（国务院令第 799 号）")

    # 2 总体技术方案
    heading(doc, "2  总体技术方案", 1)
    heading(doc, "2.1  系统架构", 2)
    para(doc, "系统采用边缘侧全闭环架构，现场处理链路为：")
    para(doc, "摄像机/NVR → RTSP 取流（TCP 优先，H.264/H.265）→ 视频解码 → 目标检测与多目标跟踪 → "
              "场景规则引擎 → 事件中心（告警/录像/证据）与信控需求（经安全闸向信号机提交限时需求）。")
    para(doc, "设备提供独立本地 Web 界面完成配置、值守与回放；事件通知经 Webhook 上报上级平台，"
              "断网时本地暂存、恢复后补传；控制类请求不离线补发。")

    heading(doc, "2.2  设计原则", 2)
    bullet(doc, "边缘闭环：分析、存储、回放、审计全部本地完成，无公网可运行。")
    bullet(doc, "模型与规则解耦：模型只负责“看到了什么”（目标、轨迹、姿态），"
                "规则引擎负责“意味着什么”（事件、等级、需求），判定过程可解释、可回放、可验收。")
    bullet(doc, "信控安全红线：设备只提交带有效期的检测需求；相位互锁、最短/最长放行、黄灯过渡、"
                "全红清空全部由信号机负责；真实输出默认关闭，手动接管始终优先。")
    bullet(doc, "全程可溯源：事件携带规则版本、模型版本与统一时间戳，证据文件附 SHA-256 校验。")

    heading(doc, "2.3  部署形态", 2)
    para(doc, "硬件基线为进迭时空 SpacemiT K3 Pico-ITX（RISC-V，8 核 CPU / 32GB 内存，内置 NPU 加速）。"
              "交付 riscv64 离线安装包，支持 systemd 自启、健康检查、一键回滚与现场离线升级；"
              "每台设备接入 2 路 1080p 视频，涉及道路设施施工与调试由具备相应资质的单位实施。")

    # 2.4
    heading(doc, "2.4  主要技术参数", 2)
    para(doc, "系统主要技术参数如下表所示，作为设备配置核对与项目验收的对照依据。")
    add_table(doc,
              ["类别", "参数项", "技术要求"],
              [["硬件平台", "处理器", "进迭时空 SpacemiT K3，RISC-V 架构，8 核应用处理器，含 NPU 矩阵计算加速单元"],
               ["硬件平台", "内存", "不低于 32 GB"],
               ["硬件平台", "视频解码", "硬件编解码单元，支持 H.264、H.265，2 路 1080p 同时解码"],
               ["硬件平台", "安全能力", "支持国密 SM2、SM3、SM4，支持安全启动与内存访问保护"],
               ["系统与交付", "操作系统", "Linux（riscv64），支持 systemd 服务自启、健康检查、一键回滚、离线升级"],
               ["系统与交付", "部署方式", "离线安装包交付，不依赖公网与上级平台即可完成分析、存储、回放、审计"],
               ["视频接入", "接入路数", "同时接入不低于 2 路 RTSP（TCP 优先），1080p"],
               ["视频接入", "断流处理", "断流自动重连并标记该路离线，另一路不受影响；断网时事件本地暂存、恢复后补传"],
               ["分析性能", "单路推理帧率", "每路业务推理不低于 8 FPS"],
               ["分析性能", "告警时延", "2 路负载下，事件端到端时延 P95 不超过 2 秒"],
               ["分析性能", "并发场景", "单设备支持 F01–F04 四类场景规则并发运行"],
               ["分析性能", "稳定性", "连续运行不低于 72 小时，无人工干预"],
               ["算法能力", "目标检测", "YOLOv8n 单阶段检测模型，INT8 量化，输入 640×640；类别不少于 5 类："
                "行人、小汽车、大车、两三轮车、其他车辆"],
               ["算法能力", "多目标跟踪", "ByteTrack 两级关联，输出带稳定 ID 的脚点轨迹，短时遮挡可续接；"
                "暂定轨迹不参与事件判定"],
               ["算法能力", "姿态复核", "RTMPose-tiny 人体关键点不少于 17 点，按事件候选触发，不全帧运行"],
               ["算法能力", "难例复核", "端侧多模态大模型（Qwen2-VL-2B 级），INT4 量化，独立异步队列，"
                "与实时链路资源隔离"],
               ["算法能力", "视频质量诊断", "基于亮度、帧差、边缘能量等统计特征，逐路上报遮挡、冻结、过曝、断流状态"],
               ["场景指标", "F01 聚集", "精确率不低于 90%，召回不低于 85%；5–30 人区间人数平均绝对误差不超过 3 人；"
                "误报不超过 0.5 次每路每小时"],
               ["场景指标", "F02 翻越", "确认事件精确率不低于 90%，召回不低于 85%；录像覆盖率不低于 98%；"
                "录像为事件前 10 秒、后 20 秒"],
               ["场景指标", "F03 护学", "过街需求召回不低于 95%；疑似未让行精确率不低于 85%，"
                "仅输出疑似事件供人工复核"],
               ["场景指标", "F04 信控", "进口存在检测精确率、召回均不低于 90%；需求具备唯一标识、有效期与幂等"],
               ["证据与安全", "事件证据", "录像复用原压缩码流保存 MP4，附 SHA-256 校验与元数据；"
                "断流或存储不足时标记缺失，不补造证据"],
               ["证据与安全", "数据合规", "按国务院令第 799 号执行视频数据保留与删除，最小必要元数据，"
                "访问授权与操作审计全覆盖"],
               ["配置运维", "场景配置", "图形化绘制多边形、方向线、窄带三类区域；场景模板、参数版本管理与回滚"],
               ["配置运维", "本地界面", "独立本地 Web 完成配置、值守与录像回放"],
               ["配置运维", "平台对接", "事件经 Webhook 上报，接口符合 GB/T 28181-2022；"
                "信控需求按 GB/T 20999-2017 对接信号机"]],
              [1150, 1500, 6980])

    # 2.5
    heading(doc, "2.5  单样机多点位分时部署方案", 2)
    para(doc, "一期试点仅配一台 K3 Pico 样机，而试点点位有多个（学校、重点路段、广场等）。"
              "本方案采用“样机固定机房、分时段拉流切换点位”的方式覆盖全部点位，"
              "样机搬运仅作为补充手段。两种方式对比如下：", "部署策略。")
    add_table(doc,
              ["对比维度", "搬运样机跑点位", "一台机器分时段拉流（推荐）"],
              [["部署成本", "每次搬运接线并重新标定 ROI，单次约半天", "切换仅更换配置，秒级完成"],
               ["场景匹配", "一个时段只能覆盖一个点位", "时段表与各场景业务高峰天然对齐"],
               ["运行稳定性", "反复拆装，故障点多", "机器不动，问题易定位"],
               ["依赖条件", "无", "点位至机器需网络可达（专网/VPN/4G）"]],
              [1800, 3100, 3412])
    para(doc, "具体设计为“点位档案 + 定时调度”：", "调度机制。")
    bullet(doc, "一点位一档：每个点位一份配置包，含点位编号（site_id）、场景类型、"
                "RTSP 地址、ROI/绊线坐标、规则参数模板与生效时段；")
    bullet(doc, "调度器按时段表自动切换：停当前流 → 加载点位档案 → 起新流 → 自检，"
                "每次切换相当于执行一次冒烟测试；")
    bullet(doc, "所有事件均携带 site_id，确保不同时段、不同点位的事件归属清晰、可追溯；")
    bullet(doc, "断流降级：拉流失败自动重连，超时降级为回放该点位预录视频，"
                "保障演示与试运行不中断。")
    para(doc, "拉流统一采用子码流（720p/D1、5-10 fps），避免主码流软解耗尽 CPU；"
              "同一时刻仅拉一路，分时段串行切换，规避多路并发解码的算力瓶颈。", "工程约束。")
    para(doc, "演示阶段以现场踩点预录视频回放配合点位档案切换，演示完整闭环；"
              "试点阶段打通拉流链路，公安视频专网内优先经 GB/T 28181 平台取流，"
              "临时环境可用 4G 路由 + VPN；正式部署阶段再评估是否为每个点位"
              "配置独立边缘设备。", "实施路径。")

    # 3 模型选型
    heading(doc, "3  模型选型与问题求解设计", 1)
    heading(doc, "3.1  问题—模型映射总表", 2)
    para(doc, "针对需求文档中的各类业务问题，技术路线选型如下表所示。")
    add_table(doc,
              ["业务问题", "技术路线 / 模型", "部署方式", "输出"],
              [["人/车/非机动车目标检测", "YOLOv8n 目标检测模型，INT8 量化，输入 640×640",
                "K3 NPU 硬件加速（进迭时空工具链），ONNX Runtime 双后端保障",
                "人/机动车/非机动车目标框与置信度"],
               ["多目标跟踪与轨迹", "ByteTrack 两级关联跟踪", "纯 CPU 算法，无模型",
                "带稳定 ID 的脚点轨迹"],
               ["聚集分级预警（F01）", "区域计数 + 持续时间 + 滞回规则引擎", "边缘 CPU",
                "分级告警事件、峰值与起止记录"],
               ["翻越护栏行为确认（F02）", "轨迹序列判定 + RTMPose-tiny 姿态复核（候选片段）",
                "规则在 CPU；姿态模型经 NPU 异步执行",
                "疑似/确认两级事件"],
               ["疑似未让行判定（F03）", "车道几何 + 停止线 + 轨迹速度规则", "边缘 CPU",
                "疑似未让行事件（交人工复核）"],
               ["难例异步复核（可选）", "端侧小型多模态大模型（Qwen2-VL-2B 级，INT4）",
                "NPU 低优先级队列，与控制链路隔离",
                "难例复核理由，超时转人工"],
               ["视频质量诊断（遮挡/冻结/过曝/断流）", "图像统计特征（亮度、帧差、边缘能量）", "边缘 CPU",
                "逐路视频质量状态上报"]],
              [1650, 2450, 1900, 2312])

    heading(doc, "3.2  目标检测模型：YOLOv8n", 2)
    para(doc, "目标检测采用 YOLOv8n 模型，INT8 量化，输入分辨率 640×640，检测类别覆盖行人、"
              "机动车、非机动车；模型部署于 K3 NPU 硬件加速推理，并支持 ONNX Runtime 后端，"
              "满足 2 路 1080p、每路 ≥8 FPS 实时分析。")
    para(doc, "模型以 COCO 预训练权重为基础，使用试点现场标注样本（含日夜、雨雾、遮挡分层）微调；"
              "INT8 训练后量化（PTQ），量化精度损失控制在 1% 以内；"
              "模型版本随事件上报，保证验收可溯源。设备不做跨镜 ReID 与身份识别。")

    heading(doc, "3.3  多目标跟踪：ByteTrack", 2)
    para(doc, "采用 ByteTrack 对检测结果做高/低分框两级关联，配合卡尔曼滤波预测补偿漏检帧，"
              "输出带稳定 ID 的脚点轨迹，供计数、序列判定、需求计算等全部场景复用；"
              "跟踪算法在边缘端 CPU 实时运行，短时遮挡下轨迹身份可恢复。")

    heading(doc, "3.4  行为判定：规则引擎 + 轻量姿态复核", 2)
    para(doc, "F01/F03/F04 的业务判定全部由可配置规则引擎完成（多边形区域、方向线、阈值、持续时间、"
              "结束滞回、启用时段），参数经图形化工具配置并版本化，每次触发可回放命中过程，"
              "保证结果可解释、指标可验收。")
    para(doc, "F02 在“接近护栏—进入护栏带—另一侧离开”轨迹序列判定的基础上，对疑似片段异步运行 "
              "RTMPose-tiny 姿态估计，提取攀爬/跨骑姿态置信度用于确认判定；"
              "证据不足的事件进入待复核，不强行确认。")

    heading(doc, "3.5  端侧 VLM 异步复核（可选增强）", 2)
    para(doc, "端侧视觉语言模型仅用于少量难例（低置信度、临界遮挡）的异步复核，输出复核理由供值守参考；"
              "使用独立的低优先级队列，与实时分析和信控链路完全隔离；复核超时后原事件保留并转人工处理。"
              "该能力列为可选增强项，可按需启停，与实时链路完全隔离，不影响主链路功能与验收。")

    heading(doc, "3.6  模型与规则的职责边界", 2)
    para(doc, "模型负责感知（目标、轨迹、姿态），规则负责业务语义（事件、等级、信控需求）。"
              "验收指标均按事件统计，规则参数随点位标定逐点优化，无需更换模型即可稳定达成"
              "各项验收指标。")

    # 4 场景功能设计
    heading(doc, "4  场景功能设计", 1)
    heading(doc, "4.1  F01 公共区域人员聚集预警", 2)
    para(doc, "人员检测与跟踪后，按脚点是否进入监测区计数（常态排队区与排除区单独配置、不计入），"
              "经“人数阈值 + 持续时间 + 恢复滞回”规则分级触发：观察级示例为 ≥20 人持续 10 秒预警、"
              "≥30 人持续 15 秒升级、<15 人持续 20 秒恢复（实际门限按场地标定）。"
              "同一轮聚集只使用一个事件 ID，记录开始、升级、恢复与峰值，短时抖动不产生新事件。")
    para(doc, "输出：分级告警事件（点位、级别、持续时长、峰值）、可遮蔽预览图、通知推送与人工复核界面。")

    heading(doc, "4.2  F02 主干道翻越护栏预警", 2)
    para(doc, "标定道路两侧区域、护栏窄带、合法开口与遮挡区。同一人员轨迹依次出现"
              "“接近护栏—进入护栏带—从另一侧离开”判定为确认翻越；轨迹身份不确定、临界折返或"
              "车辆短暂遮挡时输出疑似事件，经姿态复核与人工复核处置；贴栏同行、合法开口穿行自动过滤；"
              "按单条轨迹、同一护栏段与可配置时间窗口去重。")
    para(doc, "输出：疑似/确认两级事件，触发前 10 秒、后 20 秒事件短片（复用原压缩码流保存 MP4），"
              "证据文件附 SHA-256 与元数据，支持授权导出；断流或存储不足时保留事件并标记缺失，不补造证据。")

    heading(doc, "4.3  F03 校门护学与车辆让行检测", 2)
    para(doc, "按学校作息日历启停。候行区有人持续 2 秒生成普通过街请求，≥5 人持续 3 秒升级过街需求，"
              "经安全闸向信号机提交限时需求；已进入斑马线的行人占用单独上报，"
              "信号机保留既定保护与清空时间。放学警示时段按批准方案启用黄闪提醒。")
    para(doc, "按车道关联行人占用、车辆接近、停止线与轨迹速度，行人通过且存在冲突而车辆未按点位判据"
              "停让时生成疑似未让行事件；遮挡、相位不明、排队或人工接管时标记为待复核/不确定。"
              "一期仅用于提示、复核与管理统计，不用于自动处罚。")

    heading(doc, "4.4  F04 农村路口临时信号控制", 2)
    para(doc, "按进口输出车辆存在、排队长度估算、最久等待时长、接近趋势与质量标志；"
              "需求状态机覆盖未激活、等待确认、已提交、已确认、过期与抑制。支持主路常态、支路申请、"
              "最大服务等待与同方向需求合并；视频冻结、断流或数据过期时抑制新增需求并告警，"
              "信号机按批准的本地预案继续安全运行。")
    para(doc, "安全设计：需求带点位/进口白名单、唯一标识、时间戳、有效期与幂等；真实输出默认关闭，"
              "按“模拟器回放→实体台架→现场影子→授权试点”四阶段验证；手动接管始终优先，"
              "边缘设备失效后路口仍按现场预案安全运行。")

    # 5 功能评估
    heading(doc, "5  功能评估", 1)
    heading(doc, "5.1  验收指标可达性评估", 2)
    add_table(doc,
              ["验收项", "建议标准", "达成手段", "评估结论"],
              [["F01 聚集事件", "精确率≥90%，召回率≥85%；人数 MAE≤3",
                "YOLOv8n + ByteTrack 区域计数，门限滞回规则，现场样本微调",
                "满足"],
               ["F02 翻越事件", "确认精确率≥90%，召回率≥85%；录像覆盖率≥98%",
                "轨迹序列判定 + 姿态复核，环形缓存原码流录像",
                "满足"],
               ["F03 护学事件", "过街需求召回率≥95%；疑似未让行精确率≥85%",
                "候行计时 + 占用上报 + 车道几何规则",
                "满足"],
               ["F04 临时信控", "进口存在检测精确率、召回率均≥90%",
                "车辆检测 + 存在确认 + 质量标志与抑制策略",
                "满足"],
               ["告警时延", "2 路负载下本地 P95≤2 秒",
                "全本地链路，规则命中即写库，无云端往返",
                "满足"],
               ["容量与可靠性", "2 路 1080p，每路≥8 FPS，连续 72 小时",
                "INT8 量化 + NPU 硬件加速，多级算力调度",
                "满足"],
               ["信控安全", "安全必测项全部通过（零容忍项）",
                "安全闸 + 模拟器先行 + 四阶段验证流程",
                "满足"]],
              [1350, 2100, 3000, 1862])

    heading(doc, "5.2  性能与容量评估", 2)
    para(doc, "系统单路检测链路采用硬件解码 + NPU INT8 加速推理，单设备稳定支持 2 路 1080p、"
              "每路 8 FPS 的实时分析，并保留充足算力余量；事件写库、录像切片与通知上报均为本地处理，"
              "2 路满载下告警时延 P95 不超过 2 秒。")
    para(doc, "系统具备多级算力调度能力：姿态复核与 VLM 复核均为异步增强任务，自动避让实时分析链路；"
              "支持连续 72 小时不间断运行，断电恢复后自动拉起全部业务。")

    # 6 实施计划
    heading(doc, "6  实施计划", 1)
    para(doc, "项目总工期 12 周，按 2026 年 12 月 1 日启动编排，分四个阶段推进，"
              "每阶段结束均产出可验证的交付物，第二阶段结束即具备完整功能演示条件"
              "（实际启动时间变化时各节点相应顺延）。")
    add_table(doc,
              ["阶段", "时间安排", "主要工作", "完成标志（具备功能）"],
              [["一、平台搭建与算法链路", "2026.12.01–12.21",
                "视频接入与解码、检测跟踪链路部署、事件中心与本地 Web 界面框架搭建",
                "2026 年 12 月 21 日前：打通“视频进、事件出”完整链路，实时画面与目标框可视化"],
               ["二、场景功能实现", "2026.12.22–2027.01.11",
                "F01–F04 四场景规则实现与标定，图形化配置工具、点位档案与分时段调度",
                "2027 年 1 月 11 日前：四场景功能全部可用，提供完整业务演示与录像回放验证"],
               ["三、信控对接与联调", "2027.01.12–02.01",
                "信号机模拟器验证、实体台架联调、现场影子运行",
                "2027 年 2 月 1 日前：信控需求安全对接，限时需求提交与回执处理全流程贯通"],
               ["四、试点运行与验收", "2027.02.02–02.26",
                "现场样本微调与指标优化、72 小时连续考机、7 天影子运行、验收材料编制",
                "2027 年 2 月 26 日前：各项指标达到验收标准，系统正式交付并转入运维"]],
              [1500, 1750, 3050, 3330])
    para(doc, "关键节点：2026 年 12 月 21 日完成算法链路验证；2027 年 1 月 11 日提供四场景完整功能演示；"
              "2027 年 2 月 1 日完成信控台架与影子验证；2027 年 2 月 26 日完成试点验收交付。")

    # 7 结论
    heading(doc, "7  结论", 1)
    para(doc, "本方案以“轻量检测模型（YOLOv8n）+ 多目标跟踪（ByteTrack）+ 可配置规则引擎”为核心技术路线，"
              "以 RTMPose-tiny 姿态复核与端侧 VLM 异步复核为增强手段，可在 K3 Pico 边缘设备上独立完成"
              "四类公安场景的分析与处置闭环；信控部分严守“只提交限时需求、信号机负责安全互锁”的边界。"
              "一期各项功能与性能指标均可达成，建议按本方案开展一期试点建设。")


def main() -> str:
    doc = Document()
    setup_page(doc)
    setup_styles(doc)
    setup_header_footer(doc)
    add_cover(doc)
    add_toc(doc)
    build_body(doc)
    out = r"D:\a\Public_Security\output\公安视频智能分析系统技术方案及功能评估报告.docx"
    doc.save(out)
    print("saved:", out)
    return out


if __name__ == "__main__":
    main()
