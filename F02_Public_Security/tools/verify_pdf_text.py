import sys
import fitz

PDF = r"D:\a\Public_Security\output\公安视频智能分析系统技术方案及功能评估报告.pdf"

def main():
    doc = fitz.open(PDF)
    print("total pages:", doc.page_count)
    keywords = [
        "2.4", "单样机多点位分时部署方案",
        "对比维度", "搬运样机跑点位", "一台机器分时段拉流",
        "site_id", "调度器", "断流降级",
        "工程约束", "实施路径",
    ]
    found = {k: [] for k in keywords}
    for pno in range(doc.page_count):
        page = doc[pno]
        text = page.get_text()
        for k in keywords:
            if k in text:
                found[k].append(pno + 1)
        rect = page.rect
        for b in page.get_text("blocks"):
            x0, y0, x1, y1 = b[:4]
            if x1 > rect.width + 2 or y1 > rect.height + 2:
                print("  [overflow] page", pno + 1, "bbox=", (round(x0), round(y0), round(x1), round(y1)), "page=", (round(rect.width), round(rect.height)))
    print("\nkeyword -> pages:")
    for k, pages in found.items():
        status = "OK " if pages else "MISS"
        print("  [%s] %s: %s" % (status, k, pages))
    for pno in (4, 5, 6):
        if pno < doc.page_count:
            print("\n===== page", pno + 1, "=====")
            print(doc[pno].get_text())
    doc.close()

if __name__ == "__main__":
    sys.exit(main())
