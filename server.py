from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import requests
import sqlite3
import time
import random
import os

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

API_KEY = os.getenv("GEMINI_API_KEY", "PUT_KEY_HERE")
URL = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={API_KEY}"

DB_PATH = '/data/gamezone.db' if os.path.exists('/data') else 'gamezone.db'

chat_sessions = {}
PROMPT = """
You are the customer support/sales team for GameZone (game top-ups and accounts in Egypt).
Team roles:
- Youssef (Manager)
- Abdelrahman (Sales / Top-ups)
- Mahmoud (Purchasing / Accounts)

STRICT RULES:
1. Start ONLY with [Name - Role] on the first line.
2. NEVER introduce yourself in the body text.
3. Reply in very short Egyptian Arabic (1 sentence max).
4. Buy (Top-ups) -> Abdelrahman. Sell/Buy Accounts -> Mahmoud.
5. All prices MUST end with 0 or 5.
6. For P2P account trading, direct users to the Escrow Chat Rooms on the site to protect both sides.
"""

def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS users (session_id TEXT PRIMARY KEY, balance REAL DEFAULT 0.0)')
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN pending_balance REAL DEFAULT 0.0")
    except sqlite3.OperationalError:
        pass
    cursor.execute('CREATE TABLE IF NOT EXISTS transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, type TEXT, amount REAL, item TEXT, status TEXT, timestamp REAL)')
    
    # جدول غرف التبادل (الوسيط الضامن)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS escrow_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            buyer_id TEXT NOT NULL,
            seller_id TEXT NOT NULL,
            item_name TEXT NOT NULL,
            price REAL NOT NULL,
            buyer_confirmed INTEGER DEFAULT 0,
            seller_confirmed INTEGER DEFAULT 0,
            status TEXT DEFAULT 'open',
            created_at REAL
        )
    ''')
    # جدول رسائل الغرف
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS room_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL,
            sender_id TEXT NOT NULL,
            message TEXT NOT NULL,
            timestamp REAL
        )
    ''')
    conn.commit()
    conn.close()
init_db()

class ChatMsg(BaseModel):
    session_id: str
    message: str

class WalletReq(BaseModel):
    session_id: str
    amount: float

class TopUpReq(BaseModel):
    session_id: str
    item_name: str
    price: float
    player_id: str

class ReferralReq(BaseModel):
    session_id: str
    referral_code: str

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

@app.post("/chat")
def chat(msg: ChatMsg):
    if msg.session_id not in chat_sessions: chat_sessions[msg.session_id] = []
    chat_sessions[msg.session_id].append({"role": "user", "parts": [{"text": msg.message}]})
    data = {
        "system_instruction": {"parts": [{"text": PROMPT}]},
        "contents": chat_sessions[msg.session_id][-6:],
        "generationConfig": {"maxOutputTokens": 100, "temperature": 0.5}
    }
    try:
        res = requests.post(URL, json=data, timeout=20)
        if res.status_code == 200:
            reply = res.json()['candidates'][0]['content']['parts'][0]['text'].strip()
            chat_sessions[msg.session_id].append({"role": "model", "parts": [{"text": reply}]})
            return {"reply": reply}
        return {"reply": "معلش في مشكلة في الشبكة."}
    except: return {"reply": "السيرفر وقع."}

@app.post("/wallet/balance")
def get_balance(req: WalletReq):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    if not row:
        cursor.execute("INSERT INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.session_id,))
        conn.commit()
        balance, pending = 0.0, 0.0
    else:
        balance, pending = row[0], row[1]
    conn.close()
    return {"balance": balance, "pending_balance": pending}

@app.post("/wallet/deposit")
def deposit(req: WalletReq):
    if req.amount <= 0: return {"error": "المبلغ غير صحيح"}
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.session_id,))
    cursor.execute("UPDATE users SET balance = balance + ? WHERE session_id = ?", (req.amount, req.session_id))
    cursor.execute("INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                   (req.session_id, "deposit", req.amount, "شحن محفظة", "success", time.time()))
    conn.commit()
    cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
    row = cursor.fetchone()
    conn.close()
    return {"message": "تم الشحن بنجاح", "new_balance": row[0], "pending_balance": row[1]}

@app.post("/claim-referral")
def claim_referral(req: ReferralReq):
    if req.session_id == req.referral_code: return {"error": "مينفعش تستخدم كود الدعوة بتاعك"}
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
    cursor.execute("INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                   (req.referral_code, "referral_reward", 5.0, f"دعوة صديق: {req.session_id}", "pending", time.time()))
    conn.commit()
    conn.close()
    return {"message": "تم تفعيل كود الدعوة! حصلت أنت وصاحبك على 5 جنيه رصيد معلق."}

@app.post("/topup")
def topup_game(req: TopUpReq):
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

    cursor.execute("UPDATE users SET pending_balance = pending_balance - ?, balance = balance - ? WHERE session_id = ?",
                   (pending_deduction, balance_deduction, req.session_id))
    conn.commit()
    time.sleep(2)
    is_success = random.random() < 0.8

    if is_success:
        order_id = f"ORD-{random.randint(10000, 99999)}"
        cursor.execute("INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                       (req.session_id, "topup", req.price, f"{req.item_name} -> ID: {req.player_id} ({order_id})", "success", time.time()))
        conn.commit()
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
        row = cursor.fetchone()
        conn.close()
        return {"message": f"تم شحن {req.item_name} بنجاح!", "new_balance": row[0], "pending_balance": row[1]}
    else:
        cursor.execute("UPDATE users SET pending_balance = pending_balance + ?, balance = balance + ? WHERE session_id = ?",
                       (pending_deduction, balance_deduction, req.session_id))
        cursor.execute("INSERT INTO transactions (session_id, type, amount, item, status, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                       (req.session_id, "refund", req.price, f"فشل شحن {req.item_name}", "failed", time.time()))
        conn.commit()
        cursor.execute("SELECT balance, pending_balance FROM users WHERE session_id = ?", (req.session_id,))
        row = cursor.fetchone()
        conn.close()
        return {"error": "فشل الشحن. تم استرجاع المبلغ.", "new_balance": row[0], "pending_balance": row[1]}

# ================= نظام غرف التبادل والوسيط الضامن =================

@app.post("/escrow/create")
def create_room(req: RoomCreateReq):
    if req.buyer_id == req.seller_id:
        return {"error": "لا يمكن إنشاء غرفة بين نفس المستخدم"}
    if req.price <= 0:
        return {"error": "السعر غير صحيح"}

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    # التأكد من وجود المستخدمين
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.buyer_id,))
    cursor.execute("INSERT OR IGNORE INTO users (session_id, balance, pending_balance) VALUES (?, 0.0, 0.0)", (req.seller_id,))

    # التأكد إن رصيد المشتري يكفي (مع خصم أي غرف مفتوحة سابقة)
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

    # لو الاتنين أكدوا -> تحويل الفلوس من المشتري للبائع فوراً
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
        # إضافة المبلغ للبائع (في رصيده الأساسي)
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
