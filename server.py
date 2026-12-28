from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import requests
import sqlite3
import time
import random
import os
import re

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

API_KEY = os.getenv("GEMINI_API_KEY", "PUT_KEY_HERE")
URL = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={API_KEY}"

DB_PATH = '/data/gamezone.db' if os.path.exists('/data') else 'gamezone.db'

# مفتاح الإدارة (غيره من Railway Variables أو هنا)
ADMIN_KEY = os.getenv("ADMIN_KEY", "gamezone-admin")

chat_sessions = {}
OTP_TTL_SECONDS = 300

CATALOG = """
قائمة الأسعار الرسمية للموقع (استخدمها حرفياً وممنوع تأليف أي سعر غيرها):
- حساب ببجي أسطوري (مستوى 60، سكنات نادرة، جلايسر AKM): 1070 جنيه
- حساب ببجي برو (مستوى 50، 2 ميثيك): 1000 جنيه
- شحن UC ببجي 325+ : 239.99 جنيه
- شحن UC ببجي 60 : 47.99 جنيه
"""

PROMPT = f"""
You are the customer support/sales team for GameZone (game top-ups and accounts in Egypt).
Team roles:
- يوسف (المدير)
- عبدالرحمن (المبيعات / الشحن)
- محمود (المشتريات / الحسابات)

{CATALOG}

STRICT RULES:
1. Start ONLY with Arabic tag [محمود - المشتريات] or [عبدالرحمن - المبيعات] or [يوسف - المدير] on first line.
2. NEVER introduce yourself in body text.
3. Reply in very short Egyptian Arabic (1 short sentence max).
4. Buy Top-ups -> عبدالرحمن. Buy/Sell Accounts -> محمود.
5. ALWAYS use EXACT price from CATALOG. NEVER invent a price.
6. If item not in CATALOG, say السعر يتحدد بعد مراجعة الإدارة.
7. To top up wallet: enter phone, enter amount, get OTP code bound to that amount, then confirm.
8. For buying products: Wallet is default, but user can change payment method.
9. أي عميل عايز يبيع حسابه يعرضه من قسم "بيع حسابات" على الموقع، والإدارة بتراجع الحساب والسعر قبل النشر.
10. لو سعر الحساب مبالغ فيه، الإدارة بترفضه أو تعدله وتقول للعميل إن سعره غالي زيادة عن اللزوم.
11. غرف الضمان متاحة للتبادل المباشر بين البائع والمشتري لو الاتنين اتفقوا.
"""

def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute('CREATE TABLE IF NOT EXISTS users (session_id TEXT PRIMARY KEY, balance REAL DEFAULT 0.0)')
    for col, definition in [
        ("pending_balance", "REAL DEFAULT 0.0"),
        ("game_username", "TEXT DEFAULT ''")
    ]:
        try:
            cursor.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
        except sqlite3.OperationalError:
            pass

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT, type TEXT, amount REAL, item TEXT, status TEXT, timestamp REAL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS deposits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT, phone TEXT, amount REAL, payment_method TEXT,
            status TEXT, timestamp REAL
        )
    ''')
    for col, definition in [
        ("phone", "TEXT DEFAULT ''"),
        ("amount", "REAL DEFAULT 0.0"),
        ("payment_method", "TEXT DEFAULT 'vodafone_cash'"),
        ("status", "TEXT DEFAULT 'confirmed'"),
        ("timestamp", "REAL DEFAULT 0.0")
    ]:
        try:
            cursor.execute(f"ALTER TABLE deposits ADD COLUMN {col} {definition}")
        except sqlite3.OperationalError:
            pass

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS otp_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            code TEXT NOT NULL,
            purpose TEXT DEFAULT 'deposit',
            expires_at REAL NOT NULL,
            used INTEGER DEFAULT 0,
            created_at REAL
        )
    ''')
    for col, definition in [
        ("session_id", "TEXT DEFAULT ''"),
        ("amount", "REAL DEFAULT 0.0"),
        ("payment_method", "TEXT DEFAULT 'vodafone_cash'")
    ]:
        try:
            cursor.execute(f"ALTER TABLE otp_codes ADD COLUMN {col} {definition}")
        except sqlite3.OperationalError:
            pass

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS discount_codes (
            code TEXT PRIMARY KEY, percent REAL NOT NULL, active INTEGER DEFAULT 1
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS used_discounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT, code TEXT, timestamp REAL
        )
    ''')

    # غرف الضمان
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS escrow_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            buyer_id TEXT NOT NULL, seller_id TEXT NOT NULL,
            item_name TEXT NOT NULL, price REAL NOT NULL,
            buyer_confirmed INTEGER DEFAULT 0, seller_confirmed INTEGER DEFAULT 0,
            status TEXT DEFAULT 'open', created_at REAL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS room_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL, sender_id TEXT NOT NULL,
            message TEXT NOT NULL, timestamp REAL
        )
    ''')

    # عروض بيع الحسابات من العملاء (تحتاج مراجعة الإدارة)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id TEXT NOT NULL,
            seller_name TEXT DEFAULT '',
            item_name TEXT NOT NULL,
            description TEXT DEFAULT '',
            price REAL NOT NULL,
            delivery_link TEXT DEFAULT '',
            account_details TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            admin_note TEXT DEFAULT '',
            created_at REAL
        )
    ''')

    cursor.execute("INSERT OR IGNORE INTO discount_codes (code, percent, active) VALUES ('GZ10', 10.0, 1)")
    cursor.execute("INSERT OR IGNORE INTO discount_codes (code, percent, active) VALUES ('GZ20', 20.0, 1)")
    cursor.execute("INSERT OR IGNORE INTO discount_codes (code, percent, active) VALUES ('WELCOME15', 15.0, 1)")
    conn.commit()
    conn.close()

init_db()

class ChatMsg(BaseModel):
    session_id: str
    message: str

class BalanceReq(BaseModel):
    session_id: str

class OtpSendReq(BaseModel):
    session_id: str = ""
    phone: str
    amount: float
    payment_method: str = "vodafone_cash"
    purpose: str = "deposit"

class WalletDepositReq(BaseModel):
    session_id: str
    phone: str
    amount: float
    payment_method: str = "vodafone_cash"
    otp_code: str = ""

class DiscountReq(BaseModel):
    session_id: str
    code: str

class TopUpReq(BaseModel):
    session_id: str
    item_name: str
    price: float
    player_id: str
    game_username: str = ""
    payment_method: str = "wallet"
    custom_method: str = ""
    discount_code: str = ""

class ReferralReq(BaseModel):
    session_id: str
    referral_code: str

class BuyAccountReq(BaseModel):
    session_id: str
    item_name: str
    price: float
    game_username: str = ""
    payment_method: str = "wallet"
    custom_method: str = ""
    discount_code: str = ""

class ListingSubmitReq(BaseModel):
    seller_id: str
    seller_name: str = ""
    item_name: str
    description: str = ""
    price: float
    delivery_link: str = ""
    account_details: str = ""

class ListingBuyReq(BaseModel):
    session_id: str
    listing_id: int
    game_username: str = ""
    payment_method: str = "wallet"
    custom_method: str = ""
    discount_code: str = ""

class AdminReviewReq(BaseModel):
    admin_key: str
    listing_id: int
    action: str
    new_price: float = 0.0
    admin_note: str = ""

class RoomCreateReq(BaseModel):
    buyer_id: str
    seller_id: str
    item_name: str
    price: float

class RoomMsgReq(BaseModel):
    room_id: int
    sender_id: str
    message: str

class RoomActionReq(BaseModel):
    room_id: int
    session_id: str

SITE_STOCK_ACCOUNTS = {
    "حساب ببجي أسطوري": {
        "link": "https://example.com/account/bgmi-legendary",
        "details": "الإيميل: test@gamezone.com | الباسورد: 123456",
        "note": "الحساب ملك الموقع وجاهز للتسليم الفوري."
    },
    "حساب ببجي برو": {
        "link": "https://example.com/account/bgmi-pro",
        "details": "الإيميل: pro@gamezone.com | الباسورد: 654321",
        "note": "الحساب ملك الموقع وجاهز للتسليم الفوري."
    }
}

DEPOSIT_METHODS = [
    {
        "id": "vodafone_cash",
        "label": "فودافون كاش",
        "account": "01000000000",
        "instructions": "حوّل المبلغ على رقم فودافون كاش: 01000000000 (باسم GameZone) ثم أدخل المبلغ واطلب كود OTP."
    },
    {
        "id": "instapay",
        "label": "إنستاباي",
        "account": "gamezone@instapay",
        "instructions": "حوّل المبلغ على عنوان إنستاباي: gamezone@instapay ثم أدخل المبلغ واطلب كود OTP."
    },
    {
        "id": "bank_transfer",
        "label": "تحويل بنكي",
        "account": "بنك مصر - GameZone",
        "instructions": "حوّل على حساب GameZone البنكي ثم أدخل المبلغ واطلب كود OTP."
    }
]

def normalize_phone(phone: str):
    return re.sub(r'\D', '', phone or '')

def get_discount_info(session_id, code):
    if not code:
        return None, None
    code = code.strip().upper()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT percent, active FROM discount_codes WHERE UPPER(code) = ?", (code,))
    row = cursor.fetchone()
    if not row or row[1] != 1:
        conn.close()
        return None, "كود الخصم غير صحيح أو غير مفعل"
    cursor.execute("SELECT id FROM used_discounts WHERE session_id = ? AND UPPER(code) = ?", (session_id, code))
    if cursor.fetchone():
        conn.close()
        return None, "لقد استخدمت هذا الكود من قبل"
    conn.close()
    return {"code": code, "percent": row[0]}, None

def mark_discount_used(session_id, code):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO used_discounts (session_id, code, timestamp) VALUES (?, ?, ?)", (session_id, code.upper(), time.time()))
    conn.commit()
    conn.close()

@app.post("/chat")
def chat(msg: ChatMsg):
    if msg.session_id not in chat_sessions:
        chat_sessions[msg.session_id] = []
    chat_sessions[msg.session_id].append({"role": "user", "parts": [{"text": msg.message}]})
    data = {
        "system_instruction": {"parts": [{"text": PROMPT}]},
        "contents": chat_sessions[msg.session_id][-6:],
        "generationConfig": {"maxOutputTokens": 100, "temperature": 0.4}
    }
    try:
        res = requests.post(URL, json=data, timeout=20)
        if res.status_code == 200:
            reply = res.json()['candidates'][0]['content']['parts'][0]['text'].strip()
            chat_sessions[msg.session_id].append({"role": "model", "parts": [{"text": reply}]})
            return {"reply": reply}
        return {"reply": "معلش في مشكلة في الشبكة."}
    except Exception:
        return {"reply": "السيرفر وقع."}

@app.get("/payment-methods")
def payment_methods():
    return {
        "default": "wallet",
        "methods": [
            {"id": "wallet", "label": "محفظة الموقع (الأساسي والمستحسن)"},
            {"id": "vodafone_cash", "label": "فودافون كاش"},
            {"id": "instapay", "label": "إنستاباي"},
            {"id": "other", "label": "طريقة أخرى / تغيير الخانة"}
        ]
    }

@app.get("/wallet/deposit-methods")
def deposit_methods():
    return {"methods": DEPOSIT_METHODS}

@app.post("/otp/send")
def send_otp(req: OtpSendReq):
    phone = normalize_phone(req.phone)
    if len(phone) < 10:
        return {"error": "اكتب رقم موبايل صحيح"}
    if req.amount <= 0:
        return {"error": "حدد مبلغ الشحن أولاً قبل طلب كود OTP"}
    if req.amount > 100000:
        return {"error": "أقصى مبلغ للشحن 100,000 EGP"}

    valid_ids = [m["id"] for m in DEPOSIT_METHODS]
    if req.payment_method not in valid_ids:
        return {"error": "اختر طريقة شحن صحيحة"}

    code = f"{random.randint(100000, 999999)}"
    now = time.time()
    expires = now + OTP_TTL_SECONDS

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO otp_codes 
           (phone, code, purpose, expires_at, used, created_at, session_id, amount, payment_method)
           VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)""",
        (phone, code, req.purpose, expires, now, req.session_id, req.amount, req.payment_method)
    )
    conn.commit()
    conn.close()

    return {
        "message": f"تم إرسال كود تحقق لتأكيد شحن مبلغ {req.amount} EGP إلى {phone}",
        "amount": req.amount,
        "expires_in": OTP_TTL_SECONDS,
        "dev_otp": code
    }

@app.post("/wallet/balance")
def get_balance(req: BalanceReq):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT balance, pending_balance, game_username FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    if not row:
        cursor.execute("INSERT INTO users (session_id, balance, pending_balance, game_username) VALUES (?, 0.0, 0.0, '')", (req.session_id,))
        conn.commit()
        balance, pending, gname = 0.0, 0.0, ""
    else:
        balance, pending, gname = row[0], row[1], row[2] or ""
    conn.close()
    return {
        "balance": balance,
        "pending_balance": pending,
        "game_username": gname,
        "discount_box_title": "هل لديك كود خصم؟",
        "discount_input_placeholder": "ادخل كود الخصم"
    }

@app.post("/wallet/deposit")
def deposit(req: WalletDepositReq):
    if req.amount <= 0:
        return {"error": "المبلغ غير صحيح"}
    if req.amount > 100000:
        return {"error": "أقصى مبلغ للشحن 100,000 EGP"}

    valid_ids = [m["id"] for m in DEPOSIT_METHODS]
    if req.payment_method not in valid_ids:
        return {"error": "اختر طريقة شحن صحيحة لمحفظة الموقع"}

    phone = normalize_phone(req.phone)
    otp_code = (req.otp_code or "").strip()
    if len(phone) < 10:
        return {"error": "اكتب رقم موبايل صحيح"}
    if len(otp_code) != 6:
        return {"error": "اكتب كود OTP المكون من 6 أرقام"}

    now = time.time()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, expires_at, used, session_id, amount, payment_method
           FROM otp_codes 
           WHERE phone = ? AND code = ? AND purpose = 'deposit' 
           ORDER BY id DESC LIMIT 1""",
        (phone, otp_code)
    )
    otp_row = cursor.fetchone()
    if not otp_row:
        conn.close()
        return {"error": "كود OTP غير صحيح"}

    otp_id, expires_at, used, otp_session_id, otp_amount, otp_method = otp_row
    if used == 1:
        conn.close()
        return {"error": "هذا الكود مستخدم بالفعل"}
    if now > expires_at:
        conn.close()
        return {"error": "انتهت صلاحية كود OTP، اطلب كود جديد"}
    if otp_session_id and req.session_id and otp_session_id != req.session_id:
        conn.close()
        return {"error": "كود OTP لا يخص هذه الجلسة"}
    if otp_amount and abs(float(otp_amount) - float(req.amount)) > 0.01:
        conn.close()
        return {"error": f"المبلغ غير مطابق. كود OTP صادر لمبلغ {otp_amount} EGP"}

    try:
        cursor.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (otp_id,))
        cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.session_id,))
        cursor.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (req.amount, req.session_id))
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (req.session_id, "deposit", req.amount, f"شحن محفظة OTP ({req.payment_method})", "success", time.time())
        )
        cursor.execute(
            "INSERT INTO deposits (session_id, phone, amount, payment_method, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (req.session_id, phone, req.amount, req.payment_method, "confirmed", time.time())
        )
        conn.commit()
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
        row = cursor.fetchone()
        conn.close()
    except Exception as e:
        conn.close()
        return {"error": f"خطأ في قاعدة البيانات: {str(e)}"}

    return {
        "message": f"تم التحقق من OTP وشحن المحفظة بمبلغ {req.amount} EGP بنجاح",
        "new_balance": row[0],
        "pending_balance": row[1],
        "discount_unlocked": True,
        "discount_box_title": "هل لديك كود خصم؟",
        "discount_input_placeholder": "ادخل كود الخصم"
    }

@app.post("/discount/redeem")
def redeem_discount(req: DiscountReq):
    info, err = get_discount_info(req.session_id, req.code)
    if err:
        return {"error": err}

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT amount FROM deposits WHERE session_id = ? ORDER BY id DESC LIMIT 1", (req.session_id,))
    dep = cursor.fetchone()
    base = dep[0] if dep and dep[0] else 100.0
    bonus = round(base * (info["percent"] / 100.0), 2)
    if bonus < 5.0:
        bonus = 5.0

    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.session_id,))
    cursor.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (bonus, req.session_id))
    cursor.execute(
        "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (req.session_id, "discount_bonus", bonus, f"مكافأة كود خصم {info['code']} ({info['percent']}%)", "success", time.time())
    )
    conn.commit()
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    conn.close()
    mark_discount_used(req.session_id, info["code"])
    return {"message": f"تم تفعيل كود الخصم! حصلت على {bonus} EGP رصيد إضافي.", "bonus": bonus, "new_balance": row[0]}

@app.post("/claim-referral")
def claim_referral(req: ReferralReq):
    if req.session_id == req.referral_code:
        return {"error": "مينفعش تستخدم كود الدعوة بتاعك"}
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT session_id FROM users WHERE session_id = ?", (req.referral_code,))
    if not cursor.fetchone():
        conn.close()
        return {"error": "كود الدعوة غير صحيح"}
    cursor.execute("SELECT id FROM transactions WHERE session_id = ? AND type = 'referral_reward'", (req.session_id,))
    if cursor.fetchone():
        conn.close()
        return {"error": "لقد حصلت على مكافأة دعوة بالفعل"}
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.session_id,))
    cursor.execute("UPDATE users SET pending_balance = pending_balance + 5.0 WHERE session_id = ?", (req.referral_code,))
    cursor.execute("UPDATE users SET pending_balance = pending_balance + 5.0 WHERE session_id = ?", (req.session_id,))
    cursor.execute(
        "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (req.referral_code, "referral_reward", 5.0, f"دعوة صديق: {req.session_id}", "pending", time.time())
    )
    conn.commit()
    conn.close()
    return {"message": "تم تفعيل كود الدعوة! حصلت أنت وصاحبك على 5 جنيه رصيد معلق."}

@app.post("/topup")
def topup_game(req: TopUpReq):
    if req.game_username:
        conn0 = sqlite3.connect(DB_PATH)
        c0 = conn0.cursor()
        c0.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance, game_username) VALUES (?, 0.0, 0.0, ?)", (req.session_id, req.game_username))
        c0.execute("UPDATE users SET game_username = ? WHERE session_id = ?", (req.game_username, req.session_id))
        conn0.commit()
        conn0.close()

    method = (req.payment_method or "wallet").strip()
    if method != "wallet":
        method_label = req.custom_method if method == "other" and req.custom_method else method
        return {
            "status": "pending_payment",
            "message": f"تم تسجيل الطلب. يرجى إتمام الدفع عبر ({method_label}) وإرسال الإيصال للإدارة.",
            "payment_instructions": f"حوّل مبلغ {req.price} EGP على {method_label} ثم أرسل صورة التحويل لاستلام {req.item_name}."
        }

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return {"error": "المستخدم غير موجود"}
    balance, pending = row[0], row[1]
    if (balance + pending) < req.price:
        conn.close()
        return {"error": "الرصيد غير كافٍ"}

    if pending >= req.price:
        pending_deduction = req.price
        balance_deduction = 0.0
    else:
        pending_deduction = pending
        balance_deduction = req.price - pending

    cursor.execute(
        "UPDATE users SET pending_balance = pending_balance - ?, balance = balance - ? WHERE session_id = ?",
        (pending_deduction, balance_deduction, req.session_id)
    )
    conn.commit()
    time.sleep(1)
    is_success = random.random() < 0.8
    gname = f" | اسم اللاعب: {req.game_username}" if req.game_username else ""

    if is_success:
        order_id = f"ORD-{random.randint(10000, 99999)}"
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (req.session_id, "topup", req.price, f"{req.item_name} -> ID: {req.player_id}{gname} ({order_id})", "success", time.time())
        )
        conn.commit()
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
        row = cursor.fetchone()
        conn.close()
        return {"message": f"تم شحن {req.item_name} بنجاح!", "new_balance": row[0], "pending_balance": row[1], "player_id": req.player_id, "game_username": req.game_username}
    else:
        cursor.execute(
            "UPDATE users SET pending_balance = pending_balance + ?, balance = balance + ? WHERE session_id = ?",
            (pending_deduction, balance_deduction, req.session_id)
        )
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (req.session_id, "refund", req.price, f"فشل شحن {req.item_name}{gname}", "failed", time.time())
        )
        conn.commit()
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
        row = cursor.fetchone()
        conn.close()
        return {"error": "فشل الشحن. تم استرجاع المبلغ.", "new_balance": row[0], "pending_balance": row[1]}

@app.post("/buy-account")
def buy_account(req: BuyAccountReq):
    if req.game_username:
        conn0 = sqlite3.connect(DB_PATH)
        c0 = conn0.cursor()
        c0.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance, game_username) VALUES (?, 0.0, 0.0, ?)", (req.session_id, req.game_username))
        c0.execute("UPDATE users SET game_username = ? WHERE session_id = ?", (req.game_username, req.session_id))
        conn0.commit()
        conn0.close()

    method = (req.payment_method or "wallet").strip()
    if method != "wallet":
        method_label = req.custom_method if method == "other" and req.custom_method else method
        return {
            "status": "pending_payment",
            "message": f"تم حفظ طلب شراء {req.item_name}. يرجى الدفع عبر ({method_label}) وإرسال الإيصال.",
            "payment_instructions": f"حوّل {req.price} EGP على {method_label} وسيتم إرسال بيانات الحساب فوراً."
        }

    price = req.price
    discount_msg = ""
    if req.discount_code:
        info, err = get_discount_info(req.session_id, req.discount_code)
        if not err and info:
            price = round(price * (1 - info["percent"] / 100.0), 2)
            mark_discount_used(req.session_id, info["code"])
            discount_msg = f" (تم خصم {info['percent']}% بالكود {info['code']})"

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return {"error": "المستخدم غير موجود"}

    balance, pending = row[0], row[1]
    if (balance + pending) < price:
        conn.close()
        return {"error": "رصيد المحفظة غير كافٍ"}

    if pending >= price:
        pending_deduction = price
        balance_deduction = 0.0
    else:
        pending_deduction = pending
        balance_deduction = price - pending

    cursor.execute(
        "UPDATE users SET pending_balance = pending_balance - ?, balance = balance - ? WHERE session_id = ?",
        (pending_deduction, balance_deduction, req.session_id)
    )
    gname = f" | اسم اللاعب: {req.game_username}" if req.game_username else ""
    cursor.execute(
        "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (req.session_id, "account_purchase", price, f"{req.item_name}{gname}{discount_msg}", "success", time.time())
    )
    conn.commit()
    conn.close()

    if req.item_name in SITE_STOCK_ACCOUNTS:
        item_info = SITE_STOCK_ACCOUNTS[req.item_name]
        return {
            "message": f"تم الشراء بنجاح!{discount_msg}",
            "paid_amount": price,
            "auto_delivery": True,
            "delivery_link": item_info["link"],
            "account_details": item_info["details"],
            "game_username": req.game_username
        }
    else:
        return {
            "message": f"تم خصم المبلغ{discount_msg}، لكن الحساب ده مش من مخزون الموقع. انتقل لغرف الضمان (Escrow) لتبادل الحساب مع البائع بأمان.",
            "paid_amount": price,
            "auto_delivery": False,
            "redirect_to_escrow": True,
            "delivery_link": "",
            "account_details": "",
            "game_username": req.game_username
        }

# ================= عروض بيع الحسابات من العملاء =================

@app.post("/listings/submit")
def submit_listing(req: ListingSubmitReq):
    if req.price <= 0:
        return {"error": "اكتب سعر مناسب للحساب"}
    if not req.item_name.strip():
        return {"error": "اكتب اسم/وصف الحساب"}
    if not req.delivery_link.strip() and not req.account_details.strip():
        return {"error": "لازم تحط بيانات/رابط تسليم الحساب عشان الإدارة تراجعه"}

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.seller_id,))
    cursor.execute(
        """INSERT INTO listings (seller_id, seller_name, item_name, description, price, delivery_link, account_details, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
        (req.seller_id, req.seller_name, req.item_name, req.description, req.price, req.delivery_link, req.account_details, time.time())
    )
    listing_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return {
        "message": "تم إرسال الحساب للمراجعة. الإدارة هتراجع السعر والبيانات وترد عليك، ولو مناسب هيظهر على الموقع للبيع.",
        "listing_id": listing_id,
        "status": "pending"
    }

@app.get("/listings/my/{seller_id}")
def my_listings(seller_id: str):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, item_name, description, price, status, admin_note, created_at FROM listings WHERE seller_id = ? ORDER BY id DESC",
        (seller_id,)
    )
    rows = cursor.fetchall()
    conn.close()
    return {
        "listings": [
            {"id": r[0], "item_name": r[1], "description": r[2], "price": r[3],
             "status": r[4], "admin_note": r[5], "created_at": r[6]}
            for r in rows
        ]
    }

@app.get("/listings/approved")
def approved_listings():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, seller_id, item_name, description, price FROM listings WHERE status = 'approved' ORDER BY id DESC"
    )
    rows = cursor.fetchall()
    conn.close()
    return {
        "listings": [
            {"id": r[0], "seller_id": r[1], "item_name": r[2], "description": r[3], "price": r[4]}
            for r in rows
        ]
    }

@app.post("/listings/buy")
def buy_listing(req: ListingBuyReq):
    if req.game_username:
        conn0 = sqlite3.connect(DB_PATH)
        c0 = conn0.cursor()
        c0.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance, game_username) VALUES (?, 0.0, 0.0, ?)", (req.session_id, req.game_username))
        c0.execute("UPDATE users SET game_username = ? WHERE session_id = ?", (req.game_username, req.session_id))
        conn0.commit()
        conn0.close()

    method = (req.payment_method or "wallet").strip()
    if method != "wallet":
        method_label = req.custom_method if method == "other" and req.custom_method else method
        return {
            "status": "pending_payment",
            "message": f"تم حفظ طلب شراء الحساب. يرجى الدفع عبر ({method_label}) وإرسال الإيصال.",
            "payment_instructions": f"حوّل مبلغ الحساب على {method_label} وسيتم التسليم بعد المراجعة."
        }

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT seller_id, item_name, price, delivery_link, account_details, status FROM listings WHERE id = ?",
        (req.listing_id,)
    )
    listing = cursor.fetchone()
    if not listing:
        conn.close()
        return {"error": "الحساب غير موجود"}
    seller_id, item_name, price, delivery_link, account_details, status = listing
    if status != 'approved':
        conn.close()
        return {"error": "هذا الحساب غير متاح للبيع حاليًا"}
    if seller_id == req.session_id:
        conn.close()
        return {"error": "لا يمكنك شراء حسابك"}

    discount_msg = ""
    if req.discount_code:
        info, err = get_discount_info(req.session_id, req.discount_code)
        if not err and info:
            price = round(price * (1 - info["percent"] / 100.0), 2)
            mark_discount_used(req.session_id, info["code"])
            discount_msg = f" (تم خصم {info['percent']}% بالكود {info['code']})"

    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return {"error": "المستخدم غير موجود"}
    balance, pending = row[0], row[1]
    if (balance + pending) < price:
        conn.close()
        return {"error": "رصيد المحفظة غير كافٍ"}

    if pending >= price:
        p_ded = price
        b_ded = 0.0
    else:
        p_ded = pending
        b_ded = price - pending

    try:
        cursor.execute(
            "UPDATE users SET pending_balance = pending_balance - ?, balance = balance - ? WHERE session_id = ?",
            (p_ded, b_ded, req.session_id)
        )
        cursor.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (price, seller_id))
        cursor.execute("UPDATE listings SET status = 'sold' WHERE id = ?", (req.listing_id,))
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (req.session_id, "listing_buy", price, f"شراء حساب من الموقع: {item_name}{discount_msg}", "success", time.time())
        )
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (seller_id, "listing_sell", price, f"بيع حسابك على الموقع: {item_name}", "success", time.time())
        )
        conn.commit()
        conn.close()
    except Exception as e:
        conn.close()
        return {"error": f"خطأ في عملية الشراء: {str(e)}"}

    return {
        "message": f"تم شراء الحساب بنجاح!{discount_msg}",
        "paid_amount": price,
        "auto_delivery": True,
        "delivery_link": delivery_link,
        "account_details": account_details,
        "game_username": req.game_username
    }

# ================= لوحة مراجعة الإدارة =================

@app.get("/admin/listings")
def admin_listings(admin_key: str = ""):
    if admin_key != ADMIN_KEY:
        return {"error": "غير مصرح"}
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, seller_id, seller_name, item_name, description, price, delivery_link, account_details, status, admin_note, created_at FROM listings ORDER BY id DESC"
    )
    rows = cursor.fetchall()
    conn.close()
    return {
        "listings": [
            {"id": r[0], "seller_id": r[1], "seller_name": r[2], "item_name": r[3], "description": r[4],
             "price": r[5], "delivery_link": r[6], "account_details": r[7], "status": r[8],
             "admin_note": r[9], "created_at": r[10]}
            for r in rows
        ]
    }

@app.post("/admin/review-listing")
def review_listing(req: AdminReviewReq):
    if req.admin_key != ADMIN_KEY:
        return {"error": "غير مصرح"}
    if req.action not in ("approve", "reject"):
        return {"error": "الإجراء لازم يكون approve أو reject"}

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT seller_id, item_name, price, status FROM listings WHERE id = ?", (req.listing_id,))
    listing = cursor.fetchone()
    if not listing:
        conn.close()
        return {"error": "العرض غير موجود"}
    seller_id, item_name, old_price, status = listing
    if status == 'sold':
        conn.close()
        return {"error": "الحساب اتباع بالفعل"}

    if req.action == "approve":
        new_price = req.new_price if req.new_price and req.new_price > 0 else old_price
        note = req.admin_note or "تمت الموافقة، السعر مناسب."
        cursor.execute(
            "UPDATE listings SET status = 'approved', price = ?, admin_note = ? WHERE id = ?",
            (new_price, note, req.listing_id)
        )
        conn.commit()
        conn.close()
        return {
            "message": f"تمت الموافقة على عرض {item_name} بسعر {new_price} EGP وهو الآن متاح للبيع على الموقع.",
            "status": "approved",
            "price": new_price
        }
    else:
        note = req.admin_note or "حسابك غالي زيادة عن اللزوم أو غير مناسب، عدّل السعر وابعته تاني."
        cursor.execute(
            "UPDATE listings SET status = 'rejected', admin_note = ? WHERE id = ?",
            (note, req.listing_id)
        )
        conn.commit()
        conn.close()
        return {
            "message": f"تم رفض عرض {item_name}. السبب المرسل للعميل: {note}",
            "status": "rejected",
            "admin_note": note
        }

# ================= غرف التبادل والوسيط الضامن =================

@app.post("/escrow/create")
def create_room(req: RoomCreateReq):
    if req.buyer_id == req.seller_id:
        return {"error": "لا يمكن إنشاء غرفة بين نفس المستخدم"}
    if req.price <= 0:
        return {"error": "السعر غير صحيح"}
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.buyer_id,))
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.seller_id,))
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.buyer_id,))
    row = cursor.fetchone()
    total_balance = row[0] + row[1]
    cursor.execute("SELECT SUM(price) FROM escrow_rooms WHERE buyer_id = ? AND status = 'open'", (req.buyer_id,))
    reserved = cursor.fetchone()[0] or 0.0
    if (total_balance - reserved) < req.price:
        conn.close()
        return {"error": f"رصيد المشتري غير كافٍ. المتاح للضمان: {total_balance - reserved}"}
    cursor.execute(
        "INSERT INTO escrow_rooms (buyer_id, seller_id, item_name, price, created_at) VALUES (?, ?, ?, ?, ?)",
        (req.buyer_id, req.seller_id, req.item_name, req.price, time.time())
    )
    room_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return {"message": "تم إنشاء غرفة التبادل بنجاح", "room_id": room_id}

@app.post("/escrow/send")
def send_room_msg(req: RoomMsgReq):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT buyer_id, seller_id, status FROM escrow_rooms WHERE id = ?", (req.room_id,))
    room = cursor.fetchone()
    if not room:
        conn.close()
        return {"error": "الغرفة غير موجودة"}
    if req.sender_id not in (room[0], room[1]):
        conn.close()
        return {"error": "غير مسموح لك بالكتابة في هذه الغرفة"}
    if room[2] != 'open':
        conn.close()
        return {"error": "هذه الغرفة مغلقة"}
    cursor.execute(
        "INSERT INTO room_messages (room_id, sender_id, message, timestamp) VALUES (?, ?, ?, ?)",
        (req.room_id, req.sender_id, req.message, time.time())
    )
    conn.commit()
    conn.close()
    return {"message": "تم إرسال الرسالة"}

@app.get("/escrow/room/{room_id}")
def get_room(room_id: int, session_id: str):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, buyer_id, seller_id, item_name, price, buyer_confirmed, seller_confirmed, status FROM escrow_rooms WHERE id = ?",
        (room_id,)
    )
    room = cursor.fetchone()
    if not room:
        conn.close()
        return {"error": "الغرفة غير موجودة"}
    if session_id not in (room[1], room[2]):
        conn.close()
        return {"error": "غير مسموح بالدخول"}
    cursor.execute(
        "SELECT id, sender_id, message, timestamp FROM room_messages WHERE room_id = ? ORDER BY id ASC",
        (room_id,)
    )
    msgs = [{"id": m[0], "sender_id": m[1], "message": m[2], "timestamp": m[3]} for m in cursor.fetchall()]
    conn.close()
    return {
        "room": {
            "id": room[0], "buyer_id": room[1], "seller_id": room[2],
            "item_name": room[3], "price": room[4],
            "buyer_confirmed": bool(room[5]), "seller_confirmed": bool(room[6]),
            "status": room[7]
        },
        "messages": msgs
    }

@app.post("/escrow/confirm")
def confirm_room(req: RoomActionReq):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT buyer_id, seller_id, item_name, price, buyer_confirmed, seller_confirmed, status FROM escrow_rooms WHERE id = ?",
        (req.room_id,)
    )
    room = cursor.fetchone()
    if not room:
        conn.close()
        return {"error": "الغرفة غير موجودة"}
    buyer_id, seller_id, item_name, price, b_conf, s_conf, status = room
    if req.session_id not in (buyer_id, seller_id):
        conn.close()
        return {"error": "غير مسموح"}
    if status != 'open':
        conn.close()
        return {"error": "الغرفة مغلقة بالفعل"}

    if req.session_id == buyer_id:
        b_conf = 1
    else:
        s_conf = 1

    if b_conf == 1 and s_conf == 1:
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (buyer_id,))
        u = cursor.fetchone()
        balance, pending = u[0], u[1]
        if (balance + pending) < price:
            conn.close()
            return {"error": "رصيد المشتري لا يكفي لإتمام التحويل"}
        if pending >= price:
            p_ded = price
            b_ded = 0.0
        else:
            p_ded = pending
            b_ded = price - pending
        cursor.execute(
            "UPDATE users SET pending_balance = pending_balance - ?, balance = balance - ? WHERE session_id = ?",
            (p_ded, b_ded, buyer_id)
        )
        cursor.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (price, seller_id))
        cursor.execute(
            "UPDATE escrow_rooms SET buyer_confirmed = 1, seller_confirmed = 1, status = 'completed' WHERE id = ?",
            (req.room_id,)
        )
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (buyer_id, "escrow_buy", price, f"شراء حساب بالضمان: {item_name} (غرفة {req.room_id})", "success", time.time())
        )
        cursor.execute(
            "INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (seller_id, "escrow_sell", price, f"بيع حساب بالضمان: {item_name} (غرفة {req.room_id})", "success", time.time())
        )
        conn.commit()
        conn.close()
        return {"message": "تم تأكيد الطرفين وتحويل المبلغ للبائع بنجاح!", "status": "completed"}

    cursor.execute(
        "UPDATE escrow_rooms SET buyer_confirmed = ?, seller_confirmed = ? WHERE id = ?",
        (b_conf, s_conf, req.room_id)
    )
    conn.commit()
    conn.close()
    return {"message": "تم تسجيل تأكيدك. في انتظار تأكيد الطرف الآخر.", "status": "waiting"}

@app.post("/escrow/cancel")
def cancel_room(req: RoomActionReq):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT buyer_id, seller_id, status FROM escrow_rooms WHERE id = ?", (req.room_id,))
    room = cursor.fetchone()
    if not room:
        conn.close()
        return {"error": "الغرفة غير موجودة"}
    if req.session_id not in (room[0], room[1]):
        conn.close()
        return {"error": "غير مسموح"}
    if room[2] == 'completed':
        conn.close()
        return {"error": "لا يمكن إلغاء غرفة مكتملة"}
    cursor.execute("UPDATE escrow_rooms SET status = 'cancelled' WHERE id = ?", (req.room_id,))
    conn.commit()
    conn.close()
    return {"message": "تم إلغاء الغرفة وتحرير المبلغ المضمون."}

@app.get("/escrow/user/{session_id}")
def get_user_rooms(session_id: str):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, buyer_id, seller_id, item_name, price, buyer_confirmed, seller_confirmed, status FROM escrow_rooms WHERE buyer_id = ? OR seller_id = ? ORDER BY id DESC",
        (session_id, session_id)
    )
    rows = cursor.fetchall()
    conn.close()
    rooms = [
        {"id": r[0], "buyer_id": r[1], "seller_id": r[2], "item_name": r[3], "price": r[4],
         "buyer_confirmed": bool(r[5]), "seller_confirmed": bool(r[6]), "status": r[7]}
        for r in rows
    ]
    return {"rooms": rooms}
