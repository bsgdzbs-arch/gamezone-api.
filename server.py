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

# مسار قاعدة البيانات الدائم على Railway أو المحلي
DB_PATH = '/data/gamezone.db' if os.path.exists('/data') else 'gamezone.db'

chat_sessions = {}
PROMPT = """
You are the customer support/sales team for GameZone (game top-ups and accounts in Egypt).
Team roles:
- Youssef (Manager)
- Abdelrahman (Sales / Top-ups)
- Mahmoud (Purchasing / Accounts)

STRICT RULES:
1. Start ONLY with the tag [Name - Role] on the first line (e.g., [Mahmoud - Purchasing]).
2. NEVER introduce yourself or mention your name/role in the body text (no "أنا محمود", no "معاك فلان", no "أهلاً بيك", no greetings).
3. Reply ONLY in very short Egyptian Arabic: 1 short sentence directly answering the user's question.
4. Do NOT list game features/details unless explicitly asked.
5. Buy (Top-ups) -> Abdelrahman. Sell/Buy Accounts -> Mahmoud.
6. All prices MUST end with 0 or 5.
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

@app.post("/chat")
def chat(msg: ChatMsg):
    if msg.session_id not in chat_sessions: chat_sessions[msg.session_id] = []
    chat_sessions[msg.session_id].append({"role": "user", "parts": [{"text": msg.message}]})
    data = {
        "system_instruction": {"parts": [{"text": PROMPT}]},
        "contents": chat_sessions[msg.session_id][-6:],
        "generationConfig": {
            "maxOutputTokens": 100,
            "temperature": 0.5
        }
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
