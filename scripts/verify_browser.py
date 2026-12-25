"""Playwright E2E, 9-viewport responsiveness, dark mode, offline PWA, Voice capability & screenshots."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import web
from playwright.async_api import async_playwright

from krikbuzz.app import create_app
from krikbuzz.config import Settings

OUT_DIR = ROOT / "artifacts" / "screenshots"
OUT_DIR.mkdir(parents=True, exist_ok=True)

VIEWPORTS = [
    (320, 640),
    (360, 740),
    (390, 844),
    (412, 915),
    (768, 1024),
    (1024, 768),
    (1366, 768),
    (1440, 900),
    (1920, 1080),
]


async def run_server(port: int):
    cfg = Settings(
        db_path=":memory:",
        port=port,
        host="127.0.0.1",
        sim_autostart=False,
        sim_interval_seconds=2.3,
        log_level="WARNING",
        env="development",
    )
    app = create_app(cfg)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    return runner, app["runtime"]


async def main() -> None:
    port = 18089
    runner, rt = await run_server(port)
    base_url = f"http://127.0.0.1:{port}"
    report: dict = {"viewports": [], "journeys": {}, "voice": {}, "offline_pwa": {}}

    try:
        # Seed realistic 2nd innings match state (1 full innings + 3.2 overs into chase!)
        events_1 = [4, 1, 6, 0, 2, 1, "Wd", 4, 0, 1, 6, 2, "W", 1, 4, 0, 2, 6, "Nb+4", 1, "W", 0, 4, 1]
        for ev in events_1:
            await rt.tick("demo", forced_event=ev)
        while True:
            b = await rt.tick("demo", forced_event="W")
            if b["end"]:
                break
        # Seed 2nd innings so chase equation, RRR, worm overlay, and prev innings are visible
        for ev in [6, 4, 1, 2, 0, "Wd", 1, 4, 0, 6, "W", 1, 2, 4, 0, 1, 6, 2, "Lb1", 1]:
            await rt.tick("demo", forced_event=ev)
        # Generate innings 1 summary cleanly
        await rt._build_innings_summary("demo", 1, "IND")

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            context = await browser.new_context(viewport={"width": 1440, "height": 900})
            page = await context.new_page()
            console_errors = []
            page_errors = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            await page.goto(base_url, wait_until="networkidle")
            await page.wait_for_selector(".ball-row", timeout=8000)
            # Wait briefly for SW registration & live WS
            await page.wait_for_timeout(1200)

            # Confirm live ball pushed via WS
            score_before = await page.text_content("#hero-score")
            await rt.tick("demo", forced_event=6)
            await page.wait_for_timeout(600)
            score_after = await page.text_content("#hero-score")
            assert score_after != score_before, f"Live WS update failed: {score_before} -> {score_after}"
            report["journeys"]["live_ws_update"] = f"{score_before} -> {score_after}"

            # Sign up via UI modal
            await page.click("#account-btn")
            await page.click("#auth-toggle")
            await page.fill("#auth-name", "Rohit Fan")
            await page.fill("#auth-email", "rohit@krikbuzz.test")
            await page.fill("#auth-password", "cricket2026")
            await page.click("#auth-submit")
            await page.wait_for_selector("#account-btn:has-text('Rohit')", timeout=6000)
            report["journeys"]["signup_ui"] = "PASS"

            # Make prediction
            pred_btns = page.locator(".pred-btn")
            await pred_btns.nth(1).click()
            await page.wait_for_selector("#pred-feedback:has-text('Locked')", timeout=5000)
            report["journeys"]["prediction_ui"] = "PASS"

            # Post fan chat + react
            await page.fill("#chat-input", "What a thrilling chase!")
            await page.click("#chat-form button[type='submit']")
            await page.wait_for_selector(".chat-msg-text:has-text('What a thrilling chase!')", timeout=5000)
            await page.locator(".react-btn").first.click()
            await page.wait_for_timeout(400)
            report["journeys"]["chat_and_react"] = "PASS"

            # Ask the Match
            await page.fill("#ask-input", "Compare both innings")
            await page.click("#ask-form button[type='submit']")
            await page.wait_for_selector("#answer-box:not([hidden])", timeout=5000)
            ans_txt = await page.text_content("#answer-text")
            assert "innings" in ans_txt.lower(), ans_txt
            report["journeys"]["ask_grounded"] = ans_txt

            # Voice capability check
            voice_caps = await page.evaluate("""() => ({
                speechRecognition: !!(window.SpeechRecognition || window.webkitSpeechRecognition),
                speechSynthesis: 'speechSynthesis' in window,
                pushManager: 'PushManager' in window,
                serviceWorker: 'serviceWorker' in navigator,
                indexedDB: 'indexedDB' in window
            })""")
            report["voice"] = voice_caps

            # Clear toast & scroll to top before crisp desktop screenshots
            await page.evaluate("() => { document.getElementById('toast').textContent = ''; window.scrollTo(0, 0); }")
            await page.wait_for_timeout(150)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-live-light.png"), full_page=True)
            await page.click("button[data-tab='scorecard']")
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(250)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-scorecard-light.png"), full_page=True)
            await page.click("button[data-tab='analysis']")
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(350)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-analysis-light.png"), full_page=True)
            await page.click("button[data-tab='summaries']")
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(250)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-summaries-light.png"), full_page=True)

            # Dark mode screenshot
            await page.click("#theme-btn")
            await page.click("button[data-tab='live']")
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(300)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-live-dark.png"), full_page=True)
            await page.click("button[data-tab='analysis']")
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(300)
            await page.screenshot(path=str(OUT_DIR / "desktop-1440-analysis-dark.png"), full_page=True)
            await page.click("#theme-btn")  # back to light
            await page.click("button[data-tab='live']")

            # Responsive sweep across ALL 9 required viewports (also report any offending element)
            for w, h in VIEWPORTS:
                await page.set_viewport_size({"width": w, "height": h})
                await page.evaluate("() => window.scrollTo(0, 0)")
                await page.wait_for_timeout(180)
                metrics = await page.evaluate("""() => {
                    const cw = document.documentElement.clientWidth;
                    const sw = document.documentElement.scrollWidth;
                    const offenders = [];
                    if (sw > cw + 1) {
                        for (const el of document.querySelectorAll('*')) {
                            const r = el.getBoundingClientRect();
                            if (r.right > cw + 1.5 && r.width > 0) {
                                offenders.push({tag: el.tagName, id: el.id, cls: el.className, right: Math.round(r.right)});
                                if (offenders.length >= 4) break;
                            }
                        }
                    }
                    return { scrollWidth: sw, clientWidth: cw, overflow: sw > cw + 1, offenders };
                }""")
                report["viewports"].append({"width": w, "height": h, **metrics})
                if w == 390:
                    await page.screenshot(path=str(OUT_DIR / "mobile-390-live.png"), full_page=False)
                    await page.click("button[data-mnav='scorecard']")
                    await page.wait_for_timeout(250)
                    await page.screenshot(path=str(OUT_DIR / "mobile-390-scorecard.png"), full_page=False)
                    await page.click("button[data-mnav='analysis']")
                    await page.wait_for_timeout(250)
                    await page.screenshot(path=str(OUT_DIR / "mobile-390-analysis.png"), full_page=False)
                    await page.click("button[data-mnav='predict']")
                    await page.wait_for_timeout(250)
                    await page.screenshot(path=str(OUT_DIR / "mobile-390-predict.png"), full_page=False)
                    await page.click("button[data-mnav='live']")

            # Check Offline PWA Reload!
            await page.set_viewport_size({"width": 1366, "height": 768})
            sw_ready = await page.evaluate("""async () => {
                if (!('serviceWorker' in navigator)) return false;
                const reg = await navigator.serviceWorker.ready;
                return !!reg.active;
            }""")
            await page.wait_for_timeout(800)
            # Reload once so SW controls page, then go offline and reload!
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(600)
            await context.set_offline(True)
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_timeout(800)
            offline_score = await page.text_content("#hero-score")
            offline_banner_hidden = await page.get_attribute("#offline-banner", "hidden")
            report["offline_pwa"] = {
                "sw_active": sw_ready,
                "offline_score_rendered": offline_score,
                "offline_banner_visible": offline_banner_hidden is None,
            }
            await page.screenshot(path=str(OUT_DIR / "offline-reload.png"), full_page=False)
            await context.set_offline(False)

            report["console_errors"] = console_errors
            report["page_errors"] = page_errors
            await browser.close()

    finally:
        await runner.cleanup()

    out_json = ROOT / "artifacts" / "playwright_report.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
