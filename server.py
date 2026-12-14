"""Вебсервер: сторінка статистики, CSV, адмінка пошукових патернів і запуск збору.

Слухає 127.0.0.1 або всю локальну мережу (LAN_ACCESS=1); в інтернет відкривається
тунелем ngrok (tunnel.py). Адмінка захищена паролем ADMIN_PASSWORD (.env), сесійним
cookie і CSRF-токеном.
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta
from functools import wraps
from typing import Any, Callable

from flask import (
    Flask, abort, flash, redirect, render_template, request, send_file, session, url_for,
)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix

import dashboard
import jobs
import mention_filters
import patterns
import storage
import tunnel
from collector.trends import make_batches
from config import DATA_DIR, STATIC_DIR, TEMPLATES_DIR, load_settings
from pipeline import ALL_SOURCES, SOURCE_TITLES

log = logging.getLogger(__name__)

LOGIN_WINDOW = 15 * 60
LOGIN_MAX_FAILS = 5


class _AutoSecureSession(SecureCookieSessionInterface):
    """Cookie з прапорцем Secure, коли запит прийшов по HTTPS (через ngrok)."""

    def get_cookie_secure(self, app: Flask) -> bool:  # noqa: D102
        return request.is_secure


class _LoopbackProxyFix:
    """Довіряє X-Forwarded-* лише від 127.0.0.1 (агент ngrok).

    Клієнти з локальної мережі приходять напряму, і підробленим заголовком не можуть
    обійти ліміт спроб входу.
    """

    def __init__(self, app: Any) -> None:
        self.app = app
        self.fixed = ProxyFix(app, x_for=1, x_proto=1, x_host=1)

    def __call__(self, environ: dict[str, Any], start_response: Any) -> Any:
        if environ.get("REMOTE_ADDR") in ("127.0.0.1", "::1"):
            return self.fixed(environ, start_response)
        return self.app(environ, start_response)


def site_links(host: str, port: int) -> list[tuple[str, str]]:
    """Адреси сайту: публічна (ngrok), у локальній мережі, на цьому комп'ютері."""
    links: list[tuple[str, str]] = []
    if url := tunnel.public_url():
        links.append(("Публічна (ngrok)", url))
    if host in ("0.0.0.0", "::") and (ip := tunnel.lan_ip()):
        links.append(("Локальна мережа", f"http://{ip}:{port}"))
    links.append(("Цей комп'ютер", f"http://127.0.0.1:{port}"))
    return links


def _secret_key() -> str:
    """SECRET_KEY з env або згенерований і збережений у data/.secret_key."""
    env = os.getenv("SECRET_KEY", "").strip()
    if env:
        return env
    path = DATA_DIR / ".secret_key"
    if not path.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def create_app() -> Flask:
    """Фабрика Flask-застосунку."""
    app = Flask(__name__, template_folder=str(TEMPLATES_DIR), static_folder=str(STATIC_DIR))
    app.wsgi_app = _LoopbackProxyFix(app.wsgi_app)  # type: ignore[method-assign]
    app.secret_key = _secret_key()
    app.session_interface = _AutoSecureSession()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    admin_password = os.getenv("ADMIN_PASSWORD", "")
    if not admin_password:
        log.warning("ADMIN_PASSWORD не задано: адмінка вимкнена")
    elif len(admin_password) < 12:
        log.warning("ADMIN_PASSWORD коротший за 12 символів: сайт публічний через ngrok, оберіть довший")
    failed_logins: dict[str, deque[float]] = defaultdict(deque)

    # --- безпека ------------------------------------------------------------

    @app.after_request
    def _headers(resp):  # type: ignore[no-untyped-def]
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if request.path.startswith("/admin"):
            resp.headers["Cache-Control"] = "no-store"
            resp.headers["X-Robots-Tag"] = "noindex"
        return resp

    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    def check_csrf() -> None:
        sent = request.form.get("csrf", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Форма застаріла. Оновіть сторінку й спробуйте ще раз.")

    def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not admin_password:
                return render_template("admin_disabled.html.j2"), 503
            if not session.get("admin"):
                return redirect(url_for("login"))
            if request.method == "POST":
                check_csrf()
            return view(*args, **kwargs)

        return wrapper

    # --- публічні сторінки ----------------------------------------------------

    @app.get("/")
    def index():  # type: ignore[no-untyped-def]
        ctx = dashboard.build_context(request.args.get("branch", ""))
        return render_template("dashboard.html.j2", **ctx, is_admin=bool(session.get("admin")))

    @app.get("/data/<name>.csv")
    def csv_file(name: str):  # type: ignore[no-untyped-def]
        if name not in storage.KEYS or not storage.csv_path(name).exists():
            abort(404)
        return send_file(storage.csv_path(name), mimetype="text/csv", as_attachment=True,
                         download_name=f"ual-stats-{name}.csv", max_age=300)

    @app.get("/healthz")
    def healthz():  # type: ignore[no-untyped-def]
        return {"ok": True, "collecting": jobs.runner.running}

    # --- вхід ---------------------------------------------------------------

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():  # type: ignore[no-untyped-def]
        if not admin_password:
            return render_template("admin_disabled.html.j2"), 503
        if request.method == "GET":
            return render_template("login.html.j2")
        check_csrf()
        ip = request.remote_addr or "?"
        fails = failed_logins[ip]
        now = time.monotonic()
        while fails and now - fails[0] > LOGIN_WINDOW:
            fails.popleft()
        if len(fails) >= LOGIN_MAX_FAILS:
            log.warning("Забагато спроб входу з %s", ip)
            return render_template("login.html.j2", error="Забагато спроб. Спробуйте через 15 хвилин."), 429
        if hmac.compare_digest(request.form.get("password", "").encode(), admin_password.encode()):
            fails.clear()
            session.clear()
            session.permanent = True
            session["admin"] = True
            return redirect(url_for("admin"))
        fails.append(now)
        log.warning("Невдалий вхід в адмінку з %s", ip)
        return render_template("login.html.j2", error="Неправильний пароль."), 401

    @app.post("/admin/logout")
    @admin_required
    def logout():  # type: ignore[no-untyped-def]
        session.clear()
        return redirect(url_for("index"))

    # --- адмінка ------------------------------------------------------------

    @app.get("/admin")
    @admin_required
    def admin():  # type: ignore[no-untyped-def]
        p = patterns.load()
        settings = load_settings()
        n_batches = len(make_batches(settings.keywords, settings.anchor, settings.batch_size))
        run = jobs.runner.snapshot()
        sched = jobs.scheduler
        return render_template(
            "admin.html.j2",
            p=p,
            n_batches=n_batches,
            n_requests=n_batches * 6,
            minutes=round(n_batches * 6 * (settings.min_sleep + settings.max_sleep) / 2 / 60),
            run=run,
            sources=[(s, SOURCE_TITLES[s]) for s in ALL_SOURCES],
            next_run=sched.next_run.strftime("%d.%m.%Y, %H:%M") if sched and sched.next_run else None,
            schedule_time=os.getenv("SCHEDULE_TIME", "07:15"),
            max_keywords=patterns.MAX_KEYWORDS,
            max_hashtags=patterns.MAX_HASHTAGS,
            account_platforms=patterns.ACCOUNT_PLATFORMS,
            flags=sorted(({"url": u, **v} for u, v in mention_filters.load_flags().items()),
                         key=lambda x: x.get("flagged_at", ""), reverse=True),
            status=dashboard.status_rows(storage.load_status()),
            links=site_links(app.config.get("BIND_HOST", "127.0.0.1"), app.config.get("BIND_PORT", 0)),
        )

    def _apply(action: Callable[[], Any], ok: str) -> Any:
        try:
            action()
            flash(ok, "ok")
        except patterns.PatternError as exc:
            flash(str(exc), "error")
        return redirect(url_for("admin") + request.form.get("back", ""))

    @app.post("/admin/keywords/add")
    @admin_required
    def keyword_add():  # type: ignore[no-untyped-def]
        term = request.form.get("term", "")
        return _apply(lambda: patterns.add_keyword(term, bool(request.form.get("noisy"))),
                      f"Запит «{' '.join(term.split())}» додано. Дані з'являться після наступного збору.")

    @app.post("/admin/keywords/remove")
    @admin_required
    def keyword_remove():  # type: ignore[no-untyped-def]
        term = request.form.get("term", "")
        return _apply(lambda: patterns.remove_keyword(term), f"Запит «{term}» видалено. Історія лишається в CSV.")

    @app.post("/admin/keywords/noisy")
    @admin_required
    def keyword_noisy():  # type: ignore[no-untyped-def]
        term, noisy = request.form.get("term", ""), request.form.get("noisy") == "1"
        label = "неоднозначним" if noisy else "основним"
        return _apply(lambda: patterns.set_noisy(term, noisy), f"Запит «{term}» тепер {label}.")

    @app.post("/admin/keywords/anchor")
    @admin_required
    def keyword_anchor():  # type: ignore[no-untyped-def]
        term = request.form.get("term", "")
        return _apply(lambda: patterns.set_anchor(term), f"Якірне слово: «{term}».")

    @app.post("/admin/hashtags/add")
    @admin_required
    def hashtag_add():  # type: ignore[no-untyped-def]
        tag = request.form.get("tag", "")
        return _apply(lambda: patterns.add_hashtag(tag), f"Хештег #{tag.strip().lstrip('#').lower()} додано.")

    @app.post("/admin/hashtags/remove")
    @admin_required
    def hashtag_remove():  # type: ignore[no-untyped-def]
        tag = request.form.get("tag", "")
        return _apply(lambda: patterns.remove_hashtag(tag), f"Хештег #{tag} видалено.")

    @app.post("/admin/mentions/flag")
    @admin_required
    def mention_flag():  # type: ignore[no-untyped-def]
        f = request.form
        try:
            mention_filters.flag(f.get("url", ""), {k: f.get(k, "") for k in ("platform", "author", "query", "text")})
            flash("Позначено «Не про УАЛ»: згадку приховано. Список позначених — у Керуванні.", "ok")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect(url_for("index") + "#mentions")

    @app.post("/admin/mentions/unflag")
    @admin_required
    def mention_unflag():  # type: ignore[no-untyped-def]
        mention_filters.unflag(request.form.get("url", ""))
        flash("Згадку повернуто на сайт.", "ok")
        return redirect(url_for("admin") + "#filters")

    @app.post("/admin/stopwords/add")
    @admin_required
    def stopword_add():  # type: ignore[no-untyped-def]
        word = request.form.get("word", "")
        return _apply(lambda: patterns.add_stop_word(word), f"Стоп-слово «{' '.join(word.split())}» додано.")

    @app.post("/admin/stopwords/remove")
    @admin_required
    def stopword_remove():  # type: ignore[no-untyped-def]
        word = request.form.get("word", "")
        return _apply(lambda: patterns.remove_stop_word(word), f"Стоп-слово «{word}» прибрано.")

    @app.post("/admin/accounts/add")
    @admin_required
    def account_add():  # type: ignore[no-untyped-def]
        f = request.form
        return _apply(lambda: patterns.add_account(f.get("platform", ""), f.get("handle", ""), f.get("label", "")),
                      "Акаунт додано. Дані з'являться після наступного збору.")

    @app.post("/admin/accounts/remove")
    @admin_required
    def account_remove():  # type: ignore[no-untyped-def]
        f = request.form
        return _apply(lambda: patterns.remove_account(f.get("platform", ""), f.get("handle", "")),
                      f"Акаунт {f.get('handle', '')} прибрано зі стеження.")

    @app.post("/admin/collect")
    @admin_required
    def collect_now():  # type: ignore[no-untyped-def]
        chosen = [s for s in request.form.getlist("sources") if s in ALL_SOURCES]
        if not chosen:
            flash("Оберіть хоча б одне джерело.", "error")
        elif jobs.runner.start(chosen, reason="вручну з адмінки"):
            flash("Збір запущено. Сторінка оновлюватиметься, доки він триває.", "ok")
        else:
            flash("Збір уже триває.", "error")
        return redirect(url_for("admin") + "#collect")

    @app.errorhandler(400)
    def bad_request(err):  # type: ignore[no-untyped-def]
        return render_template("message.html.j2", title="Помилка запиту", text=err.description), 400

    @app.errorhandler(404)
    def not_found(err):  # type: ignore[no-untyped-def]
        return render_template("message.html.j2", title="Сторінку не знайдено", text="Перевірте адресу."), 404

    return app


def serve(
    host: str = "127.0.0.1", port: int = 8077, scheduler: bool = True, public: bool = True
) -> None:
    """Запускає production-сервер waitress (+ щоденний планувальник і тунель ngrok)."""
    from waitress import serve as waitress_serve

    app = create_app()
    app.config.update(BIND_HOST=host, BIND_PORT=port)
    if scheduler:
        jobs.start_scheduler()
    if public:
        tunnel.start(port)
    for title, url in site_links(host, port):
        log.info("%s: %s (керування: %s/admin)", title, url, url)
    try:
        waitress_serve(app, host=host, port=port, threads=8, ident="ual-stats")
    finally:
        tunnel.stop()
