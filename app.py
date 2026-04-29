from flask import Flask, render_template, request, redirect, session, flash, jsonify, url_for
import os
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import secrets
from datetime import datetime, timedelta
import difflib

from database import init_db, query_db, insert_db, get_db_connection
from email_service import send_email

app = Flask(__name__)
app.secret_key = 'ai-complaint-manager-secret-key-2026'
app.config['UPLOAD_FOLDER'] = 'static/uploads'
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Initialize Database
init_db()

# AI Category Detection (simple)
def detect_category(text):
    text = text.lower()
    if "water" in text: return "Water Issue"
    elif "road" in text or "pothole" in text: return "Road Issue"
    elif "garbage" in text: return "Garbage Issue"
    elif "electric" in text: return "Electricity Issue"
    else: return "General"

# Priority Detection
def detect_priority(category, description=""):
    desc_lower = description.lower()
    if any(keyword in desc_lower for keyword in ["urgent", "emergency", "fire", "accident", "critical", "severe"]):
        return "Emergency"
    if category == "Electricity Issue": return "High"
    elif category == "Water Issue": return "Medium"
    else: return "Low"

def is_duplicate(title, description, threshold=0.8):
    # Fetch recent active/resolved complaints (last 50)
    recent_complaints = query_db('SELECT title, description FROM complaints ORDER BY created_at DESC LIMIT 50')
    if not recent_complaints:
        return False
        
    for c in recent_complaints:
        title_sim = difflib.SequenceMatcher(None, title.lower(), c['title'].lower()).ratio()
        desc_sim = difflib.SequenceMatcher(None, description.lower(), c['description'].lower()).ratio()
        
        # Consider duplicate if description is very similar or title and description are both very similar
        if desc_sim > threshold or (title_sim > threshold and desc_sim > 0.6):
            return True
            
    return False

# --- Auth Routes ---

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        role = request.form.get('role', 'user')

        user = query_db('SELECT * FROM users WHERE username = ?', (username,), one=True)
        if user and check_password_hash(user['password'], password):
            if user['role'] != role:
                flash('Incorrect role selected for this account.', 'error')
                return redirect('/login')
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user['role']
            flash('Logged in successfully!', 'success')
            return redirect('/')
        else:
            flash('Invalid username or password.', 'error')
            return redirect('/login')

    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        email = request.form['email']
        password = request.form['password']
        role = request.form.get('role', 'user')

        existing = query_db('SELECT * FROM users WHERE username = ? OR email = ?', (username, email), one=True)
        if existing:
            flash('Username or Email already exists.', 'error')
            return redirect('/register')

        hashed_pw = generate_password_hash(password)
        insert_db('INSERT INTO users (username, email, password, role) VALUES (?, ?, ?, ?)',
                  (username, email, hashed_pw, role))
        
        send_email(email, "Welcome to AI Complaint Manager", f"Hello {username},<br><br>Thank you for registering at AI Complaint Manager!")
        
        flash('Account created! Please login.', 'success')
        return redirect('/login')

    return render_template('register.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out successfully.', 'success')
    return redirect('/login')

@app.route('/forgot_password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form['email']
        user = query_db('SELECT * FROM users WHERE email = ?', (email,), one=True)
        if user:
            token = secrets.token_urlsafe(32)
            expires = datetime.now() + timedelta(minutes=15)
            # Remove any existing tokens for this user
            conn = get_db_connection()
            conn.execute('DELETE FROM password_reset WHERE user_id = ?', (user['id'],))
            conn.execute('INSERT INTO password_reset (user_id, token, expires_at) VALUES (?, ?, ?)',
                         (user['id'], token, expires.strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit()
            conn.close()

            reset_link = url_for('reset_password', token=token, _external=True)
            send_email(user['email'], "Password Reset Request", 
                       f"Click <a href='{reset_link}'>here</a> to reset your password. Valid for 15 minutes.")
            flash('A password reset link has been sent to your email.', 'success')
        else:
            flash('If the email is registered, a reset link will be sent.', 'success') # Anti-enumeration
        return redirect('/login')
    return render_template('forgot_password.html')

@app.route('/reset_password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    token_record = query_db('SELECT * FROM password_reset WHERE token = ?', (token,), one=True)
    if not token_record:
        flash('Invalid or expired token.', 'error')
        return redirect('/forgot_password')
    
    expires_at = datetime.strptime(token_record['expires_at'], '%Y-%m-%d %H:%M:%S')
    if datetime.now() > expires_at:
        flash('Token has expired. Please request a new one.', 'error')
        return redirect('/forgot_password')

    if request.method == 'POST':
        new_password = request.form['password']
        hashed_pw = generate_password_hash(new_password)
        
        conn = get_db_connection()
        conn.execute('UPDATE users SET password = ? WHERE id = ?', (hashed_pw, token_record['user_id']))
        conn.execute('DELETE FROM password_reset WHERE user_id = ?', (token_record['user_id'],))
        conn.commit()
        conn.close()
        
        flash('Password successfully reset. Please log in.', 'success')
        return redirect('/login')

    return render_template('reset_password.html', token=token)

# --- Main Routes ---

@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect('/login')
    
    # Fetch all complaints, calculate votes, and order by votes descending
    complaints = query_db('''
        SELECT c.*, u.username as author_name, 
        (SELECT COUNT(*) FROM votes WHERE complaint_id = c.id) as vote_count,
        (SELECT image_path FROM complaint_images WHERE complaint_id = c.id AND image_type = 'before' LIMIT 1) as before_image,
        (SELECT image_path FROM complaint_images WHERE complaint_id = c.id AND image_type = 'after' LIMIT 1) as after_image
        FROM complaints c
        JOIN users u ON c.user_id = u.id
        ORDER BY vote_count DESC, c.created_at DESC
    ''')
    
    # We also need to see if the current user upvoted a complaint to highlight the button
    user_votes = query_db('SELECT complaint_id FROM votes WHERE user_id = ?', (session['user_id'],))
    voted_set = set(row['complaint_id'] for row in user_votes) if user_votes else set()

    # Load comments for each complaint
    complaints_list = []
    if complaints:
        for c in complaints:
            cdict = dict(c)
            comments = query_db('''
                SELECT cm.*, u.username 
                FROM comments cm 
                JOIN users u ON cm.user_id = u.id 
                WHERE cm.complaint_id = ? 
                ORDER BY cm.created_at ASC
            ''', (c['id'],))
            cdict['comments'] = [dict(cm) for cm in comments] if comments else []
            complaints_list.append(cdict)

    return render_template('index.html', complaints=complaints_list, voted_set=voted_set)

@app.route('/submit', methods=['POST'])
def submit():
    if 'user_id' not in session:
        return redirect('/login')

    title = request.form['title']
    description = request.form['description']
    image = request.files.get('image')
    image_path = ""

    if image and image.filename:
        filename = secure_filename(image.filename)
        image_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        image.save(image_path)

    # Check for duplicates before inserting
    if is_duplicate(title, description):
        flash('This complaint seems to be a duplicate of an already submitted issue.', 'error')
        return redirect('/')

    category = detect_category(description)
    user_priority = request.form.get('priority', 'Auto')
    
    if user_priority == 'Auto':
        priority = detect_priority(category, description)
    else:
        priority = user_priority

    complaint_id = insert_db('''
        INSERT INTO complaints (title, description, category, priority, user_id, image) 
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (title, description, category, priority, session['user_id'], image_path))
    
    if image_path:
        # Also store it as a before_image? Wait, user upload is general image
        pass

    return redirect('/')

@app.route('/resolve/<int:id>', methods=['GET'])
def resolve(id):
    if 'user_id' not in session or session.get('role') != 'admin':
        flash('Only administrators can resolve complaints.', 'error')
        return redirect('/')
    
    conn = get_db_connection()
    conn.execute('UPDATE complaints SET status = ? WHERE id = ?', ('Resolved', id))
    conn.commit()
    conn.close()
    
    complaint = query_db('SELECT * FROM complaints WHERE id = ?', (id,), one=True)
    if complaint:
        user = query_db('SELECT email FROM users WHERE id = ?', (complaint['user_id'],), one=True)
        if user:
            send_email(user['email'], f"Issue Resolved: {complaint['title']}", 
                       "Your complaint has been marked as resolved by an administrator.")
                       
    flash('Complaint resolved.', 'success')
    return redirect('/')

@app.route('/delete_complaint/<int:id>', methods=['POST'])
def delete_complaint(id):
    if 'user_id' not in session:
        return redirect('/login')
        
    complaint = query_db('SELECT * FROM complaints WHERE id = ?', (id,), one=True)
    if not complaint:
        flash('Complaint not found.', 'error')
        return redirect('/')
        
    # Allow deletion if user owns the complaint OR is admin
    if complaint['user_id'] != session['user_id'] and session.get('role') != 'admin':
        flash('You are not authorized to delete this complaint.', 'error')
        return redirect('/')
        
    conn = get_db_connection()
    # Explicitly delete related records first to avoid FK constraint issues
    conn.execute('DELETE FROM votes WHERE complaint_id = ?', (id,))
    conn.execute('DELETE FROM comments WHERE complaint_id = ?', (id,))
    conn.execute('DELETE FROM complaint_images WHERE complaint_id = ?', (id,))
    conn.execute('DELETE FROM complaints WHERE id = ?', (id,))
    conn.commit()
    conn.close()
    
    flash('Complaint deleted successfully.', 'success')
    return redirect('/')

@app.route('/upvote/<int:id>', methods=['POST'])
def upvote(id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
        
    user_id = session['user_id']
    existing = query_db('SELECT * FROM votes WHERE complaint_id = ? AND user_id = ?', (id, user_id), one=True)
    
    if existing:
        return jsonify({'error': 'Already voted'}), 400
        
    insert_db('INSERT INTO votes (complaint_id, user_id) VALUES (?, ?)', (id, user_id))
    return jsonify({'success': True})

@app.route('/comment/<int:id>', methods=['POST'])
def comment(id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
        
    text = request.form.get('comment_text')
    if not text:
        return redirect(url_for('index'))
        
    insert_db('INSERT INTO comments (complaint_id, user_id, comment_text) VALUES (?, ?, ?)',
              (id, session['user_id'], text))
              
    complaint = query_db('SELECT * FROM complaints WHERE id = ?', (id,), one=True)
    if complaint:
        c_user = query_db('SELECT email FROM users WHERE id = ?', (complaint['user_id'],), one=True)
        if c_user and session['role'] == 'admin':
            send_email(c_user['email'], f"New Admin Reply on: {complaint['title']}", 
                       f"An admin replied: {text}")

    return redirect(url_for('index'))

@app.route('/delete_comment/<int:id>', methods=['GET'])
def delete_comment(id):
    if session.get('role') != 'admin':
        flash('Unauthorized', 'error')
        return redirect('/')
        
    conn = get_db_connection()
    conn.execute('DELETE FROM comments WHERE id = ?', (id,))
    conn.commit()
    conn.close()
    flash('Comment deleted.', 'success')
    return redirect('/')

@app.route('/upload_admin_image/<int:id>', methods=['POST'])
def upload_admin_image(id):
    if session.get('role') != 'admin':
        flash('Unauthorized', 'error')
        return redirect('/')
        
    img_type = request.form.get('image_type') # 'before' or 'after'
    image = request.files.get('image')
    
    if image and image.filename and img_type in ['before', 'after']:
        filename = secure_filename(image.filename)
        path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        image.save(path)
        
        insert_db('INSERT INTO complaint_images (complaint_id, image_type, image_path) VALUES (?, ?, ?)',
                  (id, img_type, path))
        flash(f'{img_type.capitalize()} image uploaded successfully.', 'success')
        
    next_url = request.form.get('next', '/dashboard')
    return redirect(next_url)

@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session or session.get('role') != 'admin':
        flash('Only administrators can access the dashboard.', 'error')
        return redirect('/')

    complaints = query_db('SELECT c.*, u.username as submitted_by FROM complaints c JOIN users u ON c.user_id = u.id')
    total = len(complaints) if complaints else 0
    pending = sum(1 for c in complaints if c['status'] == 'Pending') if complaints else 0
    resolved = sum(1 for c in complaints if c['status'] == 'Resolved') if complaints else 0
    high_priority = sum(1 for c in complaints if c['priority'] == 'High') if complaints else 0

    categories = {}
    if complaints:
        for c in complaints:
            cat = c['category']
            categories[cat] = categories.get(cat, 0) + 1

    return render_template('dashboard.html',
                           complaints=complaints,
                           total=total,
                           pending=pending,
                           resolved=resolved,
                           high_priority=high_priority,
                           categories=categories)

# --- Chatbot API ---
import re

def chatbot_response(message, user_id=None, role='user'):
    msg = message.lower().strip()
    
    # Smalltalk
    if re.search(r'\b(hello|hi|hey|greetings)\b', msg):
        return "👋 Hello! I'm your Smart AI Complaint Assistant. How can I help you today?"
        
    # Database Intents
    if "my complaint" in msg or "status" in msg and user_id:
        complaints = query_db('SELECT status FROM complaints WHERE user_id = ?', (user_id,))
        if not complaints:
            return "📁 You haven't submitted any complaints yet. Type **file** to learn how!"
        pending = sum(1 for c in complaints if c['status'] == 'Pending')
        resolved = sum(1 for c in complaints if c['status'] == 'Resolved')
        return f"📊 You have **{len(complaints)} total complaints**.<br>⏳ Pending: {pending}<br>✅ Resolved: {resolved}"

    if ("admin" in msg or "stats" in msg or "dashboard" in msg) and role == 'admin':
        complaints = query_db('SELECT status FROM complaints')
        total = len(complaints) if complaints else 0
        resolved = sum(1 for c in complaints if c['status'] == 'Resolved') if complaints else 0
        return f"📈 **System Stats:**<br>Total Cases: {total}<br>Resolved: {resolved}<br>Pending: {total - resolved}"

    # Troubleshooting / Help Intents
    if "how" in msg and "submit" in msg or "file" in msg:
        return "📝 **To file a complaint:**<br>1. Go to the Home page.<br>2. Fill in the 'Title' and 'Description'.<br>3. Pick a Priority or leave it on 'Auto'.<br>4. Click Submit!"
    
    if "priority" in msg or "emergency" in msg:
        return "🚨 **Priorities Explained:**<br>- **Emergency**: Critical danger or damage.<br>- **High**: Severe issues needing fast attention.<br>- **Medium**: Disruptive but not immediately dangerous.<br>- **Low**: Minor inconveniences."
        
    if "delete" in msg or "remove" in msg:
        return "🗑️ **To delete a complaint**, look for the red 'Delete' button below your authored issue. Note: Admins can't be deleted!"
        
    if "vote" in msg or "upvote" in msg:
        return "⇧ You can click the **Votes button** on any complaint to upvote it! Higher voted complaints get more attention."
        
    if "resolve" in msg:
        if role == 'admin':
            return "✔ As an admin, click the **Resolve** button on any pending complaint."
        else:
            return "🔒 Only administrators can resolve complaints. If your issue is fixed, please comment on it to let us know!"

    if "help" in msg:
        return "🤖 **Help Menu:**<br>Try asking:<br>- 'What is the status of my complaints?'<br>- 'How do I file an issue?'<br>- 'Explain priorities'<br>- 'How do I vote?'"
        
    return "🤔 I'm not sure about that. Try asking for **help**, or ask about the **status** of your complaints!"

@app.route('/chat', methods=['POST'])
def chat():
    if 'user_id' not in session:
        return jsonify({'reply': 'Please log in first.'}), 401
    data = request.get_json()
    message = data.get('message', '').strip()
    if not message:
        return jsonify({'reply': 'Please type a message!'})
        
    reply = chatbot_response(message, user_id=session.get('user_id'), role=session.get('role', 'user'))
    return jsonify({'reply': reply})

if __name__ == '__main__':
    app.run(debug=True)