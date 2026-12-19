import re
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="VowTrail API")
from collab import router as collab_router
app.include_router(collab_router)


from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RequestIn(BaseModel):
    text: str


CHECKS = {
    "pages": ["page", "pages", "home", "about", "contact", "landing"],
    "features": ["login", "payment", "cart", "chat", "search", "form", "blog", "booking"],
    "content": ["content", "logo", "images", "photos", "text", "copy"],
    "deadline": ["deadline", "days", "week", "month", "asap", "quickly", "urgent", "by"],
    "definition_of_done": ["approved", "launch", "complete", "tested", "sign off"],
}

VAGUE_WORDS = ["modern", "quickly", "asap", "simple", "nice", "good", "soon", "clean"]

RIPPLE = {
    "pages": ["Design effort", "Cost", "Timeline"],
    "features": ["Backend work", "Database", "Cost", "Testing"],
    "content": ["Who writes text/images", "Launch date"],
    "deadline": ["Team workload", "Feature scope", "Cost"],
    "definition_of_done": ["Final payment", "Revision count"],
}

QUESTIONS = {
    "pages": "How many pages do you need, and which ones?",
    "features": "What must the website do (login, payments, search...)?",
    "content": "Who will provide the text, images and logo?",
    "deadline": "What is the exact deadline date?",
    "definition_of_done": "How will we know the project is finished?",
}


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def find_evidence(sentences, keywords):
    for s in sentences:
        low = s.lower()
        if any(re.search(rf"\b{re.escape(k)}\b", low) for k in keywords):
            return s
    return None


def is_vague(sentence: str) -> bool:
    low = sentence.lower()
    has_vague = any(w in low for w in VAGUE_WORDS)
    has_number = bool(re.search(r"\d", low))
    return has_vague and not has_number


@app.post("/analyze")
def analyze(req: RequestIn):
    sentences = split_sentences(req.text)
    results = []

    for name, keywords in CHECKS.items():
        proof = find_evidence(sentences, keywords)
        if proof is None:
            status = "missing"
        elif is_vague(proof):
            status = "unclear"
        else:
            status = "confirmed"

        results.append({
            "requirement": name,
            "status": status,
            "evidence": proof,
            "ripple": RIPPLE[name] if status != "confirmed" else [],
        })

    questions = [QUESTIONS[r["requirement"]] for r in results if r["status"] != "confirmed"]

    brief = {
        "confirmed": [r for r in results if r["status"] == "confirmed"],
        "needs_clarification": [r for r in results if r["status"] != "confirmed"],
        "client_questions": questions,
    }
    return {"analysis": results, "brief": brief}


@app.get("/")
def home():
    return {"message": "VowTrail API is running"}
SCENARIOS = {
    "pages": [
        {"name": "Basic", "features": "3 pages: Home, About, Contact", "deliverables": "Static pages, contact form", "effort": "2-3 days"},
        {"name": "Standard", "features": "5-7 pages with blog", "deliverables": "Pages, blog, SEO setup", "effort": "1-2 weeks"},
        {"name": "Advanced", "features": "10+ pages with admin panel", "deliverables": "Pages, CMS, analytics", "effort": "3-4 weeks"},
    ],
    "features": [
        {"name": "Basic", "features": "Contact form only", "deliverables": "Working form, email alert", "effort": "1-2 days"},
        {"name": "Standard", "features": "Login and search", "deliverables": "User accounts, search page", "effort": "1-2 weeks"},
        {"name": "Advanced", "features": "Login, payment, cart", "deliverables": "Online store, payment gateway", "effort": "4-6 weeks"},
    ],
    "deadline": [
        {"name": "Fast", "features": "Core pages only", "deliverables": "Minimum working site", "effort": "1 week"},
        {"name": "Balanced", "features": "Core pages and key features", "deliverables": "Tested site", "effort": "3 weeks"},
        {"name": "Relaxed", "features": "Full feature set", "deliverables": "Polished, tested site", "effort": "6 weeks"},
    ],
}


class ScenarioIn(BaseModel):
    requirement: str


@app.post("/scenarios")
def scenarios(req: ScenarioIn):
    options = SCENARIOS.get(req.requirement)
    if options is None:
        return {"error": "No scenarios for this requirement"}
    return {"requirement": req.requirement, "options": options}
import os
import json
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

MODELS = ["gemini-3.5-flash-lite"]

AI_PROMPT = """You analyse a client's project request for a freelancer.
Check these 5 requirements: pages, features, content, deadline, definition_of_done.
For each one return:
- "requirement": the name
- "status": "confirmed" if the client clearly said it, "unclear" if it is vague
  (example: "quickly", "modern"), "missing" if never mentioned
- "evidence": the exact sentence copied from the client's request, or null if missing
Return ONLY a JSON list of 5 objects. No extra text."""


@app.post("/analyze-ai")
def analyze_ai(req: RequestIn):
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    prompt = AI_PROMPT + "\n\nClient request:\n" + req.text

    items = None
    last_error = None
    for model in MODELS:
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            items = json.loads(resp.text)
            break
        except Exception as e:
            last_error = str(e)

    if items is None:
        return {"error": last_error}

    results = []
    for item in items:
        name = item.get("requirement")
        if name not in CHECKS:
            continue
        status = item.get("status")
        if status not in ("confirmed", "unclear", "missing"):
            status = "missing"

        # Proof must really be in the client's text
        evidence = item.get("evidence")
        if evidence and evidence not in req.text:
            evidence = None

        results.append({
            "requirement": name,
            "status": status,
            "evidence": evidence,
            "ripple": RIPPLE[name] if status != "confirmed" else [],
        })

    questions = [QUESTIONS[r["requirement"]] for r in results if r["status"] != "confirmed"]
    brief = {
        "confirmed": [r for r in results if r["status"] == "confirmed"],
        "needs_clarification": [r for r in results if r["status"] != "confirmed"],
        "client_questions": questions,
    }
    return {"analysis": results, "brief": brief}
import os
import sqlite3
from datetime import datetime

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "briefs.db")

def run_db(sql, args=()):
    con = sqlite3.connect(DB)
    with con:
        rows = con.execute(sql, args).fetchall()
    con.close()
    return rows

run_db("CREATE TABLE IF NOT EXISTS briefs (id INTEGER PRIMARY KEY, message TEXT, brief TEXT, created TEXT)")

@app.post("/briefs")
def save_brief(data: dict):
    run_db("INSERT INTO briefs (message, brief, created) VALUES (?, ?, ?)",
           (data.get("message", ""), data.get("brief", ""), datetime.now().strftime("%d-%m-%Y %H:%M")))
    return {"saved": True}

@app.get("/briefs")
def list_briefs():
    rows = run_db("SELECT message, brief, created FROM briefs ORDER BY id DESC")
    return [{"message": m, "brief": b, "created": c} for m, b, c in rows]