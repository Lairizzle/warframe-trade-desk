import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
DATA_DIR = DATA_HOME / "warframe-trade-desk"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "inventory_manager.sqlite3"

def db():
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row; return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS inventory (item_key TEXT PRIMARY KEY, display_name TEXT NOT NULL, quantity INTEGER NOT NULL, raw_id TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP, source_quantity INTEGER, manual_sold INTEGER NOT NULL DEFAULT 0, variant_json TEXT)""")
        inventory_columns = {row["name"] for row in c.execute("PRAGMA table_info(inventory)")}
        for name, declaration in (("source_quantity", "INTEGER"), ("manual_sold", "INTEGER NOT NULL DEFAULT 0"), ("variant_json", "TEXT")):
            if name not in inventory_columns:
                c.execute(f"ALTER TABLE inventory ADD COLUMN {name} {declaration}")
        c.execute("UPDATE inventory SET source_quantity=quantity WHERE source_quantity IS NULL")
        c.execute("""CREATE TABLE IF NOT EXISTS market_orders (order_id TEXT PRIMARY KEY, item_key TEXT, display_name TEXT NOT NULL, quantity INTEGER NOT NULL, price INTEGER, order_type TEXT, raw_json TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        c.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("""CREATE TABLE IF NOT EXISTS item_catalog (item_id TEXT PRIMARY KEY, slug TEXT, display_name TEXT NOT NULL, tradable INTEGER NOT NULL DEFAULT 0, bulk_tradable INTEGER NOT NULL DEFAULT 0, max_rank INTEGER, max_charges INTEGER, max_amber_stars INTEGER, max_cyan_stars INTEGER, subtypes_json TEXT, tags_json TEXT, icon TEXT, raw_json TEXT, game_ref TEXT, tradeability_known INTEGER NOT NULL DEFAULT 0)""")
        catalog_columns = {row["name"] for row in c.execute("PRAGMA table_info(item_catalog)")}
        if "game_ref" not in catalog_columns:
            c.execute("ALTER TABLE item_catalog ADD COLUMN game_ref TEXT")
        if "tradeability_known" not in catalog_columns:
            c.execute("ALTER TABLE item_catalog ADD COLUMN tradeability_known INTEGER NOT NULL DEFAULT 0")
        c.execute("""CREATE TABLE IF NOT EXISTS market_prices (item_id TEXT PRIMARY KEY, best_sell INTEGER, second_sell INTEGER, best_buy INTEGER, median_sell REAL, sell_count INTEGER, buy_count INTEGER, fetched_at TEXT DEFAULT CURRENT_TIMESTAMP, raw_json TEXT)""")

def norm(value: str) -> str:
    value = value.rsplit("/", 1)[-1]
    value = re.sub(r"([a-z])([A-Z])", r"\1 \2", value)
    value = re.sub(r"[^a-zA-Z0-9]+", " ", value).strip().lower()
    return re.sub(r"\s+", " ", value)


def game_ref_norm(value: str) -> str:
    # Preserve the full DE path; unlike display-name normalization, do not
    # collapse distinct game references that happen to share a basename.
    return re.sub(r"/+", "/", str(value or "").strip()).strip("/").casefold()

def walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values(): yield from walk(value)
    elif isinstance(obj, list):
        for value in obj: yield from walk(value)

def parse_inventory(payload: Any):
    records, seen = {}, set()
    for node in walk(payload):
        item_id = node.get("ItemType") or node.get("itemType") or node.get("item_type")
        name = node.get("name") or node.get("Name") or node.get("displayName") or node.get("DisplayName")
        qty = next((node[k] for k in ("ItemCount", "itemCount", "quantity", "count") if k in node), None)
        if not isinstance(qty, (int, float)): continue
        identifier = str(name or item_id or ""); key = norm(identifier)
        if not key: continue
        sig = (key, int(qty), str(item_id or ""))
        if sig in seen: continue
        seen.add(sig)
        # Only use explicit rank-like fields. Generic level/upgrade fields can
        # mean something else in Warframe's inventory payload and are ignored.
        rank = next((node[k] for k in ("ModRank", "modRank", "rank", "Rank") if isinstance(node.get(k), int) and not isinstance(node.get(k), bool)), None)
        variant = {"rank": rank} if rank is not None else {}
        records[key] = {"key": key, "name": identifier.rsplit("/", 1)[-1], "quantity": max(0, int(qty)), "raw_id": str(item_id or ""), "variant": variant}
    return list(records.values()), 0

def save_inventory(payload):
    records, unparsed = parse_inventory(payload)
    with db() as c:
        previous = {r["item_key"]: dict(r) for r in c.execute("SELECT * FROM inventory")}
        c.execute("DELETE FROM inventory")
        rows = []
        for r in records:
            old = previous.get(r["key"], {})
            old_source = old.get("source_quantity")
            if old_source is None: old_source = old.get("quantity", 0)
            pending = max(0, int(old.get("manual_sold") or 0))
            # When the next game snapshot reflects a sale, consume the pending
            # local adjustment so the same sale is not subtracted twice.
            observed_drop = max(0, int(old_source) - r["quantity"])
            pending = max(0, pending - observed_drop)
            effective = max(0, r["quantity"] - pending)
            rows.append((r["key"], r["name"], effective, r["raw_id"], r["quantity"], pending, json.dumps(r.get("variant") or {})))
        c.executemany("INSERT INTO inventory(item_key,display_name,quantity,raw_id,source_quantity,manual_sold,variant_json) VALUES(?,?,?,?,?,?,?)", rows)
        c.execute("INSERT OR REPLACE INTO metadata VALUES('inventory_imported_at',datetime('now'))")
    return len(records), unparsed


def mark_inventory_sold(item_key: str, quantity: int = 1):
    if quantity < 1: raise ValueError("Sold quantity must be at least one.")
    with db() as c:
        row = c.execute("SELECT quantity,manual_sold FROM inventory WHERE item_key=?", (item_key,)).fetchone()
        if not row: raise ValueError("Inventory item not found. Refresh inventory first.")
        if quantity > int(row["quantity"]): raise ValueError(f"Only {row['quantity']} units are currently recorded as owned.")
        c.execute("UPDATE inventory SET quantity=quantity-?, manual_sold=manual_sold+?, updated_at=CURRENT_TIMESTAMP WHERE item_key=?", (quantity, quantity, item_key))
        c.execute("INSERT OR REPLACE INTO metadata VALUES('last_manual_sale_at',datetime('now'))")
    return int(row["quantity"]) - quantity

def save_catalog(items):
    rows=[]
    for item in items:
        if not isinstance(item,dict) or not item.get("id"): continue
        i18n=item.get("i18n") if isinstance(item.get("i18n"),dict) else {}
        en=i18n.get("en") if isinstance(i18n.get("en"),dict) else {}
        # The /v2/items catalogue is the authoritative set of market-listed
        # items. Membership is the positive tradeability signal when the
        # optional `tradable` property is omitted. Explicit false is excluded.
        # `tradeability_known` means verified by catalogue membership, not
        # that the optional property was present in the payload.
        tradable = item.get("tradable") is not False
        rows.append((str(item["id"]),str(item.get("slug") or ""),str(en.get("name") or item.get("slug") or "Unknown"),int(bool(tradable)),int(bool(item.get("bulkTradable"))),item.get("maxRank"),item.get("maxCharges"),item.get("maxAmberStars"),item.get("maxCyanStars"),json.dumps(item.get("subtypes") or []),json.dumps(item.get("tags") or []),en.get("thumb") or en.get("icon"),json.dumps(item),str(item.get("gameRef") or ""),1))
    with db() as c:
        c.execute("DELETE FROM item_catalog")
        c.executemany("""INSERT INTO item_catalog (item_id,slug,display_name,tradable,bulk_tradable,max_rank,max_charges,max_amber_stars,max_cyan_stars,subtypes_json,tags_json,icon,raw_json,game_ref,tradeability_known) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",rows)
        c.execute("INSERT OR REPLACE INTO metadata VALUES('catalog_imported_at',datetime('now'))")
    return len(rows)


def catalog_lookup():
    with db() as c: rows=[dict(r) for r in c.execute("SELECT * FROM item_catalog")]
    by_id={r["item_id"]:r for r in rows}; by_name={}; by_game_ref={}; basename_candidates={}
    for row in rows:
        by_name.setdefault(norm(row["display_name"]),row)
        ref=(row.get("game_ref") or "").strip()
        if ref:
            by_game_ref.setdefault(game_ref_norm(ref),row)
            basename_candidates.setdefault(norm(ref.rsplit("/",1)[-1]),[]).append(row)
    by_game_basename={k:v[0] for k,v in basename_candidates.items() if len(v)==1}
    return by_id,by_name,by_game_ref,by_game_basename

def save_orders(orders, item_lookup=None):
    item_lookup=item_lookup or {}; rows=[]
    for i,order in enumerate(orders):
        if not isinstance(order,dict): continue
        typ=str(order.get("type") or order.get("orderType") or "").lower()
        if typ and typ!="sell": continue
        item=order.get("item") if isinstance(order.get("item"),dict) else {}
        i18n=item.get("i18n") if isinstance(item.get("i18n"),dict) else {}; en=i18n.get("en") if isinstance(i18n.get("en"),dict) else {}
        item_id=order.get("itemId") or item.get("id")
        meta=item_lookup.get(str(item_id),{}) if isinstance(item_lookup.get(str(item_id)),dict) else {}
        name=en.get("name") or item.get("name") or order.get("itemName") or order.get("slug") or meta.get("display_name") or (item_lookup.get(str(item_id)) if isinstance(item_lookup.get(str(item_id)),str) else None)
        if not name: continue
        try: qty=int(order.get("quantity",order.get("amount",0)))
        except (TypeError,ValueError): continue
        oid=str(order.get("id") or order.get("orderId") or f"import-{i}-{norm(str(name))}")
        try: price=int(order.get("platinum",order.get("price"))) if order.get("platinum",order.get("price")) is not None else None
        except (TypeError,ValueError): price=None
        rows.append((oid,norm(str(name)),str(name),max(0,qty),price,"sell",json.dumps(order)))
    with db() as c:
        c.execute("DELETE FROM market_orders")
        c.executemany("INSERT INTO market_orders(order_id,item_key,display_name,quantity,price,order_type,raw_json) VALUES(?,?,?,?,?,?,?)",rows)
        c.execute("INSERT OR REPLACE INTO metadata VALUES('orders_imported_at',datetime('now'))")
    return len(rows)

def save_price(item_id, book):
    sells=sorted([int(x["platinum"]) for x in book.get("sell",[]) if isinstance(x,dict) and str(x.get("platinum","")).isdigit() and int(x["platinum"])>0])
    buys=sorted([int(x["platinum"]) for x in book.get("buy",[]) if isinstance(x,dict) and str(x.get("platinum","")).isdigit() and int(x["platinum"])>0],reverse=True)
    median=sorted(sells)[len(sells)//2] if sells else None
    with db() as c:
        c.execute("INSERT OR REPLACE INTO market_prices(item_id,best_sell,second_sell,best_buy,median_sell,sell_count,buy_count,fetched_at,raw_json) VALUES(?,?,?,?,?,?,?,datetime('now'),?)",(item_id,sells[0] if sells else None,sells[1] if len(sells)>1 else None,buys[0] if buys else None,median,len(sells),len(buys),json.dumps(book)))

def set_metadata(key,value):
    with db() as c: c.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)",(key,value))
def metadata():
    with db() as c: return {r["key"]:r["value"] for r in c.execute("SELECT key,value FROM metadata")}

def _inventory_catalog_matches(inv_rows, by_game_ref, by_game_basename, by_name):
    matched={}
    for row in inv_rows:
        raw_id=(row.get("raw_id") or "").strip()
        cat=by_game_ref.get(game_ref_norm(raw_id)) if raw_id else None
        if cat is None and raw_id: cat=by_game_basename.get(norm(raw_id.rsplit("/",1)[-1]))
        if cat is None: cat=by_name.get(norm(row["display_name"]))
        if cat: matched[row["item_key"]]=cat
    return matched


def _order_catalog_match(order, by_name, by_id):
    try: raw=json.loads(order.get("raw_json") or "{}")
    except (TypeError,json.JSONDecodeError): raw={}
    item=raw.get("item") if isinstance(raw.get("item"),dict) else {}
    item_id=raw.get("itemId") or item.get("id")
    return (by_id.get(str(item_id)) if item_id else None) or by_name.get(norm(order["display_name"]))


def dashboard_data():
    with db() as c:
        inv=[dict(r) for r in c.execute("SELECT * FROM inventory ORDER BY display_name COLLATE NOCASE")]
        orders=[dict(r) for r in c.execute("SELECT * FROM market_orders ORDER BY display_name COLLATE NOCASE")]
    by_id,by_name,by_game_ref,by_game_basename=catalog_lookup()
    inv_cat=_inventory_catalog_matches(inv,by_game_ref,by_game_basename,by_name)
    owned_catalog={cat["item_id"]:row["quantity"] for row in inv if (cat:=inv_cat.get(row["item_key"])) is not None}
    owned_key={r["item_key"]:r["quantity"] for r in inv}
    inv_name_catalog={cat["item_id"]:cat["display_name"] for row in inv if (cat:=inv_cat.get(row["item_key"])) is not None}
    totals={}; names={}
    for order in orders:
        cat=_order_catalog_match(order,by_name,by_id)
        key=f"catalog:{cat['item_id']}" if cat else f"name:{order['item_key']}"
        totals[key]=totals.get(key,0)+order["quantity"]; names.setdefault(key,order["display_name"])
    rows=[]
    for key,listed in totals.items():
        if key.startswith("catalog:"):
            item_id=key.split(":",1)[1]; qty=owned_catalog.get(item_id); name=inv_name_catalog.get(item_id,names[key])
        else:
            item_key=key.split(":",1)[1]; qty=owned_key.get(item_key)
            name=next((r["display_name"] for r in inv if r["item_key"]==item_key),names[key])
        if qty is None: rows.append({"name":name,"owned":None,"listed":listed,"status":"UNMATCHED","shortfall":None})
        else: rows.append({"name":name,"owned":qty,"listed":listed,"status":"OVERLISTED" if listed>qty else "OK","shortfall":max(0,listed-qty)})
    return inv,orders,sorted(rows,key=lambda r:(r["status"]!="OVERLISTED",r["name"].lower()))


def _item_category(cat):
    """Collapse Warframe.market's many descriptive tags into a short set."""
    try: tags = [str(t).casefold() for t in json.loads(cat.get("tags_json") or "[]")]
    except (TypeError, json.JSONDecodeError): tags = []
    name = f"{cat.get('display_name','')} {cat.get('slug','')}".casefold().replace("_", " ")
    groups = [
        ("Mods", ("mods", "mod")),
        ("Blueprints", ("blueprints", "blueprint", "components", "prime parts", "parts")),
        ("Warframes", ("warframes", "warframe")),
        ("Weapons", ("weapons", "weapon", "primary", "secondary", "melee")),
        ("Companions", ("companions", "companion", "sentinels", "pets")),
        ("Arcanes", ("arcanes", "arcane")),
        ("Relics", ("relics", "relic")),
        ("Resources", ("resources", "resource", "fish", "gems", "minerals", "ores", "plants")),
        ("Decorations", ("decorations", "decoration", "ayatan", "sculptures")),
    ]
    for label, needles in groups:
        if any(any(n in tag for n in needles) for tag in tags): return label
    # Use recognizable item-name clues when the tag set is too generic.
    if "mod" in name: return "Mods"
    if "blueprint" in name or "prime " in name: return "Blueprints"
    if "warframe" in name: return "Warframes"
    if any(x in name for x in ("rifle", "pistol", "sword", "blade", "weapon")): return "Weapons"
    return "Other"


def inventory_categories():
    return sorted({row.get("category", "Other") for row in inventory_view()}, key=str.casefold)


def inventory_view(search="",scope="all",category="all"):
    inv,orders,_=dashboard_data(); by_id,by_name,by_game_ref,by_game_basename=catalog_lookup()
    inv_cat=_inventory_catalog_matches(inv,by_game_ref,by_game_basename,by_name)
    listed_catalog={}; listed_name={}
    for order in orders:
        cat=_order_catalog_match(order,by_name,by_id)
        if cat: listed_catalog[cat["item_id"]]=listed_catalog.get(cat["item_id"],0)+order["quantity"]
        else: listed_name[order["item_key"]]=listed_name.get(order["item_key"],0)+order["quantity"]
    with db() as c: price_map={r["item_id"]:dict(r) for r in c.execute("SELECT * FROM market_prices")}
    out=[]
    for row in inv:
        cat=inv_cat.get(row["item_key"])
        # The normal inventory is strictly the intersection of owned items
        # and the Warframe.market catalogue. Never expose unmatched game-only
        # inventory or catalogue entries explicitly marked non-tradeable.
        if not cat or not cat.get("tradable"): continue
        listed=listed_catalog.get(cat["item_id"],0)
        if scope=="listed" and not listed: continue
        item_category = _item_category(cat)
        if category != "all" and item_category.casefold() != category.casefold(): continue
        if search and search.lower() not in row["display_name"].lower(): continue
        price=price_map.get(cat["item_id"]) if cat else None; best=price["best_sell"] if price else None
        suggested=max(1,best-1) if best and price.get("sell_count",0)>1 else best
        variants=bool(cat and (cat.get("max_rank") is not None or cat.get("max_charges") is not None or cat.get("max_amber_stars") is not None or cat.get("max_cyan_stars") is not None or json.loads(cat.get("subtypes_json") or "[]")))
        try: inv_variant = json.loads(row.get("variant_json") or "{}")
        except (TypeError, json.JSONDecodeError): inv_variant = {}
        out.append({**row,"inventory_variant":inv_variant,"detected_rank":inv_variant.get("rank"),"display_name":cat["display_name"] if cat else row["display_name"],"listed":listed,"shortfall":max(0,listed-row["quantity"]),"status":"OVERLISTED" if listed>row["quantity"] else ("LISTED" if listed else "UNLISTED"),"item":cat,"subtypes":json.loads(cat.get("subtypes_json") or "[]") if cat else [],"category":item_category,"has_variants":variants,"price":price,"suggested":suggested,"est_value":(suggested or best or 0)*row["quantity"]})
    return out


def listing_view():
    inv,orders,_=dashboard_data(); by_id,by_name,by_game_ref,by_game_basename=catalog_lookup()
    inv_cat=_inventory_catalog_matches(inv,by_game_ref,by_game_basename,by_name)
    owned_catalog={cat["item_id"]:row["quantity"] for row in inv if (cat:=inv_cat.get(row["item_key"])) is not None}
    owned_key={r["item_key"]:r["quantity"] for r in inv}
    with db() as c: price_map={r["item_id"]:dict(r) for r in c.execute("SELECT * FROM market_prices")}
    order_catalog={order["order_id"]:_order_catalog_match(order,by_name,by_id) for order in orders}
    listed_totals={}
    for order in orders:
        cat=order_catalog[order["order_id"]]
        group_key=f"catalog:{cat['item_id']}" if cat else f"name:{order['item_key']}"
        listed_totals[group_key]=listed_totals.get(group_key,0)+order["quantity"]
    out=[]
    for order in orders:
        cat=order_catalog[order["order_id"]]; qty=owned_catalog.get(cat["item_id"]) if cat else owned_key.get(order["item_key"])
        price=price_map.get(cat["item_id"]) if cat else None
        group_key=f"catalog:{cat['item_id']}" if cat else f"name:{order['item_key']}"
        total_listed=listed_totals[group_key]
        try: order_raw=json.loads(order.get("raw_json") or "{}")
        except (TypeError,json.JSONDecodeError): order_raw={}
        out.append({**order,"variant":{k:order_raw.get(k) for k in ("rank","charges","subtype","amberStars","cyanStars","perTrade") if order_raw.get(k) is not None},"item":cat,"subtypes":json.loads(cat.get("subtypes_json") or "[]") if cat else [],"item_id":cat["item_id"] if cat else None,"owned":qty,"total_listed":total_listed,"shortfall":max(0,total_listed-qty) if qty is not None else None,"status":"UNMATCHED" if qty is None else ("OVERLISTED" if total_listed>qty else "OK"),"best_sell":price["best_sell"] if price else None,"best_buy":price["best_buy"] if price else None,"median_sell":price["median_sell"] if price else None,"suggested":max(1,price["best_sell"]-1) if price and price["best_sell"] and price["sell_count"]>1 else (price["best_sell"] if price else None)})
    return out
