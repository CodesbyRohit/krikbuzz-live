"""Run real Lighthouse CLI against a live Krikbuzz server instance."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import web

from krikbuzz.app import create_app
from krikbuzz.config import Settings

ART = ROOT / "artifacts"
ART.mkdir(parents=True, exist_ok=True)


async def run_lighthouse(url: str, preset: str, out_json: Path) -> dict:
    lh_tmp = ART / f".lh-tmp-{preset}"
    lh_tmp.mkdir(parents=True, exist_ok=True)
    cmd = [
        "powershell",
        "-NoProfile",
        "-Command",
        (
            f"$env:TEMP='{lh_tmp}'; $env:TMP='{lh_tmp}'; "
            f"lighthouse '{url}' --output=json --output-path='{out_json}' "
            f"--quiet --chrome-flags='--headless --no-sandbox --user-data-dir={lh_tmp}' "
            + ("--preset=desktop " if preset == "desktop" else "")
            + "'--only-categories=performance,accessibility,best-practices,seo'"
        ),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if not out_json.exists():
        return {"error": f"Lighthouse failed ({proc.returncode}): {stderr.decode(errors='ignore')[:400]}"}
    data = json.loads(out_json.read_text(encoding="utf-8"))
    cats = {k: round((v.get("score") or 0) * 100) for k, v in data.get("categories", {}).items()}
    audits = data.get("audits", {})
    vitals = {
        "LCP": audits.get("largest-contentful-paint", {}).get("displayValue"),
        "CLS": audits.get("cumulative-layout-shift", {}).get("displayValue"),
        "TBT": audits.get("total-blocking-time", {}).get("displayValue"),
        "FCP": audits.get("first-contentful-paint", {}).get("displayValue"),
        "SI": audits.get("speed-index", {}).get("displayValue"),
    }
    return {"preset": preset, "scores": cats, "vitals": vitals}


async def main() -> None:
    port = 18090
    cfg = Settings(db_path=":memory:", port=port, host="127.0.0.1", sim_autostart=False, log_level="WARNING")
    app = create_app(cfg)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    rt = app["runtime"]
    try:
        for ev in [4, 1, 6, 0, 2, 1, "Wd", "W", 4, 0, 1, 6, 2, 1, 4, 0, 1, 2]:
            await rt.tick("demo", forced_event=ev)
        url = f"http://127.0.0.1:{port}"
        res_desk = await run_lighthouse(url, "desktop", ART / "lighthouse-desktop.json")
        res_mob = await run_lighthouse(url, "mobile", ART / "lighthouse-mobile.json")
        summary = {"desktop": res_desk, "mobile": res_mob}
        (ART / "lighthouse-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
