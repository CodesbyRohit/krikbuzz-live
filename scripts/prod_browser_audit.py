"""Playwright production browser audit against https://krikbuzz-live-77m9.onrender.com.

Tests:
- Live WS score update & browser refresh recovery
- Offline PWA scorecard (SW active, IndexedDB cached score rendered offline + offline banner)
- Service worker header (Cache-Control: no-cache) & scope
- Mobile responsiveness across all 9 viewports (320px to 1920px)
- Keyboard accessibility (skip link, Tab focus ring, dialog Escape)
- Voice Ask-the-Match & Web Push UI capability checks (clearly separated from manual mic/OS push)
- Saves screenshots under artifacts/prod-screenshots/
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright

BASE = os.getenv("PROD_URL", "https://krikbuzz-live-77m9.onrender.com").rstrip("/")
OUT = Path(__file__).resolve().parent.parent / "artifacts" / "prod-screenshots"
OUT.mkdir(parents=True, exist_ok=True)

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


async def main() -> None:
    report: dict = {"url": BASE, "viewports": [], "pwa": {}, "a11y": {}, "bonus_apis": {}, "refresh_recovery": {}}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()
        online_errors = []
        page_errors = []
        offline_phase = False
        page.on("console", lambda m: (online_errors.append(m.text) if (m.type == "error" and not offline_phase) else None))
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        resp = await page.goto(BASE, wait_until="networkidle", timeout=45000)
        assert resp and resp.status == 200
        await page.wait_for_selector(".ball-row", timeout=20000)
        await page.wait_for_timeout(1500)

        # Wait for live ball progression (refresh recovery baseline)
        score_1 = await page.text_content("#hero-score")
        await page.wait_for_timeout(3200)
        score_2 = await page.text_content("#hero-score")
        report["refresh_recovery"]["before_reload_scores"] = [score_1, score_2]

        # Desktop screenshot
        await page.evaluate("() => window.scrollTo(0, 0)")
        await page.screenshot(path=str(OUT / "prod-1440-live.png"), full_page=False)

        # Check Voice & Push UI capabilities (automated part only!)
        report["bonus_apis"] = await page.evaluate("""() => ({
            speechRecognition: !!(window.SpeechRecognition || window.webkitSpeechRecognition),
            speechSynthesis: 'speechSynthesis' in window,
            pushManager: 'PushManager' in window,
            notificationApi: 'Notification' in window,
            serviceWorker: 'serviceWorker' in navigator,
            indexedDB: 'indexedDB' in window
        })""")
        # Verify Voice panel opens cleanly with language selector
        await page.click("#voice-open-btn")
        await page.wait_for_selector("#voice-panel:not([hidden])", timeout=3000)
        report["bonus_apis"]["voice_panel_opens"] = True
        langs = await page.eval_on_selector_all("#voice-lang option", "els => els.map(e => e.value)")
        report["bonus_apis"]["voice_languages"] = langs
        await page.click("#voice-cancel-btn")

        # Verify Push dialog opens cleanly
        await page.click("#push-btn")
        await page.wait_for_selector("#push-dialog[open]", timeout=3000)
        push_state_text = await page.text_content("#push-state")
        report["bonus_apis"]["push_dialog_state"] = push_state_text
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(200)
        dlg_closed_esc = not await page.evaluate("() => document.getElementById('push-dialog').open")

        # Keyboard accessibility check
        await page.evaluate("() => { document.activeElement && document.activeElement.blur(); }")
        await page.keyboard.press("Tab")
        first_focus = await page.evaluate("() => ({tag: document.activeElement?.tagName, cls: document.activeElement?.className, text: document.activeElement?.textContent?.trim()})")
        for _ in range(4):
            await page.keyboard.press("Tab")
        tab_focus = await page.evaluate("() => ({tag: document.activeElement?.tagName, id: document.activeElement?.id, outline: getComputedStyle(document.activeElement).outlineStyle})")
        landmarks = await page.evaluate("""() => ({
            hasHeader: !!document.querySelector('header'),
            hasMain: !!document.querySelector('main'),
            hasAside: !!document.querySelector('aside'),
            hasNav: document.querySelectorAll('nav').length,
            hasSkipLink: !!document.querySelector('.skip-link'),
            hasLiveRegions: document.querySelectorAll('[aria-live]').length,
            missingAltImages: [...document.querySelectorAll('img:not([alt])')].length,
            unnamedButtons: [...document.querySelectorAll('button')].filter(b => !b.textContent.trim() && !b.getAttribute('aria-label')).length
        })""")
        report["a11y"] = {
            "dialog_closed_with_escape": dlg_closed_esc,
            "first_tab_target": first_focus,
            "fifth_tab_focus": tab_focus,
            "landmarks": landmarks,
        }

        # Responsive sweep across all 9 viewports
        for w, h in VIEWPORTS:
            await page.set_viewport_size({"width": w, "height": h})
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(180)
            m = await page.evaluate("() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1})")
            report["viewports"].append({"width": w, "height": h, **m})
            if w == 390:
                await page.screenshot(path=str(OUT / "prod-390-live.png"), full_page=False)

        # Service worker registration & upgrade check
        await page.set_viewport_size({"width": 1440, "height": 900})
        sw_info = await page.evaluate("""async () => {
            if (!('serviceWorker' in navigator)) return {supported: false};
            const reg = await navigator.serviceWorker.ready;
            const swRes = await fetch('/sw.js', {cache: 'no-store'});
            return {
                supported: true,
                active: !!reg.active,
                scope: reg.scope,
                scriptURL: reg.active?.scriptURL,
                swCacheControl: swRes.headers.get('cache-control'),
                swBodyVersion: (await swRes.text()).match(/CACHE_VERSION\\s*=\\s*"([^"]+)"/)?.[1] || null,
            };
        }""")
        report["pwa"]["service_worker"] = sw_info

        # Reload once online to verify refresh recovery & ensure SW controls page
        await page.reload(wait_until="networkidle", timeout=30000)
        await page.wait_for_selector(".ball-row", timeout=15000)
        await page.wait_for_timeout(1000)
        reloaded_score = await page.text_content("#hero-score")
        status_online = await page.text_content("#status-text")
        report["refresh_recovery"]["after_online_reload"] = {"score": reloaded_score, "status": status_online}

        # Go OFFLINE and reload to verify Offline PWA Scorecard!
        offline_phase = True
        await context.set_offline(True)
        await page.reload(wait_until="domcontentloaded", timeout=15000)
        await page.wait_for_timeout(1200)
        off_score = await page.text_content("#hero-score")
        off_banner = await page.evaluate("() => !document.getElementById('offline-banner').hidden")
        off_balls = await page.evaluate("() => document.querySelectorAll('.ball-row').length")
        report["pwa"]["offline_reload"] = {
            "cached_score_rendered": off_score,
            "offline_banner_visible": off_banner,
            "cached_ball_rows": off_balls,
            "pass": bool(off_score and "IND" in off_score or "AUS" in off_score) and off_banner and off_balls > 0,
        }
        await page.screenshot(path=str(OUT / "prod-offline-reload.png"), full_page=False)
        await context.set_offline(False)

        report["online_console_errors"] = online_errors
        report["page_errors"] = page_errors
        await browser.close()

    out_json = Path(__file__).resolve().parent.parent / "artifacts" / "prod_browser_audit.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
