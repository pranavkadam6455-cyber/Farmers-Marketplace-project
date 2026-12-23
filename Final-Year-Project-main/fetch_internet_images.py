"""
Fetches real product photographs from Wikipedia / Wikimedia Commons for every product
in Farmers Market Place and saves them locally into static/products/web/.
Also updates static/products/web/manifest.json and the SQL products table.
"""
import concurrent.futures
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request

from db import get_connection, db_transaction

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_IMG_DIR = os.path.join(BASE_DIR, "static", "products", "web")
MANIFEST_PATH = os.path.join(WEB_IMG_DIR, "manifest.json")
HEADERS = {"User-Agent": "FarmersMarketPlaceBot/1.0 (https://localhost; educational-project)"}

# Map APMC/Indian agricultural terms to clean Wikipedia article titles for accurate photos
TITLE_HINTS = {
    "bhindi(ladies finger)": "Okra",
    "bottle gourd": "Calabash",
    "tender bottle gourd (lauki)": "Calabash",
    "bitter gourd": "Momordica charantia",
    "ashgourd": "Winter melon",
    "ridgeguard(tori)": "Luffa",
    "snakeguard": "Trichosanthes cucumerina",
    "sponge gourd": "Luffa aegyptiaca",
    "pointed gourd (parval)": "Trichosanthes dioica",
    "little gourd (kundru)": "Coccinia grandis",
    "round gourd": "Praecitrullus fistulosus",
    "tinda": "Praecitrullus fistulosus",
    "brinjal": "Eggplant",
    "cabbage": "Cabbage",
    "fresh green cabbage (kobi)": "Cabbage",
    "cauliflower": "Cauliflower",
    "cucumbar(kheera)": "Cucumber",
    "arhar (tur/red gram)(whole)": "Pigeon pea",
    "arhar dal(tur dal)": "Pigeon pea",
    "unpolished arhar tur dal": "Pigeon pea",
    "bengal gram(gram)(whole)": "Chickpea",
    "bengal gram dal (chana dal)": "Chickpea",
    "kabuli chana(chickpeas-white)": "Chickpea",
    "black gram (urd beans)(whole)": "Vigna mungo",
    "black gram dal (urd dal)": "Vigna mungo",
    "green gram (moong)(whole)": "Mung bean",
    "green gram dal (moong dal)": "Mung bean",
    "lentil (masur)(whole)": "Lentil",
    "masur dal": "Lentil",
    "cowpea (lobia/karamani)": "Cowpea",
    "cowpea(veg)": "Cowpea",
    "kulthi(horse gram)": "Macrotyloma uniflorum",
    "moath dal": "Moth bean",
    "mataki": "Moth bean",
    "alasande gram": "Cowpea",
    "bajra(pearl millet/cumbu)": "Pearl millet",
    "hybrid cumbu": "Pearl millet",
    "t.v. cumbu": "Pearl millet",
    "jowar(sorghum)": "Sorghum",
    "ragi (finger millet)": "Finger millet",
    "foxtail millet(navane)": "Foxtail millet",
    "kodo millet(varagu)": "Kodo millet",
    "thinai (italian millet)": "Foxtail millet",
    "barley (jau)": "Barley",
    "paddy(dhan)(basmati)": "Basmati",
    "paddy(dhan)(common)": "Rice",
    "wheat atta": "Atta flour",
    "sharbati whole wheat": "Wheat",
    "golden wheat grain": "Wheat",
    "gur(jaggery)": "Jaggery",
    "chikoos(sapota)": "Manilkara zapota",
    "custard apple (sharifa)": "Sugar-apple",
    "seetapal": "Sugar-apple",
    "karbuja(musk melon)": "Muskmelon",
    "mousambi(sweet lime)": "Citrus limetta",
    "jamun(narale hannu)": "Syzygium cumini",
    "amla(nelli kai)": "Phyllanthus emblica",
    "drumstick": "Moringa oleifera",
    "elephant yam (suran)": "Amorphophallus paeoniifolius",
    "amphophalus": "Amorphophallus paeoniifolius",
    "colacasia": "Taro",
    "cluster beans": "Guar",
    "guar": "Guar",
    "guar seed(cluster beans seed)": "Guar",
    "french beans (frasbean)": "Green bean",
    "indian beans (seam)": "Lablab",
    "chapparad avare": "Lablab",
    "green avare (w)": "Lablab",
    "surat beans (papadi)": "Lablab",
    "cummin seed(jeera)": "Cumin",
    "ajwan": "Ajwain",
    "soanf": "Fennel",
    "suva (dill seed)": "Dill",
    "methi seeds": "Fenugreek",
    "methi(leaves)": "Fenugreek",
    "mint(pudina)": "Mentha",
    "coriander(leaves)": "Coriander",
    "corriander seed": "Coriander",
    "cinamon(dalchini)": "Cinnamon",
    "cardamoms": "Cardamom",
    "turmeric (raw)": "Turmeric",
    "ginger(dry)": "Ginger",
    "ginger(green)": "Ginger",
    "green chilli": "Chili pepper",
    "chili red": "Chili pepper",
    "dry chillies": "Chili pepper",
    "spicy fresh green chilli": "Chili pepper",
    "chilly capsicum": "Bell pepper",
    "capsicum": "Bell pepper",
    "sesamum(sesame,gingelly,til)": "Sesame",
    "gingelly oil": "Sesame oil",
    "ground nut seed": "Peanut",
    "groundnut": "Peanut",
    "groundnut (split)": "Peanut",
    "groundnut pods (raw)": "Peanut",
    "soyabean": "Soybean",
    "farm roasted soyabean": "Soybean",
    "fresh a2 gir cow milk": "Milk",
    "organic buffalo whole milk": "Buffalo milk",
    "pure bilona desi ghee": "Ghee",
    "farm fresh malai paneer": "Paneer",
    "traditional matka curd (dahi)": "Dahi (curd)",
    "cultured white farm butter": "Butter",
    "spiced farm chaas (buttermilk)": "Chaas",
    "fresh farm khoya (mawa)": "Khoa",
    "sabu dan": "Sago",
    "rajgir": "Amaranth",
    "isabgul (psyllium)": "Psyllium",
    "arecanut(betelnut/supari)": "Areca nut",
    "betal leaves": "Betel",
    "fresh farm potatoes": "Potato",
    "organic red carrots": "Carrot",
    "baby sweet carrots": "Carrot",
    "vine-ripened tomatoes": "Tomato",
    "himachal fresh apples": "Apple",
    "premium basmati rice": "Basmati",
    "sweet golden pineapple": "Pineapple",
    "tender green coconut": "Coconut",
    "sweet farm green peas": "Pea",
    "green peas": "Pea",
    "peas wet": "Pea",
    "peas(dry)": "Pea",
    "field pea": "Pea",
    "white peas": "Pea",
    "onion green": "Scallion",
    "raddish": "Radish",
    "knool khol": "Kohlrabi",
    "mashrooms": "Mushroom",
    "cashewnuts": "Cashew",
    "almond(badam)": "Almond",
    "dry grapes": "Raisin",
    "niger seed (ramtil)": "Guizotia abyssinica",
    "taramira": "Eruca vesicaria",
    "mahua": "Madhuca longifolia",
    "mahua seed(hippe seed)": "Madhuca longifolia",
    "tapioca": "Cassava",
    "yam (ratalu)": "Yam (vegetable)",
    "suvarna gadde": "Amorphophallus paeoniifolius",
    "chow chow": "Chayote",
    "seemebadnekai": "Chayote",
    "thondekai": "Coccinia grandis",
    "kartali (kantola)": "Momordica dioica",
    "long melon(kakri)": "Armenian cucumber",
    "leafy vegetable": "Leaf vegetable",
    "season leaves": "Leaf vegetable",
}


def _clean_search_term(product_name: str) -> str:
    raw = product_name.replace("Farm Fresh ", "").strip()
    low = product_name.lower().strip()
    if low in TITLE_HINTS:
        return TITLE_HINTS[low]
    raw_low = raw.lower().strip()
    if raw_low in TITLE_HINTS:
        return TITLE_HINTS[raw_low]
    # Remove parenthetical hints for general Wikipedia lookup
    cleaned = re.sub(r"\([^)]*\)", "", raw).strip()
    return cleaned or raw


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    digest = hashlib.md5(name.encode("utf-8")).hexdigest()[:6]
    return f"{slug[:40]}-{digest}"


def _fetch_json(url: str):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _query_wikipedia_batch(titles: list[str]) -> dict[str, str]:
    joined = "|".join(titles)
    url = (
        "https://en.wikipedia.org/w/api.php?"
        + urllib.parse.urlencode(
            {
                "action": "query",
                "titles": joined,
                "prop": "pageimages",
                "format": "json",
                "pithumbsize": "500",
                "redirects": "1",
            }
        )
    )
    data = _fetch_json(url)
    query = data.get("query", {})
    norm_map = {n["from"]: n["to"] for n in query.get("normalized", [])}
    redir_map = {r["from"]: r["to"] for r in query.get("redirects", [])}

    page_thumbs = {}
    for page in query.get("pages", {}).values():
        thumb = page.get("thumbnail", {}).get("source")
        if thumb:
            page_thumbs[page["title"]] = thumb

    out = {}
    for t in titles:
        cur = norm_map.get(t, t)
        cur = redir_map.get(cur, cur)
        if cur in page_thumbs:
            out[t] = page_thumbs[cur]
    return out


def _search_commons_image(term: str) -> str:
    # Fallback: search Wikipedia first, then Wikimedia Commons File namespace
    url = (
        "https://en.wikipedia.org/w/api.php?"
        + urllib.parse.urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": term,
                "gsrlimit": "3",
                "prop": "pageimages",
                "format": "json",
                "pithumbsize": "500",
            }
        )
    )
    data = _fetch_json(url)
    for page in data.get("query", {}).get("pages", {}).values():
        thumb = page.get("thumbnail", {}).get("source")
        if thumb:
            return thumb

    c_url = (
        "https://commons.wikimedia.org/w/api.php?"
        + urllib.parse.urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{term} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": "3",
                "prop": "imageinfo",
                "iiprop": "url|mime",
                "iiurlwidth": "500",
                "format": "json",
            }
        )
    )
    cdata = _fetch_json(c_url)
    for page in cdata.get("query", {}).get("pages", {}).values():
        infos = page.get("imageinfo", [])
        if infos:
            info = infos[0]
            if info.get("mime", "").startswith("image/"):
                return info.get("thumburl") or info.get("url", "")
    return ""


def _download_image(item):
    prod_id, prod_name, thumb_url = item
    if not thumb_url:
        return prod_id, prod_name, None
    ext = ".png" if thumb_url.lower().endswith(".png") else ".jpg"
    fname = f"{_slugify(prod_name)}{ext}"
    dest = os.path.join(WEB_IMG_DIR, fname)
    rel_url = f"/static/products/web/{fname}"
    if os.path.exists(dest) and os.path.getsize(dest) > 1024:
        return prod_id, prod_name, rel_url
    try:
        req = urllib.request.Request(thumb_url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=15) as resp:
            content = resp.read()
        if len(content) > 1024:
            with open(dest, "wb") as f:
                f.write(content)
            return prod_id, prod_name, rel_url
    except Exception:
        pass
    return prod_id, prod_name, None


def run_fetch():
    os.makedirs(WEB_IMG_DIR, exist_ok=True)
    conn = get_connection()
    try:
        rows = [dict(r) for r in conn.execute("SELECT id, name, image_url FROM products ORDER BY id ASC").fetchall()]
    finally:
        conn.close()

    # Load existing manifest if present
    manifest = {}
    if os.path.exists(MANIFEST_PATH):
        try:
            with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}

    term_by_id = {r["id"]: _clean_search_term(r["name"]) for r in rows}
    unique_terms = list(dict.fromkeys(term_by_id.values()))
    term_to_url = {}

    # Batch query Wikipedia in chunks of 40
    for i in range(0, len(unique_terms), 40):
        batch = unique_terms[i : i + 40]
        try:
            term_to_url.update(_query_wikipedia_batch(batch))
        except Exception as exc:
            print("Batch query warning:", exc)

    missing_terms = [t for t in unique_terms if t not in term_to_url]
    print(f"Batch matched {len(term_to_url)}/{len(unique_terms)} terms; searching fallback for {len(missing_terms)} terms...")

    def _lookup_one(term):
        try:
            return term, _search_commons_image(term)
        except Exception:
            return term, ""

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for term, url in pool.map(_lookup_one, missing_terms):
            if url:
                term_to_url[term] = url

    # Ensure each product downloads its own distinct file (even if two share a Wikipedia query, each gets its own file)
    tasks = [(r["id"], r["name"], term_to_url.get(term_by_id[r["id"]], "")) for r in rows]
    updated = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_download_image, tasks))

    with db_transaction() as conn:
        for prod_id, prod_name, rel_url in results:
            if rel_url:
                manifest[prod_name] = rel_url
                conn.execute("UPDATE products SET image_url = ? WHERE id = ?", (rel_url, prod_id))
                updated += 1

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"Downloaded/linked real internet images for {updated}/{len(rows)} products.")


if __name__ == "__main__":
    run_fetch()
