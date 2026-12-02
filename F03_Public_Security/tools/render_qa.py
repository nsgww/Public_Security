# -*- coding: utf-8 -*-
"""渲染 QA：Word COM 更新目录域并导出 PDF，PyMuPDF 逐页出 PNG。

用法: python tools/render_qa.py [docx路径]
"""
from __future__ import annotations

import os
import sys

import fitz  # PyMuPDF
import win32com.client as win32

DEFAULT_DOCX = r"D:\a\Public_Security\output\公安视频智能分析系统技术方案及功能评估报告.docx"
OUT_DIR = r"D:\a\Public_Security\output"
QA_DIR = os.path.join(OUT_DIR, "qa")


def main() -> int:
    docx_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DOCX
    pdf_path = os.path.splitext(docx_path)[0] + ".pdf"
    os.makedirs(QA_DIR, exist_ok=True)
    tmp_pdf = os.path.join(QA_DIR, "_render_tmp.pdf")

    word = win32.Dispatch("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    try:
        doc = word.Documents.Open(docx_path)
        doc.Fields.Update()
        for i in range(1, doc.TablesOfContents.Count + 1):
            doc.TablesOfContents.Item(i).Update()
        doc.Repaginate()
        doc.Save()                       # 目录页码写回 docx
        doc.SaveAs(tmp_pdf, FileFormat=17)   # wdFormatPDF，先导出到临时文件
        pages = doc.ComputeStatistics(2)  # wdStatisticPages
        doc.Close(False)
    finally:
        word.Quit()

    # 官方 PDF 可能被预览器（WPS 等）占用：尝试替换，失败则保留临时文件并告警
    try:
        os.replace(tmp_pdf, pdf_path)
        print("pdf:", pdf_path, "pages:", pages)
    except OSError as e:
        print("WARN: 官方 PDF 被占用，未更新:", e)
        print("pdf(临时):", tmp_pdf, "pages:", pages)
        pdf_path = tmp_pdf

    pdf = fitz.open(pdf_path)
    for i, page in enumerate(pdf):
        pix = page.get_pixmap(dpi=110)
        pix.save(os.path.join(QA_DIR, f"page-{i + 1:02d}.png"))
    print("png pages:", len(pdf), "->", QA_DIR)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
