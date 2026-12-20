import asyncio
import json
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, Request, Form, BackgroundTasks
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from app.core import init_db, save_inventory, save_orders, dashboard_data, metadata, parse_inventory, save_catalog, catalog_lookup, inventory_view, listing_view, inventory_categories, save_price, set_metadata, mark_inventory_sold
from app.market import fetch_my_orders, fetch_item_catalog, validate_token, save_token, clear_token, load_token, fetch_top_orders, update_order, delete_order, create_order
from app.game_inventory import fetch_inventory_from_game

app = FastAPI(title="Warframe Inventory Manager")
price_refresh_running = False
price_refresh_lock = asyncio.Lock()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))

@app.on_event("startup")
def startup(): init_db()

def page(request, name, **context):
    meta=metadata()
    try: meta["prices_error_samples_list"]=json.loads(meta.get("prices_error_samples","[]"))
    except (TypeError,ValueError): meta["prices_error_samples_list"]=[]
    return templates.TemplateResponse(request=request, name=name, context={"request":request,"meta":meta,"wfm_connected":bool(load_token()),**context})

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    inv, orders, rows = dashboard_data()
    priced_inventory = inventory_view()
    prices_count = len([x for x in priced_inventory if x.get("price")])
    inventory_value = sum(x["est_value"] for x in priced_inventory)
    listed_value = sum((x["price"] or 0)*(x["quantity"] or 0) for x in orders)
    overlisted = sum(1 for x in rows if x["status"]=="OVERLISTED")
    return page(request,"dashboard.html",inventory=inv,orders=orders,rows=rows,prices_count=prices_count,overlisted=overlisted,inventory_value=inventory_value,listed_value=listed_value)

@app.get("/inventory", response_class=HTMLResponse)
async def inventory(request: Request, q: str="", scope: str="all", sort: str="name", category: str="all"):
    # Automatically start the daily baseline when the inventory page is opened
    # and the last completed refresh is older than 24 hours.
    if load_token():
        from datetime import datetime, timezone
        last=metadata().get("prices_refreshed_at", "")
        stale=True
        if last:
            try:
                dt=datetime.fromisoformat(last.replace("Z","+00:00"))
                if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
                stale=(datetime.now(timezone.utc)-dt.astimezone(timezone.utc)).total_seconds()>=86400
            except ValueError: pass
        if stale and not price_refresh_running:
            asyncio.create_task(_run_price_refresh(False))
    rows=inventory_view(q,scope,category)
    if sort=="quantity": rows.sort(key=lambda r:r["quantity"],reverse=True)
    elif sort=="value": rows.sort(key=lambda r:r["est_value"],reverse=True)
    elif sort=="price": rows.sort(key=lambda r:(r["suggested"] is None,r["suggested"] or 0))
    else: rows.sort(key=lambda r:r["display_name"].lower())
    total_value=sum(r["est_value"] for r in rows)
    return page(request,"inventory.html",rows=rows,q=q,scope=scope,sort=sort,category=category,categories=inventory_categories(),total_value=total_value)

@app.get("/listings", response_class=HTMLResponse)
def listings(request: Request, bulk: str="", sold: str=""):
    rows=listing_view()
    return page(request,"listings.html",rows=rows,bulk=bulk,sold=sold,counts={"total":len(rows),"overlisted":sum(r["status"]=="OVERLISTED" for r in rows),"unmatched":sum(r["status"]=="UNMATCHED" for r in rows),"priced":sum(r.get("suggested") is not None for r in rows)})

@app.post("/import/inventory")
async def import_inventory(file: UploadFile = File(...)):
    try:
        payload=json.loads((await file.read()).decode("utf-8-sig")); save_inventory(payload)
    except Exception as e: return HTMLResponse(f"Inventory import failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/inventory",status_code=303)

@app.post("/import/orders")
async def import_orders(file: UploadFile = File(...)):
    try:
        payload=json.loads((await file.read()).decode("utf-8-sig")); orders=payload.get("data",payload) if isinstance(payload,dict) else payload
        if not isinstance(orders,list): raise ValueError("Expected a JSON array or API response with a data array.")
        catalog=await fetch_item_catalog(); save_catalog(catalog); item_lookup={str(x.get("id")):((x.get("i18n") or {}).get("en") or {}).get("name",x.get("slug")) for x in catalog if x.get("id")}
        save_orders(orders,item_lookup)
    except Exception as e: return HTMLResponse(f"Orders import failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/listings",status_code=303)

@app.post("/connect/wfm")
async def connect_wfm(request: Request):
    form=await request.form(); raw_token=str(form.get("token","")).strip()
    try:
        token,user=await validate_token(raw_token); save_token(token)
    except Exception as e: return HTMLResponse(f"Connection failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/",status_code=303)

@app.post("/disconnect/wfm")
async def disconnect_wfm(): clear_token(); return RedirectResponse("/",status_code=303)

@app.post("/fetch/orders")
async def fetch_orders():
    try:
        orders=await fetch_my_orders(); catalog=await fetch_item_catalog(); save_catalog(catalog)
        item_lookup={str(x.get("id")):((x.get("i18n") or {}).get("en") or {}).get("name",x.get("slug")) for x in catalog if x.get("id")}
        imported=save_orders(orders,item_lookup)
        if orders and imported==0: raise RuntimeError("Orders were returned, but none could be resolved to item names. Existing records may need a parser update.")
    except Exception as e: return HTMLResponse(f"Market fetch failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/listings",status_code=303)

@app.post("/fetch/inventory")
async def fetch_inventory():
    try:
        payload,info=await fetch_inventory_from_game(); records,_=parse_inventory(payload)
        if not records: raise RuntimeError("Inventory response was received, but parser found zero item records. Existing inventory was left untouched.")
        save_inventory(payload); set_metadata("inventory_source",f"running game ({info['source']})"); set_metadata("inventory_capture",f"PID {info['pid']}; scanned {info['bytes_read']//(1024*1024)} MiB")
    except Exception as e: return HTMLResponse(f"Game inventory capture failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/inventory",status_code=303)

@app.post("/orders/{order_id}/sold")
async def close_sold_elsewhere_order(order_id: str):
    try:
        rows = listing_view()
        row = next((r for r in rows if r["order_id"] == order_id), None)
        if not row: raise ValueError("Order not found. Sync your market listings first.")
        if not str(order_id).startswith("import-"):
            await delete_order(order_id)
            orders = await fetch_my_orders()
            catalog = await fetch_item_catalog(); save_catalog(catalog)
            lookup = {str(x.get("id")): ((x.get("i18n") or {}).get("en") or {}).get("name", x.get("slug")) for x in catalog if x.get("id")}
            save_orders(orders, lookup)
        else:
            raise ValueError("This is an imported placeholder order. Sync live market orders before closing it.")
        set_metadata("last_sold_elsewhere_note", f"Closed stale sell order for {row['display_name']} after an in-game sale.")
    except Exception as e:
        return HTMLResponse(f"Could not close stale order: {e}<p><a href='/listings'>Back</a></p>", status_code=400)
    return RedirectResponse("/listings?sold=1", status_code=303)


@app.post("/inventory/{item_key}/sold")
async def mark_sold(item_key: str, quantity: int = Form(1)):
    try:
        remaining = mark_inventory_sold(item_key, quantity)
        set_metadata("last_manual_sale_note", f"Marked {quantity} unit(s) sold; {remaining} remain in the local inventory snapshot.")
    except Exception as e:
        return HTMLResponse(f"Could not mark item sold: {e}<p><a href='/inventory'>Back</a></p>", status_code=400)
    return RedirectResponse("/inventory?sold=1", status_code=303)


@app.post("/fetch/catalog")
async def refresh_catalog():
    try:
        items=await fetch_item_catalog(); count=save_catalog(items); set_metadata("catalog_count",str(count))
    except Exception as e: return HTMLResponse(f"Catalog refresh failed: {e}<p><a href='/'>Back</a></p>",status_code=400)
    return RedirectResponse("/inventory",status_code=303)

async def _run_price_refresh(force: bool = False):
    global price_refresh_running
    async with price_refresh_lock:
        if price_refresh_running:
            return
        price_refresh_running = True
        failures=[]; done=0; skipped=0; empty_books=0; targets=[]
        try:
            set_metadata("prices_refresh_status", "running")
            set_metadata("prices_progress_done", "0")
            set_metadata("prices_progress_total", "0")
            set_metadata("prices_progress_current", "Preparing inventory and catalogue")
            catalog=await fetch_item_catalog(); save_catalog(catalog)
            items=inventory_view(scope="tradable")
            seen=set()
            for row in items:
                cat=row.get("item")
                if cat and cat.get("item_id") and cat["item_id"] not in seen:
                    seen.add(cat["item_id"]); targets.append(cat)
            if not targets:
                raise RuntimeError("No matched catalogue items were eligible for price refresh. Check inventory matching and tradeability classification.")
            from datetime import datetime, timezone
            now=datetime.now(timezone.utc)
            # Daily baseline: skip price books refreshed within the last 24 hours.
            from app.core import db
            with db() as c:
                cached={r["item_id"]:r["fetched_at"] for r in c.execute("SELECT item_id,fetched_at FROM market_prices")}
            work=[]
            for cat in targets:
                stamp=cached.get(cat["item_id"])
                fresh=False
                if stamp and not force:
                    try:
                        dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
                        fresh=(now-dt).total_seconds()<86400
                    except ValueError: pass
                if fresh: skipped+=1
                else: work.append(cat)
            total=len(work)
            set_metadata("prices_target_count",str(len(targets)))
            set_metadata("prices_progress_total",str(total))
            set_metadata("prices_progress_skipped",str(skipped))
            for index,cat in enumerate(work,1):
                set_metadata("prices_progress_done",str(index-1))
                set_metadata("prices_progress_current",cat.get("display_name") or cat.get("slug") or "Fetching item")
                try:
                    book=await fetch_top_orders(cat.get("slug") or "",item_id=cat["item_id"])
                    save_price(cat["item_id"],book); done+=1
                    if not book["sell"] and not book["buy"]: empty_books+=1
                except Exception as e:
                    failures.append(f"{cat['display_name']}: {str(e)[:180]}")
                set_metadata("prices_progress_done",str(index))
                await asyncio.sleep(0.36)
            stamp=datetime.now().astimezone().isoformat(timespec="seconds")
            set_metadata("prices_refreshed_at",stamp)
            set_metadata("prices_refreshed_count",str(done))
            set_metadata("prices_failed_count",str(len(failures)))
            set_metadata("prices_empty_count",str(empty_books))
            set_metadata("prices_skipped_count",str(skipped))
            set_metadata("prices_error_samples",json.dumps(failures[:8]))
            set_metadata("prices_refresh_status", "ok" if not failures else ("partial" if done or skipped else "failed"))
            set_metadata("prices_progress_current", "Complete")
        except Exception as e:
            set_metadata("prices_refresh_status","failed")
            set_metadata("prices_refresh_error",str(e)[:500])
            set_metadata("prices_progress_current",str(e)[:200])
        finally:
            price_refresh_running=False

@app.post("/fetch/prices")
async def refresh_prices(background_tasks: BackgroundTasks, force: str = Form("false")):
    if price_refresh_running:
        return RedirectResponse("/inventory?prices=running",status_code=303)
    background_tasks.add_task(_run_price_refresh, force.lower()=="true")
    return RedirectResponse("/inventory?prices=started",status_code=303)

@app.get("/prices/status")
def prices_status():
    m=metadata()
    return {"status":m.get("prices_refresh_status","idle"),"done":int(m.get("prices_progress_done","0") or 0),"total":int(m.get("prices_progress_total","0") or 0),"current":m.get("prices_progress_current",""),"skipped":int(m.get("prices_progress_skipped","0") or 0),"error":m.get("prices_refresh_error","")}

@app.post("/orders/update-suggested")
async def update_suggested_listings():
    """Apply cached price suggestions and fully reconcile unsafe sell orders.

    Unmatched orders are deleted on explicit user confirmation. Matched groups
    are reduced to captured stock; orders that cannot retain at least one unit
    are deleted. No quantities are increased.
    """
    rows = listing_view()
    if not rows:
        return RedirectResponse("/listings?bulk=none", status_code=303)

    # This is an explicit user action: refresh only the distinct catalogue
    # items represented by current sell orders, never the whole inventory.
    item_ids = sorted({str(r["item_id"]) for r in rows if r.get("item_id")})
    by_id, *_ = catalog_lookup()
    price_refresh_failed = set()
    for item_id in item_ids:
        cat = by_id.get(item_id)
        if not cat or not cat.get("tradable"):
            price_refresh_failed.add(item_id)
            continue
        try:
            book = await fetch_top_orders(cat.get("slug") or "", item_id=item_id)
            save_price(item_id, book)
            await asyncio.sleep(0.36)
        except Exception as e:
            price_refresh_failed.add(item_id)
            set_metadata("bulk_update_price_refresh_error", f"{cat.get('display_name', item_id)}: {str(e)[:180]}")

    # Rebuild from the freshly saved books so suggested prices are current.
    # If a targeted refresh failed, suppress that item's cached suggestion:
    # quantity reconciliation may proceed, but a stale price must not be sent.
    rows = listing_view()
    for row in rows:
        if row.get("item_id") in price_refresh_failed:
            row["suggested"] = None

    # Decide the complete action plan before making any live API changes.
    groups = {}
    unmatched = []
    for row in rows:
        if row.get("item_id") and row.get("owned") is not None:
            groups.setdefault(row["item_id"], []).append(row)
        else:
            unmatched.append(row)

    delete_ids = {row["order_id"] for row in unmatched}
    quantity_updates = {}
    for item_id, group in groups.items():
        # Preserve order quantities in their current stable order, allocating
        # remaining stock to earlier orders. Any order receiving zero units is
        # removed rather than attempting an invalid zero-quantity order.
        remaining = max(0, int(group[0]["owned"] or 0))
        for row in group:
            old_qty = max(0, int(row["quantity"] or 0))
            keep = min(old_qty, remaining)
            if keep <= 0:
                delete_ids.add(row["order_id"])
            elif keep != old_qty:
                quantity_updates[row["order_id"]] = keep
            remaining -= keep

    # Unmatched orders have no reliable inventory link, but their market order
    # IDs are authoritative: delete exactly those orders the user asked to clear.
    deleted = 0
    changed_prices = changed_quantities = skipped_prices = 0
    errors = []
    for row in rows:
        oid = row["order_id"]
        if oid in delete_ids:
            if str(oid).startswith("import-"):
                errors.append(f"{row['display_name']}: cannot delete an imported placeholder order ID; sync live orders first")
                continue
            try:
                await delete_order(oid)
                deleted += 1
                await asyncio.sleep(0.36)
            except Exception as e:
                errors.append(f"Delete {row['display_name']}: {str(e)[:140]}")
            continue

        changes = {}
        suggested = row.get("suggested")
        if suggested and int(suggested) > 0:
            if row.get("price") != int(suggested):
                changes["platinum"] = int(suggested)
        else:
            skipped_prices += 1
        if oid in quantity_updates:
            changes["quantity"] = quantity_updates[oid]
        if changes:
            try:
                await update_order(oid, changes)
                if "platinum" in changes: changed_prices += 1
                if "quantity" in changes: changed_quantities += 1
                await asyncio.sleep(0.36)
            except Exception as e:
                errors.append(f"Update {row['display_name']}: {str(e)[:140]}")

    try:
        orders = await fetch_my_orders()
        catalog = await fetch_item_catalog()
        save_catalog(catalog)
        lookup = {str(x.get("id")): ((x.get("i18n") or {}).get("en") or {}).get("name", x.get("slug")) for x in catalog if x.get("id")}
        save_orders(orders, lookup)
    except Exception as e:
        errors.append(f"Order sync: {str(e)[:140]}")

    summary = (f"Deleted {deleted} orders (unmatched or excess stock); updated {changed_quantities} quantities "
               f"and {changed_prices} prices. Skipped {skipped_prices} prices without suggestions.")
    if errors:
        summary += f" {len(errors)} errors: " + " | ".join(errors[:4])
    set_metadata("bulk_update_summary", summary)
    set_metadata("bulk_update_deleted", str(deleted))
    set_metadata("bulk_update_prices", str(changed_prices))
    set_metadata("bulk_update_quantities", str(changed_quantities))
    set_metadata("bulk_update_errors", json.dumps(errors[:12]))
    return RedirectResponse("/listings?bulk=done", status_code=303)


@app.post("/orders/{order_id}/update")
async def update_listing(order_id: str, price: int=Form(...), quantity: int=Form(...), rank: int | None=Form(None), charges: int | None=Form(None), subtype: str | None=Form(None), amberStars: int | None=Form(None), cyanStars: int | None=Form(None), perTrade: int | None=Form(None)):
    if price<1 or quantity<1: return HTMLResponse("Price and quantity must be positive.<p><a href='/listings'>Back</a></p>",status_code=400)
    try:
        inv, current_orders, _ = dashboard_data()
        target = next((o for o in current_orders if o["order_id"] == order_id), None)
        listing = next((r for r in listing_view() if r["order_id"] == order_id), None)
        if listing and listing.get("item_id"):
            by_id, *_ = catalog_lookup()
            cat = by_id.get(str(listing["item_id"]))
            if not cat or not cat.get("tradable"):
                raise ValueError("This order is not matched to a confirmed Warframe.market catalogue item.")
            variant = {k:v for k,v in {"rank":rank,"charges":charges,"subtype":subtype,"amberStars":amberStars,"cyanStars":cyanStars}.items() if v is not None and v != ""}
            book = await fetch_top_orders(cat.get("slug") or "", item_id=listing["item_id"], variant=variant)
            if not variant: save_price(listing["item_id"], book)
        if target:
            owned = next((x["quantity"] for x in inv if x["item_key"] == target["item_key"]), None)
            if owned is not None:
                other_listed = sum(x["quantity"] for x in current_orders if x["item_key"] == target["item_key"] and x["order_id"] != order_id)
                if quantity + other_listed > owned:
                    raise ValueError(f"That would list {quantity + other_listed} total, but the captured inventory contains only {owned}.")
        changes={"platinum":price,"quantity":quantity}
        if listing and listing.get("item_id"):
            cat = catalog_lookup()[0].get(str(listing["item_id"]))
            if cat:
                for key, form_value, max_key in (("rank",rank,"max_rank"),("charges",charges,"max_charges"),("amberStars",amberStars,"max_amber_stars"),("cyanStars",cyanStars,"max_cyan_stars")):
                    if cat.get(max_key) is not None:
                        if form_value is None or not 0 <= form_value <= int(cat[max_key]): raise ValueError(f"{key} must be between 0 and {cat[max_key]}.")
                        changes[key]=form_value
                subtypes=json.loads(cat.get("subtypes_json") or "[]")
                if subtypes:
                    if subtype not in subtypes: raise ValueError("Choose a valid subtype for this item.")
                    changes["subtype"]=subtype
                if cat.get("bulk_tradable"):
                    if perTrade is None or perTrade < 1 or perTrade > 6 or quantity % perTrade: raise ValueError("Per-trade quantity must be 1–6 and divide the order quantity.")
                    changes["perTrade"]=perTrade
        await update_order(order_id,changes)
        orders=await fetch_my_orders(); catalog=await fetch_item_catalog(); save_catalog(catalog)
        lookup={str(x.get("id")):((x.get("i18n") or {}).get("en") or {}).get("name",x.get("slug")) for x in catalog if x.get("id")}; save_orders(orders,lookup)
    except Exception as e: return HTMLResponse(f"Listing update failed: {e}<p><a href='/listings'>Back</a></p>",status_code=400)
    return RedirectResponse("/listings",status_code=303)

@app.post("/inventory/{item_id}/list")
async def create_listing(item_id: str, price: int=Form(...), quantity: int=Form(...), visible: str=Form("true"), rank: int | None=Form(None), charges: int | None=Form(None), subtype: str | None=Form(None), amberStars: int | None=Form(None), cyanStars: int | None=Form(None), perTrade: int | None=Form(None)):
    if price<1 or quantity<1: return HTMLResponse("Price and quantity must be positive.<p><a href='/inventory'>Back</a></p>",status_code=400)
    ids, *_ = catalog_lookup(); cat=ids.get(item_id)
    if not cat or not cat["tradable"]: return HTMLResponse("That item is not marked tradable in the Warframe.market catalogue.<p><a href='/inventory'>Back</a></p>",status_code=400)
    payload={"itemId":item_id,"type":"sell","platinum":price,"quantity":quantity,"visible":visible.lower()=="true"}
    variant={}
    if rank is None:
        current_rank_row = next((r for r in inventory_view() if r.get("item") and r["item"]["item_id"] == item_id), None)
        if current_rank_row and current_rank_row.get("detected_rank") is not None:
            rank = int(current_rank_row["detected_rank"])
    for key, value, max_key in (("rank",rank,"max_rank"),("charges",charges,"max_charges"),("amberStars",amberStars,"max_amber_stars"),("cyanStars",cyanStars,"max_cyan_stars")):
        if cat.get(max_key) is not None:
            if value is None or not 0 <= value <= int(cat[max_key]):
                return HTMLResponse(f"{key} is required and must be between 0 and {cat[max_key]}.<p><a href='/inventory'>Back</a></p>",status_code=400)
            payload[key]=value; variant[key]=value
    subtypes=json.loads(cat.get("subtypes_json") or "[]")
    if subtypes:
        if subtype not in subtypes: return HTMLResponse("Choose a valid subtype.<p><a href='/inventory'>Back</a></p>",status_code=400)
        payload["subtype"]=subtype; variant["subtype"]=subtype
    if cat.get("bulk_tradable"):
        if perTrade is None or perTrade < 1 or perTrade > 6 or quantity % perTrade:
            return HTMLResponse("Per-trade quantity must be 1–6 and divide the order quantity.<p><a href='/inventory'>Back</a></p>",status_code=400)
        payload["perTrade"]=perTrade
    inv_rows=inventory_view()
    current=next((r for r in inv_rows if r.get("item") and r["item"]["item_id"]==item_id),None)
    available=(current["quantity"]-current["listed"]) if current else 0
    if quantity>available:
        return HTMLResponse(f"You have {available} unlisted units available in the last inventory snapshot; no order was sent.<p><a href='/inventory'>Back</a></p>",status_code=400)
    try:
        # Last-second order-book check: update local snapshot and stop if the
        # entered price is now above the current suggested competitive price.
        from app.core import db
        with db() as c:
            old=c.execute("SELECT best_sell,sell_count FROM market_prices WHERE item_id=?",(item_id,)).fetchone()
        old_suggested=(max(1,old["best_sell"]-1) if old and old["best_sell"] and old["sell_count"]>1 else (old["best_sell"] if old else None))
        book=await fetch_top_orders(cat.get("slug") or "", item_id=item_id, variant=variant)
        asks=sorted(int(x["platinum"]) for x in book.get("sell",[]) if isinstance(x,dict) and str(x.get("platinum","" )).isdigit() and int(x["platinum"])>0)
        live_suggested=max(1,asks[0]-1) if asks and len(asks)>1 else (asks[0] if asks else None)
        if not variant: save_price(item_id,book)
        if not variant and old_suggested is not None and live_suggested is not None and old_suggested != live_suggested and price == old_suggested:
            raise ValueError(f"Market price changed since the last snapshot. Current lowest ask is {asks[0]}p; current suggestion is {live_suggested}p. Your order was NOT created. Review the updated price and submit again.")
        await create_order(payload)
        orders=await fetch_my_orders(); catalog=await fetch_item_catalog(); save_catalog(catalog)
        lookup={str(x.get("id")):((x.get("i18n") or {}).get("en") or {}).get("name",x.get("slug")) for x in catalog if x.get("id")}; save_orders(orders,lookup)
    except Exception as e: return HTMLResponse(f"Listing creation failed: {e}<p><a href='/inventory'>Back</a></p>",status_code=400)
    return RedirectResponse("/listings",status_code=303)


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    return page(request, "help.html")
