# -*- coding: utf-8 -*-
"""大屏回归检查：控制台零报错 + 关键交互 + 截图。"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path(sys.argv[1] if len(sys.argv) > 1 else
            r"C:\Users\admin\Desktop\全天录音AI解析2026.11.6\全天录音数据大屏.html")
OUT = Path(__file__).resolve().parent / "output" / "shots"
OUT.mkdir(parents=True, exist_ok=True)

errors: list[str] = []
logs: list[str] = []

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
    pg.on("console", lambda m: (errors.append(f"[console.{m.type}] {m.text}") if m.type == "error" else logs.append(m.text)))
    pg.on("pageerror", lambda e: errors.append(f"[pageerror] {e}"))
    pg.goto(HTML.as_uri())
    pg.wait_for_timeout(1800)

    dims = pg.evaluate("""() => ({
      h: document.body.scrollHeight,
      w: document.body.scrollWidth,
      kpis: document.querySelectorAll('.kpi').length,
      bars: document.querySelectorAll('.bar').length,
      rows: document.querySelectorAll('tr.data').length,
      donut: document.querySelectorAll('#donut circle').length,
      words: document.querySelectorAll('.hb').length,
      topics: document.querySelectorAll('.tp').length,
      hours: document.querySelectorAll('.hcard').length,
      overflowX: document.documentElement.scrollWidth > window.innerWidth,
      kpiTexts: [...document.querySelectorAll('.kpi-val b')].map(e => e.textContent),
      info: document.querySelector('#tinfo').textContent,
    })""")
    print("dims:", dims)
    pg.screenshot(path=str(OUT / "01-hero.png"), clip={"x": 0, "y": 0, "width": 1920, "height": 1080})
    pg.screenshot(path=str(OUT / "02-full.png"), full_page=True)

    # 展开第一行
    pg.click("tr.data")
    pg.wait_for_timeout(350)
    detail = pg.evaluate("""() => {
      const d = document.querySelector('.detail-row');
      return d ? {segs: d.querySelectorAll('.sitem').length, text: d.innerText.slice(0, 160)} : null;
    }""")
    print("detail:", detail)
    pg.screenshot(path=str(OUT / "03-detail.png"), clip={"x": 0, "y": max(0, pg.evaluate("document.querySelector('.tbl-wrap').getBoundingClientRect().top + window.scrollY - 120")), "width": 1920, "height": 800}, full_page=True)

    # 搜索
    pg.fill("#q", "权限")
    pg.wait_for_timeout(300)
    print("search 权限:", pg.evaluate("() => ({rows: document.querySelectorAll('tr.data').length, info: document.querySelector('#tinfo').textContent})"))
    pg.fill("#q", "")

    # 空转写筛选
    pg.click("#statusChips .fchip[data-s='empty']")
    pg.wait_for_timeout(300)
    print("empty filter:", pg.evaluate("() => ({rows: document.querySelectorAll('tr.data').length, info: document.querySelector('#tinfo').textContent})"))
    pg.click("#statusChips .fchip[data-s='all']")

    # 话题筛选
    pg.click(".tp")
    pg.wait_for_timeout(300)
    print("topic filter:", pg.evaluate("() => ({rows: document.querySelectorAll('tr.data').length, info: document.querySelector('#tinfo').textContent})"))

    # 分页（先清掉筛选，回到全量）
    pg.click(".tp")
    pg.wait_for_timeout(250)
    print("topic off:", pg.evaluate("() => document.querySelector('#tinfo').textContent"))
    pg.click(".pbtn[data-p='next']")
    pg.wait_for_timeout(500)
    print("page2:", pg.evaluate("() => document.querySelector('#tinfo').textContent"))

    # 时间轴 hover
    pg.locator(".bar").nth(2).hover()
    pg.wait_for_timeout(300)
    print("tip visible:", pg.evaluate("() => document.querySelector('#tip').classList.contains('show')"))

    # 窄屏
    pg.set_viewport_size({"width": 1366, "height": 900})
    pg.wait_for_timeout(500)
    pg.screenshot(path=str(OUT / "04-1366.png"), clip={"x": 0, "y": 0, "width": 1366, "height": 900})
    print("overflow 1366:", pg.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))

    b.close()

print("ERRORS:", len(errors))
for e in errors:
    print(" -", e)
