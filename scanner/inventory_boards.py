"""Build 24 x 72 in inventory boards for Big Thunder Marine.

Uses the same WARP10 / coasttechnology.org JSON feed as scanner/dealers/big_thunder_marine.py.
All three locations are combined; each card shows its location.

Output (boards/), each file is one 24 in wide x 72 in tall board:
  BTM_NEW_Board_1_of_N.pdf ...        new boats
  BTM_PRE-OWNED_Board_1_of_N.pdf ...  pre-owned boats
  photo_check.json                    which photo each boat uses

Layout: 4 cards across. Boats flow in one continuous grid, ordered by category and then price (high to low).
Each photo box is 4:3 and shows the WHOLE listing photo (nothing cropped). If a photo is not 4:3, the
leftover space is filled with a blurred copy of the same photo, so there are no grey or white bars.
Photos are turned upright using their embedded rotation (EXIF) tag, so phone photos are not sideways.
Photo rule: the listing's own `display_image`. If that file is a small/low-resolution image (under
MIN_W px wide), the next images in the SAME listing's gallery (up to 5) are tried and the first
large one is used; if none is large, the largest one is used and scaled up to fill the box.
Boards for a condition are balanced so each has about the same number of boats, and the rows are spaced
to fill each board top to bottom.
Price rule: shows MSRP (struck through) when the feed lists one, next to the current price.
"""
from __future__ import annotations
import glob, io, json, math, os, re, sys, time
import requests
from PIL import Image, ImageFilter, ImageOps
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
TW, TH = 1400, 1050
MIN_W, MIN_H = 900, 600
MAX_TRY = 6
_PHOTO_CACHE: dict[str, tuple] = {}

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

def candidate_images(it):
    """The listing's OWN photos in priority order: display_image first, then its own gallery."""
    out = []
    disp = it.get("display_image")
    if isinstance(disp, str) and disp.startswith("http"): out.append(disp)
    for im in (it.get("images") or []):
        u = im.get("url") if isinstance(im, dict) else None
        if isinstance(u, str) and u.startswith("http") and u not in out: out.append(u)
    return out[:MAX_TRY]

def fit_whole(im):
    """Return a 4:3 image showing the whole photo (scaled up if small); leftover space is a blurred copy."""
    w, h = im.size
    if abs((w / h) - (TW / TH)) < 0.03:
        return ImageOps.fit(im, (TW, TH), Image.LANCZOS)
    bg = ImageOps.fit(im, (TW // 8, TH // 8), Image.BILINEAR).filter(ImageFilter.GaussianBlur(3)).resize((TW, TH), Image.BILINEAR)
    fg = ImageOps.contain(im, (TW, TH), Image.LANCZOS)
    bg.paste(fg, ((TW - fg.width) // 2, (TH - fg.height) // 2))
    return bg

def load_image(session, url):
    r = session.get(url, headers={"User-Agent": HEADERS["User-Agent"], "Referer": HEADERS["Referer"]}, timeout=30)
    r.raise_for_status()
    im = Image.open(io.BytesIO(r.content))
    try:
        im = ImageOps.exif_transpose(im)
    except Exception as e:
        print("rotation check failed", url, e, file=sys.stderr)
    return im.convert("RGB")

def photo_bytes(session, urls):
    """Return (jpeg_bytes, url_used, (w, h)) using the first large image among the listing's own photos."""
    key = urls[0]
    if key in _PHOTO_CACHE: return _PHOTO_CACHE[key]
    best, best_url = None, None
    for u in urls:
        try:
            im = load_image(session, u)
        except Exception as e:
            print("photo failed", u, e, file=sys.stderr); continue
        if best is None or im.width * im.height > best.width * best.height:
            best, best_url = im, u
        if im.width >= MIN_W and im.height >= MIN_H:
            best, best_url = im, u
            break
    res = (None, None, None)
    if best is not None:
        buf = io.BytesIO(); fit_whole(best).save(buf, "JPEG", quality=85)
        res = (buf.getvalue(), best_url, best.size)
    _PHOTO_CACHE[key] = res
    return res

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
        cands = candidate_images(it)
        ptxt, pval = price_of(it)
        rows.append(dict(loc=loc, cond=cond, cat=cat, title=title, stock=stock, price=ptxt, msrp=msrp_of(it, pval),
                         cands=cands, n_images=len(it.get("images") or []),
                         sort=pval or (it.get("price_msrp") or 0)))
    return rows

def build(rows, base, cond, sess, used):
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
    y_title = H - M - lh - 50
    y0 = y_title - 40
    avail = y0 - M
    total = len(sub)

    pw = cw - 8 * s
    PH = pw * TH / TW
    ch = 4 * s + PH + 46 * s

    items = []
    for cat in CATS:
        items.extend(sorted([r for r in sub if r["cat"] == cat], key=lambda r: -float(r["sort"] or 0)))

    max_rows = max(1, int((avail + gap) // (ch + gap)))
    n_boards = max(1, math.ceil(math.ceil(len(items) / cols) / max_rows))
    base_n, extra = divmod(len(items), n_boards)
    sizes = [base_n + (1 if i < extra else 0) for i in range(n_boards)]
    files, pos = [], 0

    for b, size in enumerate(sizes):
        chunk = items[pos:pos + size]; pos += size
        if not chunk: continue
        nrows = math.ceil(len(chunk) / cols)
        vgap = gap if nrows < 2 else min(max((avail - nrows * ch) / (nrows - 1), gap), gap * 2.5)
        name = f"{base}_Board_{b + 1}_of_{n_boards}.pdf"
        c = canvas.Canvas(os.path.join(OUTDIR, name), pagesize=(W, H))
        c.drawImage(logo, (W - lw) / 2, H - M - lh, lw, lh, mask="auto")
        c.setFillColor(BLUE); c.setFont("Helvetica-Bold", 44)
        c.drawString(M, y_title, f"{label}  -  {total} BOATS")
        for idx, r in enumerate(chunk):
            rr, cc = divmod(idx, cols)
            x = M + cc * (cw + gap); y = y0 - rr * (ch + vgap)
            c.setLineWidth(1.5)
            c.setStrokeColor(colors.lightgrey); c.setFillColor(colors.white)
            c.roundRect(x, y - ch, cw, ch, 4 * s, fill=1)
            data, url_used, size_px = photo_bytes(sess, r["cands"]) if r["cands"] else (None, None, None)
            used.append({"stock": r["stock"], "title": r["title"], "file": fname(url_used), "used_gallery_pos": (r["cands"].index(url_used) if url_used in r["cands"] else None),
                         "px": list(size_px) if size_px else None, "n_images": r["n_images"]})
            px, py = x + 4 * s, y - 4 * s - PH
            if data:
                c.drawImage(ImageReader(io.BytesIO(data)), px, py, pw, PH)
            else:
                c.setFillColor(colors.HexColor("#e9eef4")); c.rect(px, py, pw, PH, stroke=0, fill=1)
                c.setFillColor(colors.grey); c.setFont("Helvetica", 7 * s); c.drawCentredString(x + cw / 2, py + PH / 2 - 3 * s, "NO PHOTO")
            base_y = py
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
    print(f"{len(items)} raw / {len(rows)} on boards; {sum(1 for r in rows if r['cands'])} with photos; "
          f"{sum(1 for r in rows if r['msrp'])} with MSRP; logo={os.path.basename(LOGO)}")
    os.makedirs(OUTDIR, exist_ok=True)
    if not rows: sys.exit("No rows - not overwriting existing boards")
    for old in glob.glob(os.path.join(OUTDIR, "*.pdf")) + glob.glob(os.path.join(OUTDIR, "debug_images.json")):
        os.remove(old)
    sess = requests.Session()
    used = []
    for cond, base in (("New", "BTM_NEW"), ("Pre-owned", "BTM_PRE-OWNED")):
        out = build(rows, base, cond, sess, used)
        print(f"{cond}: {len([r for r in rows if r['cond'] == cond])} boats -> {len(out)} board(s): {', '.join(out)}")
    with open(DEBUG, "w") as fh:
        json.dump(used, fh, separators=(",", ":"))
    small = [u for u in used if u["px"] and (u["px"][0] < MIN_W or u["px"][1] < MIN_H)]
    print(f"{len(small)} boats only have a small photo:", ", ".join(f"{u['stock']}({u['px'][0]}x{u['px'][1]})" for u in small))
