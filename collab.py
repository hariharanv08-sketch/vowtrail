"""VOWTRAIL collaboration module: auth, roles, shared projects,
version history, approval workflow, notifications, live updates."""
import os, sqlite3, difflib, datetime
import bcrypt, jwt
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel

SECRET = os.getenv("JWT_SECRET", "change-this-secret-in-env")
DB = "briefs.db"
router = APIRouter()
bearer = HTTPBearer()


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
        email TEXT UNIQUE, password_hash TEXT);
    CREATE TABLE IF NOT EXISTS projects(
        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT,
        content TEXT, version_no INTEGER DEFAULT 1, created_by INTEGER);
    CREATE TABLE IF NOT EXISTS project_members(
        project_id INTEGER, user_id INTEGER, role TEXT,
        PRIMARY KEY(project_id, user_id));
    CREATE TABLE IF NOT EXISTS brief_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER,
        version_no INTEGER, content TEXT, changed_by INTEGER, created_at TEXT);
    CREATE TABLE IF NOT EXISTS change_requests(
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER,
        proposed_content TEXT, reason TEXT, status TEXT DEFAULT 'pending',
        requested_by INTEGER, reviewed_by INTEGER, created_at TEXT);
    CREATE TABLE IF NOT EXISTS notifications(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
        message TEXT, is_read INTEGER DEFAULT 0, created_at TEXT);
    """)
    conn.commit()
    conn.close()


init_db()

# ---------- helpers ----------
def make_token(uid):
    return jwt.encode({"uid": uid, "exp": datetime.datetime.utcnow() + datetime.timedelta(days=1)},
                      SECRET, algorithm="HS256")


def uid_from_token(token):
    try:
        return jwt.decode(token, SECRET, algorithms=["HS256"])["uid"]
    except Exception:
        raise HTTPException(401, "Invalid or expired token. Please log in again.")


def current_user(cred: HTTPAuthorizationCredentials = Depends(bearer)):
    uid = uid_from_token(cred.credentials)
    conn = db()
    u = conn.execute("SELECT id,name,email FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    if not u:
        raise HTTPException(401, "User not found.")
    return dict(u)


def role_in(conn, pid, uid):
    r = conn.execute("SELECT role FROM project_members WHERE project_id=? AND user_id=?",
                     (pid, uid)).fetchone()
    if not r:
        raise HTTPException(403, "You are not a member of this project.")
    return r["role"]


def notify_project(conn, pid, message, skip=None):
    for m in conn.execute("SELECT user_id FROM project_members WHERE project_id=?", (pid,)):
        if m["user_id"] != skip:
            conn.execute("INSERT INTO notifications(user_id,message,created_at) VALUES(?,?,?)",
                         (m["user_id"], message, now()))


# ---------- live updates (WebSocket) ----------
rooms = {}  # project_id -> list of websockets


async def broadcast(pid, event):
    for ws in list(rooms.get(pid, [])):
        try:
            await ws.send_json(event)
        except Exception:
            rooms[pid].remove(ws)


@router.websocket("/ws/{pid}")
async def ws_endpoint(ws: WebSocket, pid: int, token: str):
    try:
        uid = uid_from_token(token)
        conn = db()
        role_in(conn, pid, uid)
        conn.close()
    except HTTPException:
        await ws.close(code=4001)
        return
    await ws.accept()
    rooms.setdefault(pid, []).append(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in rooms.get(pid, []):
            rooms[pid].remove(ws)


# ---------- auth ----------
class RegisterIn(BaseModel):
    name: str
    email: str
    password: str


class LoginIn(BaseModel):
    email: str
    password: str


@router.post("/auth/register")
def register(d: RegisterIn):
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE email=?", (d.email,)).fetchone():
        raise HTTPException(400, "This email is already registered.")
    h = bcrypt.hashpw(d.password.encode(), bcrypt.gensalt()).decode()
    cur = conn.execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?)",
                       (d.name, d.email, h))
    conn.commit()
    uid = cur.lastrowid
    conn.close()
    return {"token": make_token(uid), "name": d.name}


@router.post("/auth/login")
def login(d: LoginIn):
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE email=?", (d.email,)).fetchone()
    conn.close()
    if not u or not bcrypt.checkpw(d.password.encode(), u["password_hash"].encode()):
        raise HTTPException(401, "Wrong email or password.")
    return {"token": make_token(u["id"]), "name": u["name"]}


# ---------- projects ----------
class ProjectIn(BaseModel):
    title: str
    content: str


class MemberIn(BaseModel):
    email: str
    role: str  # client or developer


@router.get("/projects")
def list_projects(user=Depends(current_user)):
    conn = db()
    rows = conn.execute("""SELECT p.id,p.title,p.version_no,m.role FROM projects p
        JOIN project_members m ON m.project_id=p.id WHERE m.user_id=?""", (user["id"],)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@router.post("/projects")
def create_project(d: ProjectIn, user=Depends(current_user)):
    conn = db()
    cur = conn.execute("INSERT INTO projects(title,content,created_by) VALUES(?,?,?)",
                       (d.title, d.content, user["id"]))
    pid = cur.lastrowid
    conn.execute("INSERT INTO project_members VALUES(?,?,?)", (pid, user["id"], "manager"))
    conn.execute("INSERT INTO brief_versions(project_id,version_no,content,changed_by,created_at) "
                 "VALUES(?,?,?,?,?)", (pid, 1, d.content, user["id"], now()))
    conn.commit()
    conn.close()
    return {"id": pid}


@router.get("/projects/{pid}")
def get_project(pid: int, user=Depends(current_user)):
    conn = db()
    role = role_in(conn, pid, user["id"])
    p = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    members = conn.execute("""SELECT u.name,u.email,m.role FROM project_members m
        JOIN users u ON u.id=m.user_id WHERE m.project_id=?""", (pid,)).fetchall()
    conn.close()
    return {**dict(p), "my_role": role, "members": [dict(m) for m in members]}


@router.post("/projects/{pid}/members")
async def add_member(pid: int, d: MemberIn, user=Depends(current_user)):
    if d.role not in ("client", "developer"):
        raise HTTPException(400, "Role must be client or developer.")
    conn = db()
    if role_in(conn, pid, user["id"]) != "manager":
        raise HTTPException(403, "Only the manager can add members.")
    u = conn.execute("SELECT id,name FROM users WHERE email=?", (d.email,)).fetchone()
    if not u:
        raise HTTPException(404, "No user with that email. Ask them to register first.")
    conn.execute("INSERT OR REPLACE INTO project_members VALUES(?,?,?)", (pid, u["id"], d.role))
    notify_project(conn, pid, f"{u['name']} joined the project as {d.role}.")
    conn.commit()
    conn.close()
    await broadcast(pid, {"type": "members"})
    return {"ok": True}


# ---------- versions ----------
@router.get("/projects/{pid}/versions")
def versions(pid: int, user=Depends(current_user)):
    conn = db()
    role_in(conn, pid, user["id"])
    rows = conn.execute("""SELECT v.version_no,v.content,v.created_at,u.name AS changed_by
        FROM brief_versions v JOIN users u ON u.id=v.changed_by
        WHERE v.project_id=? ORDER BY v.version_no DESC""", (pid,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@router.get("/projects/{pid}/diff")
def diff(pid: int, v1: int, v2: int, user=Depends(current_user)):
    conn = db()
    role_in(conn, pid, user["id"])
    a = conn.execute("SELECT content FROM brief_versions WHERE project_id=? AND version_no=?",
                     (pid, v1)).fetchone()
    b = conn.execute("SELECT content FROM brief_versions WHERE project_id=? AND version_no=?",
                     (pid, v2)).fetchone()
    conn.close()
    if not a or not b:
        raise HTTPException(404, "Version not found.")
    lines = difflib.unified_diff(a["content"].splitlines(), b["content"].splitlines(),
                                 f"v{v1}", f"v{v2}", lineterm="")
    return {"diff": list(lines)}


# ---------- change requests / approvals ----------
class ChangeIn(BaseModel):
    proposed_content: str
    reason: str = ""


@router.post("/projects/{pid}/change-requests")
async def propose(pid: int, d: ChangeIn, user=Depends(current_user)):
    conn = db()
    if role_in(conn, pid, user["id"]) not in ("developer", "manager"):
        raise HTTPException(403, "Clients cannot propose edits. Ask your developer.")
    conn.execute("""INSERT INTO change_requests(project_id,proposed_content,reason,requested_by,created_at)
        VALUES(?,?,?,?,?)""", (pid, d.proposed_content, d.reason, user["id"], now()))
    notify_project(conn, pid, f"{user['name']} requested a scope change. Approval needed.",
                   skip=user["id"])
    conn.commit()
    conn.close()
    await broadcast(pid, {"type": "change_request"})
    return {"ok": True}


@router.get("/projects/{pid}/change-requests")
def list_changes(pid: int, user=Depends(current_user)):
    conn = db()
    role_in(conn, pid, user["id"])
    rows = conn.execute("""SELECT c.id,c.proposed_content,c.reason,c.status,c.created_at,
        u.name AS requested_by FROM change_requests c JOIN users u ON u.id=c.requested_by
        WHERE c.project_id=? ORDER BY c.id DESC""", (pid,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


async def review(cid, user, approve):
    conn = db()
    c = conn.execute("SELECT * FROM change_requests WHERE id=?", (cid,)).fetchone()
    if not c:
        raise HTTPException(404, "Change request not found.")
    pid = c["project_id"]
    if role_in(conn, pid, user["id"]) not in ("client", "manager"):
        raise HTTPException(403, "Only the client or manager can approve or reject.")
    if c["requested_by"] == user["id"]:
        raise HTTPException(403, "You cannot review your own request.")
    if c["status"] != "pending":
        raise HTTPException(400, "This request was already reviewed.")
    if approve:
        p = conn.execute("SELECT version_no FROM projects WHERE id=?", (pid,)).fetchone()
        new_v = p["version_no"] + 1
        conn.execute("UPDATE projects SET content=?, version_no=? WHERE id=?",
                     (c["proposed_content"], new_v, pid))
        conn.execute("INSERT INTO brief_versions(project_id,version_no,content,changed_by,created_at) "
                     "VALUES(?,?,?,?,?)", (pid, new_v, c["proposed_content"], c["requested_by"], now()))
    status = "approved" if approve else "rejected"
    conn.execute("UPDATE change_requests SET status=?, reviewed_by=? WHERE id=?",
                 (status, user["id"], cid))
    notify_project(conn, pid, f"{user['name']} {status} a scope change.", skip=user["id"])
    conn.commit()
    conn.close()
    await broadcast(pid, {"type": "reviewed", "status": status})
    return {"status": status}


@router.post("/change-requests/{cid}/approve")
async def approve(cid: int, user=Depends(current_user)):
    return await review(cid, user, True)


@router.post("/change-requests/{cid}/reject")
async def reject(cid: int, user=Depends(current_user)):
    return await review(cid, user, False)


# ---------- notifications ----------
@router.get("/notifications")
def notifications(user=Depends(current_user)):
    conn = db()
    rows = conn.execute("SELECT id,message,is_read,created_at FROM notifications "
                        "WHERE user_id=? ORDER BY id DESC LIMIT 30", (user["id"],)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@router.post("/notifications/read")
def mark_read(user=Depends(current_user)):
    conn = db()
    conn.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
    conn.commit()
    conn.close()
    return {"ok": True}
