import datetime
import os
from flask import Flask, render_template, request, redirect, session, send_file, url_for
import sqlite3
import json
from utils.ai_helper import get_health_advice
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
import re
import threading
import time
import secrets

app = Flask(__name__)
app.secret_key = "secret123"
from dotenv import load_dotenv
from authlib.integrations.flask_client import OAuth

load_dotenv()

app.config['GOOGLE_CLIENT_ID'] = os.getenv('GOOGLE_CLIENT_ID')
app.config['GOOGLE_CLIENT_SECRET'] = os.getenv('GOOGLE_CLIENT_SECRET')
oauth = OAuth(app)

google = oauth.register(
    name='google',
    client_id=app.config['GOOGLE_CLIENT_ID'],
    client_secret=app.config['GOOGLE_CLIENT_SECRET'],
    server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',  # ✅ FIX
    client_kwargs={
        'scope': 'openid email profile'
    }
)
# ---------- BACKGROUND EMAIL REMINDER ----------
# Provide your Gmail credentials here for the email reminder feature to work
EMAIL_SENDER = "akashsai881@gmail.com"
EMAIL_PASSWORD = "xaruqeckdvpuwxlz"

def email_reminder_loop():
    while True:
        try:
            now = datetime.datetime.now()
            now_str = now.strftime("%H:%M")
            date_str = now.strftime("%Y-%m-%d")
            conn = sqlite3.connect('database.db')
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            
            # Find medications not yet taken at the current time and date
            c.execute("SELECT m.id, m.name, u.email FROM medications m JOIN users u ON m.user = u.name WHERE m.taken=0 AND m.time=? AND (m.date=? OR m.date='' OR m.date IS NULL)", (now_str, date_str))
            meds = c.fetchall()
            conn.close()
            
            if meds:
                import smtplib
                from email.message import EmailMessage
                
                # Attempt to login once and send to all users with reminders this minute
                try:
                    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
                        # Only login if credentials have been updated from defaults
                        if EMAIL_PASSWORD != "your_16_character_app_password":
                            s.login(EMAIL_SENDER, EMAIL_PASSWORD)
                            
                        for m in meds:
                            print(f"\n[EMAIL TRIGGER] -> Sending email to {m['email']} - 'Reminder to take medication: {m['name']}'")
                            if EMAIL_PASSWORD != "your_16_character_app_password":
                                msg = EmailMessage()
                                msg.set_content(f"Hello,\n\nThis is an automated reminder from HealthSense to take your medication: {m['name']}.\n\nPlease mark it as taken in your dashboard once you have consumed it.\n\nStay healthy!\n- HealthSense Team")
                                msg["Subject"] = "⏰ HealthSense: Medication Reminder"
                                msg["From"] = EMAIL_SENDER
                                msg["To"] = m['email']
                                s.send_message(msg)
                            else:
                                print(f"⚠️ [WARNING]: Email not sent to {m['email']} because EMAIL_SENDER is not configured.")
                                
                except Exception as e:
                    print(f"⚠️ [SMTP ERROR]: {e}")
                
        except Exception as e:
            print(f"Loop ERROR: {e}")
            
        # Calculate exactly how many seconds until the next minute boundary to avoid drift
        sleep_time = 60 - datetime.datetime.now().second
        time.sleep(sleep_time)

# Start daemon thread that runs forever in the background
threading.Thread(target=email_reminder_loop, daemon=True).start()

# ---------- DATABASE SETUP ----------
def init_db():
    conn = sqlite3.connect('database.db')
    c = conn.cursor()

    # Users table
    c.execute('''CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT,
                    email TEXT,
                    password TEXT
                )''')

    # Migrations for users table (new fields)
    user_columns = ["phone TEXT", "age TEXT", "gender TEXT", "blood_group TEXT", "allergies TEXT", "chronic_diseases TEXT"]
    for col in user_columns:
        try:
            c.execute(f"ALTER TABLE users ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass

    # History table (with timestamp)
    c.execute('''CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user TEXT,
                    symptom TEXT,
                    result TEXT,
                    time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )''')

    # Migrate existing history table
    try:
        c.execute("ALTER TABLE history ADD COLUMN result TEXT DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE history ADD COLUMN report_hash TEXT")
    except sqlite3.OperationalError:
        pass

    # Vitals table
    c.execute('''CREATE TABLE IF NOT EXISTS vitals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user TEXT,
                    bp TEXT,
                    sugar TEXT,
                    heart_rate TEXT,
                    oxygen TEXT,
                    time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )''')

    # Medications table
    c.execute('''CREATE TABLE IF NOT EXISTS medications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user TEXT,
                    name TEXT,
                    time TEXT,
                    taken INTEGER DEFAULT 0
                )''')

    # Migrate existing medications table
    try:
        c.execute("ALTER TABLE medications ADD COLUMN date TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    # Blood Donors table
    c.execute('''CREATE TABLE IF NOT EXISTS blood_donors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_email TEXT,
                    name TEXT,
                    blood_group TEXT,
                    age TEXT,
                    city TEXT,
                    phone TEXT,
                    time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )''')

    # Run migration to update old name-based entries to email-based entries
    try:
        c.execute("SELECT name, email FROM users")
        all_users = c.fetchall()
        for name, email in all_users:
            if name and email and name != email:
                c.execute("UPDATE history SET user=? WHERE user=?", (email, name))
                c.execute("UPDATE vitals SET user=? WHERE user=?", (email, name))
                c.execute("UPDATE medications SET user=? WHERE user=?", (email, name))
                c.execute("UPDATE blood_donors SET user_email=? WHERE user_email=?", (email, name))
    except Exception as e:
        print(f"Migration error: {e}")

    conn.commit()
    conn.close()

init_db()

def get_daily_tip():
    tips = [
        "Drink at least 8 glasses of water daily 💧",
        "Sleep for 7-8 hours 😴",
        "Exercise regularly 🏃‍♂️",
        "Eat more fruits and vegetables 🥗",
        "Avoid junk food 🍔",
        "Practice meditation 🧘",
        "Wash hands regularly 🧼",
        "Limit screen time 📱",
        "Stay hydrated in summer ☀️",
        "Maintain good posture 🪑"
    ]

    # change tip daily using date
    day = datetime.datetime.now().day
    return tips[day % len(tips)]



@app.route('/login/google')   # also fix route name
def google_login():
    nonce = secrets.token_urlsafe(16)   # ✅ generate nonce
    session['nonce'] = nonce            # ✅ store in session

    return google.authorize_redirect(
        redirect_uri=url_for('google_callback', _external=True),
        nonce=nonce,                    # ✅ pass nonce
        prompt='select_account'
    )

@app.route('/google_callback')
def google_callback():
    token = google.authorize_access_token()

    nonce = session.get('nonce')   # ✅ get nonce

    user_info = google.parse_id_token(token, nonce=nonce)   # ✅ FIX

    session['user'] = user_info['email']

    # Insert into users if they don't exist so profile page can load their email
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE email=?", (user_info['email'],))
    user = c.fetchone()
    if not user:
        name = user_info.get('name') or user_info.get('email').split('@')[0]
        c.execute("INSERT INTO users (name, email) VALUES (?, ?)", (name, user_info['email']))
        conn.commit()
        session['user_name'] = name
    else:
        session['user_name'] = user[1]  # user[1] is name
    conn.close()

    return redirect('/dashboard')

# ---------- HOME ----------
@app.route('/')
def home():
    return render_template('index.html')
# ---------- REGISTER ----------
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name')
        email = request.form.get('email')
        password = request.form.get('password')
        phone = request.form.get('phone', '')
        age = request.form.get('age', '')
        gender = request.form.get('gender', '')
        blood_group = request.form.get('blood_group', '')
        
        # Disclaimer check
        disclaimer = request.form.get('disclaimer')
        if not disclaimer:
            return "You must accept the medical disclaimer.", 400

        conn = sqlite3.connect('database.db')
        c = conn.cursor()
        c.execute("""INSERT INTO users (name, email, password, phone, age, gender, blood_group) 
                     VALUES (?, ?, ?, ?, ?, ?, ?)""",
                  (name, email, password, phone, age, gender, blood_group))
        conn.commit()
        conn.close()

        return redirect('/login')

    return render_template('register.html')

# ---------- LOGIN ----------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form['email']
        password = request.form['password']

        conn = sqlite3.connect('database.db')
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE email=? AND password=?", (email, password))
        user = c.fetchone()
        conn.close()

        if user:
            session['user'] = user[2]  # store email
            session['user_name'] = user[1]  # store name for display
            return redirect('/dashboard')
        else:
            return "Invalid Credentials"

    return render_template('login.html')



# ---------- DASHBOARD ----------
@app.route('/dashboard')
def dashboard():
    if 'user' in session:

        conn = sqlite3.connect('database.db')
        c = conn.cursor()

        c.execute("SELECT id, symptom, time FROM history WHERE user=? ORDER BY time DESC",
                  (session['user'],))
        history = c.fetchall()

        conn.close()

        tip = get_daily_tip()

        return render_template('dashboard.html', 
                               name=session.get('user_name', session['user']), 
                               history=history,
                               tip=tip)

    return redirect('/login')

import uuid

# ---------- PROFILE ----------
@app.route('/profile', methods=['GET', 'POST'])
def profile():
    if 'user' not in session:
        return redirect('/login')
        
    conn = sqlite3.connect('database.db')
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    # Make sure all columns exist if they didn't get added
    if request.method == 'POST':
        new_name = request.form.get('name', '').strip()
        phone = request.form.get('phone', '')
        age = request.form.get('age', '')
        gender = request.form.get('gender', '')
        blood_group = request.form.get('blood_group', '')
        allergies = request.form.get('allergies', '')
        chronic = request.form.get('chronic_diseases', '')
        
        try:
            c.execute("UPDATE users SET name=?, phone=?, age=?, gender=?, blood_group=?, allergies=?, chronic_diseases=? WHERE email=?",
                      (new_name, phone, age, gender, blood_group, allergies, chronic, session['user']))
            conn.commit()
            session['user_name'] = new_name
        except sqlite3.OperationalError:
            pass # fallback
            
    try:
        c.execute("SELECT * FROM users WHERE email=?", (session['user'],))
        user_info = dict(c.fetchone() or {})
    except Exception:
        user_info = {}
    
    # Insights
    c.execute("SELECT symptom, COUNT(*) as c FROM history WHERE user=? GROUP BY symptom ORDER BY c DESC LIMIT 1", (session['user'],))
    most_common = c.fetchone()
    
    c.execute("SELECT count(*) as t FROM history WHERE user=?", (session['user'],))
    total_searches = c.fetchone()
    
    conn.close()
    
    return render_template('profile.html', user_info=user_info, most_common=most_common, total_searches=total_searches)

# ---------- VITALS ----------
@app.route('/vitals', methods=['GET', 'POST'])
def vitals():
    if 'user' not in session:
        return redirect('/login')
        
    conn = sqlite3.connect('database.db')
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    if request.method == 'POST':
        bp = request.form.get('bp', '')
        sugar = request.form.get('sugar', '')
        heart = request.form.get('heart_rate', '')
        oxygen = request.form.get('oxygen', '')
        local_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        c.execute("INSERT INTO vitals (user, bp, sugar, heart_rate, oxygen, time) VALUES (?, ?, ?, ?, ?, ?)",
                  (session['user'], bp, sugar, heart, oxygen, local_time))
        conn.commit()
        
    c.execute("SELECT * FROM vitals WHERE user=? ORDER BY time DESC", (session['user'],))
    vitals_data = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return render_template('vitals.html', vitals=vitals_data)

# ---------- MEDICATIONS ----------
@app.route('/medications', methods=['GET', 'POST'])
def medications():
    if 'user' not in session:
        return redirect('/login')
        
    conn = sqlite3.connect('database.db')
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    if request.method == 'POST':
        if 'delete' in request.form:
            med_id = request.form.get('id')
            c.execute("DELETE FROM medications WHERE id=? AND user=?", (med_id, session['user']))
        elif 'taken' in request.form:
            med_id = request.form.get('id')
            c.execute("UPDATE medications SET taken=1 WHERE id=? AND user=?", (med_id, session['user']))
        else:
            name = request.form.get('name', '')
            time = request.form.get('time', '')
            dates_str = request.form.get('dates', '')
            
            if dates_str:
                dates = [d.strip() for d in dates_str.split(',')]
                for d in dates:
                    c.execute("INSERT INTO medications (user, name, time, date) VALUES (?, ?, ?, ?)",
                              (session['user'], name, time, d))
            else:
                c.execute("INSERT INTO medications (user, name, time, date) VALUES (?, ?, ?, ?)",
                          (session['user'], name, time, ''))
        conn.commit()
        
    c.execute("SELECT * FROM medications WHERE user=? ORDER BY date ASC, time ASC", (session['user'],))
    meds_data = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return render_template('medications.html', medications=meds_data)

# ---------- BLOOD DIRECTORY ----------
@app.route('/blood', methods=['GET', 'POST'])
def blood():
    if 'user' not in session:
        return redirect('/login')
        
    conn = sqlite3.connect('database.db')
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    if request.method == 'POST':
        name = request.form.get('name', '')
        bg = request.form.get('blood_group', '')
        age = request.form.get('age', '')
        city = request.form.get('city', '')
        phone = request.form.get('phone', '')
        
        c.execute("INSERT INTO blood_donors (user_email, name, blood_group, age, city, phone) VALUES (?, ?, ?, ?, ?, ?)",
                  (session['user'], name, bg, age, city, phone))
        conn.commit()
        
    c.execute("SELECT * FROM blood_donors ORDER BY time DESC")
    donors = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return render_template('blood.html', donors=donors)

# ---------- DIET SUGGESTIONS ----------
@app.route('/diet')
def diet():
    if 'user' not in session:
        return redirect('/login')
    
    food_items = [
        {
            "name": "Ginger",
            "uses": "Aids digestion, reduces nausea, helps fight cold/flu, has anti-inflammatory properties.",
            "avoid": "Avoid if you have bleeding disorders or are taking blood-thinning medications. Do not consume in large amounts before surgery."
        },
        {
            "name": "Garlic",
            "uses": "Boosts immune system, helps lower blood pressure, has antibacterial effects.",
            "avoid": "Avoid before surgery (increases bleeding risk) or if you have severe acid reflux/ulcers."
        },
        {
            "name": "Turmeric",
            "uses": "Powerful anti-inflammatory, antioxidant, helps with joint pain and skin health.",
            "avoid": "Limit use if you have kidney stones or gallbladder disease. Avoid excessive amounts during pregnancy."
        },
        {
            "name": "Papaya",
            "uses": "Improves digestion, rich in Vitamin C, promotes wound healing.",
            "avoid": "Avoid raw/unripe papaya during pregnancy as it can trigger contractions."
        },
        {
            "name": "Lemon",
            "uses": "Hydrating, rich in Vitamin C, aids digestion and skin health.",
            "avoid": "Avoid excessive use if you have canker sores, acid reflux (GERD), or sensitive tooth enamel."
        },
        {
            "name": "Honey",
            "uses": "Natural cough suppressant, antibacterial, good for wound healing.",
            "avoid": "Strictly avoid giving to infants under 1 year old due to risk of botulism."
        },
        {
            "name": "Green Tea",
            "uses": "Rich in antioxidants, boosts metabolism, improves brain function.",
            "avoid": "Avoid late at night (caffeine), or if you have severe anemia (can reduce iron absorption)."
        },
        {
            "name": "Milk/Dairy",
            "uses": "Good source of calcium and Vitamin D for bone health.",
            "avoid": "Avoid if strictly lactose intolerant. Some people avoid dairy during severe colds as it may thicken mucus."
        },
        {
            "name": "Apple",
            "uses": "Rich in fiber and antioxidants, promotes heart health and excellent for digestion.",
            "avoid": "Avoid eating on a completely empty stomach if you have severe acid reflux or Irritable Bowel Syndrome (IBS) triggered by high fructose."
        },
        {
            "name": "Spinach",
            "uses": "High in iron, folate, and calcium; excellent for eye health and lowering blood pressure.",
            "avoid": "Avoid in large amounts if you have a history of calcium-oxalate kidney stones or are on strict blood-thinning medication (due to High Vitamin K)."
        },
        {
            "name": "Almonds",
            "uses": "Excellent source of healthy fats, protein, and Vitamin E; helps improve cholesterol levels.",
            "avoid": "Avoid if you have a tree nut allergy. Consume in moderation if you are on a strict low-calorie diet."
        },
        {
            "name": "Oats",
            "uses": "Helps lower cholesterol, stabilizes blood sugar levels, and is very high in dietary fiber.",
            "avoid": "Avoid if you have Celiac disease and the oats are not certified gluten-free, as cross-contamination is common."
        },
        {
            "name": "Cinnamon",
            "uses": "Helps regulate blood sugar, has strong anti-inflammatory and antimicrobial properties.",
            "avoid": "Avoid large doses of Cassia cinnamon if you have liver issues, as it contains coumarin which can be toxic in high amounts."
        },
        {
            "name": "Yogurt (Curd)",
            "uses": "Great source of probiotics, aids in gut health and digestion, and boosts immunity.",
            "avoid": "Avoid if you have severe dairy/casein allergies. Some traditional practices recommend avoiding it during severe respiratory infections or at night."
        },
        {
            "name": "Beetroot",
            "uses": "Improves blood flow, lowers blood pressure, and boosts stamina / exercise performance.",
            "avoid": "Avoid daily high consumption if you are prone to oxalate-based kidney stones."
        },
        {
            "name": "Mint",
            "uses": "Relieves indigestion, naturally breath-freshening, and has a soothing effect on the stomach.",
            "avoid": "Avoid if you suffer from severe GERD (Gastroesophageal Reflux Disease) as it can relax the esophageal sphincter and worsen acid reflux."
        }
    ]
    return render_template('diet.html', food_items=food_items)

# ---------- BMI CALCULATOR ----------
@app.route('/bmi')
def bmi():
    if 'user' not in session:
        return redirect('/login')
    return render_template('bmi.html')

@app.route('/delete_blood/<int:id>', methods=['POST'])
def delete_blood(id):
    if 'user' not in session:
        return redirect('/login')
        
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("DELETE FROM blood_donors WHERE id=? AND user_email=?", (id, session['user']))
    conn.commit()
    conn.close()
    
    return redirect('/blood')

# ---------- SHARED REPORT ----------
@app.route('/share_report/<int:id>', methods=['POST'])
def share_report(id):
    if 'user' not in session:
        return {"status": "error", "message": "unauthorized"}, 401
    
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    
    report_hash = str(uuid.uuid4())
    c.execute("UPDATE history SET report_hash=? WHERE id=? AND user=?", (report_hash, id, session['user']))
    conn.commit()
    conn.close()
    return {"status": "success", "hash": report_hash}

@app.route('/shared/<report_hash>')
def shared_view(report_hash):
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("SELECT symptom, result FROM history WHERE report_hash=?", (report_hash,))
    row = c.fetchone()
    conn.close()
    
    if not row:
        return "Report not found or expired", 404
        
    symptom, result_json = row
    result = json.loads(result_json)
    
    return render_template('result.html', result=result, symptom=symptom, shared=True)

# ---------- ANALYZE ----------
@app.route('/analyze', methods=['POST'])
def analyze():
    if 'user' not in session:
        return redirect('/login')

    symptom = request.form['symptom']

    # Get result (fake AI)
    result = get_health_advice(symptom)

    # Save to history
    local_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("INSERT INTO history (user, symptom, result, time) VALUES (?, ?, ?, ?)",
              (session['user'], symptom, json.dumps(result), local_time))
    conn.commit()
    history_id = c.lastrowid
    conn.close()

    # Hospital data
    hospitals = [
        {"name": "Apollo Hospital Hyderabad", "lat": 17.412, "lon": 78.407},
        {"name": "Yashoda Hospital Hyderabad", "lat": 17.447, "lon": 78.391},
        {"name": "Care Hospital Hyderabad", "lat": 17.435, "lon": 78.389}
    ]

    return render_template('result.html', result=result, hospitals=hospitals, symptom=symptom, history_id=history_id)

# ---------- DELETE HISTORY ----------
@app.route('/delete_history/<int:id>')
def delete_history(id):
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("DELETE FROM history WHERE id=?", (id,))
    conn.commit()
    conn.close()

    return redirect('/dashboard')

# ---------- VIEW HISTORY RESULT ----------
@app.route('/history/<int:id>')
def view_history(id):
    if 'user' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("SELECT symptom, result FROM history WHERE id=? AND user=?", (id, session['user']))
    row = c.fetchone()
    conn.close()
    
    if not row:
        return redirect('/dashboard')
    
    symptom, result_json = row
    result = json.loads(result_json)
    
    # Hospital data
    hospitals = [
        {"name": "Apollo Hospital Hyderabad", "lat": 17.412, "lon": 78.407},
        {"name": "Yashoda Hospital Hyderabad", "lat": 17.447, "lon": 78.391},
        {"name": "Care Hospital Hyderabad", "lat": 17.435, "lon": 78.389}
    ]
    
    return render_template('result.html', result=result, hospitals=hospitals, symptom=symptom, history_id=id)

def generate_pdf(result, symptom):
    import re
    safe_name = re.sub(r'[^a-zA-Z0-9_]', '', symptom.replace(" ", "_"))
    file_path = f"health_report_{safe_name}.pdf"
    c = canvas.Canvas(file_path, pagesize=A4)
    
    # Helper function to wrap text
    def draw_wrapped_text(canvas_obj, text, x, y, max_width=500, font_size=10):
        lines = []
        words = text.split()
        current_line = ""
        
        for word in words:
            test_line = f"{current_line} {word}".strip()
            if len(test_line) * (font_size * 0.5) > max_width:
                if current_line:
                    lines.append(current_line)
                current_line = word
            else:
                current_line = test_line
        if current_line:
            lines.append(current_line)
        
        for line in lines:
            canvas_obj.drawString(x, y, line)
            y -= font_size + 2
        return y
    
    # Helper function to add new page
    def new_page(canvas_obj):
        canvas_obj.showPage()
        return A4[1] - 50

    width, height = A4
    y = height - 50

    # Title
    c.setFont("Helvetica-Bold", 18)
    c.drawString(50, y, "Health Analysis Report")
    y -= 30

    # Symptom
    c.setFont("Helvetica-Bold", 12)
    c.drawString(50, y, f"Symptom: {symptom}")
    y -= 20

    # Severity
    c.setFont("Helvetica", 11)
    c.drawString(50, y, f"Severity: {result.get('severity', 'N/A')}")
    y -= 25

    # Causes
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Causes:")
    y -= 15
    c.setFont("Helvetica", 10)
    for cause in result.get('causes', []):
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"• {cause}", 70, y, max_width=450)
        y -= 5

    y -= 10

    # Symptoms
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Symptoms:")
    y -= 15
    c.setFont("Helvetica", 10)
    for symptom_item in result.get('symptoms', []):
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"• {symptom_item}", 70, y, max_width=450)
        y -= 5

    y -= 10

    # Medicines
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Medicines:")
    y -= 15
    c.setFont("Helvetica", 10)
    for med in result.get('medicines', []):
        if y < 60:
            y = new_page(c)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(70, y, f"• {med.get('name', 'N/A')}")
        y -= 12
        c.setFont("Helvetica", 9)
        y = draw_wrapped_text(c, f"Uses: {med.get('uses', 'N/A')}", 85, y, max_width=420)
        y -= 3
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"Dosage: {med.get('dosage', 'N/A')}", 85, y, max_width=420)
        y -= 8

    y -= 10

    # Ayurvedic
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Ayurvedic Remedies:")
    y -= 15
    c.setFont("Helvetica", 10)
    for remedy in result.get('ayurvedic', []):
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"• {remedy}", 70, y, max_width=450)
        y -= 5

    y -= 10

    # Diet
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Diet Recommendations:")
    y -= 15
    c.setFont("Helvetica", 10)
    for diet in result.get('diet', []):
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"• {diet}", 70, y, max_width=450)
        y -= 5

    y -= 10

    # Precautions
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Precautions:")
    y -= 15
    c.setFont("Helvetica", 10)
    for precaution in result.get('precautions', []):
        if y < 60:
            y = new_page(c)
        y = draw_wrapped_text(c, f"• {precaution}", 70, y, max_width=450)
        y -= 5

    y -= 10

    # Doctor Suggestion
    if y < 80:
        y = new_page(c)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, y, "Doctor Suggestion:")
    y -= 15
    c.setFont("Helvetica", 10)
    doctor_text = result.get('doctor', 'Consult a healthcare professional.')
    y = draw_wrapped_text(c, doctor_text, 70, y, max_width=450)

    c.save()
    return file_path

# ---------- DOWNLOAD PDF ----------
@app.route('/download_pdf/<int:id>')
def download_pdf(id):
    if 'user' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('database.db')
    c_db = conn.cursor()
    c_db.execute("SELECT symptom, result FROM history WHERE id=? AND user=?", (id, session['user']))
    row = c_db.fetchone()
    conn.close()
    
    if not row:
        return redirect('/dashboard')
    
    symptom, result_json = row
    result = json.loads(result_json)
    
    pdf_file = generate_pdf(result, symptom)
    
    import re
    safe_filename = re.sub(r'[^a-zA-Z0-9_]', '', symptom.replace(" ", "_"))
    return send_file(pdf_file, as_attachment=True, download_name=f'{safe_filename}_report.pdf')

# ---------- LOGOUT ----------
@app.route('/logout')
def logout():
    session.pop('user', None)
    session.pop('user_name', None)
    return redirect('/login')

# ---------- RUN ----------
if __name__ == '__main__':
    app.run(debug=True)