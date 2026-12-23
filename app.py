import os
import subprocess
import sqlite3
import time
import socket
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_from_directory, abort
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# --- Конфигурация (USB-режим) ---
PRINTER = 'HP_USB'
SCANNER = 'escl:http://localhost:60000'
BASE_DIR = '/home/pi/user_data'
DB_PATH = '/home/pi/scan-server/prints.db'
ALLOWED_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg'}

app = Flask(__name__)
app.secret_key = os.environ.get("HOME_PRINT_SECRET_KEY") or os.urandom(32)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Пожалуйста, войдите в систему.'

class User(UserMixin):
    def __init__(self, user_id, username):
        self.id = user_id
        self.username = username

@login_manager.user_loader
def load_user(user_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT id, username FROM users WHERE id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return User(row[0], row[1])
    return None

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    os.makedirs(BASE_DIR, exist_ok=True)
    conn = get_db()
    conn.execute('''CREATE TABLE IF NOT EXISTS users 
                    (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password TEXT)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS prints 
                    (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, filename TEXT, copies TEXT, sides TEXT, ts TEXT)''')
    conn.commit()
    conn.close()

def get_user_dir():
    if not current_user.is_authenticated:
        return None
    user_dir = os.path.join(BASE_DIR, str(current_user.id))
    os.makedirs(user_dir, exist_ok=True)
    return user_dir

def cleanup_old_files():
    threshold = time.time() - (7 * 24 * 3600)
    for root, dirs, files in os.walk(BASE_DIR):
        for file in files:
            filepath = os.path.join(root, file)
            if os.path.getmtime(filepath) < threshold:
                try:
                    os.remove(filepath)
                except OSError:
                    pass

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/')
@login_required
def index():
    cleanup_old_files()
    user_dir = get_user_dir()
    files = []
    if user_dir:
        files = [f for f in os.listdir(user_dir) if os.path.isfile(os.path.join(user_dir, f))]
        files.sort(key=lambda x: os.path.getmtime(os.path.join(user_dir, x)), reverse=True)
    
    conn = get_db()
    history = conn.execute(
        "SELECT filename, copies, sides, ts FROM prints WHERE username = ? ORDER BY id DESC LIMIT 20", 
        (current_user.username,)
    ).fetchall()
    conn.close()
    
    return render_template('index.html', files=files, history=history)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()
        if user and check_password_hash(user['password'], password):
            login_user(User(user['id'], user['username']))
            return redirect(url_for('index'))
        flash('Неверный логин или пароль')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        if not username or not password:
            flash('Заполните все поля')
            return redirect(url_for('register'))
        
        hashed_pw = generate_password_hash(password)
        conn = get_db()
        try:
            cursor = conn.cursor()
            cursor.execute("INSERT INTO users (username, password) VALUES (?, ?)", (username, hashed_pw))
            conn.commit()
            conn.close()
            flash('Регистрация успешна! Теперь войдите.')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            conn.close()
            flash('Пользователь с таким именем уже существует')
    return render_template('register.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/scan', methods=['POST'])
@login_required
def scan():
    user_dir = get_user_dir()
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'scan_{current_user.username}_{ts}.png'
    filepath = os.path.join(user_dir, filename)
    
    try:
        result = subprocess.run(
            ['scanimage', '-d', SCANNER, '--mode=Color', '--source=Flatbed', '--resolution=150', '--format=png'],
            capture_output=True, timeout=120
        )
        
        if result.returncode != 0:
            error_msg = result.stderr.decode('utf-8', errors='ignore')[:200]
            flash(f'Ошибка сканера: {error_msg}')
        elif len(result.stdout) < 1000:
            flash('Сканер вернул пустой файл. Проверьте, лежит ли документ на стекле и закрыта ли крышка.')
        else:
            with open(filepath, 'wb') as f:
                f.write(result.stdout)
            flash(f'Сканирование завершено! Файл: {filename}')
    except subprocess.TimeoutExpired:
        flash('Тайм-аут сканера. Попробуйте снова.')
    except Exception as e:
        flash(f'Ошибка: {str(e)}')
        
    return redirect(url_for('index'))

@app.route('/print', methods=['POST'])
@login_required
def print_file():
    user_dir = get_user_dir()
    f = request.files.get('file')
    
    if f and f.filename and allowed_file(f.filename):
        filename = secure_filename(f.filename)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        safe_filename = f"{ts}_{filename}"
        filepath = os.path.join(user_dir, safe_filename)
        f.save(filepath)
        
        copies = request.form.get('copies', '1')
        sides = 'two-sided-long-edge' if request.form.get('duplex') else 'one-sided'
        
        try:
            r = subprocess.run(
                ['lp', '-d', PRINTER, '-n', copies, '-o', f'sides={sides}', filepath],
                capture_output=True, text=True, timeout=60
            )
            
            if r.returncode == 0:
                conn = get_db()
                conn.execute(
                    "INSERT INTO prints (username, filename, copies, sides, ts) VALUES (?, ?, ?, ?, ?)",
                    (current_user.username, filename, copies, 'двусторонняя' if sides != 'one-sided' else 'односторонняя', datetime.now().strftime('%d.%m.%Y %H:%M'))
                )
                conn.commit()
                conn.close()
                flash(f'Файл "{filename}" отправлен на принтер {PRINTER}!')
            else:
                flash(f'Ошибка печати: {r.stderr}')
        except Exception as e:
            flash(f'Ошибка при отправке на печать: {str(e)}')
    else:
        flash('Файл не выбран или формат не поддерживается (только PDF, PNG, JPG).')
        
    return redirect(url_for('index'))

@app.route('/download/<filename>')
@login_required
def download(filename):
    safe_name = secure_filename(filename)
    user_dir = get_user_dir()
    filepath = os.path.join(user_dir, safe_name)
    
    if not os.path.abspath(filepath).startswith(os.path.abspath(user_dir)):
        abort(403)
        
    if os.path.exists(filepath):
        return send_from_directory(user_dir, safe_name, as_attachment=True)
    else:
        flash('Файл не найден или был удалён (старые файлы удаляются через 7 дней).')
        return redirect(url_for('index'))

@app.route('/poster')
def poster():
    qr_path = os.path.join(app.static_folder, 'qr.png')
    if not os.path.exists(qr_path):
        try:
            import qrcode
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                s.close()
            except Exception:
                ip = '192.168.1.117'
            
            url = f"https://{ip}/"
            qr = qrcode.QRCode(box_size=10, border=4)
            qr.add_data(url)
            qr.make(fit=True)
            qr.make_image(fill_color='black', back_color='white').save(qr_path)
        except Exception:
            pass
            
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        display_ip = s.getsockname()[0]
        s.close()
    except Exception:
        display_ip = '192.168.1.117'
        
    return render_template('poster.html', url=f"https://{display_ip}/")

if __name__ == '__main__':
    init_db()
    cert_path = os.path.join(os.path.dirname(__file__), 'certs', 'cert.pem')
    key_path = os.path.join(os.path.dirname(__file__), 'certs', 'key.pem')
    app.run(host='0.0.0.0', port=443, debug=False, ssl_context=(cert_path, key_path))
