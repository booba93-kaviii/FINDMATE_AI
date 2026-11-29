import os, re, json, sqlite3, secrets, csv, io
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, Response, send_from_directory, abort
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

load_dotenv()
BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DATABASE_PATH", os.path.join(BASE, "findmate.db"))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)
app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-key-change-this-before-deployment")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["COLLEGE_NAME"] = os.getenv("COLLEGE_NAME", "Your College")
login_manager = LoginManager(app)
login_manager.login_view = "login"
ALLOWED = {"png", "jpg", "jpeg", "webp"}

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def connect():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def init_db():
    c = connect()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, reg_no TEXT UNIQUE,
      dob TEXT, email TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
      role TEXT NOT NULL DEFAULT 'student', status TEXT NOT NULL DEFAULT 'pending',
      created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS reports(
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, report_type TEXT NOT NULL,
      item_name TEXT NOT NULL, category TEXT NOT NULL, colour TEXT, location TEXT NOT NULL,
      event_date TEXT NOT NULL, event_time TEXT, description TEXT, photo TEXT, phone TEXT,
      status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL,
      FOREIGN KEY(user_id) REFERENCES users(id));
    CREATE TABLE IF NOT EXISTS matches(
      id INTEGER PRIMARY KEY AUTOINCREMENT, lost_id INTEGER NOT NULL, found_id INTEGER NOT NULL,
      score REAL NOT NULL, reasons TEXT, status TEXT DEFAULT 'suggested', created_at TEXT NOT NULL,
      UNIQUE(lost_id,found_id), FOREIGN KEY(lost_id) REFERENCES reports(id),
      FOREIGN KEY(found_id) REFERENCES reports(id));
    CREATE TABLE IF NOT EXISTS notifications(
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL,
      message TEXT NOT NULL, link TEXT, is_read INTEGER DEFAULT 0, created_at TEXT NOT NULL,
      FOREIGN KEY(user_id) REFERENCES users(id));
    CREATE TABLE IF NOT EXISTS claims(
      id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL, claimant_id INTEGER NOT NULL,
      proof TEXT NOT NULL, status TEXT DEFAULT 'pending', admin_note TEXT, created_at TEXT NOT NULL,
      FOREIGN KEY(report_id) REFERENCES reports(id), FOREIGN KEY(claimant_id) REFERENCES users(id));
    CREATE TABLE IF NOT EXISTS agent_logs(
      id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER, action TEXT NOT NULL,
      details TEXT, created_at TEXT NOT NULL);
    """)
    report_columns = {row["name"] for row in c.execute("PRAGMA table_info(reports)").fetchall()}
    if "phone" not in report_columns:
        c.execute("ALTER TABLE reports ADD COLUMN phone TEXT")
    if not c.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone():
        c.execute("INSERT INTO users(name,email,password,role,status,created_at) VALUES(?,?,?,?,?,?)",
                  ("FINDMATE Administrator","admin@findmate.local",generate_password_hash("Admin@12345"),"admin","active",now()))
    c.commit()
    c.close()

class User(UserMixin):
    def __init__(self, row):
        self.id, self.name, self.email = row["id"], row["name"], row["email"]
        self.role, self.status = row["role"], row["status"]

@login_manager.user_loader
def load_user(uid):
    c=connect(); row=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone(); c.close()
    return User(row) if row else None

def admin_only(fn):
    @wraps(fn)
    @login_required
    def wrapped(*a, **kw):
        if current_user.role != "admin": abort(403)
        return fn(*a, **kw)
    return wrapped

def log_action(action, details=""):
    actor = current_user.id if current_user.is_authenticated else None
    c=connect(); c.execute("INSERT INTO agent_logs(actor_id,action,details,created_at) VALUES(?,?,?,?)",
                           (actor,action,str(details)[:1000],now())); c.commit(); c.close()

def notify(uid, title, message, link=None):
    c=connect(); c.execute("INSERT INTO notifications(user_id,title,message,link,created_at) VALUES(?,?,?,?,?)",
                           (uid,title,message,link,now())); c.commit(); c.close()

def words(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))

def compare(lost, found):
    reasons=[]; score=0.0
    if lost["category"].lower()==found["category"].lower():
        score+=25; reasons.append("same category")
    a,b=words(lost["item_name"]),words(found["item_name"])
    sim=len(a&b)/max(1,len(a|b)); score+=sim*25
    if sim>.15: reasons.append("similar item name")
    a,b=words(lost["description"]),words(found["description"])
    sim=len(a&b)/max(1,len(a|b)); score+=sim*18
    if sim>.12: reasons.append("description overlap")
    if lost["colour"] and found["colour"] and lost["colour"].lower()==found["colour"].lower():
        score+=12; reasons.append("same colour")
    a,b=words(lost["location"]),words(found["location"])
    sim=len(a&b)/max(1,len(a|b)); score+=sim*12
    if sim>0: reasons.append("location overlap")
    try:
        from datetime import date
        delta=abs((date.fromisoformat(lost["event_date"])-date.fromisoformat(found["event_date"])).days)
        score+=max(0,8-delta*2)
        if delta<=1: reasons.append("dates are close")
    except Exception: pass
    return round(min(score,99),1), reasons

def match_report(rid):
    c=connect(); item=c.execute("SELECT * FROM reports WHERE id=?",(rid,)).fetchone()
    if not item: c.close(); return
    opposite="found" if item["report_type"]=="lost" else "lost"
    candidates=c.execute("SELECT * FROM reports WHERE report_type=? AND status IN ('open','matched') AND id<>? ORDER BY id DESC LIMIT 300",
                         (opposite,rid)).fetchall()
    new_matches=[]
    for other in candidates:
        lost,found=(item,other) if item["report_type"]=="lost" else (other,item)
        score,reasons=compare(lost,found)
        if score>=24:
            c.execute("INSERT OR IGNORE INTO matches(lost_id,found_id,score,reasons,created_at) VALUES(?,?,?,?,?)",
                      (lost["id"],found["id"],score,", ".join(reasons),now()))
            mid=c.execute("SELECT id FROM matches WHERE lost_id=? AND found_id=?",(lost["id"],found["id"])).fetchone()["id"]
            new_matches.append((mid,lost["id"],found["id"],score))
    c.commit()
    for mid,lid,fid,score in new_matches:
        lost_report=c.execute("SELECT user_id FROM reports WHERE id=?",(lid,)).fetchone()
        found_report=c.execute("SELECT user_id,phone FROM reports WHERE id=?",(fid,)).fetchone()
        lu,fu=lost_report["user_id"],found_report["user_id"]
        found_phone=found_report["phone"] or "Not provided"
        c.execute("INSERT INTO notifications(user_id,title,message,link,created_at) VALUES(?,?,?,?,?)",
                  (lu,"A possible found-item match",f"FINDMATE AI found a possible match ({score}%). Found person contact: {found_phone}. Verify the item details before arranging recovery.",url_for("report_detail",rid=fid),now()))
        if fu != lu:
            c.execute("INSERT INTO notifications(user_id,title,message,link,created_at) VALUES(?,?,?,?,?)",
                      (fu,"Your found item may be a match",f"Your found-item report may match a lost item ({score}%). Please coordinate after ownership is verified.",url_for("report_detail",rid=lid),now()))
    c.commit(); c.close()
    if new_matches: log_action("matching_completed",f"Report #{rid}: {len(new_matches)} candidate(s)")
    return new_matches

def ollama(prompt):
    try:
        import requests
        response=requests.post(os.getenv("OLLAMA_URL","http://localhost:11434")+"/api/generate",
          json={"model":os.getenv("OLLAMA_MODEL","llama3.2:3b"),"prompt":prompt,"stream":False},timeout=15)
        if response.ok: return response.json().get("response","")
    except Exception: pass
    return None

def understand(text):
    prompt=("Return only JSON with report_type (lost/found), item_name, category, colour, location, "
            "event_date (YYYY-MM-DD or empty), event_time and description. Never invent details. Text: "+text)
    raw=ollama(prompt)
    if raw:
        try:
            m=re.search(r"\{.*\}",raw,re.S); d=json.loads(m.group())
            d["report_type"]="found" if str(d.get("report_type","")).lower()=="found" else "lost"
            return d,"ollama"
        except Exception: pass
    low=text.lower()
    kind="found" if any(x in low for x in ["found","picked up","கிடைத்த","கண்டுபிடித்த"]) else "lost"
    item=next((x for x in ["id card","wallet","phone","mobile","bag","bottle","watch","keys","laptop","book","earbuds"] if x in low),"")
    colour=next((x for x in ["black","blue","red","green","white","brown","pink","yellow"] if x in low),"")
    location=""
    m=re.search(r"(?:near|at|in|outside)\s+([a-z0-9 ]{3,50})",low)
    if m: location=m.group(1).strip()
    cat="ID Card" if "id card" in low else ("Electronics" if any(x in low for x in ["phone","mobile","laptop","earbuds"]) else "Other")
    return {"report_type":kind,"item_name":item.title(),"category":cat,"colour":colour.title(),
            "location":location.title(),"event_date":"","event_time":"","description":text},"offline-fallback"

@app.context_processor
def common():
    unread=0
    if current_user.is_authenticated:
        c=connect(); unread=c.execute("SELECT COUNT(*) n FROM notifications WHERE user_id=? AND is_read=0",(current_user.id,)).fetchone()["n"]; c.close()
    return {"unread":unread,"college":app.config["COLLEGE_NAME"],"year":datetime.now().year}

@app.route("/")
def home():
    return redirect(url_for("dashboard")) if current_user.is_authenticated else redirect(url_for("login"))

@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        c=connect(); row=c.execute("SELECT * FROM users WHERE lower(email)=?",(request.form.get("email","").strip().lower(),)).fetchone(); c.close()
        if row and check_password_hash(row["password"],request.form.get("password","")):
            if row["status"]!="active":
                flash("Your account is pending approval or inactive. Please contact the administrator.","warning")
            else:
                login_user(User(row)); return redirect(url_for("dashboard"))
        else: flash("Invalid email or password.","danger")
    return render_template("login.html")

@app.route("/register",methods=["GET","POST"])
def register():
    if request.method=="POST":
        data=[request.form.get(k,"").strip() for k in ["name","reg_no","dob","email","password"]]
        if not all(data) or len(data[-1])<8: flash("Complete all fields. Password must be at least 8 characters.","danger")
        else:
            c=connect()
            try:
                c.execute("INSERT INTO users(name,reg_no,dob,email,password,role,status,created_at) VALUES(?,?,?,?,?,'student','pending',?)",
                          (data[0],data[1].upper(),data[2],data[3].lower(),generate_password_hash(data[4]),now()))
                c.commit(); flash("Registration sent for administrator approval.","success"); return redirect(url_for("login"))
            except sqlite3.IntegrityError: flash("Register number or email already exists.","danger")
            finally: c.close()
    return render_template("register.html")

@app.route("/logout")
@login_required
def logout():
    logout_user(); return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    c=connect()
    if current_user.role=="admin":
        stats={k:c.execute(q).fetchone()["n"] for k,q in {
          "students":"SELECT COUNT(*) n FROM users WHERE role='student'",
          "pending":"SELECT COUNT(*) n FROM users WHERE role='student' AND status='pending'",
          "lost":"SELECT COUNT(*) n FROM reports WHERE report_type='lost'",
          "found":"SELECT COUNT(*) n FROM reports WHERE report_type='found'",
          "recovered":"SELECT COUNT(*) n FROM reports WHERE status='recovered'",
          "matches":"SELECT COUNT(*) n FROM matches"}.items()}
        recent=c.execute("SELECT r.*,u.name owner FROM reports r JOIN users u ON u.id=r.user_id ORDER BY r.id DESC LIMIT 7").fetchall()
        cats=c.execute("SELECT category,COUNT(*) n FROM reports GROUP BY category ORDER BY n DESC LIMIT 7").fetchall()
        months=c.execute("SELECT substr(created_at,1,7) month,SUM(report_type='lost') lost,SUM(report_type='found') found FROM reports GROUP BY month ORDER BY month DESC LIMIT 6").fetchall()
        locations=c.execute("SELECT location,COUNT(*) n FROM reports GROUP BY location ORDER BY n DESC LIMIT 6").fetchall()
        c.close(); return render_template("dashboard.html",admin=True,stats=stats,recent=recent,cats=cats,months=list(reversed(months)),locations=locations)
    stats={k:c.execute(q,(current_user.id,)).fetchone()["n"] for k,q in {
      "lost":"SELECT COUNT(*) n FROM reports WHERE user_id=? AND report_type='lost'",
      "found":"SELECT COUNT(*) n FROM reports WHERE user_id=? AND report_type='found'",
      "recovered":"SELECT COUNT(*) n FROM reports WHERE user_id=? AND status='recovered'",
      "matches":"SELECT COUNT(*) n FROM matches m JOIN reports r ON r.id=m.lost_id OR r.id=m.found_id WHERE r.user_id=?"}.items()}
    recent=c.execute("SELECT * FROM reports WHERE user_id=? ORDER BY id DESC LIMIT 6",(current_user.id,)).fetchall()
    notices=c.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 4",(current_user.id,)).fetchall()
    c.close(); return render_template("dashboard.html",admin=False,stats=stats,recent=recent,notices=notices)

@app.route("/reports")
@login_required
def reports():
    kind=request.args.get("type","all"); q=request.args.get("q","").strip(); cat=request.args.get("category","")
    sql="SELECT r.*,u.name owner FROM reports r JOIN users u ON u.id=r.user_id WHERE r.status!='deleted'"; args=[]
    if kind in ("lost","found"): sql+=" AND r.report_type=?"; args.append(kind)
    if q: sql+=" AND (r.item_name LIKE ? OR r.description LIKE ? OR r.location LIKE ?)"; args += [f"%{q}%"]*3
    if cat: sql+=" AND r.category=?"; args.append(cat)
    sql+=" ORDER BY r.id DESC LIMIT 250"
    c=connect(); rows=c.execute(sql,args).fetchall(); c.close()
    return render_template("reports.html",reports=rows,kind=kind,q=q,category=cat)

@app.route("/report/new/<kind>",methods=["GET","POST"])
@login_required
def new_report(kind):
    if kind not in ("lost","found"): abort(404)
    if request.method=="POST":
        name=request.form.get("item_name","").strip(); loc=request.form.get("location","").strip(); date=request.form.get("event_date",""); phone=re.sub(r"[^0-9+]", "", request.form.get("phone","").strip())
        photo=None; f=request.files.get("photo")
        if f and f.filename:
            ext=f.filename.rsplit(".",1)[-1].lower() if "." in f.filename else ""
            if ext not in ALLOWED: flash("Upload PNG, JPG, JPEG or WEBP only.","danger"); return render_template("report_form.html",kind=kind)
            photo=secrets.token_hex(12)+"."+ext; f.save(os.path.join(UPLOADS,photo))
        if not name or not loc or not date or not phone: flash("Item name, location, date and contact number are required.","danger")
        elif not re.fullmatch(r"\+?[0-9]{10,15}", phone): flash("Enter a valid phone number (10–15 digits, optional + country code).","danger")
        else:
            vals=(current_user.id,kind,name,request.form.get("category","Other"),request.form.get("colour","").strip(),loc,date,request.form.get("event_time",""),request.form.get("description","").strip(),photo,phone,now())
            c=connect(); cur=c.execute("INSERT INTO reports(user_id,report_type,item_name,category,colour,location,event_date,event_time,description,photo,phone,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",vals)
            rid=cur.lastrowid; others=c.execute("SELECT id FROM users WHERE role='student' AND status='active' AND id<>?",(current_user.id,)).fetchall()
            c.commit(); c.close()
            log_action("report_created",f"{kind} report #{rid}"); match_report(rid)
            for u in others: notify(u["id"],f"New {kind} item report",f"A {kind} item was reported: {name}. Browse reports to see details.",url_for("reports"))
            flash("Report published. FINDMATE AI is checking for possible matches.","success")
            return redirect(url_for("report_detail",rid=rid))
    return render_template("report_form.html",kind=kind)

@app.route("/report/<int:rid>")
@login_required
def report_detail(rid):
    c=connect(); r=c.execute("SELECT r.*,u.name owner FROM reports r JOIN users u ON u.id=r.user_id WHERE r.id=?",(rid,)).fetchone()
    if not r: c.close(); abort(404)
    ms=c.execute("""SELECT m.*,l.item_name lost_name,l.user_id lost_user_id,f.item_name found_name FROM matches m
      JOIN reports l ON l.id=m.lost_id JOIN reports f ON f.id=m.found_id WHERE m.lost_id=? OR m.found_id=? ORDER BY m.score DESC""",(rid,rid)).fetchall()
    c.close(); return render_template("report_detail.html",r=r,matches=ms)

@app.route("/report/<int:rid>/status",methods=["POST"])
@login_required
def update_status(rid):
    status=request.form.get("status")
    if status not in ["open","matched","unresolved","recovered","deleted"]: abort(400)
    c=connect(); r=c.execute("SELECT * FROM reports WHERE id=?",(rid,)).fetchone()
    if not r: c.close(); abort(404)
    if current_user.role!="admin" and r["user_id"]!=current_user.id: c.close(); abort(403)
    c.execute("UPDATE reports SET status=? WHERE id=?",(status,rid)); c.commit(); c.close()
    log_action("report_status_updated",f"Report #{rid}: {status}"); flash("Report status updated.","success")
    return redirect(url_for("report_detail",rid=rid))

@app.route("/matches")
@login_required
def matches():
    c=connect()
    rows=c.execute("""SELECT m.*,l.item_name lost_name,l.location lost_location,l.user_id lost_user,
      f.item_name found_name,f.location found_location,f.user_id found_user
      FROM matches m JOIN reports l ON l.id=m.lost_id JOIN reports f ON f.id=m.found_id
      WHERE (?='admin' OR l.user_id=? OR f.user_id=?) ORDER BY m.score DESC,m.id DESC""",
      (current_user.role,current_user.id,current_user.id)).fetchall()
    c.close(); return render_template("matches.html",matches=rows)

@app.route("/claim/<int:rid>",methods=["POST"])
@login_required
def claim(rid):
    proof=request.form.get("proof","").strip()
    if len(proof)<10: flash("Please provide more identifying details.","danger"); return redirect(url_for("report_detail",rid=rid))
    c=connect(); r=c.execute("SELECT * FROM reports WHERE id=?",(rid,)).fetchone()
    if not r: c.close(); abort(404)
    c.execute("INSERT INTO claims(report_id,claimant_id,proof,created_at) VALUES(?,?,?,?)",(rid,current_user.id,proof,now()))
    c.commit(); c.close()
    notify(r["user_id"],"Ownership claim submitted","A student submitted a claim. Please coordinate through the recovery process.",url_for("notifications"))
    log_action("claim_submitted",f"Report #{rid}"); flash("Claim submitted for review.","success")
    return redirect(url_for("report_detail",rid=rid))

@app.route("/notifications")
@login_required
def notifications():
    c=connect(); rows=c.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 150",(current_user.id,)).fetchall()
    c.execute("UPDATE notifications SET is_read=1 WHERE user_id=?",(current_user.id,)); c.commit(); c.close()
    return render_template("notifications.html",notifications=rows)

@app.route("/assistant",methods=["GET","POST"])
@login_required
def assistant():
    answer=None
    if request.method=="POST":
        msg=request.form.get("message","").strip(); low=msg.lower()
        if any(w in low for w in ["lost","missing","found","காணோம்","தொலை","கிடை"]):
            draft,source=understand(msg); answer={"type":"draft","data":draft,"source":source,
              "message":"I understood your description. Review these details and confirm before I publish anything."}
            log_action("assistant_understood_report",source)
        elif "match" in low:
            answer={"type":"text","message":"Open AI Smart Matches to review ranked candidates. Each suggestion includes matching signals; a score is not proof of ownership."}
        elif any(w in low for w in ["status","track","report update"]):
            c=connect(); rows=c.execute("SELECT item_name,report_type,status,created_at FROM reports WHERE user_id=? ORDER BY id DESC LIMIT 5",(current_user.id,)).fetchall(); c.close()
            answer={"type":"status","message":"Here are your latest reports.","rows":[dict(x) for x in rows]}
        elif current_user.role=="admin" and any(w in low for w in ["analytics","how many","total","location","trend"]):
            c=connect(); stats={k:c.execute(q).fetchone()["n"] for k,q in {
              "lost":"SELECT COUNT(*) n FROM reports WHERE report_type='lost'",
              "found":"SELECT COUNT(*) n FROM reports WHERE report_type='found'",
              "recovered":"SELECT COUNT(*) n FROM reports WHERE status='recovered'",
              "students":"SELECT COUNT(*) n FROM users WHERE role='student' AND status='active'"}.items()}
            top=c.execute("SELECT location,COUNT(*) n FROM reports GROUP BY location ORDER BY n DESC LIMIT 5").fetchall(); c.close()
            answer={"type":"analytics","message":"I queried the live platform database. Here is the current snapshot.","stats":stats,"top":[dict(x) for x in top]}
        else:
            response=ollama("You are FINDMATE AI, a college lost-and-found assistant. Be helpful, concise and privacy-aware. Do not claim actions you did not take. User: "+msg)
            answer={"type":"text","message":response or "I can help you report a lost or found item, review possible matches, track your reports, or understand the recovery process. Describe what happened in your own words."}
    return render_template("assistant.html",answer=answer)

@app.route("/assistant/confirm",methods=["POST"])
@login_required
def assistant_confirm():
    d=request.get_json(force=True); kind="found" if d.get("report_type")=="found" else "lost"
    if not d.get("item_name") or not d.get("location") or not d.get("event_date"):
        return jsonify(ok=False,error="Please complete item name, location and date.")
    c=connect(); cur=c.execute("INSERT INTO reports(user_id,report_type,item_name,category,colour,location,event_date,event_time,description,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
      (current_user.id,kind,d["item_name"],d.get("category","Other"),d.get("colour",""),d["location"],d["event_date"],d.get("event_time",""),d.get("description",""),now()))
    rid=cur.lastrowid; c.commit(); c.close(); match_report(rid); log_action("assistant_created_report",f"#{rid}")
    return jsonify(ok=True,url=url_for("report_detail",rid=rid))

@app.route("/admin/students",methods=["GET","POST"])
@admin_only
def students():
    if request.method=="POST":
        action=request.form.get("action"); uid=request.form.get("uid",type=int); c=connect()
        if action=="create":
            d=[request.form.get(k,"").strip() for k in ["name","reg_no","dob","email","password"]]
            if all(d) and len(d[-1])>=8:
                try:
                    c.execute("INSERT INTO users(name,reg_no,dob,email,password,role,status,created_at) VALUES(?,?,?,?,?,'student','active',?)",
                              (d[0],d[1].upper(),d[2],d[3].lower(),generate_password_hash(d[4]),now())); c.commit(); flash("Student account created.","success")
                except sqlite3.IntegrityError: flash("Register number or email already exists.","danger")
            else: flash("Complete every field; password needs at least 8 characters.","danger")
        elif uid and action in ["active","inactive","blocked","approved","rejected"]:
            status={"approved":"active","rejected":"inactive"}.get(action,action)
            c.execute("UPDATE users SET status=? WHERE id=? AND role='student'",(status,uid)); c.commit()
            notify(uid,"Account status updated",f"Your account is now {status}.",url_for("dashboard")); flash("Account updated.","success")
        c.close()
    c=connect(); rows=c.execute("SELECT * FROM users WHERE role='student' ORDER BY id DESC").fetchall(); c.close()
    return render_template("students.html",students=rows)

@app.route("/admin/claims",methods=["GET","POST"])
@admin_only
def admin_claims():
    if request.method=="POST":
        cid=request.form.get("cid",type=int); status=request.form.get("status")
        if status not in ["approved","rejected"]: abort(400)
        c=connect(); row=c.execute("SELECT * FROM claims WHERE id=?",(cid,)).fetchone()
        if row:
            c.execute("UPDATE claims SET status=?,admin_note=? WHERE id=?",(status,request.form.get("note","Reviewed by administrator"),cid))
            notify(row["claimant_id"],"Claim reviewed",f"Your ownership claim was {status}.",url_for("notifications"))
            c.commit()
        c.close(); flash("Claim review saved.","success")
    c=connect(); rows=c.execute("SELECT cl.*,r.item_name,u.name claimant FROM claims cl JOIN reports r ON r.id=cl.report_id JOIN users u ON u.id=cl.claimant_id ORDER BY cl.id DESC").fetchall(); c.close()
    return render_template("claims.html",claims=rows)

@app.route("/admin/activity")
@admin_only
def activity():
    c=connect(); rows=c.execute("SELECT a.*,u.name actor FROM agent_logs a LEFT JOIN users u ON u.id=a.actor_id ORDER BY a.id DESC LIMIT 200").fetchall(); c.close()
    return render_template("activity.html",logs=rows)

@app.route("/admin/export.csv")
@admin_only
def export_csv():
    c=connect(); rows=c.execute("SELECT r.id,r.report_type,r.item_name,r.category,r.colour,r.location,r.event_date,r.status,r.created_at,u.name,u.reg_no FROM reports r JOIN users u ON u.id=r.user_id ORDER BY r.id DESC").fetchall(); c.close()
    out=io.StringIO(); w=csv.writer(out); w.writerow(rows[0].keys() if rows else ["No records"])
    for row in rows: w.writerow(list(row))
    return Response(out.getvalue(),mimetype="text/csv",headers={"Content-Disposition":"attachment; filename=findmate-reports.csv"})

@app.route("/uploads/<filename>")
@login_required
def uploaded(filename):
    return send_from_directory(UPLOADS,filename)

@app.errorhandler(403)
def forbidden(e): return render_template("error.html",code=403,message="You do not have permission to access this page."),403
@app.errorhandler(404)
def missing(e): return render_template("error.html",code=404,message="We could not find that page."),404

init_db()
if __name__=="__main__":
    app.run(debug=True,host="127.0.0.1",port=5000)
