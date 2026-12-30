"""Optional browser smoke for an exported full replay suite report."""
import argparse
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("report", type=Path)
parser.add_argument("--screens", type=Path, help="Optional screenshot directory")
args = parser.parse_args()
path = args.report
if args.screens:
    args.screens.mkdir(parents=True, exist_ok=True)
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.environ.get("CHROME") or None)
    page = browser.new_page(viewport={"width":1440,"height":1060})
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(path.resolve().as_uri())
    assert page.locator("tbody tr").count()==7
    assert page.locator("article.case-card").count()==7
    assert page.get_by_text("ALL EXPECTATIONS MATCHED").is_visible()
    assert page.locator(".metric-value").all_inner_texts()==["7/7","5/5","2/2","0"]
    if args.screens: page.screenshot(path=str(args.screens / "report-desktop.png"), animations="disabled")
    page.get_by_role("button",name="负向对照",exact=True).click()
    assert page.locator("tbody tr:visible").count()==2
    assert page.locator("article.case-card:visible").count()==2
    page.locator("tbody tr:visible").first.get_by_text("查看详情 ↗").click()
    assert page.locator("article.case-card:visible").first.locator(".token.duplicate").count()==2
    assert page.locator("article.case-card:visible").last.locator(".token.missing").count()==1
    page.locator("article.case-card:visible").first.locator("details summary").first.click()
    assert page.locator("article.case-card:visible").first.locator("details[open]").count()==1
    if args.screens: page.screenshot(path=str(args.screens / "report-fault-evidence.png"), animations="disabled")
    page.get_by_role("button",name="未预期异常").click()
    assert page.locator("#empty").is_visible()
    page.get_by_role("button",name="全部",exact=True).click()
    assert page.locator("tbody tr:visible").count()==7
    for width in [390,320]:
        page.set_viewport_size({"width":width,"height":860})
        page.evaluate("window.scrollTo(0,0)")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width == 390 and args.screens: page.screenshot(path=str(args.screens / "report-mobile.png"), animations="disabled")
        page.get_by_role("button",name="正常场景",exact=True).click()
        assert page.locator("tbody tr:visible").count()==5
        page.get_by_role("button",name="全部",exact=True).click()
    assert not errors, errors
    # Print mode must retain all scenarios regardless of filter.
    page.get_by_role("button",name="负向对照",exact=True).click()
    page.emulate_media(media="print")
    assert page.locator("tbody tr:visible").count()==7
    assert page.locator("article.case-card:visible").count()==7
    print("Report smoke passed: 7 rows, exact metrics, filters, deep links, accordion, 390/320px, print")
    browser.close()
