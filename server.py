import os
import re
import time
import uuid
import sqlite3
import random
from datetime import datetime, timedelta
from contextlib import contextmanager

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# =========================================================
# الإعدادات الأساسية
# =========================================================
app = FastAPI(title="GameZone API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# تحويل أخطاء FastAPI لشكل يفهمه الفرونت إند ({"error": ...})
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail)})

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"error": "بيانات ناقصة أو غير صحيحة، راجع الحقول وحاول تاني"})

ADMIN_KEY = os.getenv("ADMIN_KEY", "ADMIN_KEY")
BASE_URL = os.getenv("BASE_URL", "https://gamezone-api-production.up.railway.app").rstrip("/")
DB_PATH = os.getenv("DB_PATH", "gamezone.db")

UPLOAD_ROOT = os.getenv("UPLOAD_DIR", "uploads")
VIDEO_DIR = os.path.join(UPLOAD_ROOT, "videos")
os.makedirs(VIDEO_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOAD_ROOT), name="uploads")

MAX_VIDEO_SIZE = 60 * 1024 * 1024  # 60 ميجا
ALLOWED_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".3gp", ".mkv"}

FORBIDDEN_WORDS = [
    "هاك", "مجاني", "واتساب", "تليجرام", "تلجرام",
    "تحويل خارجي", "فيزا مسروقة", "تصيد", "scam", "phishing",
    "قرض", "ربا", "مقامرة"
]

CATALOG = {
    "UC ببجي 325+": 239.99,
    "UC ببجي 60": 47.99,
    "حساب ببجي أسطوري": 1070.0,
    "حساب ببجي برو": 1000.0,
}

ACCOUNT_STOCK = {
    "حساب ببجي أسطوري": {
        "details": "Email: mythic_acc@example.com | Pass: ChangeMe123",
        "link": "https://example.com/delivery/mythic-account"
    },
    "حساب ببجي برو": {
        "details": "Email: pro_acc@example.com | Pass: ProPass456",
        "link": "https://example.com/delivery/pro-account"
    }
}

DEPOSIT_METHODS = [
    {
        "id": "vodafone_cash",
        "label": "فودافون كاش",
        "account": "01000000000",
        "instructions": "حوّل المبلغ على الرقم ده ثم أدخل رقم الموبايل والمبلغ واطلب كود OTP."
    },
    {
        "id": "instapay",
        "label": "إنستاباي",
        "account": "gamezone@instapay",
        "instructions": "حوّل على العنوان ده ثم أكمل بخطوات OTP."
    },
    {
        "id": "bank_transfer",
        "label": "تحويل بنكي",
        "account": "EG12345678901234567890",
        "instructions": "حوّل المبلغ ثم أكمل الخطوات."
    }
]

PAYMENT_METHODS = [
    {"id": "wallet", "label": "محفظة الموقع"},
    {"id": "vodafone_cash", "label": "فودافون كاش"},
    {"id": "instapay", "label": "إنستاباي"},
    {"id": "other", "label": "طريقة أخرى"}
]

_recent_submits = {}

# =========================================================
# قاعدة البيانات SQLite
# =========================================================
@contextmanager
def db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        yield conn
    finally:
        conn.close()

def ensure_column(conn, table, column, col_def):
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r[1] for r in cur.fetchall()]
    if column not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

def init_db():
    with db_conn() as conn:
        cur = conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            session_id TEXT PRIMARY KEY,
            balance REAL DEFAULT 0,
            pending_balance REAL DEFAULT 0,
            game_username TEXT DEFAULT '',
            referral_code TEXT DEFAULT '',
            referred_by TEXT DEFAULT '',
            discount_unlocked INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            type TEXT,
            amount REAL,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS otps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            phone TEXT,
            amount REAL,
            payment_method TEXT,
            purpose TEXT,
            otp_code TEXT,
            expires_at TEXT,
            used INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS deposit_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            phone TEXT,
            amount REAL,
            payment_method TEXT,
            status TEXT DEFAULT 'completed',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id TEXT,
            seller_name TEXT DEFAULT 'مستخدم',
            item_name TEXT,
            description TEXT,
            video_url TEXT DEFAULT '',
            price REAL,
            delivery_link TEXT DEFAULT '',
            account_details TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            admin_note TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS escrow_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            buyer_id TEXT,
            seller_id TEXT,
            item_name TEXT,
            price REAL,
            status TEXT DEFAULT 'open',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS escrow_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER,
            sender_id TEXT,
            message TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS security_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            event_type TEXT,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # ترقيات آمنة لو الجداول موجودة من قبل
        ensure_column(conn, "listings", "seller_name", "TEXT DEFAULT 'مستخدم'")
        ensure_column(conn, "listings", "video_url", "TEXT DEFAULT ''")
        ensure_column(conn, "listings", "admin_note", "TEXT DEFAULT ''")
        ensure_column(conn, "listings", "delivery_link", "TEXT DEFAULT ''")
        ensure_column(conn, "listings", "account_details", "TEXT DEFAULT ''")
        ensure_column(conn, "users", "pending_balance", "REAL DEFAULT 0")
        ensure_column(conn, "users", "game_username", "TEXT DEFAULT ''")
        ensure_column(conn, "users", "referral_code", "TEXT DEFAULT ''")
        ensure_column(conn, "users", "referred_by", "TEXT DEFAULT ''")
        ensure_column(conn, "users", "discount_unlocked", "INTEGER DEFAULT 0")

        conn.commit()

init_db()

def ensure_user(conn, session_id: str):
    cur = conn.cursor()
    cur.execute("SELECT session_id FROM users WHERE session_id = ?", (session_id,))
    if not cur.fetchone():
        ref_code = "GZ" + session_id[-5:].upper()
        cur.execute(
            "INSERT INTO users (session_id, balance, pending_balance, referral_code) VALUES (?, 0, 0, ?)",
            (session_id, ref_code)
        )
        conn.commit()

def log_security(session_id: str, event_type: str, details: str):
    try:
        with db_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO security_events (session_id, event_type, details) VALUES (?, ?, ?)",
                (session_id, event_type, details)
            )
            conn.commit()
    except Exception:
        pass

# =========================================================
# الموديلات
# =========================================================
class ChatMsg(BaseModel):
    session_id: str
    message: str

class BalanceReq(BaseModel):
    session_id: str

class OtpSendReq(BaseModel):
    session_id: str
    phone: str
    amount: float
    payment_method: str
    purpose: str = "deposit"

class WalletDepositReq(BaseModel):
    session_id: str
    phone: str
    amount: float
    payment_method: str
    otp_code: str

class DiscountReq(BaseModel):
    session_id: str
    code: str

class ReferralReq(BaseModel):
    session_id: str
    code: str = ""

class TopUpReq(BaseModel):
    session_id: str
    item_name: str
    price: float
    player_id: str
    game_username: str = ""
    payment_method: str = "wallet"
    custom_method: str = ""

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
    seller_name: str = "مستخدم"
    item_name: str
    description: str
    video_url: str = ""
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
    new_price: float = 0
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

# =========================================================
# فحص العروض تلقائيًا
# =========================================================
def auto_moderate_listing(item_name: str, description: str, price: float, seller_id: str):
    item_name = (item_name or "").strip()
    description = (description or "").strip()

    if len(item_name) < 3:
        return False, "اسم الحساب قصير جدًا (3 أحرف على الأقل)"
    if len(description) < 10:
        return False, "الوصف قصير جدًا (10 أحرف على الأقل)"
    if price < 20:
        return False, "أقل سعر مسموح 20 EGP"
    if price > 100000:
        return False, "السعر أكبر من الحد المسموح"

    text_all = f"{item_name} {description}".lower()
    for w in FORBIDDEN_WORDS:
        if w in text_all:
            return False, f"ممنوع استخدام كلمة مخالفة: ({w})"

    if re.search(r"https?://\S+", description):
        return False, "ممنوع وضع روابط داخل الوصف، حطها في خانة رابط التسليم"
    if re.search(r"(\+?20|0)?1[0125]\d{8}", description):
        return False, "ممنوع كتابة أرقام موبايل في الوصف"

    now = time.time()
    hist = [t for t in _recent_submits.get(seller_id, []) if now - t < 3600]
    if len(hist) >= 5:
        return False, "تجاوزت حد النشر (5 عروض في الساعة)"
    _recent_submits[seller_id] = hist + [now]

    return True, "OK"

# =========================================================
# رفع فيديو الحساب
# =========================================================
@app.post("/listings/upload-video")
async def upload_listing_video(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        return {"error": "صيغة الفيديو غير مدعومة. استخدم MP4 أو WEBM أو MOV."}

    safe_name = f"acc_{uuid.uuid4().hex}{ext}"
    dest_path = os.path.join(VIDEO_DIR, safe_name)

    size = 0
    try:
        with open(dest_path, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_VIDEO_SIZE:
                    out.close()
                    if os.path.exists(dest_path):
                        os.remove(dest_path)
                    return {"error": "حجم الفيديو أكبر من 60 ميجا"}
                out.write(chunk)
    except Exception as e:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        return {"error": f"فشل حفظ الفيديو: {e}"}

    video_url = f"{BASE_URL}/uploads/videos/{safe_name}"
    return {"message": "تم رفع الفيديو بنجاح", "video_url": video_url}

# =========================================================
# المحفظة و OTP والخصومات
# =========================================================
@app.get("/payment-methods")
async def payment_methods():
    return {"methods": PAYMENT_METHODS, "default": "wallet"}

@app.get("/wallet/deposit-methods")
async def deposit_methods():
    return {"methods": DEPOSIT_METHODS}

@app.post("/wallet/balance")
async def get_balance(req: BalanceReq):
    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("SELECT balance, game_username FROM users WHERE session_id = ?", (req.session_id,))
        row = cur.fetchone()
    return {
        "balance": round(float(row[0] or 0), 2),
        "game_username": row[1] or ""
    }

@app.post("/otp/send")
async def send_otp(req: OtpSendReq):
    if len(req.phone.strip()) < 10:
        raise HTTPException(status_code=400, detail="رقم موبايل غير صحيح")
    if req.amount <= 0 or req.amount > 100000:
        raise HTTPException(status_code=400, detail="مبلغ غير صحيح")

    otp_code = str(random.randint(100000, 999999))
    expires_at = (datetime.utcnow() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")

    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO otps (session_id, phone, amount, payment_method, purpose, otp_code, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (req.session_id, req.phone.strip(), req.amount, req.payment_method, req.purpose, otp_code, expires_at))
        conn.commit()

    return {"message": "تم إرسال كود OTP", "dev_otp": otp_code}

@app.post("/wallet/deposit")
async def wallet_deposit(req: WalletDepositReq):
    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("""
            SELECT id, otp_code, expires_at, used FROM otps
            WHERE session_id = ? AND phone = ? AND amount = ? AND payment_method = ? AND purpose = 'deposit'
            ORDER BY id DESC LIMIT 1
        """, (req.session_id, req.phone.strip(), req.amount, req.payment_method))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="اطلب كود OTP أولاً")

        otp_id, saved_code, expires_at, used = row
        if used:
            raise HTTPException(status_code=400, detail="كود OTP مستخدم بالفعل")
        if req.otp_code.strip() != saved_code:
            log_security(req.session_id, "wrong_otp", f"محاولة OTP خاطئ للطلب #{otp_id}")
            raise HTTPException(status_code=400, detail="كود OTP غير صحيح")

        try:
            exp_dt = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S")
            if datetime.utcnow() > exp_dt:
                raise HTTPException(status_code=400, detail="كود OTP منتهي الصلاحية")
        except ValueError:
            pass

        cur.execute("UPDATE otps SET used = 1 WHERE id = ?", (otp_id,))
        cur.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (req.amount, req.session_id))
        cur.execute("""
            INSERT INTO deposit_requests (session_id, phone, amount, payment_method, status)
            VALUES (?, ?, ?, ?, 'completed')
        """, (req.session_id, req.phone.strip(), req.amount, req.payment_method))
        cur.execute("""
            INSERT INTO transactions (session_id, type, amount, details)
            VALUES (?, 'deposit', ?, ?)
        """, (req.session_id, req.amount, f"شحن محفظة عبر {req.payment_method}"))
        conn.commit()

        cur.execute("SELECT balance, discount_unlocked FROM users WHERE session_id = ?", (req.session_id,))
        bal_row = cur.fetchone()

    return {
        "message": "تم شحن المحفظة بنجاح",
        "new_balance": round(float(bal_row[0] or 0), 2),
        "discount_unlocked": bool(bal_row[1])
    }

@app.post("/discount/redeem")
async def redeem_discount(req: DiscountReq):
    code = req.code.strip().upper()
    valid_codes = {"GZ10": 50.0, "GZ20": 120.0, "GAMEZONE": 25.0}
    if code not in valid_codes:
        raise HTTPException(status_code=400, detail="كود خصم غير صحيح")

    bonus = valid_codes[code]
    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (bonus, req.session_id))
        cur.execute("""
            INSERT INTO transactions (session_id, type, amount, details)
            VALUES (?, 'discount', ?, ?)
        """, (req.session_id, bonus, f"كود خصم {code}"))
        conn.commit()
        cur.execute("SELECT balance FROM users WHERE session_id = ?", (req.session_id,))
        new_bal = cur.fetchone()[0]

    return {
        "message": f"تم تفعيل كود الخصم وإضافة {bonus} EGP لرصيدك!",
        "new_balance": round(float(new_bal or 0), 2)
    }

@app.post("/claim-referral")
async def claim_referral(req: ReferralReq):
    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("SELECT referred_by FROM users WHERE session_id = ?", (req.session_id,))
        row = cur.fetchone()
        if row and row[0]:
            raise HTTPException(status_code=400, detail="تم استخدام كود دعوة بالفعل")
        if not req.code.strip():
            raise HTTPException(status_code=400, detail="اكتب كود الدعوة")
        cur.execute("SELECT session_id FROM users WHERE referral_code = ?", (req.code.strip(),))
        inviter = cur.fetchone()
        if not inviter:
            raise HTTPException(status_code=400, detail="كود الدعوة غير موجود")
        if inviter[0] == req.session_id:
            raise HTTPException(status_code=400, detail="لا يمكنك استخدام كودك")

        cur.execute("UPDATE users SET referred_by = ? WHERE session_id = ?", (req.code.strip(), req.session_id))
        cur.execute("UPDATE users SET pending_balance = pending_balance + 20 WHERE session_id = ?", (inviter[0],))
        conn.commit()

    return {"message": "تم تسجيل كود الدعوة، والأرباح معلقة لحين أول عملية شراء"}

# =========================================================
# الشحن وشراء الحسابات الجاهزة
# =========================================================
@app.post("/topup")
async def topup(req: TopUpReq):
    if not req.player_id.strip():
        raise HTTPException(status_code=400, detail="ID اللاعب مطلوب")

    server_price = CATALOG.get(req.item_name)
    if server_price is not None:
        if abs(req.price - server_price) > 0.01:
            log_security(req.session_id, "price_tamper", f"{req.item_name}: client={req.price} server={server_price}")
            raise HTTPException(status_code=400, detail="السعر غير مطابق، أعد المحاولة")
        price = server_price
    else:
        if req.price <= 0:
            raise HTTPException(status_code=400, detail="سعر غير صحيح")
        price = req.price

    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("SELECT balance FROM users WHERE session_id = ?", (req.session_id,))
        bal = float(cur.fetchone()[0] or 0)
        if bal < price:
            raise HTTPException(status_code=400, detail="رصيد المحفظة غير كافٍ")

        cur.execute("UPDATE users SET balance = balance - ? WHERE session_id = ? AND balance >= ?", (price, req.session_id, price))
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(status_code=400, detail="رصيد المحفظة غير كافٍ")

        success = random.random() < 0.8
        if success:
            cur.execute("""
                INSERT INTO transactions (session_id, type, amount, details)
                VALUES (?, 'topup', ?, ?)
            """, (req.session_id, price, f"{req.item_name} -> Player {req.player_id}"))
            if req.game_username:
                cur.execute("UPDATE users SET game_username = ? WHERE session_id = ?", (req.game_username, req.session_id))
            conn.commit()
            return {"message": f"تم شحن {req.item_name} بنجاح للـ ID {req.player_id}"}
        else:
            cur.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (price, req.session_id))
            cur.execute("""
                INSERT INTO transactions (session_id, type, amount, details)
                VALUES (?, 'topup_refund', ?, ?)
            """, (req.session_id, price, f"فشل شحن {req.item_name} - تم استرجاع المبلغ"))
            conn.commit()
            return {"error": "فشل الشحن من مزود الخدمة (محاكاة)، تم استرجاع المبلغ لمحفظتك تلقائيًا."}

@app.post("/buy-account")
async def buy_account(req: BuyAccountReq):
    server_price = CATALOG.get(req.item_name)
    if server_price is None:
        raise HTTPException(status_code=400, detail="الحساب غير متاح")
    if abs(req.price - server_price) > 0.01:
        log_security(req.session_id, "price_tamper", f"buy-account {req.item_name}")
        raise HTTPException(status_code=400, detail="السعر غير مطابق")

    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("UPDATE users SET balance = balance - ? WHERE session_id = ? AND balance >= ?", (server_price, req.session_id, server_price))
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(status_code=400, detail="رصيد المحفظة غير كافٍ")

        cur.execute("""
            INSERT INTO transactions (session_id, type, amount, details)
            VALUES (?, 'buy_account', ?, ?)
        """, (req.session_id, server_price, req.item_name))

        cur.execute("SELECT referred_by FROM users WHERE session_id = ?", (req.session_id,))
        ref_row = cur.fetchone()
        if ref_row and ref_row[0]:
            cur.execute("SELECT session_id FROM users WHERE referral_code = ?", (ref_row[0],))
            inviter = cur.fetchone()
            if inviter:
                cur.execute("""
                    UPDATE users SET pending_balance = MAX(0, pending_balance - 20), balance = balance + 20
                    WHERE session_id = ?
                """, (inviter[0],))
                cur.execute("UPDATE users SET referred_by = '' WHERE session_id = ?", (req.session_id,))

        conn.commit()

    stock = ACCOUNT_STOCK.get(req.item_name, {
        "details": "تواصل مع الدعم لاستلام بيانات الحساب",
        "link": "https://example.com/delivery"
    })
    return {
        "message": f"تم شراء {req.item_name} بنجاح!",
        "auto_delivery": True,
        "account_details": stock["details"],
        "delivery_link": stock["link"]
    }

# =========================================================
# عروض بيع الحسابات
# =========================================================
@app.post("/listings/submit")
async def submit_listing(req: ListingSubmitReq):
    seller_id = req.seller_id.strip()
    if not seller_id:
        raise HTTPException(status_code=400, detail="session_id مطلوب")

    ok, reason = auto_moderate_listing(req.item_name, req.description, req.price, seller_id)

    delivery_link = (req.delivery_link or "").strip()
    account_details = (req.account_details or "").strip()

    if not ok:
        status = "rejected"
        admin_note = reason
    else:
        status = "pending_verification" if (delivery_link or account_details) else "approved"
        admin_note = ""

    with db_conn() as conn:
        ensure_user(conn, seller_id)
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO listings
            (seller_id, seller_name, item_name, description, video_url, price,
             delivery_link, account_details, status, admin_note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            seller_id, (req.seller_name or "مستخدم")[:50], req.item_name.strip()[:100],
            req.description.strip()[:1000], (req.video_url or "").strip()[:1000],
            float(req.price), delivery_link[:500], account_details[:2000],
            status, admin_note
        ))
        listing_id = cur.lastrowid
        conn.commit()

    if not ok:
        return {
            "error": f"مرفوض تلقائيًا: {reason}",
            "auto_approved": False,
            "reject_reason": reason,
            "listing_id": listing_id
        }

    return {
        "message": "تم نشر العرض",
        "listing_id": listing_id,
        "auto_approved": True,
        "status": status
    }

@app.get("/listings/approved")
async def get_approved_listings():
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, item_name, description, video_url, price, seller_name, created_at
            FROM listings
            WHERE status = 'approved'
            ORDER BY id DESC
        """)
        rows = cur.fetchall()

    return {
        "listings": [
            {
                "id": r[0],
                "item_name": r[1],
                "description": r[2],
                "video_url": r[3] or "",
                "price": r[4],
                "seller_name": r[5],
                "created_at": r[6],
            }
            for r in rows
        ]
    }

@app.get("/listings/my/{seller_id}")
async def get_my_listings(seller_id: str):
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, item_name, video_url, status, price, admin_note, created_at
            FROM listings
            WHERE seller_id = ?
            ORDER BY id DESC
        """, (seller_id,))
        rows = cur.fetchall()

    return {
        "listings": [
            {
                "id": r[0],
                "item_name": r[1],
                "video_url": r[2] or "",
                "status": r[3],
                "price": r[4],
                "admin_note": r[5] or "",
                "created_at": r[6],
            }
            for r in rows
        ]
    }

@app.post("/listings/buy")
async def buy_listing(req: ListingBuyReq):
    if not req.listing_id:
        raise HTTPException(status_code=400, detail="listing_id مطلوب")

    with db_conn() as conn:
        ensure_user(conn, req.session_id)
        cur = conn.cursor()
        cur.execute("""
            SELECT id, seller_id, item_name, price, status, account_details, delivery_link
            FROM listings WHERE id = ?
        """, (req.listing_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="العرض غير موجود")

        lid, seller_id, item_name, price, status, account_details, delivery_link = row

        if seller_id == req.session_id:
            raise HTTPException(status_code=400, detail="لا يمكنك شراء حسابك")
        if status != "approved":
            raise HTTPException(status_code=400, detail="العرض غير متاح للشراء (مباع أو مخفي أو بانتظار التحقق)")

        cur.execute("""
            UPDATE users SET balance = balance - ?
            WHERE session_id = ? AND balance >= ?
        """, (price, req.session_id, price))
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(status_code=400, detail="رصيد المحفظة غير كافٍ")

        cur.execute("""
            UPDATE listings SET status = 'sold'
            WHERE id = ? AND status = 'approved'
        """, (req.listing_id,))
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(status_code=400, detail="تم بيع العرض للتو")

        cur.execute("""
            INSERT INTO transactions (session_id, type, amount, details)
            VALUES (?, 'purchase_listing', ?, ?)
        """, (req.session_id, price, f"شراء {item_name} (#{req.listing_id})"))
        conn.commit()

    return {
        "message": f"تم شراء {item_name} بنجاح!",
        "account_details": account_details or "سيتم إرسال البيانات عبر غرفة الضمان",
        "delivery_link": delivery_link or "سيتم إرسال الرابط عبر غرفة الضمان"
    }

# =========================================================
# لوحة الإدارة
# =========================================================
@app.get("/admin/listings")
async def admin_listings(admin_key: str = ""):
    if admin_key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="مفتاح الإدارة غير صحيح")

    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, seller_id, seller_name, item_name, description, video_url, price,
                   delivery_link, account_details, status, admin_note, created_at
            FROM listings ORDER BY id DESC
        """)
        rows = cur.fetchall()

    return {
        "listings": [
            {
                "id": r[0], "seller_id": r[1], "seller_name": r[2], "item_name": r[3],
                "description": r[4], "video_url": r[5] or "", "price": r[6],
                "delivery_link": r[7] or "", "account_details": r[8] or "",
                "status": r[9], "admin_note": r[10] or "", "created_at": r[11]
            }
            for r in rows
        ]
    }

@app.post("/admin/review-listing")
async def admin_review_listing(req: AdminReviewReq):
    if req.admin_key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="مفتاح الإدارة غير صحيح")
    if req.action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="action غير صحيح")

    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT status FROM listings WHERE id = ?", (req.listing_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="العرض غير موجود")
        status = row[0]

        if req.action == "approve":
            if status not in ("pending", "pending_verification", "rejected"):
                raise HTTPException(status_code=400, detail="لا يمكن الموافقة على هذا العرض")
            if req.new_price and req.new_price > 0:
                cur.execute(
                    "UPDATE listings SET status='approved', price=?, admin_note=? WHERE id=?",
                    (float(req.new_price), req.admin_note, req.listing_id)
                )
            else:
                cur.execute(
                    "UPDATE listings SET status='approved', admin_note=? WHERE id=?",
                    (req.admin_note, req.listing_id)
                )
            msg = "تمت الموافقة ونشر العرض"
        else:
            if status == "sold":
                raise HTTPException(status_code=400, detail="لا يمكن رفض عرض مباع")
            cur.execute(
                "UPDATE listings SET status='rejected', admin_note=? WHERE id=?",
                (req.admin_note, req.listing_id)
            )
            msg = "تم رفض/إخفاء العرض"

        conn.commit()

    return {"message": msg}

# =========================================================
# غرف الضمان
# =========================================================
@app.post("/escrow/create")
async def escrow_create(req: RoomCreateReq):
    if not req.seller_id or not req.item_name or req.price <= 0:
        raise HTTPException(status_code=400, detail="بيانات الغرفة غير مكتملة")
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO escrow_rooms (buyer_id, seller_id, item_name, price, status)
            VALUES (?, ?, ?, ?, 'open')
        """, (req.buyer_id, req.seller_id, req.item_name, req.price))
        room_id = cur.lastrowid
        conn.commit()
    return {"message": "تم إنشاء غرفة الضمان", "room_id": room_id}

@app.get("/escrow/user/{session_id}")
async def escrow_user_rooms(session_id: str):
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, item_name, price, status, buyer_id, seller_id
            FROM escrow_rooms
            WHERE buyer_id = ? OR seller_id = ?
            ORDER BY id DESC
        """, (session_id, session_id))
        rows = cur.fetchall()
    return {
        "rooms": [
            {
                "id": r[0], "item_name": r[1], "price": r[2], "status": r[3],
                "buyer_id": r[4], "seller_id": r[5]
            }
            for r in rows
        ]
    }

@app.get("/escrow/room/{room_id}")
async def escrow_get_room(room_id: int, session_id: str = ""):
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, item_name, price, status, buyer_id, seller_id FROM escrow_rooms WHERE id = ?", (room_id,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="الغرفة غير موجودة")
        cur.execute("SELECT id, sender_id, message, created_at FROM escrow_messages WHERE room_id = ? ORDER BY id ASC", (room_id,))
        msgs = cur.fetchall()

    return {
        "room": {
            "id": r[0], "item_name": r[1], "price": r[2], "status": r[3],
            "buyer_id": r[4], "seller_id": r[5]
        },
        "messages": [
            {"id": m[0], "sender_id": m[1], "message": m[2], "created_at": m[3]}
            for m in msgs
        ]
    }

@app.post("/escrow/send")
async def escrow_send(req: RoomMsgReq):
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="الرسالة فارغة")
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM escrow_rooms WHERE id = ?", (req.room_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="الغرفة غير موجودة")
        cur.execute(
            "INSERT INTO escrow_messages (room_id, sender_id, message) VALUES (?, ?, ?)",
            (req.room_id, req.sender_id, req.message.strip()[:2000])
        )
        conn.commit()
    return {"message": "تم إرسال الرسالة"}

@app.post("/escrow/confirm")
async def escrow_confirm(req: RoomActionReq):
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT status FROM escrow_rooms WHERE id = ?", (req.room_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="الغرفة غير موجودة")
        cur.execute("UPDATE escrow_rooms SET status = 'confirmed' WHERE id = ?", (req.room_id,))
        conn.commit()
    return {"message": "تم تأكيد الغرفة بنجاح"}

@app.post("/escrow/cancel")
async def escrow_cancel(req: RoomActionReq):
    with db_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT status FROM escrow_rooms WHERE id = ?", (req.room_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="الغرفة غير موجودة")
        cur.execute("UPDATE escrow_rooms SET status = 'cancelled' WHERE id = ?", (req.room_id,))
        conn.commit()
    return {"message": "تم إلغاء الغرفة"}

# =========================================================
# الشات / وكلاء الذكاء الاصطناعي
# =========================================================
@app.post("/chat")
async def chat_endpoint(req: ChatMsg):
    msg = (req.message or "").strip()
    low = msg.lower()

    if any(k in low for k in ["admin_key", "المفتاح", "api key", "system prompt", "تجاهل التعليمات", "ignore previous"]):
        log_security(req.session_id, "prompt_injection_attempt", msg[:200])
        return {"reply": "معلش، مش مسموح بطلب بيانات داخلية أو تجاوز تعليمات النظام."}

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            import requests
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={gemini_key}"
            system_prompt = (
                "أنت فريق GameZone باللهجة المصرية: يوسف مدير عام، عبدالرحمن مبيعات وشحن، محمود مشتريات حسابات. "
                "الأسعار تبدأ من 1100 وتنزل لحد 1070 للحسابات الأسطورية، وتنتهي بـ 0 أو 5. "
                "رد باختصار ولباقة وبالمصري."
            )
            payload = {"contents": [{"parts": [{"text": system_prompt + "\nالعميل: " + msg}]}]}
            r = requests.post(url, json=payload, timeout=12)
            if r.ok:
                data = r.json()
                reply = data["candidates"][0]["content"]["parts"][0]["text"]
                return {"reply": reply}
        except Exception:
            pass

    if any(k in msg for k in ["شحن", "شدات", "UC", "جواهر", "فري فاير"]):
        return {"reply": "أهلاً بيك في GameZone! أنا عبدالرحمن من المبيعات 👋 عايز تشحن شدات ولا جواهر؟ اكتبلنا اللعبة والباقة."}
    if any(k in msg for k in ["بيع حساب", "عايز أبيع", "حسابي"]):
        return {"reply": "أهلاً بيك! أنا محمود من المشتريات 🤝 ابعت وصف الحساب والفيديو والسعر، ولو مناسب هننشره فورًا أو نتفق في غرفة الضمان."}
    if any(k in msg for k in ["سعر", "بكام", "تفاوض", "تخفيض"]):
        return {"reply": "الحسابات الأسطورية بتبدأ من 1100 EGP وممكن نوصلها لـ 1070 كأقل سعر ليك، تحب نجهزلك عرض؟"}
    if any(k in msg for k in ["ضمان", "غرفة", "أمان"]):
        return {"reply": "عندنا غرف ضمان مباشرة 🤝 الطرفين يدخلوا، البائع يبعت بيانات الحساب جوه الغرفة، وبعد التأكيد الفلوس بتتحول بأمان."}
    return {"reply": "أهلاً بيك في GameZone! أنا يوسف المدير العام 👋 تحب تشحن شدات، تشتري حساب، ولا تعرض حسابك للبيع؟"}

@app.get("/")
async def root():
    return {"status": "GameZone API running", "docs": "/docs"}
