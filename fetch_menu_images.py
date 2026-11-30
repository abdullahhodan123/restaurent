"""Download a food photo for every MenuItem from Wikimedia Commons."""
import os
import sys
import time
import urllib.parse
import urllib.request

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from rms.models import MenuItem  # noqa: E402

UA = {"User-Agent": "SwadGharRMS/1.0 (demo project; contact demo@example.com)"}
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "media", "menu")
os.makedirs(OUT, exist_ok=True)

# MenuItem name -> Commons search terms (in priority order).
QUERIES = {
    "Plain Rice": ["steamed white rice bowl", "boiled rice"],
    "Khichuri": ["khichdi", "khichuri"],
    "Chicken Biryani": ["chicken biryani", "biryani"],
    "Mutton Biryani": ["mutton biryani", "biryani rice meat"],
    "Beef Tehari": ["beef tehari", "tehari rice", "beef biryani"],
    "Fried Rice": ["fried rice", "egg fried rice"],
    "Chicken Curry": ["chicken curry", "chicken gravy"],
    "Beef Curry": ["beef curry", "beef stew bowl"],
    "Mutton Curry": ["mutton curry", "lamb curry"],
    "Fish Curry (Rui)": ["fish curry", "bengali fish curry"],
    "Chicken Roast": ["roast chicken", "chicken potato stew"],
    "Mixed Vegetable": ["mixed vegetables dish", "vegetable curry"],
    "Daal": ["dal bowl", "lentil curry", "daal"],
    "Chicken Chaap": ["chicken chaap", "chicken chop dish"],
    "Beef Kebab": ["beef kebab", "kofta kebab"],
    "Chicken Fry": ["fried chicken", "chicken fritter"],
    "Vegetable Spring Roll": ["spring roll", "vegetable spring rolls"],
    "Samosa": ["samosa", "samosas"],
    "Shami Kebab": ["shami kebab", "kebab patty"],
    "Naan": ["naan", "naan bread"],
    "Paratha": ["paratha", "porotta bread"],
    "Bhatura": ["bhatura", "puri bread fried"],
    "Garlic Naan": ["garlic naan", "naan bread"],
    "Water": ["bottled water glass", "water glass drink"],
    "Soft Drink": ["soft drink glass", "cola glass ice"],
    "Fresh Lime": ["lime lemonade drink", "lemonade glass"],
    "Milk Tea": ["milk tea", "chai tea cup"],
    "Coffee": ["coffee cup", "hot coffee"],
    "Lassi": ["lassi", "sweet lassie drink"],
    "Firni": ["firni", "rice pudding dessert"],
    "Kheer": ["kheer", "rice pudding Indian"],
    "Rasmalai": ["rasmalai", "rasgulla dessert"],
    "Chocolate Cake": ["chocolate cake", "chocolate cake slice"],
    "Chicken Soup": ["chicken soup", "chicken broth bowl"],
    "Chicken Wings": ["chicken wings", "buffalo chicken wings"],
    "Thai Soup": ["tom yum soup", "thai soup"],
    "Vegetable Pakora": ["vegetable pakora", "pakora fritter"],
    "Beef Bhuna": ["beef bhuna", "bhuna beef curry"],
    "Beef Kala Bhuna": ["kala bhuna", "beef curry dark"],
    "Kacchi Biryani": ["kacchi biryani", "biryani meat rice"],
    "Mixed Vegetable Curry": ["mixed vegetable curry", "vegetable curry bowl"],
    "Morog Polao": ["morog polao", "chicken polao"],
    "Borhani": ["borhani drink", "lassi salted yogurt drink"],
    "Rasgulla (2 pc)": ["rasgulla", "rasgulla dessert"],
}


def commons_search(term):
    """Return list of File: titles matching term on Wikimedia Commons."""
    params = urllib.parse.urlencode({
        "action": "query", "list": "search", "srsearch": f'filetype:bitmap {term}',
        "srnamespace": "6", "srlimit": "6", "format": "json",
    })
    url = "https://commons.wikimedia.org/w/api.php?" + params
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json_load(resp)
    return [hit["title"] for hit in data.get("query", {}).get("search", [])]


def json_load(resp):
    import json
    return json.loads(resp.read().decode("utf-8"))


def download(title, dest):
    """Download a Commons file via Special:FilePath at 800px width."""
    name = title.split(":", 1)[1].replace(" ", "_")
    url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + \
          urllib.parse.quote(name) + "?width=800"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        blob = resp.read()
    if len(blob) < 5000 or not blob.startswith(b"\xff\xd8"):  # JPEG magic
        return False
    with open(dest, "wb") as fh:
        fh.write(blob)
    return True


def main():
    ok = fail = 0
    for item in MenuItem.objects.all():
        if item.image:
            print(f"skip (has image): {item.name}")
            continue
        dest = os.path.join(OUT, f"item_{item.id}.jpg")
        done = False
        for term in QUERIES.get(item.name, [item.name]):
            try:
                for title in commons_search(term):
                    if download(title, dest):
                        print(f"OK  {item.name} <- {title}")
                        done = True
                        break
            except Exception as exc:
                print(f"ERR {item.name} / {term}: {exc}")
            if done:
                break
            time.sleep(0.3)
        if done:
            item.image.name = f"menu/item_{item.id}.jpg"
            item.save(update_fields=["image"])
            ok += 1
        else:
            print(f"MISS {item.name}")
            fail += 1
        time.sleep(0.3)
    print(f"\ndone: {ok} downloaded, {fail} missing")


if __name__ == "__main__":
    main()
