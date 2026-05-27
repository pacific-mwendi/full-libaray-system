from flask import Flask, render_template, redirect, url_for, request, flash, session, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
import os
import json

app = Flask(__name__)
app.config['SECRET_KEY'] = 'library_secret_key_2024_kenya'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///library.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'info'

ADMIN_PASSWORD = "12345"
DOWNLOAD_COST  = 50   # KSH
READ_COST      = 25   # KSH
DOWNLOAD_DAYS  = 29
READ_DAYS      = 10

BORROW_FEE     = 75   # KSH upfront flat fee
DAILY_RATE     = 3    # KSH per day held
OVERDUE_RATE   = 25   # KSH per day overdue


# ─── MODELS ───────────────────────────────────────────────────────────────────

class User(UserMixin, db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    name          = db.Column(db.String(100), nullable=False)
    email         = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role          = db.Column(db.String(20), nullable=False)  # student, teacher, admin
    school        = db.Column(db.String(150))
    phone         = db.Column(db.String(20))
    student_class = db.Column(db.String(20))
    balance       = db.Column(db.Float, default=0.0)
    is_banned     = db.Column(db.Boolean, default=False)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    failed_logins = db.Column(db.Integer, default=0)
    last_failed_login = db.Column(db.DateTime)
    transactions  = db.relationship('Transaction', backref='user', lazy=True)
    traffic_logs  = db.relationship('TrafficLog', backref='user', lazy=True)
    borrow_requests = db.relationship('BorrowRequest', backref='user', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def active_subscriptions(self):
        now = datetime.utcnow()
        return Transaction.query.filter_by(user_id=self.id, status='active').filter(
            Transaction.expires_at > now).all()


class Book(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    title         = db.Column(db.String(200), nullable=False)
    author        = db.Column(db.String(150), nullable=False)
    category      = db.Column(db.String(50), nullable=False)
    description   = db.Column(db.Text)
    image_url     = db.Column(db.String(300))
    total_copies  = db.Column(db.Integer, default=5)
    lent_copies   = db.Column(db.Integer, default=0)
    is_available  = db.Column(db.Boolean, default=True)
    added_at      = db.Column(db.DateTime, default=datetime.utcnow)
    transactions  = db.relationship('Transaction', backref='book', lazy=True)
    borrow_requests = db.relationship('BorrowRequest', backref='book', lazy=True)

    @property
    def available_copies(self):
        return max(self.total_copies - self.lent_copies, 0)

    @property
    def download_count(self):
        return Transaction.query.filter_by(book_id=self.id, transaction_type='download').count()

    @property
    def active_borrow_count(self):
        return BorrowRequest.query.filter(
            BorrowRequest.book_id == self.id,
            BorrowRequest.status.in_(['approved'])
        ).count()


class Transaction(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    book_id          = db.Column(db.Integer, db.ForeignKey('book.id'), nullable=False)
    transaction_type = db.Column(db.String(20))
    amount           = db.Column(db.Float, default=0)
    status           = db.Column(db.String(20), default='active')
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at       = db.Column(db.DateTime)


class BorrowRequest(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    book_id          = db.Column(db.Integer, db.ForeignKey('book.id'), nullable=False)
    borrower_name    = db.Column(db.String(100), nullable=False)
    borrower_email   = db.Column(db.String(120), nullable=False)
    borrower_phone   = db.Column(db.String(20),  nullable=False)
    borrower_age     = db.Column(db.Integer,      nullable=False)
    borrower_id_num  = db.Column(db.String(10),   nullable=False)
    duration_days    = db.Column(db.Integer, default=14)
    borrow_fee_paid  = db.Column(db.Float,   default=0.0)
    extra_charged    = db.Column(db.Float,   default=0.0)
    status           = db.Column(db.String(20), default='pending')
    requested_at     = db.Column(db.DateTime, default=datetime.utcnow)
    approved_at      = db.Column(db.DateTime)
    due_date         = db.Column(db.DateTime)
    returned_at      = db.Column(db.DateTime)
    admin_note       = db.Column(db.String(300))

    @property
    def days_held(self):
        if not self.approved_at:
            return 0
        end = self.returned_at if self.returned_at else datetime.utcnow()
        return max((end - self.approved_at).days, 0)

    @property
    def days_overdue(self):
        if not self.due_date:
            return 0
        now = self.returned_at if self.returned_at else datetime.utcnow()
        delta = (now - self.due_date).days
        return max(delta, 0)

    @property
    def daily_charge(self):
        return self.days_held * DAILY_RATE

    @property
    def overdue_charge(self):
        return self.days_overdue * OVERDUE_RATE

    @property
    def total_cost(self):
        return self.borrow_fee_paid + self.extra_charged

    @property
    def is_overdue(self):
        if self.status != 'approved' or not self.due_date:
            return False
        return datetime.utcnow() > self.due_date


class TrafficLog(db.Model):
    id        = db.Column(db.Integer, primary_key=True)
    user_id   = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    action    = db.Column(db.String(100))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    hour      = db.Column(db.Integer)


class Deposit(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    amount     = db.Column(db.Float, nullable=False)
    method     = db.Column(db.String(50), default='mpesa')
    phone      = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status     = db.Column(db.String(20), default='completed')


class FraudAlert(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    email_attempted  = db.Column(db.String(120))
    ip_address       = db.Column(db.String(50))
    attempts         = db.Column(db.Integer, default=1)
    first_attempt    = db.Column(db.DateTime, default=datetime.utcnow)
    last_attempt     = db.Column(db.DateTime, default=datetime.utcnow)
    is_resolved      = db.Column(db.Boolean, default=False)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


def log_traffic(user, action):
    now = datetime.utcnow()
    log = TrafficLog(user_id=user.id, action=action, timestamp=now, hour=now.hour)
    db.session.add(log)
    db.session.commit()


# ─── ROUTES ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    if current_user.is_authenticated:
        if current_user.role == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('home'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    if request.method == 'POST':
        role     = request.form.get('role')
        email    = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        ip       = request.remote_addr

        if role == 'admin':
            if password == ADMIN_PASSWORD:
                admin = User.query.filter_by(role='admin').first()
                if not admin:
                    admin = User(name='Admin', email='admin@library.com',
                                 role='admin', school='Library HQ')
                    admin.set_password(ADMIN_PASSWORD)
                    db.session.add(admin)
                    db.session.commit()
                login_user(admin)
                log_traffic(admin, 'admin_login')
                flash('Welcome, Admin!', 'success')
                return redirect(url_for('admin_dashboard'))
            else:
                flash('Invalid admin password.', 'danger')
                _record_fraud(email or 'admin', ip)
                return redirect(url_for('login'))

        user = User.query.filter_by(email=email).first()
        if user and not user.is_banned and user.check_password(password):
            if user.role != role:
                flash(f'This account is registered as {user.role}, not {role}.', 'warning')
                return redirect(url_for('login'))
            user.failed_logins = 0
            db.session.commit()
            login_user(user)
            log_traffic(user, 'login')
            flash(f'Welcome back, {user.name}!', 'success')
            return redirect(url_for('home'))
        else:
            if user:
                user.failed_logins = (user.failed_logins or 0) + 1
                user.last_failed_login = datetime.utcnow()
                db.session.commit()
                if user.failed_logins >= 3:
                    _record_fraud(email, ip)
            else:
                _record_fraud(email, ip)
            msg = 'Account is banned.' if (user and user.is_banned) else 'Invalid email or password.'
            flash(msg, 'danger')
    return render_template('login.html')


def _record_fraud(email, ip):
    alert = FraudAlert.query.filter_by(email_attempted=email, is_resolved=False).first()
    if alert:
        alert.attempts += 1
        alert.last_attempt = datetime.utcnow()
    else:
        alert = FraudAlert(email_attempted=email, ip_address=ip)
        db.session.add(alert)
    db.session.commit()


@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    if request.method == 'POST':
        role          = request.form.get('role')
        name          = request.form.get('name', '').strip()
        email         = request.form.get('email', '').strip()
        password      = request.form.get('password', '')
        school        = request.form.get('school', '').strip()
        phone         = request.form.get('phone', '').strip()
        student_class = request.form.get('student_class', '').strip()

        if User.query.filter_by(email=email).first():
            flash('Email already registered. Please log in.', 'warning')
            return redirect(url_for('login'))

        user = User(name=name, email=email, role=role, school=school,
                    phone=phone if role == 'teacher' else None,
                    student_class=student_class if role == 'student' else None)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        log_traffic(user, 'register')
        flash(f'Account created! Welcome, {name}!', 'success')
        return redirect(url_for('home'))
    return render_template('register.html')


@app.route('/logout')
@login_required
def logout():
    if not current_user.role == 'admin':
        log_traffic(current_user, 'logout')
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))


@app.route('/home')
@login_required
def home():
    if current_user.is_banned:
        logout_user()
        flash('Your account has been banned.', 'danger')
        return redirect(url_for('login'))
    log_traffic(current_user, 'home_visit')
    categories = ['sci-fi', 'scientific', 'language', 'informational']

    my_borrowed_book_ids = _get_my_borrowed_book_ids()

    books_by_cat = {}
    for cat in categories:
        # Only show books with available copies (or that this user hasn't borrowed)
        q = Book.query.filter_by(category=cat).filter(Book.lent_copies < Book.total_copies)
        if my_borrowed_book_ids:
            q = q.filter(~Book.id.in_(my_borrowed_book_ids))
        books_by_cat[cat] = q.limit(4).all()

    total_books = Book.query.count()
    total_users = User.query.filter(User.role != 'admin').count()
    lent        = Transaction.query.filter_by(transaction_type='download', status='active').count()
    return render_template('home.html', books_by_cat=books_by_cat,
                           categories=categories, total_books=total_books,
                           total_users=total_users, lent=lent)


def _get_my_borrowed_book_ids():
    if not current_user.is_authenticated:
        return []
    rows = BorrowRequest.query.filter(
        BorrowRequest.user_id == current_user.id,
        BorrowRequest.status.in_(['pending', 'approved'])
    ).with_entities(BorrowRequest.book_id).all()
    return [r.book_id for r in rows]


@app.route('/books')
@login_required
def books():
    log_traffic(current_user, 'books_browse')
    category = request.args.get('category', 'all')
    search   = request.args.get('search', '').strip()

    my_borrowed_book_ids = _get_my_borrowed_book_ids()

    query = Book.query
    if category != 'all':
        query = query.filter_by(category=category)
    if search:
        query = query.filter(
            (Book.title.ilike(f'%{search}%')) | (Book.author.ilike(f'%{search}%'))
        )
    # Only show books that have available copies (not fully borrowed out)
    # unless the current user is the one who borrowed it
    query = query.filter(Book.lent_copies < Book.total_copies)

    # Hide books this user already has pending/approved borrow for
    if my_borrowed_book_ids:
        query = query.filter(~Book.id.in_(my_borrowed_book_ids))

    all_books  = query.all()
    categories = ['sci-fi', 'scientific', 'language', 'informational']
    cat_counts = {c: Book.query.filter_by(category=c).count() for c in categories}
    return render_template('books.html', books=all_books, categories=categories,
                           selected_cat=category, search=search, cat_counts=cat_counts)


@app.route('/book/<int:book_id>')
@login_required
def book_detail(book_id):
    book = Book.query.get_or_404(book_id)
    log_traffic(current_user, f'view_book_{book_id}')
    now = datetime.utcnow()

    has_download = Transaction.query.filter_by(
        user_id=current_user.id, book_id=book_id,
        transaction_type='download', status='active'
    ).filter(Transaction.expires_at > now).first()

    has_read = Transaction.query.filter_by(
        user_id=current_user.id, book_id=book_id,
        transaction_type='read', status='active'
    ).filter(Transaction.expires_at > now).first()

    my_borrow = BorrowRequest.query.filter(
        BorrowRequest.user_id == current_user.id,
        BorrowRequest.book_id == book_id,
        BorrowRequest.status.in_(['pending', 'approved'])
    ).first()

    return render_template('book_detail.html', book=book,
                           has_download=has_download, has_read=has_read,
                           my_borrow=my_borrow,
                           borrow_fee=BORROW_FEE, daily_rate=DAILY_RATE,
                           overdue_rate=OVERDUE_RATE)


@app.route('/access_book/<int:book_id>/<access_type>', methods=['POST'])
@login_required
def access_book(book_id, access_type):
    book = Book.query.get_or_404(book_id)
    cost = DOWNLOAD_COST if access_type == 'download' else READ_COST
    days = DOWNLOAD_DAYS if access_type == 'download' else READ_DAYS

    if current_user.balance < cost:
        flash(f'Insufficient balance. You need KSH {cost}. Please top up.', 'warning')
        return redirect(url_for('subscription'))

    current_user.balance -= cost
    txn = Transaction(
        user_id=current_user.id, book_id=book_id,
        transaction_type=access_type, amount=cost,
        status='active', expires_at=datetime.utcnow() + timedelta(days=days)
    )
    if access_type == 'download':
        book.lent_copies = min(book.lent_copies + 1, book.total_copies)
    db.session.add(txn)
    db.session.commit()
    log_traffic(current_user, f'{access_type}_book_{book_id}')
    label = 'downloaded' if access_type == 'download' else 'reading access granted'
    flash(f'Book {label} for {days} days! KSH {cost} deducted.', 'success')
    return redirect(url_for('book_detail', book_id=book_id))


# ─── BORROW ROUTES ────────────────────────────────────────────────────────────

@app.route('/borrow/<int:book_id>', methods=['GET', 'POST'])
@login_required
def borrow_book(book_id):
    book = Book.query.get_or_404(book_id)

    existing = BorrowRequest.query.filter(
        BorrowRequest.user_id == current_user.id,
        BorrowRequest.book_id == book_id,
        BorrowRequest.status.in_(['pending', 'approved'])
    ).first()
    if existing:
        flash('You already have an active or pending borrow request for this book.', 'warning')
        return redirect(url_for('book_detail', book_id=book_id))

    if book.available_copies <= 0:
        flash('No copies available to borrow right now.', 'danger')
        return redirect(url_for('book_detail', book_id=book_id))

    if request.method == 'POST':
        name      = request.form.get('borrower_name', '').strip()
        email     = request.form.get('borrower_email', '').strip()
        phone     = request.form.get('borrower_phone', '').strip()
        age_str   = request.form.get('borrower_age', '').strip()
        id_num    = request.form.get('borrower_id_num', '').strip()
        duration  = request.form.get('duration_days', '14')
        try:
            duration = int(duration)
        except (ValueError, TypeError):
            duration = 14

        errors = []
        if not name:
            errors.append('Full name is required.')
        if not email:
            errors.append('Email is required.')
        if not phone:
            errors.append('Phone number is required.')
        if not age_str.isdigit() or int(age_str) < 5 or int(age_str) > 120:
            errors.append('Please enter a valid age (5–120).')
        if not id_num.isdigit() or len(id_num) != 6:
            errors.append('ID number must be exactly 6 digits.')
        if current_user.balance < BORROW_FEE:
            errors.append(f'Insufficient wallet balance. You need KSH {BORROW_FEE} to borrow. Please top up first.')

        if errors:
            for e in errors:
                flash(e, 'danger')
            return render_template('borrow_form.html', book=book,
                                   borrow_fee=BORROW_FEE, daily_rate=DAILY_RATE,
                                   overdue_rate=OVERDUE_RATE,
                                   form_data=request.form)

        current_user.balance -= BORROW_FEE

        borrow = BorrowRequest(
            user_id        = current_user.id,
            book_id        = book_id,
            borrower_name  = name,
            borrower_email = email,
            borrower_phone = phone,
            borrower_age   = int(age_str),
            borrower_id_num= id_num,
            duration_days  = duration,
            borrow_fee_paid= BORROW_FEE,
            status         = 'pending'
        )
        db.session.add(borrow)
        db.session.commit()
        log_traffic(current_user, f'borrow_request_book_{book_id}')
        flash(f'Borrow request submitted! KSH {BORROW_FEE} deducted. '
              f'Please wait for admin approval.', 'success')
        return redirect(url_for('my_borrows'))

    return render_template('borrow_form.html', book=book,
                           borrow_fee=BORROW_FEE, daily_rate=DAILY_RATE,
                           overdue_rate=OVERDUE_RATE, form_data={})


@app.route('/my-borrows')
@login_required
def my_borrows():
    log_traffic(current_user, 'view_my_borrows')
    borrows = BorrowRequest.query.filter_by(user_id=current_user.id)\
        .order_by(BorrowRequest.requested_at.desc()).all()
    return render_template('my_borrows.html', borrows=borrows,
                           daily_rate=DAILY_RATE, overdue_rate=OVERDUE_RATE,
                           now=datetime.utcnow())


@app.route('/return-book/<int:borrow_id>', methods=['POST'])
@login_required
def return_book(borrow_id):
    borrow = BorrowRequest.query.get_or_404(borrow_id)

    if borrow.user_id != current_user.id:
        flash('Unauthorized.', 'danger')
        return redirect(url_for('my_borrows'))

    if borrow.status != 'approved':
        flash('This book is not currently on an active borrow.', 'warning')
        return redirect(url_for('my_borrows'))

    now = datetime.utcnow()
    borrow.returned_at = now
    borrow.status      = 'returned'

    days_held    = max((now - borrow.approved_at).days, 0)
    daily_charge = days_held * DAILY_RATE

    overdue_days   = max((now - borrow.due_date).days, 0) if borrow.due_date else 0
    overdue_charge = overdue_days * OVERDUE_RATE

    extra = daily_charge + overdue_charge
    borrow.extra_charged = extra

    current_user.balance -= extra

    book = Book.query.get(borrow.book_id)
    if book and book.lent_copies > 0:
        book.lent_copies -= 1

    db.session.commit()
    log_traffic(current_user, f'returned_book_{borrow.book_id}')

    msg = 'Book returned successfully. '
    if extra > 0:
        msg += f'KSH {extra:.0f} charged ({days_held} days × KSH {DAILY_RATE}'
        if overdue_days > 0:
            msg += f' + {overdue_days} overdue days × KSH {OVERDUE_RATE}'
        msg += ').'
    else:
        msg += 'No extra charges.'
    flash(msg, 'success')
    return redirect(url_for('my_borrows'))


@app.route('/subscription', methods=['GET', 'POST'])
@login_required
def subscription():
    if request.method == 'POST':
        amount = float(request.form.get('amount', 0))
        phone  = request.form.get('phone', '').strip()
        method = request.form.get('method', 'mpesa')
        if amount <= 0:
            flash('Please enter a valid amount.', 'danger')
            return redirect(url_for('subscription'))
        current_user.balance += amount
        dep = Deposit(user_id=current_user.id, amount=amount, method=method, phone=phone)
        db.session.add(dep)
        db.session.commit()
        log_traffic(current_user, f'deposit_{amount}')
        flash(f'KSH {amount:.0f} added to your wallet successfully!', 'success')
        return redirect(url_for('subscription'))
    now        = datetime.utcnow()
    active_txns = Transaction.query.filter_by(
        user_id=current_user.id, status='active'
    ).filter(Transaction.expires_at > now).all()
    deposits = Deposit.query.filter_by(user_id=current_user.id)\
        .order_by(Deposit.created_at.desc()).limit(5).all()
    return render_template('subscription.html', active_txns=active_txns, deposits=deposits)


# ─── ADMIN ────────────────────────────────────────────────────────────────────

def admin_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'admin':
            flash('Admin access required.', 'danger')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


@app.route('/admin')
@login_required
@admin_required
def admin_dashboard():
    total_users  = User.query.filter(User.role != 'admin').count()
    students     = User.query.filter_by(role='student').count()
    teachers     = User.query.filter_by(role='teacher').count()
    total_books  = Book.query.count()
    active_txns  = Transaction.query.filter_by(status='active').filter(
        Transaction.expires_at > datetime.utcnow()).count()
    banned_users = User.query.filter_by(is_banned=True).count()
    fraud_alerts = FraudAlert.query.filter_by(is_resolved=False).count()

    pending_borrows  = BorrowRequest.query.filter_by(status='pending').count()
    approved_borrows = BorrowRequest.query.filter_by(status='approved').all()

    since       = datetime.utcnow() - timedelta(hours=24)
    traffic_data = db.session.query(TrafficLog.hour, db.func.count(TrafficLog.id))\
        .filter(TrafficLog.timestamp >= since).group_by(TrafficLog.hour).all()
    traffic_dict = {h: c for h, c in traffic_data}
    hourly       = [traffic_dict.get(h, 0) for h in range(24)]

    student_traffic = TrafficLog.query.join(User).filter(
        User.role == 'student', TrafficLog.timestamp >= since).count()
    teacher_traffic = TrafficLog.query.join(User).filter(
        User.role == 'teacher', TrafficLog.timestamp >= since).count()

    all_users    = User.query.filter(User.role != 'admin').order_by(User.created_at.desc()).all()
    all_books    = Book.query.order_by(Book.added_at.desc()).all()
    fraud_list   = FraudAlert.query.filter_by(is_resolved=False)\
        .order_by(FraudAlert.last_attempt.desc()).all()
    categories   = ['sci-fi', 'scientific', 'language', 'informational']
    cat_counts   = [Book.query.filter_by(category=c).count() for c in categories]

    recent_logins = TrafficLog.query.filter(TrafficLog.action.in_(['login', 'register']))\
        .order_by(TrafficLog.timestamp.desc()).limit(15).all()

    all_borrow_requests = BorrowRequest.query\
        .order_by(BorrowRequest.requested_at.desc()).all()

    return render_template('admin.html',
        total_users=total_users, students=students, teachers=teachers,
        total_books=total_books, active_txns=active_txns, banned_users=banned_users,
        fraud_alerts=fraud_alerts,
        pending_borrows=pending_borrows, approved_borrows=approved_borrows,
        all_borrow_requests=all_borrow_requests,
        hourly=json.dumps(hourly),
        student_traffic=student_traffic, teacher_traffic=teacher_traffic,
        all_users=all_users, all_books=all_books, fraud_list=fraud_list,
        categories=categories, cat_counts=json.dumps(cat_counts),
        recent_logins=recent_logins,
        now=datetime.utcnow(),
        daily_rate=DAILY_RATE, overdue_rate=OVERDUE_RATE)


@app.route('/admin/approve_borrow/<int:borrow_id>', methods=['POST'])
@login_required
@admin_required
def approve_borrow(borrow_id):
    borrow = BorrowRequest.query.get_or_404(borrow_id)
    if borrow.status != 'pending':
        flash('This request is no longer pending.', 'warning')
        return redirect(url_for('admin_dashboard'))

    duration = int(request.form.get('duration_days', borrow.duration_days or 14))
    note     = request.form.get('admin_note', '').strip()

    borrow.status      = 'approved'
    borrow.approved_at = datetime.utcnow()
    borrow.due_date    = datetime.utcnow() + timedelta(days=duration)
    borrow.duration_days = duration
    borrow.admin_note  = note

    book = Book.query.get(borrow.book_id)
    if book:
        book.lent_copies = min(book.lent_copies + 1, book.total_copies)

    db.session.commit()
    flash(f'Borrow request approved. Due date: {borrow.due_date.strftime("%d %b %Y")}.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/reject_borrow/<int:borrow_id>', methods=['POST'])
@login_required
@admin_required
def reject_borrow(borrow_id):
    borrow = BorrowRequest.query.get_or_404(borrow_id)
    if borrow.status != 'pending':
        flash('This request is no longer pending.', 'warning')
        return redirect(url_for('admin_dashboard'))

    note = request.form.get('admin_note', '').strip()
    borrow.status     = 'rejected'
    borrow.admin_note = note

    user = User.query.get(borrow.user_id)
    if user:
        user.balance += borrow.borrow_fee_paid
    db.session.commit()
    flash(f'Request rejected. KSH {borrow.borrow_fee_paid:.0f} refunded to user.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/add_book', methods=['POST'])
@login_required
@admin_required
def add_book():
    title       = request.form.get('title', '').strip()
    author      = request.form.get('author', '').strip()
    category    = request.form.get('category', '').strip()
    description = request.form.get('description', '').strip()
    image_url   = request.form.get('image_url', '').strip()
    copies      = int(request.form.get('copies', 5))
    book = Book(title=title, author=author, category=category,
                description=description, image_url=image_url, total_copies=copies)
    db.session.add(book)
    db.session.commit()
    flash(f'Book "{title}" added successfully!', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/remove_book/<int:book_id>', methods=['POST'])
@login_required
@admin_required
def remove_book(book_id):
    book  = Book.query.get_or_404(book_id)
    title = book.title
    db.session.delete(book)
    db.session.commit()
    flash(f'Book "{title}" removed.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/ban_user/<int:user_id>', methods=['POST'])
@login_required
@admin_required
def ban_user(user_id):
    user = User.query.get_or_404(user_id)
    user.is_banned = not user.is_banned
    db.session.commit()
    action = 'banned' if user.is_banned else 'unbanned'
    flash(f'User {user.name} has been {action}.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/resolve_fraud/<int:alert_id>', methods=['POST'])
@login_required
@admin_required
def resolve_fraud(alert_id):
    alert = FraudAlert.query.get_or_404(alert_id)
    alert.is_resolved = True
    db.session.commit()
    flash('Fraud alert resolved.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/api/traffic_data')
@login_required
@admin_required
def traffic_data():
    since = datetime.utcnow() - timedelta(hours=24)
    data  = db.session.query(TrafficLog.hour, db.func.count(TrafficLog.id))\
        .filter(TrafficLog.timestamp >= since).group_by(TrafficLog.hour).all()
    return jsonify({str(h): c for h, c in data})


# ─── SEED DATA ────────────────────────────────────────────────────────────────

def seed_data():
    if Book.query.count() > 0:
        return
    books = [
        ("Dune",                    "Frank Herbert",    "sci-fi",        "Epic science fiction saga set in a desert world.",                          "https://covers.openlibrary.org/b/id/8225261-L.jpg"),
        ("Foundation",              "Isaac Asimov",     "sci-fi",        "A galactic empire story spanning thousands of years.",                       "https://covers.openlibrary.org/b/id/8739161-L.jpg"),
        ("The Martian",             "Andy Weir",        "sci-fi",        "Survival on Mars with science and humor.",                                   "https://covers.openlibrary.org/b/id/8367453-L.jpg"),
        ("1984",                    "George Orwell",    "sci-fi",        "Dystopian novel about totalitarianism and surveillance.",                    "https://covers.openlibrary.org/b/id/8575708-L.jpg"),
        ("Brave New World",         "Aldous Huxley",    "sci-fi",        "A vision of a future society controlled by conditioning.",                   "https://covers.openlibrary.org/b/id/8739167-L.jpg"),
        ("A Brief History of Time", "Stephen Hawking",  "scientific",    "Exploration of cosmology, black holes, and the Big Bang.",                   "https://covers.openlibrary.org/b/id/9255566-L.jpg"),
        ("The Selfish Gene",        "Richard Dawkins",  "scientific",    "Evolution from a gene-centered perspective.",                                "https://covers.openlibrary.org/b/id/9264578-L.jpg"),
        ("Cosmos",                  "Carl Sagan",       "scientific",    "An exploration of the universe and humanity's place in it.",                 "https://covers.openlibrary.org/b/id/8739171-L.jpg"),
        ("The Origin of Species",   "Charles Darwin",   "scientific",    "Darwin's foundational work on evolution by natural selection.",              "https://covers.openlibrary.org/b/id/8739172-L.jpg"),
        ("The Elements of Style",   "Strunk & White",   "language",      "Classic guide to English language writing style.",                           "https://covers.openlibrary.org/b/id/8739173-L.jpg"),
        ("Word Power Made Easy",    "Norman Lewis",     "language",      "Vocabulary building for students and professionals.",                        "https://covers.openlibrary.org/b/id/8739174-L.jpg"),
        ("English Grammar in Use",  "Raymond Murphy",   "language",      "Self-study grammar reference for intermediate learners.",                    "https://covers.openlibrary.org/b/id/8739175-L.jpg"),
        ("Swahili Grammar",         "Frederick Johnson","language",      "Comprehensive guide to Swahili grammar and usage.",                          "https://covers.openlibrary.org/b/id/8739176-L.jpg"),
        ("Thinking, Fast and Slow", "Daniel Kahneman",  "informational", "Insights into the two systems that drive our thinking.",                     "https://covers.openlibrary.org/b/id/8739177-L.jpg"),
        ("Sapiens",                 "Yuval Noah Harari","informational", "A brief history of humankind from ancient to modern.",                       "https://covers.openlibrary.org/b/id/9255661-L.jpg"),
        ("Atomic Habits",           "James Clear",      "informational", "Tiny changes that lead to remarkable results in life.",                      "https://covers.openlibrary.org/b/id/12547897-L.jpg"),
        ("The Lean Startup",        "Eric Ries",        "informational", "Building successful businesses through innovation.",                         "https://covers.openlibrary.org/b/id/8739180-L.jpg"),
    ]
    for title, author, cat, desc, img in books:
        b = Book(title=title, author=author, category=cat, description=desc,
                 image_url=img, total_copies=10, lent_copies=0)
        db.session.add(b)
    db.session.commit()


with app.app_context():
    db.create_all()
    seed_data()

if __name__ == '__main__':
    app.run(debug=True, port=5000)