import threading, functools, http.server, time
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path("worlds/road_demo/preview").resolve()
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8077), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
errors = []
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page(viewport={"width": 1400, "height": 900})
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("http://127.0.0.1:8077/index.html")
    pg.wait_for_load_state("networkidle")
    pg.wait_for_timeout(1500)
    pg.screenshot(path=".agent-workbench/preview_3d.png")
    pg.click("text=Switch to top 2D view")
    pg.wait_for_timeout(600)
    pg.screenshot(path=".agent-workbench/preview_top.png")
    b.close()
srv.shutdown()
print("console errors:", errors if errors else "none")
