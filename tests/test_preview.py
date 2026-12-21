"""Preview: offline vendored assets, payload integrity, overlays present."""
import json

from argus.preview import build_preview


def test_preview_offline_and_payload(world_pkg):
    w, wd = world_pkg
    out = build_preview(w, wd)
    assert (out / "vendor" / "three.module.min.js").is_file()
    assert (out / "vendor" / "OrbitControls.js").is_file()
    html = (out / "index.html").read_text("utf-8")
    assert "cdn." not in html and "https://" not in html  # fully offline
    payload = json.loads(html.split('id="payload">')[1].split("</script>")[0])
    assert payload["heightfield"]["rows"] == 257
    assert len(payload["lanes"]) == len(w.road_network().lanes)
    assert payload["obstacles"], "obstacle envelopes required"
    assert payload["trajectory"]
    app = (out / "app.js").read_text("utf-8")
    for feature in ("Lane boundaries", "Centerline direction", "obstacle envelopes", "top 2D"):
        assert feature in app
