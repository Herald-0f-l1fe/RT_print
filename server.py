from http.client import HTTPException

import direct_print

import ssl
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime
from flask import Flask, abort, flash, redirect, render_template, request, send_from_directory, url_for, jsonify
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# Хитрость: склеиваем строки, чтобы Telegram не съел двойные подчеркивания
FILE_VAR = "__" + "file" + "__"
BASE = os.path.dirname(os.path.abspath(globals()[FILE_VAR]))

DB_PATH = os.path.join(BASE, 'db.sqlite3')
SCANS_DIR = os.path.join(BASE, 'scans')
UPLOAD_DIR = os.path.join(BASE, 'uploads')
CERT_DIR = os.path.join(BASE, 'certs')

os.makedirs(SCANS_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Используем просто строку "server", чтобы не писать __name__
app = Flask("server", template_folder=os.path.join(BASE, 'templates'))
app.secret_key = os.environ.get("HOME_PRINT_SECRET_KEY") or os.urandom(32)
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024 * 1024

ALLOWED_PRINT_EXT = {'pdf', 'jpg', 'jpeg', 'png', 'txt', 'doc', 'docx'}

PRINT_PRINTER = 'HP_M4103dw' 
MAX_PRINT_BYTES = 15 * 1024 * 1024
MAX_PDF_BYTES = 60 * 1024 * 1024

login_manager = LoginManager(app)
login_manager.login_view = 'login'



def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS print_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            filename TEXT NOT NULL,
            copies INTEGER DEFAULT 1,
            sides TEXT DEFAULT 'one-sided',
            ts TEXT DEFAULT CURRENT_TIMESTAMP
        );
    ''')
    conn.commit()
    conn.close()

class User(UserMixin):
    def __init__(self, id, username):
        self.id = id
        self.username = username

@login_manager.user_loader
def load_user(user_id):
    conn = get_db()
    row = conn.execute('SELECT id, username FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    if row:
        return User(row['id'], row['username'])
    return None

def get_user_dir():
    d = os.path.join(SCANS_DIR, current_user.username)
    os.makedirs(d, exist_ok=True)
    return d

def cleanup_old_scans(days=7):
    cutoff = time.time() - days * 86400
    for user_folder in os.listdir(SCANS_DIR):
        folder = os.path.join(SCANS_DIR, user_folder)
        if not os.path.isdir(folder): continue
        for f in os.listdir(folder):
            fp = os.path.join(folder, f)
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                try: os.remove(fp)
                except: pass

def translate_status(raw):
    s = raw.lower()
    if 'not ready' in s or 'offline' in s: return ('Не готов', 'status-bad')
    if 'disabled' in s or 'stopped' in s: return ('Отключён', 'status-warn')
    if 'printing' in s or 'busy' in s: return ('Печатает', 'status-busy')
    if 'idle' in s: return ('Готов', 'status-ok')
    return (raw if raw else '—', '')

def get_printer_status():
    try:
        r = subprocess.run(['lpstat', '-p', '-d'], capture_output=True, text=True, timeout=15)
        printers, default_name = [], ''
        for line in r.stdout.strip().splitlines():
            if line.startswith('system default destination:'):
                default_name = line.split(':')[-1].strip()
            elif line.startswith('printer'):
                parts = line.split(None, 2)
                name = parts[1] if len(parts) > 1 else '?'
                label, css = translate_status(parts[2] if len(parts) > 2 else '')
                printers.append({'name': name + (' (по умолч.)' if name == default_name else ''), 'status': label, 'css': css})
        return printers if printers else [{'name': '—', 'status': 'Принтер не найден', 'css': 'status-bad'}]
    except Exception as e:
        return [{'name': 'Ошибка', 'status': str(e), 'css': 'status-bad'}]

'''def get_scanner_status():
    try:
        # Проверяем lsusb — это работает мгновенно и не вешает сеть
        r = subprocess.run(['lsusb'], capture_output=True, text=True, timeout=3)
        if 'HP' in r.stdout or 'Hewlett' in r.stdout or 'LaserJet' in r.stdout:
            return {'status': 'Сканер готов (USB)', 'css': 'status-ok'}
        return {'status': 'Сканер не подключен по USB', 'css': 'status-bad'}
    except Exception as e:
        return {'status': 'Ошибка: ' + str(e)[:30], 'css': 'status-bad'}
'''

def get_scanner_status():
    # Используем ту же функцию, что и для сканирования
    device = get_scan_device()
    if device:
        return {'status': 'Сканер готов (USB)', 'css': 'status-ok'}
    return {'status': 'Сканер не подключен', 'css': 'status-bad'}

def get_print_queue():
    try:
        jobs = direct_print.active_jobs()
    except (OSError, HTTPException, direct_print.PrinterRejected):
        jobs = ['Статус заданий на принтере недоступен.']
    try:
        legacy = subprocess.run(['lpstat', '-o'], capture_output=True, text=True, timeout=3)
        jobs.extend(line for line in legacy.stdout.splitlines() if line.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return jobs

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        conn = get_db()
        row = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        if row and check_password_hash(row['password_hash'], password):
            login_user(User(row['id'], row['username']))
            return redirect(url_for('index'))
        flash('Неверный логин или пароль.')
    return render_template('auth.html', registering=False)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not re.match(r'^[a-zA-Z]+$', username):
            flash('Логин должен состоять только из латинских букв (a-zA-Z).')
            return redirect(url_for('register'))
        if len(password) < 3:
            flash('Пароль слишком короткий (мин. 3 символа).')
            return redirect(url_for('register'))
        conn = get_db()
        if conn.execute('SELECT 1 FROM users WHERE username = ?', (username,)).fetchone():
            flash('Пользователь уже существует.')
            conn.close()
            return redirect(url_for('register'))
        conn.execute('INSERT INTO users (username, password_hash) VALUES (?, ?)',
                     (username, generate_password_hash(password)))
        conn.commit()
        conn.close()
        flash('Регистрация успешна. Войдите.')
        return redirect(url_for('login'))
    return render_template('auth.html', registering=True)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/')
@login_required
def index():
    cleanup_old_scans()
    user_dir = get_user_dir()
    files = sorted(
        [f for f in os.listdir(user_dir) if os.path.isfile(os.path.join(user_dir, f))],
        key=lambda f: os.path.getmtime(os.path.join(user_dir, f)), reverse=True
    )
    conn = get_db()
    history = conn.execute(
        'SELECT filename, copies, sides, ts FROM print_history WHERE username = ? ORDER BY id DESC LIMIT 50',
        (current_user.username,)
    ).fetchall()
    conn.close()
    return render_template('index.html',
                           files=files, history=history,
                           printer_status=get_printer_status(),
                           scanner_status=get_scanner_status(),
                           print_queue=get_print_queue())

@app.route('/api/status')
@login_required
def api_status():
    return jsonify({
        'printer': get_printer_status(),
        'scanner': get_scanner_status(),
        'queue': get_print_queue()
    })

'''def get_scan_device():
    global CACHED_SCAN_DEVICE
    if CACHED_SCAN_DEVICE is not None:
        return CACHED_SCAN_DEVICE
    
    # Ищем только при первом запуске
    try:
        r = subprocess.run(['scanimage', '-L'], capture_output=True, text=True, timeout=30, errors='ignore')
        names = []
        for line in r.stdout.splitlines():
            if line.startswith('device') and '`' in line:
                names.append(line.split('`')[1])
        for n in names:
            if n.startswith('airscan') and '(USB)' in n:
                CACHED_SCAN_DEVICE = n
                return n
        for n in names:
            if n.startswith('airscan'):
                CACHED_SCAN_DEVICE = n
                return n
        for n in names:
            if n.startswith('escl'):
                CACHED_SCAN_DEVICE = n
                return n
        if names:
            CACHED_SCAN_DEVICE = names[0]
            return names[0]
    except Exception:
        pass
    return None
'''

def get_scan_device():
    # Жёстко указываем airscan USB — работает всегда
    return "airscan:e1:HP LaserJet Pro MFP 4103 [B08072] (USB)"

@app.route('/scan', methods=['POST'])
@login_required
def scan():
    user_dir = get_user_dir()
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = 'scan_' + ts + '.pdf'
    filepath = os.path.join(user_dir, filename)

    device = get_scan_device()

    base = ['scanimage']
    if device:
        base = base + ['-d', device]

    cmd = base + ['--format=pdf', '--mode=Color', '--resolution=200', '-o', filepath]
    try:
        subprocess.run(cmd, check=True, timeout=120)
        flash('Отсканировано -> ' + filename)
    except Exception:
        # Если принтер не принял цвет/300dpi — пробуем с настройками по умолчанию
        try:
            subprocess.run(base + ['--format=pdf', '-o', filepath], check=True, timeout=120)
            flash('Отсканировано (настройки по умолчанию) -> ' + filename)
        except Exception as e2:
            flash('Ошибка сканирования: ' + str(e2)[:80])
    return redirect(url_for('index'))


@app.route('/print', methods=['POST'])
@login_required
def print_file():
    upload = request.files.get('file')
    if not upload or not upload.filename:
        flash('Выберите файл для печати.')
        return redirect(url_for('index'))

    extension = upload.filename.rpartition('.')[2].lower()
    mime_type = direct_print.FORMATS.get(extension)
    if mime_type is None:
        flash('Для прямой печати выберите PDF, JPEG, DOC или DOCX. Другие файлы сначала сохраните как PDF.')
        return redirect(url_for('index'))

    try:
        copies = max(1, min(int(request.form.get('copies', 1)), 99))
    except ValueError:
        flash('Укажите количество копий от 1 до 99.')
        return redirect(url_for('index'))

    sides, sides_label = {
        'long': ('two-sided-long-edge', 'двустор. (длинный край)'),
        'short': ('two-sided-short-edge', 'двустор. (короткий край)'),
    }.get(request.form.get('duplex'), ('one-sided', 'односторонняя'))

    layout_media = request.form.get('layout_media', '')
    if layout_media and (extension != 'pdf' or layout_media not in direct_print.LAYOUT_MEDIA):
        flash('Не удалось определить формат подготовленного листа.')
        return redirect(url_for('index'))

    stream = upload.stream
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    max_bytes = MAX_PDF_BYTES if extension == 'pdf' else MAX_PRINT_BYTES
    if size == 0:
        flash('Пустой файл. Выберите другой документ.')
        return redirect(url_for('index'))
    if size > max_bytes:
        flash(f'Файл слишком большой. Максимум {max_bytes // (1024 * 1024)} МиБ.')
        return redirect(url_for('index'))
    if extension == 'pdf':
        valid_header = b'%PDF-' in stream.read(1024)
        stream.seek(0)
        if not valid_header:
            flash('Файл не похож на PDF. Экспортируйте документ в PDF и попробуйте снова.')
            return redirect(url_for('index'))

    filename = upload.filename.replace('\\', '/').rsplit('/', 1)[-1]
    title = ''.join(char for char in filename if char.isprintable())[:60] or 'Документ'
    try:
        job_id = direct_print.print_document(stream, size, title, mime_type, copies, sides, layout_media)
    except direct_print.PrinterRejected as exc:
        flash(str(exc))
        return redirect(url_for('index'))
    except (OSError, HTTPException):
        app.logger.warning('Printer did not confirm IPP submission', exc_info=True)
        flash('Принтер не подтвердил приём. Проверьте очередь перед повторной отправкой.')
        return redirect(url_for('index'))

    flash(f'Принтер принял задание №{job_id}: {title}.')
    conn = None
    try:
        conn = get_db()
        conn.execute('INSERT INTO print_history (username, filename, copies, sides) VALUES (?, ?, ?, ?)',
                     (current_user.username, filename, copies, sides_label))
        conn.commit()
    except sqlite3.Error:
        app.logger.exception('Could not save accepted print job %s to history', job_id)
        flash('Задание принято, но записать его в историю не удалось.')
    finally:
        if conn is not None:
            conn.close()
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
    flash('Файл не найден.')
    return redirect(url_for('index'))

if __name__ == '__main__':
    init_db()

    cert_path = os.path.join(CERT_DIR, 'cert.pem')
    key_path = os.path.join(CERT_DIR, 'key.pem')

    print('BASE =', BASE)
    print('cert =', cert_path, 'exists:', os.path.exists(cert_path))
    print('key =', key_path, 'exists:', os.path.exists(key_path))

    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(certfile=cert_path, keyfile=key_path)

    app.run(
        host='0.0.0.0',
        port=443,
        debug=False,
        ssl_context=ssl_context
    )
