"""Build 24 x 72 in inventory boards for Big Thunder Marine.

Uses the same WARP10 / coasttechnology.org JSON feed as scanner/dealers/big_thunder_marine.py.
All three locations are combined; each card shows its location.

Output (boards/), each file is one 24 in wide x 72 in tall board:
  BTM_NEW_Board_1_of_N.pdf ...        new boats
  BTM_PRE-OWNED_Board_1_of_N.pdf ...  pre-owned boats
  photo_check.json                    which photo each boat uses

Layout: 4 cards across. Boats flow in one continuous grid grouped by category, each category starting
with a blue header tile inside the grid. If a condition needs more than one board, the rows are split
evenly and the cards are stretched so every board is filled top to bottom (no blank areas).
Photo rule: the listing's own `display_image`; else the first entry of its own `images` list.
Photos are scaled to COVER the whole photo box (centered crop).
Price rule: shows MSRP (struck through) when the feed lists one, next to the current price.
"""
from __future__ import annotations
import glob, io, json, math, os, re, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from PIL import Image
from reportlab.lib import colors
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
CATS = ["Center Console", "Bowrider", "Ski and Wakeboard", "Pontoon", "High Performance", "Cruiser",
        "Motor Yachts", "Catamaran", "Dual Console", "Cuddy Cabin", "PWC", "Other"]
CAT_ALIAS = {"express cruiser": "Cruiser", "deck boats": "Bowrider", "deck boat": "Bowrider", "tritoon": "Pontoon"}
SKIP_CLASS = {"boat trailer", "trailer", "suv", "convertible"}
SKIP_STATUS = {"sold", "production slot"}
BLUE, RED = colors.HexColor("#004A87"), colors.HexColor("#E2211C")
PAGE_W, PAGE_H = 24 * 72, 72 * 72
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
        im = Image.open(io.BytesIO(r.content)).convert("RGB"); im.thumbnail((1400, 1000))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=85); data = buf.getvalue()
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

def build(rows, base, cond, sess):
    """Write one PDF per board. Returns list of file names."""
    sub = [r for r in rows if r["cond"] == cond]
    if not sub: return []
    W, H = PAGE_W, PAGE_H
    M, cols, gap = 54, 4, 18
    cw = (W - 2 * M - gap * (cols - 1)) / cols
    s = cw / 169.0
    label = "NEW INVENTORY" if cond == "New" else "PRE-OWNED INVENTORY"
    logo = ImageReader(LOGO); lw0, lh0 = logo.getSize()
    lh = min((W - 2 * M) * lh0 / lw0, 330); lw = lh * lw0 / lh0
    stamp = datetime.now(ZoneInfo("America/Chicago")).strftime("%m/%d/%Y %I:%M %p CT")
    y_title = H - M - lh - 50
    y0 = y_title - 40
    avail = y0 - M
    total = len(sub)

    items = []
    for cat in CATS:
        g = sorted([r for r in sub if r["cat"] == cat], key=lambda r: -float(r["sort"] or 0))
        if not g: continue
        items.append(("hdr", cat, len(g)))
        items.extend(("card", r) for r in g)

    rows_total = math.ceil(len(items) / cols)
    max_rows = max(1, int((avail + gap) // (360 + gap)))
    n_boards = math.ceil(rows_total / max_rows)
    rows_per = math.ceil(rows_total / n_boards)
    ch = (avail - (rows_per - 1) * gap) / rows_per
    PH = ch - 50 * s
    cap = rows_per * cols
    files = []

    for b in range(n_boards):
        chunk = items[b * cap:(b + 1) * cap]
        if not chunk: continue
        name = f"{base}_Board_{b + 1}_of_{n_boards}.pdf"
        c = canvas.Canvas(os.path.join(OUTDIR, name), pagesize=(W, H))
        c.drawImage(logo, (W - lw) / 2, H - M - lh, lw, lh, mask="auto")
        c.setFillColor(BLUE); c.setFont("Helvetica-Bold", 44)
        c.drawString(M, y_title, f"{label}  -  {total} BOATS")
        c.setFont("Helvetica", 20); c.setFillColor(colors.grey)
        c.drawRightString(W - M, y_title, f"Updated {stamp}   |   Board {b + 1} of {n_boards}")
        nrows_here = math.ceil(len(chunk) / cols)
        for idx, it in enumerate(chunk):
            rr, cc = divmod(idx, cols)
            x = M + cc * (cw + gap); y = y0 - rr * (ch + gap)
            c.setLineWidth(1.5)
            if it[0] == "hdr":
                c.setFillColor(BLUE); c.setStrokeColor(BLUE); c.roundRect(x, y - ch, cw, ch, 4 * s, fill=1)
                c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 15 * s)
                t = it[1].upper()
                while stringWidth(t, "Helvetica-Bold", 15 * s) > cw - 14 * s and len(t) > 4: t = t[:-1]
                c.drawCentredString(x + cw / 2, y - ch / 2 + 2 * s, t)
                c.setFont("Helvetica", 10 * s)
                c.drawCentredString(x + cw / 2, y - ch / 2 - 14 * s, f"{it[2]} boat" + ("s" if it[2] != 1 else ""))
                c.setFillColor(RED); c.rect(x + cw / 2 - 18 * s, y - ch / 2 - 24 * s, 36 * s, 2 * s, stroke=0, fill=1)
                continue
            r = it[1]
            c.setStrokeColor(colors.lightgrey); c.setFillColor(colors.white)
            c.roundRect(x, y - ch, cw, ch, 4 * s, fill=1)
            data = photo_bytes(sess, r["img"]) if r["img"] else None
            px, py, pw, phh = x + 4 * s, y - 4 * s - PH, cw - 8 * s, PH
            if data:
                ph = ImageReader(io.BytesIO(data)); iw, ih = ph.getSize()
                sc = max(pw / iw, phh / ih); dw, dh = iw * sc, ih * sc
                c.saveState()
                p = c.beginPath(); p.rect(px, py, pw, phh); c.clipPath(p, stroke=0, fill=0)
                c.drawImage(ph, px + (pw - dw) / 2, py + (phh - dh) / 2, dw, dh)
                c.restoreState()
            else:
                c.setFillColor(colors.HexColor("#e9eef4")); c.rect(px, py, pw, phh, stroke=0, fill=1)
                c.setFillColor(colors.grey); c.setFont("Helvetica", 7 * s); c.drawCentredString(x + cw / 2, py + phh / 2 - 3 * s, "NO PHOTO")
            base_y = y - 4 * s - PH
            c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 8 * s)
            t = r["title"]
            while stringWidth(t, "Helvetica-Bold", 8 * s) > cw - 8 * s and len(t) > 4: t = t[:-2]
            if t != r["title"]: t = t.rstrip() + "..."
            c.drawString(x + 4 * s, base_y - 14 * s, t)
            c.setFillColor(RED if r["price"] != "Call for Price" else colors.black)
            c.setFont("Helvetica-Bold", 10 * s); c.drawString(x + 4 * s, base_y - 27 * s, r["price"])
            if r["msrp"]:
                txt = f"MSRP {r['msrp']}"
                c.setFillColor(colors.grey); c.setFont("Helvetica", 7.5 * s)
                tw = stringWidth(txt, "Helvetica", 7.5 * s); xr = x + cw - 4 * s
                c.drawRightString(xr, base_y - 27 * s, txt)
                if r["price"] != "Call for Price":
                    c.setStrokeColor(colors.grey); c.setLineWidth(1.2)
                    c.line(xr - tw, base_y - 24.5 * s, xr, base_y - 24.5 * s)
            c.setFillColor(colors.grey); c.setFont("Helvetica", 6.5 * s)
            c.drawString(x + 4 * s, base_y - 38 * s, f"Stock # {r['stock']}  |  {r['loc']}" if r["stock"] else r["loc"])
        c.showPage(); c.save()
        files.append(name)
    return files

if __name__ == "__main__":
    items = fetch_all()
    rows = prep(items)
    urls = [r["img"] for r in rows if r["img"]]
    print(f"{len(items)} raw / {len(rows)} on boards; {len(urls)} with photo URL; {len(set(urls))} distinct photo URLs; "
          f"{sum(1 for r in rows if r['msrp'])} with MSRP; logo={os.path.basename(LOGO)}")
    os.makedirs(OUTDIR, exist_ok=True)
    if not rows: sys.exit("No rows - not overwriting existing boards")
    with open(DEBUG, "w") as fh:
        json.dump([{"stock": r["stock"], "title": r["title"], "src": r["src"], "file": fname(r["img"]),
                    "n_images": r["n_images"], "first_file": r["first_file"]} for r in rows], fh, separators=(",", ":"))
    for old in glob.glob(os.path.join(OUTDIR, "*.pdf")) + glob.glob(os.path.join(OUTDIR, "debug_images.json")):
        os.remove(old)
    sess = requests.Session()
    for cond, base in (("New", "BTM_NEW"), ("Pre-owned", "BTM_PRE-OWNED")):
        out = build(rows, base, cond, sess)
        print(f"{cond}: {len([r for r in rows if r['cond'] == cond])} boats -> {len(out)} board(s): {', '.join(out)}")
