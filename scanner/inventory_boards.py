"""Build per-location New / Pre-owned inventory boards (with photos) for Big Thunder Marine.

Uses the same WARP10 / coasttechnology.org JSON feed as scanner/dealers/big_thunder_marine.py,
but keeps ALL three locations (Lake of the Ozarks, Key Harbor, Haulover Marine Center).
Output: boards/BTM_Inventory_Boards.pdf  (+ boards/debug_images.json for verification)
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
LOGO = os.path.join(HERE, "..", "email-assets", "btm-logo-email.png")
OUT = os.path.join(HERE, "..", "boards", "BTM_Inventory_Boards.pdf")
DEBUG = os.path.join(HERE, "..", "boards", "debug_images.json")
LOCATIONS = ["Lake of the Ozarks", "Key Harbor", "Haulover Marine Center"]
CATS = ["Center Console", "Bowrider", "Ski and Wakeboard", "Pontoon", "High Performance", "Cruiser",
        "Motor Yachts", "Catamaran", "Dual Console", "Cuddy Cabin", "PWC", "Other"]
CAT_ALIAS = {"express cruiser": "Cruiser", "deck boats": "Bowrider", "deck boat": "Bowrider", "tritoon": "Pontoon"}
SKIP_CLASS = {"boat trailer", "trailer", "suv", "convertible"}
SKIP_STATUS = {"sold", "production slot"}
BLUE, RED = colors.HexColor("#004A87"), colors.HexColor("#E2211C")
IMG_RE = re.compile(r"^https?://\S+\.(?:jpe?g|png|webp)(?:\?\S*)?$", re.I)
# image URLs that belong to the dealer / location / make (logos), not to the boat itself
BAD_RE = re.compile(r"company|location|make|logo|dealer|brand|icon|placeholder|no-?image|coming|avatar|banner", re.I)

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

def find_image(it):
    """Return (url, json_path) of the listing's OWN primary photo, ignoring logos/dealer/make images."""
    cands = []
    def walk(n, path):
        if isinstance(n, dict):
            for k, v in n.items(): walk(v, f"{path}.{k}")
        elif isinstance(n, list):
            for i, v in enumerate(n): walk(v, f"{path}[{i}]")
        elif isinstance(n, str) and IMG_RE.match(n):
            fname = n.rsplit("/", 1)[-1]
            if BAD_RE.search(path) or BAD_RE.search(fname): return
            p = path.lower(); score = 0
            if re.search(r"primary|main|featured|cover|hero|first", p): score -= 3
            if re.search(r"image|photo|media|picture", p): score -= 1
            if re.search(r"large|original|full|medium", p): score -= 1
            if re.search(r"thumb|small|icon|tiny", p): score += 2
            if re.search(r"\[0\]", p): score -= 1
            cands.append((score, len(cands), n, path))
    walk(it, "")
    if not cands: return None, None
    best = sorted(cands)[0]
    return best[2], best[3]

def get_photo(session, url):
    try:
        r = session.get(url, headers={"User-Agent": HEADERS["User-Agent"], "Referer": HEADERS["Referer"]}, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB"); im.thumbnail((520, 360))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=80); buf.seek(0)
        return ImageReader(buf)
    except Exception as e:
        print("photo failed", url, e, file=sys.stderr); return None

def price_of(it):
    for k in ("price_lowest", "price_current", "price_msrp"):
        v = it.get(k)
        if isinstance(v, (int, float)) and v > 0: return f"${v:,.0f}"
    return "Call for Price"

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
        if re.search(r"dock|trailer", title, re.I): continue
        stock = str(it.get("stock_number") or it.get("stock") or it.get("stock_no") or "")
        img, img_path = find_image(it)
        rows.append(dict(loc=loc, cond=cond, cat=cat, title=title, stock=stock, price=price_of(it),
                         img=img, img_path=img_path,
                         sort=it.get("price_lowest") or it.get("price_current") or 0))
    return rows

def build(rows):
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    W, H = letter; M = 30; cols = 3; gap = 10
    cw = (W - 2 * M - gap * (cols - 1)) / cols; ch = 118
    logo = ImageReader(LOGO); lw0, lh0 = logo.getSize(); lw = W - 2 * M; lh = min(lw * lh0 / lw0, 70)
    lw = lh * lw0 / lh0
    stamp = datetime.now(ZoneInfo("America/Chicago")).strftime("%m/%d/%Y %I:%M %p CT")
    c = canvas.Canvas(OUT, pagesize=letter); sess = requests.Session()
    def header(loc, sub):
        c.drawImage(logo, (W - lw) / 2, H - M - lh, lw, lh, mask="auto")
        y = H - M - lh - 18
        c.setFillColor(BLUE); c.setFont("Helvetica-Bold", 15); c.drawString(M, y, f"{loc} - {sub}")
        c.setFont("Helvetica", 8); c.setFillColor(colors.grey); c.drawRightString(W - M, y, f"Updated {stamp}")
        return y - 14
    for loc in LOCATIONS:
        for cond in ("New", "Pre-owned"):
            sub = [r for r in rows if r["loc"] == loc and r["cond"] == cond]
            if not sub: continue
            y = header(loc, f"{cond} Inventory")
            for cat in CATS:
                g = sorted([r for r in sub if r["cat"] == cat], key=lambda r: -float(r["sort"] or 0))
                if not g: continue
                if y - 22 - ch < M: c.showPage(); y = header(loc, f"{cond} Inventory (cont.)")
                c.setFillColor(BLUE); c.rect(M, y - 14, W - 2 * M, 14, stroke=0, fill=1)
                c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 9)
                c.drawString(M + 5, y - 10.5, f"{cat.upper()}  ({len(g)})"); y -= 20
                for i in range(0, len(g), cols):
                    if y - ch < M: c.showPage(); y = header(loc, f"{cond} Inventory (cont.)")
                    for j, r in enumerate(g[i:i + cols]):
                        x = M + j * (cw + gap)
                        c.setStrokeColor(colors.lightgrey); c.setFillColor(colors.white)
                        c.roundRect(x, y - ch, cw, ch, 4, fill=1)
                        ph = get_photo(sess, r["img"]) if r["img"] else None
                        px, py, pw, phh = x + 4, y - 4 - 70, cw - 8, 70
                        if ph:
                            iw, ih = ph.getSize(); sc = min(pw / iw, phh / ih)
                            c.drawImage(ph, px + (pw - iw * sc) / 2, py + (phh - ih * sc) / 2, iw * sc, ih * sc)
                        else:
                            c.setFillColor(colors.HexColor("#e9eef4")); c.rect(px, py, pw, phh, stroke=0, fill=1)
                            c.setFillColor(colors.grey); c.setFont("Helvetica", 7); c.drawCentredString(x + cw / 2, py + 33, "NO PHOTO")
                        c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 8)
                        t = r["title"]
                        while stringWidth(t, "Helvetica-Bold", 8) > cw - 8 and len(t) > 4: t = t[:-2]
                        if t != r["title"]: t = t.rstrip() + "..."
                        c.drawString(x + 4, y - 86, t)
                        c.setFillColor(RED if r["price"] != "Call for Price" else colors.black)
                        c.setFont("Helvetica-Bold", 10); c.drawString(x + 4, y - 99, r["price"])
                        c.setFillColor(colors.grey); c.setFont("Helvetica", 6.5)
                        c.drawString(x + 4, y - 110, f"Stock # {r['stock']}" if r["stock"] else "")
                    y -= ch + 6
                y -= 4
            c.showPage()
    c.save()

if __name__ == "__main__":
    items = fetch_all()
    if items: print("sample keys:", sorted(items[0].keys()))
    rows = prep(items)
    urls = [r["img"] for r in rows if r["img"]]
    print(f"{len(items)} raw / {len(rows)} on boards; {len(urls)} with photo URL; {len(set(urls))} distinct photo URLs")
    os.makedirs(os.path.dirname(DEBUG), exist_ok=True)
    with open(DEBUG, "w") as fh:
        json.dump({"first_listing_sample": json.loads(json.dumps(items[0], default=str)) if items else None,
                   "images": [{k: r[k] for k in ("stock", "title", "img", "img_path")} for r in rows]}, fh, indent=1)
    if not rows: sys.exit("No rows - not overwriting existing boards")
    build(rows); print("wrote", OUT)
