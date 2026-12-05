"""webui.py - restaurant website for the waitress robot. Keep it next to waitress_pi.py.
Customers: menu, cart, pick a table, place an order, watch its status.
Staff (passcode): kitchen orders with a 'Send robot' button, and a menu manager (add items, prices, sold out).
Menu is saved in menu.json and orders in orders.json (same folder)."""
import json
import os
import threading
import time

from flask import Response, jsonify, request

NAME = "Robo Café"
TAGLINE = "Fresh food, brought to your table by our robot waitress"
CURRENCY = "GH₵"

HERE = os.path.dirname(os.path.abspath(__file__))
MENU_FILE, ORDER_FILE = os.path.join(HERE, "menu.json"), os.path.join(HERE, "orders.json")
OPEN = ("new", "preparing", "ready", "delivering", "arrived")

# Sample menu, used only the first time. Edit it from the Staff panel afterwards.
DEFAULT_MENU = [
    ("Jollof rice & chicken", "Mains", 55, "🍛", "Smoky party jollof with grilled chicken and salad"),
    ("Waakye special", "Mains", 45, "🍚", "Rice and beans, egg, spaghetti, gari and shito"),
    ("Banku & grilled tilapia", "Mains", 75, "🐟", "Fresh tilapia, hot pepper sauce and banku"),
    ("Fried rice & beef", "Mains", 50, "🥘", "Wok-fried rice with vegetables and spiced beef"),
    ("Chicken burger", "Fast food", 40, "🍔", "Crispy chicken, lettuce, cheese and house sauce"),
    ("Chips & chicken", "Fast food", 45, "🍟", "Golden chips with fried chicken pieces"),
    ("Sobolo", "Drinks", 12, "🍹", "Chilled hibiscus drink with ginger"),
    ("Pineapple juice", "Drinks", 15, "🥤", "Pressed to order"),
    ("Bottled water", "Drinks", 5, "💧", "500 ml"),
    ("Soft drink", "Drinks", 8, "🥫", "Coke, Fanta or Sprite"),
    ("Vanilla ice cream", "Desserts", 15, "🍨", "Two generous scoops"),
    ("Fruit salad", "Desserts", 20, "🍉", "Fresh seasonal fruit"),
]


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def pub(o):
    return {k: o[k] for k in ("id", "table", "status", "total", "items", "time")}


def register(app, get_robot, dev_ok, tables, version=""):
    tabs = list(tables)
    lock = threading.RLock()
    menu = _load(MENU_FILE, None) or [
        dict(id=f"m{i + 1}", name=n, category=c, price=p, emoji=e, desc=d, available=True)
        for i, (n, c, p, e, d) in enumerate(DEFAULT_MENU)]
    st = {"ver": 1, "menu": menu, "orders": _load(ORDER_FILE, [])}
    no = lambda: (jsonify(ok=False, message="Passcode required"), 403)

    def save_menu():
        st["ver"] += 1
        _save(MENU_FILE, st["menu"])

    def save_orders():
        st["orders"] = st["orders"][-200:]
        _save(ORDER_FILE, st["orders"])

    def find(oid):
        return next((o for o in st["orders"] if o["id"] == oid), None)

    @app.get("/")
    def w_shop():
        html = (PAGE.replace("__NAME__", NAME).replace("__TAG__", TAGLINE).replace("__CUR__", CURRENCY)
                .replace("__TABLES__", json.dumps(tabs)).replace("__VERSION__", version))
        r = Response(html, mimetype="text/html")
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.get("/api/menu")
    def w_menu_get():
        return jsonify(version=st["ver"], currency=CURRENCY, items=st["menu"])

    @app.get("/api/store")
    def w_store():
        return jsonify(menu_version=st["ver"], open=sum(o["status"] in OPEN for o in st["orders"]))

    @app.post("/api/menu")
    def w_menu_post():
        if not dev_ok():
            return no()
        d = request.get_json(silent=True) or {}
        with lock:
            if d.get("op") == "delete":
                st["menu"][:] = [m for m in st["menu"] if m["id"] != d.get("id")]
                save_menu()
                return jsonify(ok=True, message="Item deleted")
            it = d.get("item") or {}
            try:
                name = str(it.get("name", "")).strip()[:60]
                price = round(float(it.get("price")), 2)
                if not name or not 0 <= price <= 100000:
                    raise ValueError
            except (TypeError, ValueError):
                return jsonify(ok=False, message="Enter a name and a valid price")
            rec = dict(name=name, price=price,
                       category=(str(it.get("category") or "").strip()[:24] or "Other"),
                       emoji=(str(it.get("emoji") or "").strip()[:8] or "🍽️"),
                       desc=str(it.get("desc") or "").strip()[:140], available=bool(it.get("available", True)))
            cur = next((m for m in st["menu"] if m["id"] == it.get("id")), None)
            if cur:
                cur.update(rec)
            else:
                n = max([int(m["id"][1:]) for m in st["menu"]] + [0]) + 1
                st["menu"].append(dict(id=f"m{n}", **rec))
            save_menu()
        return jsonify(ok=True, message="Saved")

    @app.post("/api/place")
    def w_place():
        d = request.get_json(silent=True) or {}
        try:
            table = int(d.get("table"))
        except (TypeError, ValueError):
            table = 0
        if table not in tabs:
            return jsonify(ok=False, message=f"Choose a table from {tabs[0]} to {tabs[-1]}")
        with lock:
            if sum(o["status"] in OPEN for o in st["orders"]) >= 40:
                return jsonify(ok=False, message="The kitchen is very busy, please ask a staff member")
            byid = {m["id"]: m for m in st["menu"]}
            lines, total = [], 0.0
            for row in (d.get("items") or [])[:30]:
                try:
                    m, q = byid[row["id"]], int(row["qty"])
                except (KeyError, TypeError, ValueError):
                    continue
                if m["available"] and 1 <= q <= 20:
                    lines.append(dict(id=m["id"], name=m["name"], price=m["price"], qty=q))
                    total += m["price"] * q
            if not lines:
                return jsonify(ok=False, message="Your cart is empty or those items are sold out")
            oid = max([o["id"] for o in st["orders"]] + [0]) + 1
            o = dict(id=oid, table=table, items=lines, total=round(total, 2), status="new", time=int(time.time()), sent=0)
            st["orders"].append(o)
            save_orders()
        return jsonify(ok=True, message=f"Order #{oid} sent to the kitchen", order=pub(o))

    @app.get("/api/order/<int:oid>")
    def w_order_one(oid):
        o = find(oid)
        return jsonify(ok=bool(o), order=pub(o) if o else None)

    @app.get("/api/orders")
    def w_orders():
        if not dev_ok():
            return no()
        return jsonify(ok=True, orders=[pub(o) for o in reversed(st["orders"][-60:])])

    @app.post("/api/orders/<int:oid>")
    def w_order_act(oid):
        if not dev_ok():
            return no()
        act = (request.get_json(silent=True) or {}).get("action")
        with lock:
            o = find(oid)
            if not o:
                return jsonify(ok=False, message="No such order")
            if act in ("preparing", "ready", "delivered", "cancelled"):
                o["status"] = act
            elif act == "send":
                ok, msg = get_robot().submit("deliver", o["table"], "kitchen")
                if not ok:
                    return jsonify(ok=False, message=msg)
                o["status"], o["sent"] = "delivering", time.time()
            else:
                return jsonify(ok=False, message="Unknown action")
            save_orders()
        return jsonify(ok=True, message=f"Order #{oid}: {o['status']}")

    def track():
        """Follows the robot: delivering -> arrived -> delivered. A failed trip puts the order back to 'ready'."""
        while True:
            time.sleep(1)
            try:
                r = get_robot()
                cur, queued, state = getattr(r, "current", None), list(getattr(r, "queue", [])), getattr(r, "state", "")
                with lock:
                    changed = False
                    for o in st["orders"]:
                        if o["status"] not in ("delivering", "arrived"):
                            continue
                        trip = ("deliver", o["table"])
                        if cur == trip and state == "ARRIVED" and o["status"] == "delivering":
                            o["status"], changed = "arrived", True
                        elif cur != trip and trip not in queued and time.time() - o["sent"] > 4:
                            o["status"] = "delivered" if o["status"] == "arrived" else "ready"
                            changed = True
                    if changed:
                        save_orders()
            except Exception:
                pass

    threading.Thread(target=track, daemon=True).start()


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>__NAME__</title>
<style>
:root{--brand:#e8590c;--ink:#1c1917;--mut:#78716c;--bg:#faf6f0;--line:#ece4d8;--green:#15803d;--red:#b91c1c}
*{box-sizing:border-box}
body{margin:0;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
button,input{font:inherit}button{cursor:pointer}
.wrap{width:100%;max-width:1400px;margin:0 auto;padding:0 clamp(14px,3vw,36px)}
.row{display:flex;align-items:center;gap:10px}.wrapb{flex-wrap:wrap;margin-top:10px}.sp{flex:1}
.between{display:flex;justify-content:space-between;align-items:center;gap:10px}
.small,small{font-size:.8rem;color:var(--mut)}
.top{position:sticky;top:0;z-index:20;background:#fffffff2;backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
.top .wrap{height:62px;display:flex;align-items:center;gap:12px}
.logo{font-weight:800;font-size:1.25rem;letter-spacing:-.01em}
.pill{padding:5px 12px;border-radius:999px;font-size:.78rem;font-weight:700;background:#e7e5e4;color:#44403c}
.pill.ok{background:#dcfce7;color:#166534}.pill.bad{background:#fee2e2;color:#991b1b}.pill.busy{background:#dbeafe;color:#1e40af}.pill.warn{background:#fef3c7;color:#92400e}
.btn{border:0;border-radius:12px;padding:11px 16px;font-weight:700;color:#fff;background:var(--brand);transition:.15s}
.btn:hover{filter:brightness(1.07)}.btn:disabled{background:#d6d3d1;color:#78716c;cursor:not-allowed}
.btn.sm{padding:7px 12px;font-size:.85rem;border-radius:10px}.btn.wide{width:100%;margin-top:10px}
.btn.ghost{background:#fff;color:var(--ink);border:1px solid #d6d3d1}.btn.green{background:var(--green)}.btn.red{background:var(--red)}.btn.grey{background:#78716c}
.hero{background:radial-gradient(circle at 85% 20%,#fdba74,transparent 45%),linear-gradient(120deg,#c2410c,#ea580c 55%,#fb923c);color:#fff;padding:clamp(28px,6vw,64px) 0}
.hero h1{margin:0;font-size:clamp(1.8rem,4.5vw,3.2rem);letter-spacing:-.02em;line-height:1.1}
.hero p{margin:10px 0 18px;font-size:clamp(1rem,2vw,1.25rem);opacity:.95;max-width:640px}
.how{display:flex;gap:10px;flex-wrap:wrap}.how span{background:#ffffff2e;border:1px solid #ffffff55;padding:7px 14px;border-radius:999px;font-weight:600;font-size:.9rem}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:22px 0 14px}
.chip{border:1px solid #d6d3d1;background:#fff;border-radius:999px;padding:8px 16px;font-weight:600}.chip.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.shop{display:grid;grid-template-columns:minmax(0,1fr) 390px;gap:26px;align-items:start;padding-bottom:100px}
.menu{display:grid;grid-template-columns:repeat(auto-fill,minmax(235px,1fr));gap:18px}
.item{background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 2px 10px #44250a14;display:flex;flex-direction:column;transition:.2s}
.item:hover{transform:translateY(-3px);box-shadow:0 10px 26px #44250a22}.item.off{opacity:.6}
.art{height:130px;display:flex;align-items:center;justify-content:center;font-size:4.2rem;background:linear-gradient(135deg,#fff1e0,#ffd9b3);position:relative}
.sold{position:absolute;top:10px;right:10px;background:#1c1917;color:#fff;font-size:.72rem;padding:3px 10px;border-radius:999px;font-weight:700}
.ib{padding:14px 16px 16px;display:flex;flex-direction:column;gap:4px;flex:1}
.nm{font-weight:700;font-size:1.05rem}.ds{color:var(--mut);font-size:.86rem;flex:1}.cat{font-size:.72rem;color:#a8a29e;text-transform:uppercase;letter-spacing:.06em}
.foot{display:flex;justify-content:space-between;align-items:center;margin-top:8px}.pr{font-size:1.1rem;color:var(--brand)}
.step{display:inline-flex;align-items:center;gap:10px;background:#fff1e6;border-radius:999px;padding:3px}
.step button{width:30px;height:30px;border:0;border-radius:50%;background:var(--brand);color:#fff;font-weight:800;font-size:1.1rem;line-height:1}
.step span{min-width:16px;text-align:center;font-weight:700}
.cart{position:sticky;top:78px;background:#fff;border-radius:22px;padding:20px;box-shadow:0 6px 30px #44250a1f;max-height:calc(100vh - 96px);overflow:auto}
.cart h2{margin:0 0 4px;font-size:1.25rem}
.line{display:grid;grid-template-columns:1fr auto auto;gap:10px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.lnm small{display:block}.lt{min-width:62px;text-align:right}
.tbls{display:grid;grid-template-columns:repeat(5,1fr);gap:7px;margin:8px 0 14px}
.tbl{padding:10px 0;border:1.5px solid #d6d3d1;background:#fff;border-radius:10px;font-weight:700}.tbl.on{background:var(--brand);border-color:var(--brand);color:#fff}
.tot{display:flex;justify-content:space-between;font-weight:800;font-size:1.15rem;margin:12px 0}
.empty{color:var(--mut);text-align:center;padding:16px 0}
.sect{font-weight:700;margin:14px 0 2px}
#tracker{margin-top:14px;padding-top:14px;border-top:2px dashed var(--line)}#tracker:empty{display:none}
.prog{display:grid;grid-template-columns:repeat(6,1fr);gap:4px;margin:10px 0}.prog i{height:6px;border-radius:3px;background:#e7e5e4}.prog i.on{background:var(--green)}
.stag{padding:2px 10px;border-radius:999px;font-size:.72rem;font-weight:700;text-transform:capitalize;background:#e7e5e4}
.st-new{background:#e0e7ff;color:#3730a3}.st-preparing{background:#fef3c7;color:#92400e}.st-ready{background:#ccfbf1;color:#115e59}
.st-delivering{background:#dbeafe;color:#1e40af}.st-arrived{background:#dcfce7;color:#166534}.st-delivered{background:#e7e5e4}.st-cancelled{background:#fee2e2;color:#991b1b}
.staff{display:none;background:#fff;border:2px solid #fdba74;border-radius:20px;padding:18px;margin-top:22px}
body.devmode .staff{display:block}
.tab{border:1px solid #d6d3d1;background:#fff;border-radius:10px;padding:7px 14px;font-weight:600;color:var(--ink);text-decoration:none;font-size:.9rem}.tab.on{background:var(--ink);color:#fff}
#p_orders{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px;margin-top:14px}
.card{background:#fffdf9;border:1px solid var(--line);border-radius:14px;padding:14px}
.ord.done{opacity:.55}.olines{margin:8px 0;font-size:.92rem}
.mrow{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}.mname{flex:1;min-width:150px}.mname small{display:block}
.pin{width:90px;padding:7px;border:1px solid #d6d3d1;border-radius:8px}.cur{color:var(--mut);font-size:.85rem}
.form{margin-top:12px;display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.form label{display:flex;flex-direction:column;font-size:.8rem;color:var(--mut);gap:3px}.form input{padding:9px;border:1px solid #d6d3d1;border-radius:8px}
.form .full{grid-column:1/-1}
.cartbar{display:none;position:fixed;left:12px;right:12px;bottom:12px;z-index:25;border:0;border-radius:16px;padding:15px 18px;background:var(--ink);color:#fff;font-weight:700;justify-content:space-between;box-shadow:0 8px 30px #0006}
.close{display:none}
@media(max-width:920px){.shop{grid-template-columns:1fr}.cartbar{display:flex}body.cartopen .cartbar{display:none}
 .cart{position:fixed;left:0;right:0;bottom:0;top:auto;z-index:30;border-radius:22px 22px 0 0;max-height:88vh;transform:translateY(105%);transition:.25s}
 .cart.open{transform:none}.close{display:block;float:right}}
.modal{position:fixed;inset:0;background:#0007;display:none;align-items:center;justify-content:center;z-index:50}.modal.show{display:flex}
.modal .box{background:#fff;border-radius:18px;padding:22px;width:min(340px,92vw)}.modal input{width:100%;padding:12px;border:1px solid #d6d3d1;border-radius:10px;margin:12px 0 0}
#toast{position:fixed;left:50%;bottom:84px;transform:translate(-50%,20px);background:#1c1917;color:#fff;padding:10px 18px;border-radius:999px;opacity:0;transition:.2s;z-index:60;pointer-events:none;max-width:90vw}
#toast.show{opacity:1;transform:translate(-50%,0)}
</style></head><body>
<header class="top"><div class="wrap">
 <span class="logo">🤖 __NAME__</span><span class="sp"></span>
 <span class="pill" id="rob">Robot</span>
 <button class="btn ghost sm" id="staffBtn" onclick="staffClick()">🔒 Staff</button>
</div></header>
<section class="hero"><div class="wrap">
 <h1>Hungry? Order from your seat.</h1><p>__TAG__</p>
 <div class="how"><span>1 · Pick your food</span><span>2 · Choose your table</span><span>3 · Our robot brings it</span></div>
</div></section>
<main class="wrap">
 <section class="staff" id="staff">
  <div class="row wrapb" style="margin-top:0"><b style="font-size:1.1rem">Staff panel</b><span class="sp"></span>
   <button class="tab on" id="t_orders" onclick="tab('orders')">Orders <span id="ocount"></span></button>
   <button class="tab" id="t_menu" onclick="tab('menu')">Menu &amp; prices</button>
   <a class="tab" href="/robot">Robot console →</a></div>
  <div id="p_orders"></div>
  <div id="p_menu" style="display:none">
   <button class="btn sm" style="margin-top:14px" onclick="openForm(null)">＋ Add item</button>
   <div class="card form" id="form" style="display:none">
    <label>Name<input id="f_name" maxlength="60"></label>
    <label>Price (__CUR__)<input id="f_price" type="number" step="0.5" min="0"></label>
    <label>Category<input id="f_cat" list="catlist" maxlength="24"></label>
    <label>Emoji<input id="f_emoji" maxlength="8"></label>
    <label class="full">Description<input id="f_desc" maxlength="140"></label>
    <label style="flex-direction:row;align-items:center;gap:8px"><input id="f_av" type="checkbox" checked> Available</label>
    <div class="row full"><button class="btn sm" onclick="saveForm()">Save</button><button class="btn sm ghost" onclick="closeForm()">Cancel</button></div>
    <datalist id="catlist"></datalist>
   </div>
   <div id="mlist"></div>
  </div>
 </section>
 <div class="chips" id="cats"></div>
 <div class="shop">
  <div class="menu" id="menu"></div>
  <aside class="cart" id="cart">
   <button class="btn sm ghost close" onclick="toggleCart()">✕</button>
   <h2>Your order</h2>
   <div id="lines"></div>
   <div class="sect">Your table</div><div class="tbls" id="tables"></div>
   <div class="tot"><span>Total</span><span id="total"></span></div>
   <button class="btn wide" id="placeBtn" onclick="place()"></button>
   <div id="tracker"></div>
   <button class="btn ghost wide" onclick="callRobot()">🤖 Call the robot to my table</button>
  </aside>
 </div>
</main>
<button class="cartbar" onclick="toggleCart()"><span id="cbTxt"></span><b id="cbTot"></b></button>
<div class="modal" id="modal" onclick="if(event.target===this)closeModal()"><div class="box"><b>Staff sign in</b>
 <input id="codeIn" type="password" inputmode="numeric" placeholder="Passcode" autocomplete="off" onkeydown="if(event.key==='Enter')unlock()">
 <button class="btn wide" onclick="unlock()">Unlock</button></div></div>
<div id="toast"></div>
<script>
const CUR="__CUR__",TABLES=__TABLES__;
const $=id=>document.getElementById(id);
function h(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e;}
const money=v=>CUR+' '+Number(v).toFixed(2).replace(/\.00$/,'');
const active=o=>!!o&&!['delivered','cancelled'].includes(o.status);
const RS={IDLE:['ok','Robot ready'],NAVIGATING:['busy','Robot delivering'],ARRIVED:['busy','Robot at a table'],RETURNING:['busy','Robot returning'],HELP:['bad','Robot needs help'],TEST:['warn','Robot in test mode'],BOOT:['warn','Robot starting'],'CAMERA ONLY':['warn','Camera only']};
const STEPS=[['new','Received'],['preparing','Preparing'],['ready','Ready'],['delivering','On the way'],['arrived','Arrived'],['delivered','Delivered']];
const ACT={new:[['preparing','Start preparing',''],['cancelled','Cancel','red']],preparing:[['ready','Mark ready',''],['cancelled','Cancel','red']],ready:[['send','🤖 Send robot','green'],['cancelled','Cancel','red']],arrived:[['delivered','Mark delivered','']]};
let items=[],cat='All',cart={},menuVer=-1,orders=[],editId=null,toastT=null,lastOrder=null;
let code=sessionStorage.getItem('devcode')||'',myOrder=+localStorage.getItem('order')||0;
let table=+(new URLSearchParams(location.search).get('table')||localStorage.getItem('table')||0);
if(!TABLES.includes(table))table=0;

function toast(m){const t=$('toast');t.textContent=m||'';t.className=m?'show':'';clearTimeout(toastT);if(m)toastT=setTimeout(()=>{t.className='';},3500);}
async function api(url,body){
 const o=body===undefined?{headers:{'X-Dev-Code':code}}:{method:'POST',headers:{'Content-Type':'application/json','X-Dev-Code':code},body:JSON.stringify(body)};
 const r=await fetch(url,o);const j=await r.json().catch(()=>({ok:false,message:'Bad reply'}));
 if(r.status===403&&code)lock();return j;}

/* ---------- menu and cart ---------- */
const count=()=>Object.values(cart).reduce((a,b)=>a+b,0);
const total=()=>Object.entries(cart).reduce((s,[id,q])=>{const m=items.find(x=>x.id===id);return s+(m?m.price*q:0);},0);
function chg(id,d){const n=(cart[id]||0)+d;if(n<=0)delete cart[id];else cart[id]=Math.min(n,20);renderMenu();renderCart();}
function stepper(id,q){const s=h('div','step'),m=h('button','','−'),p=h('button','','+');
 m.onclick=()=>chg(id,-1);p.onclick=()=>chg(id,1);s.append(m,h('span','',q),p);return s;}
async function loadMenu(){
 const j=await api('/api/menu');items=j.items;menuVer=j.version;
 const cats=[...new Set(items.map(m=>m.category))];if(cat!=='All'&&!cats.includes(cat))cat='All';
 const box=$('cats');box.replaceChildren();
 ['All',...cats].forEach(c=>{const b=h('button','chip'+(c===cat?' on':''),c);b.onclick=()=>{cat=c;loadMenu();};box.appendChild(b);});
 $('catlist').replaceChildren(...cats.map(c=>{const o=document.createElement('option');o.value=c;return o;}));
 renderMenu();renderCart();renderMList();}
function renderMenu(){
 const box=$('menu');box.replaceChildren();
 items.filter(m=>cat==='All'||m.category===cat).forEach(m=>{
  const q=cart[m.id]||0,c=h('div','item'+(m.available?'':' off')),art=h('div','art',m.emoji);
  if(!m.available)art.appendChild(h('span','sold','Sold out'));
  const b=h('div','ib'),f=h('div','foot');b.append(h('div','cat',m.category),h('div','nm',m.name),h('div','ds',m.desc));
  f.appendChild(h('b','pr',money(m.price)));
  if(m.available){if(q)f.appendChild(stepper(m.id,q));else{const a=h('button','btn sm','Add');a.onclick=()=>chg(m.id,1);f.appendChild(a);}}
  b.appendChild(f);c.append(art,b);box.appendChild(c);});
 if(!box.children.length)box.appendChild(h('p','empty','Nothing here yet.'));}
function renderCart(){
 const box=$('lines');box.replaceChildren();
 Object.keys(cart).forEach(id=>{const m=items.find(x=>x.id===id);if(!m){delete cart[id];return;}
  const r=h('div','line'),nm=h('div','lnm');nm.append(h('div','',m.emoji+' '+m.name),h('small','',money(m.price)));
  r.append(nm,stepper(id,cart[id]),h('b','lt',money(m.price*cart[id])));box.appendChild(r);});
 if(!count())box.appendChild(h('p','empty','Your cart is empty. Add something tasty!'));
 $('total').textContent=money(total());
 const tb=$('tables');tb.replaceChildren();
 TABLES.forEach(t=>{const b=h('button','tbl'+(t===table?' on':''),t);b.onclick=()=>{table=t;localStorage.setItem('table',t);renderCart();};tb.appendChild(b);});
 const pb=$('placeBtn');pb.disabled=!count()||!table;
 pb.textContent=!count()?'Add items to order':(!table?'Choose your table':'Place order · '+money(total()));
 $('cbTxt').textContent=count()?count()+' item'+(count()>1?'s':'')+' · view order':(active(lastOrder)?'Track your order':'Your order');
 $('cbTot').textContent=count()?money(total()):'';}
function toggleCart(){$('cart').classList.toggle('open');document.body.classList.toggle('cartopen');}
async function place(){
 if(!count()||!table)return;$('placeBtn').disabled=true;
 const j=await api('/api/place',{table:table,items:Object.entries(cart).map(([id,qty])=>({id:id,qty:qty}))});
 toast(j.message);
 if(j.ok){cart={};myOrder=j.order.id;localStorage.setItem('order',myOrder);lastOrder=j.order;renderMenu();renderTracker();}
 renderCart();}
async function callRobot(){if(!table){toast('Choose your table first');return;}toast((await api('/api/order',{kind:'call',table:table})).message);}
function renderTracker(){
 const o=lastOrder,box=$('tracker');box.replaceChildren();if(!o)return;
 const hd=h('div','between'),lab=(STEPS.find(s=>s[0]===o.status)||[0,o.status])[1];
 hd.append(h('b','','Order #'+o.id+' · Table '+o.table),h('span','stag st-'+o.status,o.status==='cancelled'?'Cancelled':lab));
 const bar=h('div','prog'),idx=STEPS.findIndex(s=>s[0]===o.status);
 STEPS.forEach((s,i)=>bar.appendChild(h('i',o.status!=='cancelled'&&i<=idx?'on':'')));
 box.append(hd,bar,h('div','small',o.items.map(l=>l.qty+'× '+l.name).join(', ')+' — '+money(o.total)));
 if(o.status==='arrived'){const b=h('button','btn green wide','✅ I collected my order');b.onclick=async()=>{toast((await api('/api/ok',{})).message);};box.appendChild(b);}
 if(!active(o)){const b=h('button','btn ghost wide','Start a new order');b.onclick=()=>{lastOrder=null;myOrder=0;localStorage.removeItem('order');renderTracker();renderCart();};box.appendChild(b);}}

/* ---------- staff ---------- */
function applyMode(){document.body.classList.toggle('devmode',!!code);$('staffBtn').textContent=code?'🔓 Staff':'🔒 Staff';}
function lock(){code='';sessionStorage.removeItem('devcode');applyMode();}
function staffClick(){if(code){lock();toast('Staff panel locked');}else{$('modal').classList.add('show');$('codeIn').focus();}}
function closeModal(){$('modal').classList.remove('show');}
async function unlock(){
 const c=$('codeIn').value,r=await fetch('/api/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:c})});
 if(r.ok){code=c;sessionStorage.setItem('devcode',c);$('codeIn').value='';closeModal();applyMode();toast('Staff panel unlocked');tick();}
 else toast('Wrong passcode');}
function tab(t){$('p_orders').style.display=t==='orders'?'grid':'none';$('p_menu').style.display=t==='menu'?'block':'none';
 $('t_orders').classList.toggle('on',t==='orders');$('t_menu').classList.toggle('on',t==='menu');}
function ago(t){const m=Math.max(0,Math.round((Date.now()/1000-t)/60));return m<1?'just now':m+' min ago';}
function renderOrders(){
 const box=$('p_orders');box.replaceChildren();
 const n=orders.filter(active).length;$('ocount').textContent=n?'('+n+')':'';
 if(!orders.length){box.appendChild(h('p','empty','No orders yet.'));return;}
 orders.forEach(o=>{
  const c=h('div','card ord'+(active(o)?'':' done')),hd=h('div','between'),ul=h('div','olines'),bs=h('div','row wrapb');
  hd.append(h('b','','#'+o.id+' · Table '+o.table),h('span','stag st-'+o.status,o.status));
  o.items.forEach(l=>ul.appendChild(h('div','',l.qty+'× '+l.name)));
  (ACT[o.status]||[]).forEach(([a,t,k])=>{const b=h('button','btn sm '+k,t);b.onclick=()=>orderAct(o.id,a);bs.appendChild(b);});
  if(o.status==='delivering')bs.appendChild(h('span','small','🤖 on the way...'));
  c.append(hd,h('div','small',ago(o.time)+' · '+money(o.total)),ul,bs);box.appendChild(c);});}
async function orderAct(id,a){const j=await api('/api/orders/'+id,{action:a});toast(j.message);tick();}
function renderMList(){
 const box=$('mlist');box.replaceChildren();
 items.forEach(m=>{
  const r=h('div','card mrow'),nm=h('div','mname'),pr=document.createElement('input');
  nm.append(h('b','',m.emoji+' '+m.name),h('small','',m.category));
  pr.type='number';pr.step='0.5';pr.min='0';pr.value=m.price;pr.className='pin';pr.onchange=()=>saveItem(m,{price:pr.value},m.name+' price updated');
  const av=h('button','btn sm '+(m.available?'':'grey'),m.available?'Available':'Sold out');av.onclick=()=>saveItem(m,{available:!m.available});
  const ed=h('button','btn sm ghost','Edit'),dl=h('button','btn sm red','Delete');
  ed.onclick=()=>openForm(m);dl.onclick=async()=>{if(confirm('Delete '+m.name+'?')){toast((await api('/api/menu',{op:'delete',id:m.id})).message);loadMenu();}};
  r.append(nm,h('span','cur',CUR),pr,av,ed,dl);box.appendChild(r);});}
async function saveItem(m,change,msg){const j=await api('/api/menu',{item:Object.assign({},m,change)});toast(j.ok?(msg||'Saved'):j.message);loadMenu();}
function openForm(m){editId=m?m.id:null;
 $('f_name').value=m?m.name:'';$('f_price').value=m?m.price:'';$('f_cat').value=m?m.category:(cat==='All'?'':cat);
 $('f_emoji').value=m?m.emoji:'';$('f_desc').value=m?m.desc:'';$('f_av').checked=m?m.available:true;
 $('form').style.display='grid';$('form').scrollIntoView({behavior:'smooth',block:'nearest'});$('f_name').focus();}
function closeForm(){$('form').style.display='none';}
async function saveForm(){
 const j=await api('/api/menu',{item:{id:editId,name:$('f_name').value,price:$('f_price').value,category:$('f_cat').value,emoji:$('f_emoji').value,desc:$('f_desc').value,available:$('f_av').checked}});
 toast(j.message);if(j.ok){closeForm();loadMenu();}}

/* ---------- polling ---------- */
async function tick(){
 try{
  const s=await (await fetch('/api/status')).json(),r=RS[s.state]||['warn',s.state];
  $('rob').className='pill '+r[0];$('rob').textContent='🤖 '+r[1];
  const st=await (await fetch('/api/store')).json();
  if(st.menu_version!==menuVer)await loadMenu();
  if(myOrder&&(!lastOrder||active(lastOrder))){
   const j=await api('/api/order/'+myOrder);
   if(j.ok){lastOrder=j.order;renderTracker();renderCart();}
   else{myOrder=0;lastOrder=null;localStorage.removeItem('order');renderTracker();}}
  if(code){const j=await api('/api/orders');if(j.ok){orders=j.orders;renderOrders();}}
 }catch(e){$('rob').className='pill bad';$('rob').textContent='Robot offline';}}
applyMode();tab('orders');renderCart();
if(code)fetch('/api/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:code})}).then(r=>{if(!r.ok)lock();});
tick();setInterval(tick,2000);
</script></body></html>"""