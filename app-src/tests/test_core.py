from app.core import parse_inventory, norm

def test_norm():
    assert norm("/Lotus/Types/Items/FooBar") == "foo bar"

def test_parse_common_inventory_shape():
    rows, _ = parse_inventory({"Inventory": [{"ItemType": "/Lotus/Types/Items/Foo", "ItemCount": 4}]})
    assert len(rows) == 1 and rows[0]["quantity"] == 4

def test_login_json_nonce_before_id():
    from app.game_inventory import candidates_in
    raw = b'{"Nonce":"123456789","other":1,"id":"0123456789abcdef01234567"}'
    found = candidates_in(raw)
    assert any(c.account_id == '0123456789abcdef01234567' and c.nonce == '123456789' and c.source == 'login-json' for c in found)

def test_legacy_url_token():
    from app.game_inventory import candidates_in
    raw = b'https://api.warframe.com/?accountId=0123456789abcdef01234567&nonce=12345'
    found = candidates_in(raw)
    assert any(c.source == 'legacy-url' and c.nonce == '12345' for c in found)

def test_v2_orders_resolve_item_id_to_name(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'test.sqlite3'); core.init_db()
    count=core.save_orders([{'id':'order-1','itemId':'item-1','type':'sell','quantity':1,'platinum':15}], {'item-1':'Ash Prime Systems'})
    assert count==1
    _,saved,rows=core.dashboard_data()
    assert saved[0]['display_name']=='Ash Prime Systems' and rows[0]['status']=='UNMATCHED'

def test_catalog_and_price_view(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core,'DB_PATH',tmp_path/'test.sqlite3'); core.init_db()
    core.save_inventory({'Inventory':[{'ItemType':'/Lotus/Types/Items/AshPrimeSystems','ItemCount':3}]})
    core.save_catalog([{'id':'item-1','slug':'ash_prime_systems','tradable':True,'i18n':{'en':{'name':'Ash Prime Systems'}}}])
    core.save_price('item-1',{'sell':[{'platinum':20},{'platinum':25},{'platinum':27}],'buy':[{'platinum':15}]})
    rows=core.inventory_view(scope='tradable')
    assert len(rows)==1 and rows[0]['suggested']==19 and rows[0]['price']['best_buy']==15 and rows[0]['est_value']==57


def test_game_ref_matches_internal_inventory_name_to_market_item(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'game-ref.sqlite3')
    core.init_db()
    game_ref = '/Lotus/Types/Recipes/WarframeRecipes/LavosPrimeHelmetBlueprint'
    core.save_inventory({'Inventory': [{'ItemType': game_ref, 'ItemCount': 2}]})
    core.save_catalog([{
        'id': 'wfm-lavos-neuro',
        'slug': 'lavos_prime_neuroptics_blueprint',
        'gameRef': game_ref,
        'tradable': True,
        'i18n': {'en': {'name': 'Lavos Prime Neuroptics Blueprint'}},
    }])
    core.save_orders([{
        'id': 'order-lavos', 'itemId': 'wfm-lavos-neuro', 'type': 'sell',
        'quantity': 1, 'platinum': 4,
    }], {'wfm-lavos-neuro': {'display_name': 'Lavos Prime Neuroptics Blueprint'}})
    inv, orders, rows = core.dashboard_data()
    assert len(inv) == 1
    assert rows == [{
        'name': 'Lavos Prime Neuroptics Blueprint', 'owned': 2, 'listed': 1,
        'status': 'OK', 'shortfall': 0,
    }]
    view = core.inventory_view(scope='tradable')
    assert len(view) == 1
    assert view[0]['display_name'] == 'Lavos Prime Neuroptics Blueprint'
    assert view[0]['listed'] == 1


def test_game_ref_basename_fallback_requires_unique_reference(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'game-ref-ambiguous.sqlite3')
    core.init_db()
    core.save_inventory({'Inventory': [{'ItemType': 'SharedBlueprint', 'ItemCount': 1}]})
    core.save_catalog([
        {'id': 'a', 'slug': 'a', 'gameRef': '/Lotus/A/SharedBlueprint', 'tradable': True, 'i18n': {'en': {'name': 'A'}}},
        {'id': 'b', 'slug': 'b', 'gameRef': '/Lotus/B/SharedBlueprint', 'tradable': True, 'i18n': {'en': {'name': 'B'}}},
    ])
    assert core.inventory_view(scope='tradable') == []


def test_existing_catalog_database_gets_game_ref_column(tmp_path, monkeypatch):
    import sqlite3
    import app.core as core
    db_path = tmp_path / 'old.sqlite3'
    monkeypatch.setattr(core, 'DB_PATH', db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute('CREATE TABLE item_catalog (item_id TEXT PRIMARY KEY, slug TEXT, display_name TEXT NOT NULL, tradable INTEGER NOT NULL DEFAULT 0, bulk_tradable INTEGER NOT NULL DEFAULT 0, max_rank INTEGER, max_charges INTEGER, max_amber_stars INTEGER, max_cyan_stars INTEGER, subtypes_json TEXT, tags_json TEXT, icon TEXT, raw_json TEXT)')
    core.init_db()
    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute('PRAGMA table_info(item_catalog)')}
    assert 'game_ref' in cols


def test_catalog_list_entries_are_tradeable_when_field_omitted(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'catalog-implicit-tradable.sqlite3')
    core.init_db()
    game_ref = '/Lotus/Types/Recipes/Weapons/TestPart'
    core.save_inventory({'Inventory': [{'ItemType': game_ref, 'ItemCount': 2}]})
    core.save_catalog([{
        'id': 'market-item', 'slug': 'test_part', 'gameRef': game_ref,
        'i18n': {'en': {'name': 'Test Part'}},
    }])
    rows = core.inventory_view(scope='tradable')
    assert len(rows) == 1
    assert rows[0]['item']['tradable'] == 1
    assert rows[0]['item']['tradeability_known'] == 1


def test_explicit_non_tradable_catalog_entry_stays_excluded(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'catalog-explicit-false.sqlite3')
    core.init_db()
    game_ref = '/Lotus/Types/Recipes/Weapons/NotTradable'
    core.save_inventory({'Inventory': [{'ItemType': game_ref, 'ItemCount': 1}]})
    core.save_catalog([{
        'id': 'not-tradable', 'slug': 'not_tradable', 'gameRef': game_ref,
        'tradable': False, 'i18n': {'en': {'name': 'Not Tradable'}},
    }])
    assert core.inventory_view(scope='tradable') == []

def test_listing_view_aggregates_quantities_across_orders(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'aggregate-orders.sqlite3')
    core.init_db()
    game_ref='/Lotus/Types/Recipes/Weapons/TestPart'
    core.save_inventory({'Inventory':[{'ItemType':game_ref,'ItemCount':3}]})
    core.save_catalog([{'id':'part','slug':'test_part','gameRef':game_ref,'tradable':True,'i18n':{'en':{'name':'Test Part'}}}])
    core.save_orders([
        {'id':'one','itemId':'part','type':'sell','quantity':2,'platinum':10},
        {'id':'two','itemId':'part','type':'sell','quantity':2,'platinum':11},
    ], {'part':'Test Part'})
    rows=core.listing_view()
    assert len(rows)==2
    assert all(r['status']=='OVERLISTED' and r['total_listed']==4 and r['shortfall']==1 for r in rows)

def test_update_suggested_deletes_unmatched_and_excess_orders(monkeypatch):
    import asyncio
    import app.web as web
    rows = [
        {'order_id':'unmatched-1','display_name':'Unknown Part','item_id':None,'owned':None,'quantity':1,'price':5,'suggested':None},
        {'order_id':'keep-1','display_name':'Known Part','item_id':'part','owned':2,'quantity':2,'price':10,'suggested':9},
        {'order_id':'excess-1','display_name':'Known Part','item_id':'part','owned':2,'quantity':2,'price':11,'suggested':9},
    ]
    deleted, updated, metadata = [], [], {}
    monkeypatch.setattr(web, 'listing_view', lambda: rows)
    monkeypatch.setattr(web, 'catalog_lookup', lambda: ({'part': {'item_id':'part','slug':'known_part','display_name':'Known Part','tradable':1}}, {}, {}, {}))
    async def fake_book(*args, **kwargs): return {'sell': [{'platinum': 10}], 'buy': []}
    monkeypatch.setattr(web, 'fetch_top_orders', fake_book)
    monkeypatch.setattr(web, 'save_price', lambda *_: None)
    async def fake_delete(oid): deleted.append(oid)
    async def fake_update(oid, payload): updated.append((oid, payload))
    async def fake_fetch_orders(): return []
    async def fake_catalog(): return []
    monkeypatch.setattr(web, 'delete_order', fake_delete)
    monkeypatch.setattr(web, 'update_order', fake_update)
    monkeypatch.setattr(web, 'fetch_my_orders', fake_fetch_orders)
    monkeypatch.setattr(web, 'fetch_item_catalog', fake_catalog)
    monkeypatch.setattr(web, 'save_catalog', lambda _: None)
    monkeypatch.setattr(web, 'save_orders', lambda *_: 0)
    monkeypatch.setattr(web, 'set_metadata', lambda k,v: metadata.__setitem__(k,v))
    response = asyncio.run(web.update_suggested_listings())
    assert response.status_code == 303
    assert set(deleted) == {'unmatched-1', 'excess-1'}
    assert ('keep-1', {'platinum':9}) in updated
    assert 'Deleted 2 orders' in metadata['bulk_update_summary']


def test_update_suggested_deletes_all_orders_when_owned_stock_is_zero(monkeypatch):
    import asyncio
    import app.web as web
    rows = [{'order_id':'zero-1','display_name':'Out of Stock','item_id':'part','owned':0,'quantity':1,'price':10,'suggested':8}]
    deleted=[]
    monkeypatch.setattr(web, 'listing_view', lambda: rows)
    monkeypatch.setattr(web, 'catalog_lookup', lambda: ({'part': {'item_id':'part','slug':'known_part','display_name':'Known Part','tradable':1}}, {}, {}, {}))
    async def fake_book(*args, **kwargs): return {'sell': [{'platinum': 10}], 'buy': []}
    monkeypatch.setattr(web, 'fetch_top_orders', fake_book)
    monkeypatch.setattr(web, 'save_price', lambda *_: None)
    async def fake_delete(oid): deleted.append(oid)
    async def fake_fetch_orders(): return []
    async def fake_catalog(): return []
    monkeypatch.setattr(web, 'delete_order', fake_delete)
    monkeypatch.setattr(web, 'update_order', lambda *_: None)
    monkeypatch.setattr(web, 'fetch_my_orders', fake_fetch_orders)
    monkeypatch.setattr(web, 'fetch_item_catalog', fake_catalog)
    monkeypatch.setattr(web, 'save_catalog', lambda _: None)
    monkeypatch.setattr(web, 'save_orders', lambda *_: 0)
    monkeypatch.setattr(web, 'set_metadata', lambda *_: None)
    asyncio.run(web.update_suggested_listings())
    assert deleted == ['zero-1']


def test_inventory_view_hides_unmatched_and_explicit_nontradeable_by_default(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'strict-market-catalogue.sqlite3')
    core.init_db()
    core.save_inventory({'Inventory': [
        {'ItemType': '/Lotus/Types/Recipes/Weapons/TradablePart', 'ItemCount': 2},
        {'ItemType': '/Lotus/Types/Items/MiscItems/Ferrite', 'ItemCount': 500},
        {'ItemType': '/Lotus/Types/Recipes/Weapons/ExplicitFalse', 'ItemCount': 1},
    ]})
    core.save_catalog([
        {'id': 'tradable', 'slug': 'tradable_part', 'gameRef': '/Lotus/Types/Recipes/Weapons/TradablePart',
         'i18n': {'en': {'name': 'Tradable Part'}}},
        {'id': 'false', 'slug': 'explicit_false', 'gameRef': '/Lotus/Types/Recipes/Weapons/ExplicitFalse',
         'tradable': False, 'i18n': {'en': {'name': 'Explicit False'}}},
    ])
    rows = core.inventory_view()
    assert [r['display_name'] for r in rows] == ['Tradable Part']


def test_inventory_category_filter_uses_market_tags(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'categories.sqlite3')
    core.init_db()
    core.save_inventory({'Inventory': [
        {'ItemType': '/Lotus/Types/Recipes/Mods/TestMod', 'ItemCount': 2},
        {'ItemType': '/Lotus/Types/Recipes/Weapons/TestBlueprint', 'ItemCount': 1},
    ]})
    core.save_catalog([
        {'id': 'mod', 'slug': 'test_mod', 'gameRef': '/Lotus/Types/Recipes/Mods/TestMod', 'tags': ['Mods'], 'i18n': {'en': {'name': 'Test Mod'}}},
        {'id': 'bp', 'slug': 'test_blueprint', 'gameRef': '/Lotus/Types/Recipes/Weapons/TestBlueprint', 'tags': ['Blueprints'], 'i18n': {'en': {'name': 'Test Blueprint'}}},
    ])
    assert {r['display_name']: r['category'] for r in core.inventory_view()} == {'Test Mod': 'Mods', 'Test Blueprint': 'Blueprints'}
    assert [r['display_name'] for r in core.inventory_view(category='Blueprints')] == ['Test Blueprint']


def test_listing_view_preserves_order_variant_fields(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'order-variants.sqlite3')
    core.init_db()
    ref = '/Lotus/Types/Recipes/Mods/TestMod'
    core.save_inventory({'Inventory': [{'ItemType': ref, 'ItemCount': 1}]})
    core.save_catalog([{'id': 'mod', 'slug': 'test_mod', 'gameRef': ref, 'tradable': True,
                       'maxRank': 10, 'i18n': {'en': {'name': 'Test Mod'}}}])
    core.save_orders([{'id': 'order', 'itemId': 'mod', 'type': 'sell', 'quantity': 1,
                       'platinum': 20, 'rank': 7}], {'mod': 'Test Mod'})
    row = core.listing_view()[0]
    assert row['variant']['rank'] == 7
    assert row['item']['max_rank'] == 10

def test_mark_sold_and_inventory_sync_reconciles_pending_sale(tmp_path, monkeypatch):
    import app.core as core
    monkeypatch.setattr(core, 'DB_PATH', tmp_path / 'manual-sales.sqlite3')
    core.init_db()
    payload = {'Inventory': [{'ItemType': '/Lotus/Types/Recipes/Mods/TestMod', 'ItemCount': 5}]}
    core.save_inventory(payload)
    assert core.mark_inventory_sold('test mod', 2) == 3
    assert core.dashboard_data()[0][0]['quantity'] == 3
    # Game still reports the old count: keep the manual decrement.
    core.save_inventory(payload)
    assert core.dashboard_data()[0][0]['quantity'] == 3
    # Once the game snapshot reflects the two-unit sale, clear pending adjustment.
    core.save_inventory({'Inventory': [{'ItemType': '/Lotus/Types/Recipes/Mods/TestMod', 'ItemCount': 3}]})
    assert core.dashboard_data()[0][0]['quantity'] == 3


def test_inventory_parser_extracts_only_explicit_rank_fields():
    from app.core import parse_inventory
    rows, _ = parse_inventory({'Inventory': [
        {'ItemType': '/Lotus/Types/Mods/TestMod', 'ItemCount': 1, 'ModRank': 8},
        {'ItemType': '/Lotus/Types/Items/TestThing', 'ItemCount': 2, 'ItemLevel': 9},
    ]})
    by_name = {r['name']: r for r in rows}
    assert by_name['TestMod']['variant']['rank'] == 8
    assert by_name['TestThing']['variant'] == {}


def test_category_groups_granular_tags_into_broad_categories():
    import json
    from app.core import _item_category
    assert _item_category({'tags_json': json.dumps(['Prime', 'Blueprints']), 'display_name': 'Ash Prime Systems'}) == 'Blueprints'
    assert _item_category({'tags_json': json.dumps(['Rifle', 'Mods']), 'display_name': 'Serration'}) == 'Mods'
