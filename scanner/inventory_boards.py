"""Build inventory boards (with photos) for Big Thunder Marine.

Uses the same WARP10 / coasttechnology.org JSON feed as scanner/dealers/big_thunder_marine.py,
but keeps ALL three locations (Lake of the Ozarks, Key Harbor, Haulover Marine Center).

Output (boards/):
  BTM_<Location>_NEW.pdf and BTM_<Location>_PRE-OWNED.pdf   (one per location and condition)
  BTM_Inventory_Boards.pdf                                   (everything in one file)
  photo_check.json                                           (which photo each boat uses)

Photo rule: the listing's own `display_image`; else the first entry of its own `images` list.
Photos are scaled to COVER the whole photo box (centered crop), so there are no grey bars.
Price rule: shows MSRP (struck through) when the feed lists one, next to the current price.
"""
from __future__ import annotations
import io, json, os, re, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

API = "https://inventory.coasttechnology.org/api/v3/inventory/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
           "Referer": "https://bigthundermarine.com/", "Accept": "application/json"}
HERE = os.path.dirname(__file__)
_LOGO_MAIN = os.path.join(HERE, "..", "email-assets", "Big Thunder Marine logo Revised.png")
_LOGO_FALLBACK = os.path.join(HERE, "..", "email-assets", "btm-logo-email.png")
LOGO = _LOGO_MAIN if os.path.exists(_LOGO_MAIN) else _LOGO_FALLBACK
OUTDIR = os.path.join(HERE, "..", "boards")
DEBUG = os.path.join(OUTDIR, "photo_check.json")
LOCATIONS = ["Lake of the Ozarks", "Key Harbor", "Haulover Marine Center"]
CONDS = ["New", "Pre-owned"]
CATS = ["Center Console", "Bowrider", "Ski and Wakeboard", "Pontoon", "High Performance", "Cruiser",
        "Motor Yachts", "Catamaran", "Dual Console", "Cuddy Cabin", "PWC", "Other"]
CAT_ALIAS = {"express cruiser": "Cruiser", "deck boats": "Bowrider", "deck boat": "Bowrider", "tritoon": "Pontoon"}
SKIP_CLASS = {"boat trailer", "trailer", "suv", "convertible"}
SKIP_STATUS = {"sold", "production slot"}
BLUE, RED = colors.HexColor("#004A87"), colors.HexColor("#E2211C")
_PHOTO_CACHE: dict[str, bytes | None] = {}

def fetch_all():
    items, page, seen = [], 1, set()
    with requests.Session() as s:
        while page <= 40:
            r = s.get(API, headers=HEADERS, timeout=30, params={
                "filters[$and][0][displayOnWebsite][$eq]": "true", "sort[0]": "lot_status:asc",
                "sort[1]": "price_lowest:desc", "per_page": "50", "page": str(page),
                "company[0]": "72", "withUnitData": "1"})
            r.raise_for_status()
            d = r.json(); batch = d.get("data") or []
            if not batch: break
            for it in batch:
                if it.get("id") not in seen:
                    seen.add(it.get("id")); items.append(it)
            pg = d.get("pagination") or {}
            if pg.get("current_page", page) >= pg.get("last_page", page): break
            page += 1; time.sleep(0.2)
    return items

def fname(u):
    return (u or "").rsplit("/", 1)[-1]

def find_image(it):
    """Return (url, source) for the listing's OWN photo: display_image, else images[0].url."""
    disp = it.get("display_image")
    if isinstance(disp, str) and disp.startswith("http"):
        return disp, "display_image"
    for im in (it.get("images") or []):
        if isinstance(im, dict) and isinstance(im.get("url"), str) and im["url"].startswith("http"):
            return im["url"], "images[0].url"
    return None, None

def photo_bytes(session, url):
    if url in _PHOTO_CACHE: return _PHOTO_CACHE[url]
    data = None
    try:
        r = session.get(url, headers={"User-Agent": HEADERS["User-Agent"], "Referer": HEADERS["Referer"]}, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB"); im.thumbnail((700, 500))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=82); data = buf.getvalue()
    except Exception as e:
        print("photo failed", url, e, file=sys.stderr)
    _PHOTO_CACHE[url] = data
    return data

def money(v):
    return f"${v:,.0f}"

def price_of(it):
    for k in ("price_lowest", "price_current", "price_msrp"):
        v = it.get(k)
        if isinstance(v, (int, float)) and v > 0: return money(v), float(v)
    return "Call for Price", 0.0

def msrp_of(it, price_val):
    v = it.get("price_msrp")
    if isinstance(v, (int, float)) and v > 0 and (price_val == 0 or v > price_val + 0.5):
        return money(v)
    return None

def nm(x, *path):
    for p in path:
        x = (x or {}).get(p) if isinstance(x, dict) else None
    return (x or "").strip() if isinstance(x, str) else ""

def prep(items):
    rows = []
    for it in items:
        status = (it.get("lot_status") or "").strip()
        sl = status.lower()
        cls = nm(it, "unit_classification", "name")
        if sl in SKIP_STATUS or "pending" in sl or cls.lower() in SKIP_CLASS: continue
        loc = nm(it, "company_location", "name")
        if loc not in LOCATIONS: continue
        cond = "New" if "new" in nm(it, "condition", "name").lower() else "Pre-owned"
        cat = CAT_ALIAS.get(cls.lower(), cls) or "Other"
        if cat not in CATS: cat = "Other"
        title = re.sub(r"\s+", " ", (it.get("title") or "").strip())
        if not title:
            title = re.sub(r"\s+", " ", " ".join(str(x) for x in (it.get("year"), nm(it, "unit_make", "name"), nm(it, "unit_model", "name")) if x)).strip()
        if re.search(r"dock|trailer", title, re.I): continue
        stock = str(it.get("stock_number") or "")
        img, src = find_image(it)
        imgs = [i.get("url") for i in (it.get("images") or []) if isinstance(i, dict)]
        ptxt, pval = price_of(it)
        rows.append(dict(loc=loc, cond=cond, cat=cat, title=title, stock=stock, price=ptxt, msrp=msrp_of(it, pval),
                         img=img, src=src, n_images=len(imgs), first_file=fname(imgs[0]) if imgs else None,
                         sort=pval or (it.get("price_msrp") or 0)))
    return rows

def build(rows, path, locs, conds):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    W, H = letter; M = 30; cols = 3; gap = 10
    cw = (W - 2 * M - gap * (cols - 1)) / cols; ch = 150; PH = 100
    logo = ImageReader(LOGO); lw0, lh0 = logo.getSize(); lw = W - 2 * M; lh = min(lw * lh0 / lw0, 70)
    lw = lh * lw0 / lh0
    stamp = datetime.now(ZoneInfo("America/Chicago")).strftime("%m/%d/%Y %I:%M %p CT")
    c = canvas.Canvas(path, pagesize=letter); sess = requests.Session()
    def header(loc, sub):
        c.drawImage(logo, (W - lw) / 2, H - M - lh, lw, lh, mask="auto")
        y = H - M - lh - 18
        c.setFillColor(BLUE); c.setFont("Helvetica-Bold", 15); c.drawString(M, y, f"{loc} - {sub}")
        c.setFont("Helvetica", 8); c.setFillColor(colors.grey); c.drawRightString(W - M, y, f"Updated {stamp}")
        return y - 14
    pages = 0
    for loc in locs:
        for cond in conds:
            sub = [r for r in rows if r["loc"] == loc and r["cond"] == cond]
            if not sub: continue
            label = "New Inventory" if cond == "New" else "Pre-Owned Inventory"
            y = header(loc, label); pages += 1
            for cat in CATS:
                g = sorted([r for r in sub if r["cat"] == cat], key=lambda r: -float(r["sort"] or 0))
                if not g: continue
                if y - 22 - ch < M: c.showPage(); y = header(loc, label + " (cont.)")
                c.setFillColor(BLUE); c.rect(M, y - 14, W - 2 * M, 14, stroke=0, fill=1)
                c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 9)
                c.drawString(M + 5, y - 10.5, f"{cat.upper()}  ({len(g)})"); y -= 20
                for i in range(0, len(g), cols):
                    if y - ch < M: c.showPage(); y = header(loc, label + " (cont.)")
                    for j, r in enumerate(g[i:i + cols]):
                        x = M + j * (cw + gap)
                        c.setStrokeColor(colors.lightgrey); c.setFillColor(colors.white)
                        c.roundRect(x, y - ch, cw, ch, 4, fill=1)
                        data = photo_bytes(sess, r["img"]) if r["img"] else None
                        px, py, pw, phh = x + 4, y - 4 - PH, cw - 8, PH
                        if data:
                            ph = ImageReader(io.BytesIO(data)); iw, ih = ph.getSize()
                            sc = max(pw / iw, phh / ih)
                            dw, dh = iw * sc, ih * sc
                            c.saveState()
                            p = c.beginPath(); p.rect(px, py, pw, phh); c.clipPath(p, stroke=0, fill=0)
                            c.drawImage(ph, px + (pw - dw) / 2, py + (phh - dh) / 2, dw, dh)
                            c.restoreState()
                        else:
                            c.setFillColor(colors.HexColor("#e9eef4")); c.rect(px, py, pw, phh, stroke=0, fill=1)
                            c.setFillColor(colors.grey); c.setFont("Helvetica", 7); c.drawCentredString(x + cw / 2, py + phh / 2 - 3, "NO PHOTO")
                        c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 8)
                        t = r["title"]
                        while stringWidth(t, "Helvetica-Bold", 8) > cw - 8 and len(t) > 4: t = t[:-2]
                        if t != r["title"]: t = t.rstrip() + "..."
                        c.drawString(x + 4, y - 4 - PH - 14, t)
                        c.setFillColor(RED if r["price"] != "Call for Price" else colors.black)
                        c.setFont("Helvetica-Bold", 10); c.drawString(x + 4, y - 4 - PH - 27, r["price"])
                        if r["msrp"]:
                            txt = f"MSRP {r['msrp']}"
                            c.setFillColor(colors.grey); c.setFont("Helvetica", 7.5)
                            tw = stringWidth(txt, "Helvetica", 7.5); xr = x + cw - 4
                            c.drawRightString(xr, y - 4 - PH - 27, txt)
                            if r["price"] != "Call for Price":
                                c.setStrokeColor(colors.grey); c.line(xr - tw, y - 4 - PH - 24.5, xr, y - 4 - PH - 24.5)
                        c.setFillColor(colors.grey); c.setFont("Helvetica", 6.5)
                        c.drawString(x + 4, y - 4 - PH - 38, f"Stock # {r['stock']}" if r["stock"] else "")
                    y -= ch + 6
                y -= 4
            c.showPage()
    if pages: c.save()
    return pages

def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")

if __name__ == "__main__":
    items = fetch_all()
    rows = prep(items)
    urls = [r["img"] for r in rows if r["img"]]
    print(f"{len(items)} raw / {len(rows)} on boards; {len(urls)} with photo URL; {len(set(urls))} distinct photo URLs; "
          f"{sum(1 for r in rows if r['msrp'])} with MSRP; logo={os.path.basename(LOGO)}")
    os.makedirs(OUTDIR, exist_ok=True)
    with open(DEBUG, "w") as fh:
        json.dump([{"stock": r["stock"], "title": r["title"], "src": r["src"], "file": fname(r["img"]),
                    "n_images": r["n_images"], "first_file": r["first_file"]} for r in rows], fh, separators=(",", ":"))
    if not rows: sys.exit("No rows - not overwriting existing boards")
    for loc in LOCATIONS:
        for cond in CONDS:
            name = f"BTM_{slug(loc)}_{'NEW' if cond == 'New' else 'PRE-OWNED'}.pdf"
            n = build(rows, os.path.join(OUTDIR, name), [loc], [cond])
            print("wrote" if n else "skipped (no boats)", name)
    build(rows, os.path.join(OUTDIR, "BTM_Inventory_Boards.pdf"), LOCATIONS, CONDS)
    print("wrote BTM_Inventory_Boards.pdf")
