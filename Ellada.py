import asyncio
import json
import os
import re
import time
from typing import Any
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, LabeledPrice, PreCheckoutQuery
from bs4 import BeautifulSoup
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Origin": "https://kaspi.kz",
    "Referer": "https://kaspi.kz/",
}
DEFAULT_CITY_ID = "750000000"
DATA_DIR = os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.getenv("DATA_DIR", "/data")
os.makedirs(DATA_DIR, exist_ok=True)
WATCH_FILE = os.path.join(DATA_DIR, "watches.json")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
print("DATA_DIR =", DATA_DIR, "файлы:", os.listdir(DATA_DIR), flush=True)

CHECK_INTERVAL = 900
watches: dict[str, dict] = {}
TRIAL_DAYS = 7
PRICE_STARS = 100
SUB_DAYS = 30
ADMIN_IDS = [8357953083]

def atomic_save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def load_json(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"БИТЫЙ JSON {path}: {e}", flush=True)
            return {}
    return {}

def load_users():
    return load_json(USERS_FILE)

def save_users(u):
    try:
        atomic_save(USERS_FILE, u)
    except Exception as e:
        print(f"Ошибка сохранения юзеров: {e}", flush=True)

users_db = load_users()

def has_access(user_id: int) -> tuple[bool, str]:
    uid = str(user_id)
    now = time.time()
    user = users_db.get(uid)
    if not user:
        users_db[uid] = {"trial_start": now, "trial_end": now + TRIAL_DAYS * 86400, "paid_until": 0}
        save_users(users_db)
        return True, f"🎁 Пробный период активирован! У тебя {TRIAL_DAYS} дней бесплатно."
    if user.get("paid_until", 0) > now:
        days = int((user["paid_until"] - now) / 86400) + 1
        return True, f"Осталось оплаченных дней: {days}"
    if user.get("trial_end", 0) > now:
        days = int((user["trial_end"] - now) / 86400) + 1
        return True, f"Пробный период: осталось {days} дн."
    return False, "⛔ Пробный период закончился. Оплати подписку, чтобы продолжить."

def load_watches():
    global watches
    watches = load_json(WATCH_FILE)

def save_watches():
    try:
        atomic_save(WATCH_FILE, watches)
    except Exception as e:
        print(f"Ошибка сохранения: {e}", flush=True)

def resolve_merchant_id(session: requests.Session, raw_input: str) -> tuple[str, str]:
    text = raw_input.strip()
    if re.fullmatch(r"\d{4,}", text):
        return text, f"https://kaspi.kz/shop/m/{text}/products/"
    url_patterns = [r"/shop/m/(\d+)", r"/merchant/(\d+)", r"merchantId=(\d+)", r"/shop/[^/?#]+-(\d+)/?(?:\?|$)"]
    for pat in url_patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1), text
    resp = session.get(text, headers=DEFAULT_HEADERS, timeout=20, allow_redirects=True)
    final_url = str(resp.url)
    body = resp.text or ""
    for pat in url_patterns:
        m = re.search(pat, final_url)
        if m:
            return m.group(1), final_url
    body_patterns = [r'"merchantId"\s*:\s*"?(\d{4,})"?', r"/shop/m/(\d+)", r"/shop/info/merchant/(\d+)", r"merchant/(\d{4,})"]
    for pat in body_patterns:
        m = re.search(pat, body)
        if m:
            return m.group(1), final_url
    soup = BeautifulSoup(body, "html.parser")
    for link in soup.find_all(["a", "link"], href=True):
        m = re.search(r"/shop/m/(\d+)|/merchant/(\d+)|merchantId=(\d+)", link["href"])
        if m:
            mid = next(g for g in m.groups() if g)
            return mid, final_url
    raise ValueError(f"Не удалось определить ID магазина по ссылке: {text}")

def _slugify(text: str) -> str:
    translit = {
        'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo',
        'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'j', 'к': 'k', 'л': 'l', 'м': 'm',
        'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
        'ф': 'f', 'х': 'h', 'ц': 'c', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch',
        'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
    }
    text = str(text).lower()
    text = ''.join(translit.get(ch, ch) for ch in text)
    cleaned = [ch if ch.isalnum() else ' ' for ch in text]
    slug = '-'.join(''.join(cleaned).split())
    return slug or "tovar"

def _extract_products_from_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in items:
        pid = str(item.get("id") or item.get("productId") or item.get("masterSku") or "")
        name = item.get("title") or item.get("name") or item.get("productName") or f"Товар {pid}"
        price = item.get("unitPrice") or item.get("price") or item.get("minPrice")
        shop_link = item.get("shopLink") or item.get("link") or item.get("url") or ""
        if shop_link:
            shop_link = shop_link.split("?")[0]
            if shop_link.startswith("/"):
                shop_link = f"https://kaspi.kz{shop_link}"
            if "kaspi.kz/p/" in shop_link:
                shop_link = shop_link.replace("kaspi.kz/p/", "kaspi.kz/shop/p/")
            if f"/shop/p/-{pid}/" in shop_link or shop_link.endswith(f"/shop/p/{pid}/"):
                shop_link = f"https://kaspi.kz/shop/p/{_slugify(name)}-{pid}/"
        elif pid:
            shop_link = f"https://kaspi.kz/shop/p/{_slugify(name)}-{pid}/"
        if pid and price is not None:
            result.append({"id": pid, "name": name, "my_price": float(price), "url": shop_link})
    return result

def fetch_merchant_products(session: requests.Session, merchant_id: str, city_id: str, max_items: int = 100, delay: float = 0.7) -> list[dict[str, Any]]:
    clean_merchant_page = f"https://kaspi.kz/shop/m/{merchant_id}/products/"
    headers = {**DEFAULT_HEADERS, "Accept": "application/json, text/plain, */*", "Referer": clean_merchant_page, "X-KS-City": city_id}
    products: list[dict[str, Any]] = []
    page = 0
    api_url = "https://kaspi.kz/yml/product-view/pl/results"
    while len(products) < max_items:
        params = {"page": page, "q": f":allMerchants:{merchant_id}", "text": "", "sort": "relevance", "qs": "", "ui": "d", "i": "-1", "c": city_id}
        resp = session.get(api_url, params=params, headers=headers, timeout=20)
        if resp.status_code != 200:
            break
        data = resp.json()
        cards = data.get("data") or data.get("cards") or data.get("products") or []
        if not cards:
            break
        products.extend(_extract_products_from_items(cards))
        page += 1
        time.sleep(delay)
    if products:
        return products[:max_items]
    html_headers = {**DEFAULT_HEADERS, "X-KS-City": city_id}
    html_resp = session.get(clean_merchant_page, headers=html_headers, timeout=20)
    html_resp.raise_for_status()
    html = html_resp.text
    m = re.search(r"BACKEND\.components\.catalog\s*=\s*(\{.*?\});\s*\n", html, re.DOTALL)
    if m:
        try:
            catalog_json = json.loads(m.group(1))
            cards = catalog_json.get("productListData", {}).get("cards") or catalog_json.get("cards") or []
            products = _extract_products_from_items(cards)
        except json.JSONDecodeError:
            pass
    return products[:max_items]

def fetch_product_offers(session: requests.Session, product_id: str, product_url: str, city_id: str, max_pages: int = 2, delay: float = 0.7) -> list[dict[str, Any]]:
    api_url = f"https://kaspi.kz/yml/offer-view/offers/{product_id}"
    headers = {**DEFAULT_HEADERS, "Accept": "application/json, text/plain, */*", "Content-Type": "application/json; charset=UTF-8", "Referer": product_url or "https://kaspi.kz/"}
    all_offers: list[dict[str, Any]] = []
    page_size = 64
    for page in range(max_pages):
        payload = {"cityId": city_id, "limit": page_size, "page": page, "sort": True}
        resp = session.post(api_url, json=payload, headers=headers, timeout=20)
        resp.raise_for_status()
        offers = resp.json().get("offers") or []
        if not offers:
            break
        all_offers.extend(offers)
        if len(offers) < page_size:
            break
        time.sleep(delay)
    return all_offers

def analyze_competitors(my_merchant_id: str, my_price: float, offers: list[dict[str, Any]]) -> dict[str, Any]:
    competitors: list[dict[str, Any]] = []
    for o in offers:
        merchant_id = str(o.get("merchantId") or "")
        merchant_name = o.get("merchantName") or "Неизвестный продавец"
        price = o.get("price")
        if price is None:
            continue
        price_val = float(price)
        if my_merchant_id and merchant_id == my_merchant_id:
            continue
        competitors.append({"merchant": merchant_name, "price": price_val, "diff": price_val - my_price})
    competitors.sort(key=lambda x: x["price"])
    cheaper = [c for c in competitors if c["price"] < my_price]
    min_comp_price = competitors[0]["price"] if competitors else None
    return {"competitors_count": len(competitors), "cheaper_count": len(cheaper), "min_competitor_price": min_comp_price, "price_gap_to_min": (min_comp_price - my_price) if min_comp_price is not None else None, "top_cheaper": cheaper[:3], "all_competitors": competitors}

def check_watch_once(watch: dict) -> list[str]:
    merchant_id = watch["merchant_id"]
    city_id = watch.get("city_id", DEFAULT_CITY_ID)
    limit = watch.get("limit", 100)
    last_state = watch.get("last_state", {}) or {}
    session = requests.Session()
    try:
        session.get("https://kaspi.kz/", headers=DEFAULT_HEADERS, timeout=20)
    except requests.RequestException:
        pass
    products = fetch_merchant_products(session=session, merchant_id=merchant_id, city_id=city_id, max_items=limit)
    alerts: list[str] = []
    new_state: dict[str, dict] = {}
    is_first = len(last_state) == 0
    for prod in products:
        pid = prod["id"]
        my_price = prod["my_price"]
        product_url = prod.get("url") or f"https://kaspi.kz/shop/p/-{pid}/"
        try:
            offers = fetch_product_offers(session=session, product_id=pid, product_url=product_url, city_id=city_id)
            for o in offers:
                if str(o.get("merchantId") or "") == merchant_id and o.get("price") is not None:
                    my_price = float(o["price"])
                    break
            stats = analyze_competitors(merchant_id, my_price, offers)
        except Exception:
            continue
        new_state[pid] = {"my_price": my_price, "min_comp": stats["min_competitor_price"], "count": stats["competitors_count"], "name": prod["name"], "url": product_url}
        if is_first:
            continue
        prev = last_state.get(pid)
        if prev is None:
            continue
        if stats["competitors_count"] > prev.get("count", 0):
            alerts.append(f"🆕 НОВЫЙ ПРОДАВЕЦ!\nТовар: {prod['name']}\nБыло: {prev.get('count', 0)} | Стало: {stats['competitors_count']}\nТвоя цена: {my_price:,.0f} ₸".replace(",", " ") + f"\nСсылка: {product_url}")
        if stats["min_competitor_price"] is not None and stats["min_competitor_price"] < my_price:
            prev_min = prev.get("min_comp")
            if prev_min is None or prev_min >= my_price or stats["min_competitor_price"] < prev_min:
                alerts.append(f"⚠️ КТО-ТО ПОСТАВИЛ НИЖЕ!\nТовар: {prod['name']}\nТвоя цена: {my_price:,.0f} ₸".replace(",", " ") + f"\nЕго цена: {stats['min_competitor_price']:,.0f} ₸".replace(",", " ") + f"\nСсылка: {product_url}")
        time.sleep(0.4)
    watch["last_state"] = new_state
    return alerts

def run_competitor_check(raw_url: str, city_id: str = DEFAULT_CITY_ID, limit: int = 100) -> str:
    session = requests.Session()
    try:
        session.get("https://kaspi.kz/", headers=DEFAULT_HEADERS, timeout=20)
    except requests.RequestException:
        pass
    merchant_id, resolved_url = resolve_merchant_id(session, raw_url)
    products = fetch_merchant_products(session=session, merchant_id=merchant_id, city_id=city_id, max_items=limit)
    if not products:
        return f"Магазин ID: {merchant_id}\nНе удалось получить список товаров. Возможно, изменился формат API Kaspi или требуется передача cookies."
    lines: list[str] = [f"Магазин ID: {merchant_id} | Город: {city_id}", f"Проверено товаров: {len(products)}", f"Источник: {resolved_url}", ""]
    for idx, prod in enumerate(products, start=1):
        my_price = prod["my_price"]
        product_url = prod.get("url") or f"https://kaspi.kz/shop/p/-{prod['id']}/"
        try:
            offers = fetch_product_offers(session=session, product_id=prod["id"], product_url=product_url, city_id=city_id)
            for o in offers:
                if str(o.get("merchantId") or "") == merchant_id and o.get("price") is not None:
                    my_price = float(o["price"])
                    break
            stats = analyze_competitors(merchant_id, my_price, offers)
        except requests.RequestException as exc:
            lines.append(f"{idx}. {prod['name']}")
            lines.append(f"   Ссылка: {product_url}")
            lines.append(f"   Ошибка загрузки офферов: {exc}")
            lines.append("")
            continue
        lines.append(f"{idx}. {prod['name']}")
        lines.append(f"   Ссылка: {product_url}")
        lines.append(f"   Цена магазина: {my_price:,.0f} ₸".replace(",", " "))
        if stats["min_competitor_price"] is None:
            lines.append("   Конкурентов нет.")
        else:
            gap = stats["price_gap_to_min"]
            gap_str = f"{gap:+,.0f} ₸".replace(",", " ") if gap is not None else "—"
            min_p = f"{stats['min_competitor_price']:,.0f} ₸".replace(",", " ")
            lines.append(f"   Конкурентов: {stats['competitors_count']} | Дешевле нас: {stats['cheaper_count']} | Мин. цена: {min_p} ({gap_str})")
            for comp in stats["top_cheaper"]:
                c_price = f"{comp['price']:,.0f} ₸".replace(",", " ")
                c_diff = f"{comp['diff']:+,.0f} ₸".replace(",", " ")
                lines.append(f"   • {comp['merchant']}: {c_price} ({c_diff})")
        lines.append("")
        time.sleep(0.5)
    return "\n".join(lines).strip()

def split_message(text: str, chunk_size: int = 3900) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines(keepends=True):
        if len(line) > chunk_size:
            if current:
                chunks.append("".join(current))
                current = []
                current_len = 0
            for i in range(0, len(line), chunk_size):
                chunks.append(line[i:i + chunk_size])
            continue
        if current_len + len(line) > chunk_size:
            chunks.append("".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += len(line)
    if current:
        chunks.append("".join(current))
    return chunks

dp = Dispatcher()
bot_instance: Bot | None = None

async def watch_loop():
    await asyncio.sleep(10)
    while True:
        await asyncio.sleep(CHECK_INTERVAL)
        if not bot_instance:
            continue
        for chat_id_str, watch in list(watches.items()):
            try:
                ok, _ = has_access(int(chat_id_str))
                if not ok:
                    continue
            except Exception:
                pass
            try:
                alerts = await asyncio.to_thread(check_watch_once, watch)
                save_watches()
                for alert in alerts:
                    await bot_instance.send_message(int(chat_id_str), alert, disable_web_page_preview=True)
            except Exception as e:
                print(f"Ошибка watch {chat_id_str}: {e}", flush=True)

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

@dp.message(Command("admin"))
async def cmd_admin(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Тебе сюда нельзя 😎")
        return
    await message.answer(
        "👑 Админ панель\n\n"
        "/users - список всех юзеров\n"
        "/stats - сколько всего, сколько платных\n"
        "/give <user_id> <дней> - выдать подписку\n"
        "/take <user_id> - забрать подписку\n"
        "/broadcast <текст> - рассылка всем"
    )

@dp.message(Command("users"))
async def cmd_users(message: Message):
    if not is_admin(message.from_user.id):
        return
    if not users_db:
        await message.answer("Пока никого нет")
        return
    lines = []
    for uid, u in users_db.items():
        now = time.time()
        paid = u.get("paid_until", 0)
        trial = u.get("trial_end", 0)
        if paid > now:
            status = f"💰 оплачен до {time.strftime('%d.%m', time.localtime(paid))}"
        elif trial > now:
            status = "🎁 пробный"
        else:
            status = "⛔ закончился"
        lines.append(f"{uid} - {status}")
    await message.answer("\n".join(lines))

@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    now = time.time()
    total = len(users_db)
    paid = sum(1 for u in users_db.values() if u.get("paid_until", 0) > now)
    trial = sum(1 for u in users_db.values() if u.get("paid_until", 0) <= now and u.get("trial_end", 0) > now)
    await message.answer(f"👥 Всего: {total}\n💰 Платных: {paid}\n🎁 На пробном: {trial}\n👀 Слежек активных: {len(watches)}")

@dp.message(Command("give"))
async def cmd_give(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Так: /give 123456789 30")
        return
    uid = parts[1]
    days = int(parts[2])
    now = time.time()
    user = users_db.get(uid, {"trial_start": now, "trial_end": now, "paid_until": 0})
    base = max(user.get("paid_until", 0), now)
    user["paid_until"] = base + days * 86400
    users_db[uid] = user
    save_users(users_db)
    await message.answer(f"✅ Выдал {uid} на {days} дней")
    try:
        if bot_instance:
            await bot_instance.send_message(int(uid), f"🎉 Админ выдал тебе подписку на {days} дней!")
    except Exception:
        pass

@dp.message(Command("take"))
async def cmd_take(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Так: /take 123456789")
        return
    uid = parts[1]
    if uid in users_db:
        users_db[uid]["paid_until"] = 0
        users_db[uid]["trial_end"] = 0
        save_users(users_db)
        await message.answer(f"❌ Забрал у {uid}")

@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message):
    if not is_admin(message.from_user.id):
        return
    text = (message.text or "").replace("/broadcast", "", 1).strip()
    if not text:
        await message.answer("Так: /broadcast Привет всем!")
        return
    sent = 0
    for uid in list(users_db.keys()):
        try:
            if bot_instance:
                await bot_instance.send_message(int(uid), text)
                sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Отправил {sent} людям")

@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    ok, msg = has_access(message.from_user.id)
    await message.answer(f"{msg}\n\nОтправьте ссылку на магазин Kaspi.kz, и я проверю цены конкурентов.\n\nКоманды:\n/check <ссылка> [city_id] [limit]\n/watch <ссылка>\n/unwatch\n/status\n/pay - оплатить 100 ⭐ на 30 дней")

@dp.message(Command("check"))
async def cmd_check(message: Message) -> None:
    ok, msg = has_access(message.from_user.id)
    if not ok:
        await message.answer(f"{msg}\n\nНажми /pay чтобы оплатить 100 ⭐ за 30 дней")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Укажите ссылку после команды /check")
        return
    raw_url = parts[1]
    city_id = parts[2] if len(parts) >= 3 and re.fullmatch(r"\d{9}", parts[2]) else DEFAULT_CITY_ID
    limit = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 100
    limit = max(1, min(limit, 1000))
    status_msg = await message.answer(f"Собираю данные... {msg}")
    try:
        report = await asyncio.to_thread(run_competitor_check, raw_url, city_id, limit)
    except Exception as exc:
        await status_msg.edit_text(f"Ошибка при проверке: {exc}")
        return
    await status_msg.delete()
    for part in split_message(report):
        await message.answer(part, disable_web_page_preview=True)

@dp.message(Command("watch"))
async def cmd_watch(message: Message) -> None:
    ok, msg = has_access(message.from_user.id)
    if not ok:
        await message.answer(f"{msg}\n\nНажми /pay чтобы оплатить 100 ⭐ за 30 дней")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Укажите ссылку: /watch <ссылка>")
        return
    raw_url = parts[1]
    city_id = parts[2] if len(parts) >= 3 and re.fullmatch(r"\d{9}", parts[2]) else DEFAULT_CITY_ID
    limit = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 1000
    status_msg = await message.answer("Включаю слежку... Первая проверка, пару минут...")
    try:
        session = requests.Session()
        merchant_id, _ = await asyncio.to_thread(resolve_merchant_id, session, raw_url)
        watch = {"raw_url": raw_url, "merchant_id": merchant_id, "city_id": city_id, "limit": limit, "last_state": {}}
        await asyncio.to_thread(check_watch_once, watch)
        watches[str(message.chat.id)] = watch
        save_watches()
        await status_msg.edit_text(f"✅ Слежка включена! Товаров: {len(watch['last_state'])} Проверяю каждые 15 мин.")
    except Exception as exc:
        await status_msg.edit_text(f"Ошибка: {exc}")

@dp.message(Command("unwatch"))
async def cmd_unwatch(message: Message) -> None:
    chat_id = str(message.chat.id)
    if chat_id in watches:
        del watches[chat_id]
        save_watches()
        await message.answer("❌ Слежка выключена.")
    else:
        await message.answer("Слежка не была включена.")

@dp.message(Command("status"))
async def cmd_status(message: Message) -> None:
    ok, msg = has_access(message.from_user.id)
    w = watches.get(str(message.chat.id))
    watch_text = f"👀 Слежу за: {w['merchant_id']} Товаров: {len(w.get('last_state', {}))}" if w else "Слежка не включена. /watch <ссылка>"
    await message.answer(f"Подписка: {msg}\nДоступ: {'✅ есть' if ok else '❌ нет'}\n{watch_text}\n\nОплатить: /pay")

@dp.message(Command("pay"))
async def cmd_pay(message: Message):
    await message.answer_invoice(title="Подписка Kaspi Bot", description="Доступ на 30 дней ко всем функциям", payload="sub_30_days", currency="XTR", prices=[LabeledPrice(label="Подписка 30 дней", amount=PRICE_STARS)])

@dp.pre_checkout_query()
async def pre_checkout(pre: PreCheckoutQuery):
    await pre.answer(ok=True)

@dp.message(F.successful_payment)
async def on_pay(message: Message):
    uid = str(message.from_user.id)
    now = time.time()
    user = users_db.get(uid, {})
    base = max(user.get("paid_until", 0), now)
    user["paid_until"] = base + SUB_DAYS * 86400
    users_db[uid] = user
    save_users(users_db)
    await message.answer(f"✅ Оплата прошла! Подписка до {time.strftime('%d.%m.%Y', time.localtime(user['paid_until']))}")

@dp.message(F.text)
async def handle_link(message: Message) -> None:
    text = (message.text or "").strip()
    if "kaspi.kz" not in text and not re.fullmatch(r"\d{4,}", text):
        await message.answer("Пришлите ссылку на магазин Kaspi.kz или команду /check <ссылка>.")
        return
    ok, msg = has_access(message.from_user.id)
    if not ok:
        await message.answer(f"{msg}\n\nНажми /pay чтобы оплатить 100 ⭐ за 30 дней")
        return
    status_msg = await message.answer("Проверяю каталог магазина и цены конкурентов...")
    try:
        report = await asyncio.to_thread(run_competitor_check, text, DEFAULT_CITY_ID, 100)
    except Exception as exc:
        await status_msg.edit_text(f"Ошибка при проверке: {exc}")
        return
    await status_msg.delete()
    for part in split_message(report):
        await message.answer(part, disable_web_page_preview=True)
if __name__ == "__main__":
    asyncio.run(main())
@dp.message(Command("balance"))
async def cmd_balance(message: Message):
    if not is_admin(message.from_user.id):
        return
    try:
        bal = await bot_instance.get_my_star_balance()
        await message.answer(f"⭐ Баланс бота: {bal.amount} звёзд")
    except Exception as e:
        await message.answer(f"Не получилось узнать баланс: {e}")  

async def main():
    global bot_instance
    load_watches()
    bot_instance = Bot(token=BOT_TOKEN)
    asyncio.create_task(watch_loop())
    await dp.start_polling(bot_instance)

