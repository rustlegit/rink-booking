# app/auth/routes.py — authentication routes.
#
# Routes provided:
#   GET       /auth/check-email             — AJAX: does this email match >1 account?
#   GET/POST  /auth/login                   — email + password login
#   GET       /auth/logout                  — logout
#   GET/POST  /auth/forced-reset            — set new password after card number change
#   GET/POST  /auth/activate               — request an activation code (emailed)
#   GET/POST  /auth/reset                   — request a password reset code (emailed)
#   GET/POST  /auth/enter-code             — type the emailed 6-digit code
#   GET/POST  /auth/set-password           — set password after a verified code
#   GET/POST  /auth/pin-offer              — offer kiosk PIN after first login
#   GET/POST  /auth/account               — account settings (kiosk PIN, password change)
#
# Activation and reset share the same 6-digit code mechanism (code hash and
# expiry on the Member model — the columns keep their auth_token_* names from
# the emailed-link era this replaced; a member's Hotmail junked the activation
# mail and Outlook disabled the link inside it even after it was moved to the
# inbox, so the email now carries a code to type instead, with no link to
# disable). The distinction is tracked via first_login_complete: False means
# activation is pending; True means the member has already activated and any
# code use is a password reset. The requesting member is remembered in the
# session, so the enter-code page needs only the code; only the newest code is
# valid, and a lost session just means requesting a fresh one. Guesses are
# throttled through auth_code_attempt — the third sibling of the steward and
# kiosk PIN throttles — and repeat REQUESTS are throttled separately by a
# resend cooldown in _start_code_flow, so the request forms cannot be used to
# bomb a member's inbox.
#
# Shared-email disambiguation: some members share a household email. The login
# form calls /auth/check-email via JS and reveals a membership number field if
# the email matches more than one account. The activate and reset-request forms
# always include the membership number field.
#
# Card number change: a sync that changes a member's card number leaves the
# password alone. Until Oct 2026 it set password_reset_required and login
# diverted to /auth/forced-reset; nothing sets that flag or leads to that route
# now, and the route is left in place rather than cut out of the ticket code.

import hashlib
from datetime import datetime, timezone, timedelta

from itsdangerous import BadSignature, URLSafeTimedSerializer

from flask import (
    render_template, redirect, url_for, flash, request,
    current_app, session, jsonify, abort,
)
from flask_login import login_user, logout_user, login_required, current_user
from urllib.parse import urlsplit

from app.auth import bp
from app.models import (
    db, Member, Steward, AdminUser, PinAttempt, AuthCodeAttempt, LoginAttempt,
    AUTH_CODE_EXPIRY_HOURS,
)
from app.utils import (
    SESSION_KIOSK_MEMBER_ID, SESSION_STEWARD_PIN_VERIFIED_AT, SESSION_STEWARD_ID_ELEVATED,
    SESSION_STEWARD_ELEVATED_AT_KIOSK, SESSION_STEWARD_HARD_EXPIRES_AT,
    get_staff_pin_max_elevation_minutes, clear_steward_elevation,
    steward_elevation_remaining_ms,
    get_client_ip, get_staff_pin_max_failures, get_staff_pin_cooldown_minutes,
    get_staff_pin_max_failures_per_ip,
    get_auth_code_max_failures, get_auth_code_cooldown_minutes,
    get_auth_code_max_failures_per_ip, get_auth_code_resend_cooldown_minutes,
    get_login_max_failures, get_login_max_failures_per_ip, get_login_cooldown_minutes,
)

# Uniform response to any failed PIN verification. Deliberately says neither
# whether the steward exists nor whether the PIN was the wrong part — the two
# distinct messages this replaced let an attacker enumerate valid steward ids.
PIN_FAILURE_MESSAGE  = "Incorrect steward or PIN."
PIN_COOLDOWN_MESSAGE = ("Too many incorrect attempts. "
                        "Please wait {minutes} minutes and try again.")

# Uniform response to any failed activation/reset code entry. Covers wrong
# code, expired code, and no pending request at all — distinguishing them
# would reveal whether the requested details matched a registered account.
CODE_FAILURE_MESSAGE  = ("That code is incorrect or has expired. "
                         "Check the newest email you were sent, or request a new code.")
CODE_COOLDOWN_MESSAGE = PIN_COOLDOWN_MESSAGE

# Session keys for the activation/reset code flow. Pending = a code has been
# requested for this member; verified = the code was entered correctly and the
# set-password page is unlocked. Flow records which request form started it,
# for page wording and the "request a new code" link only.
SESSION_ADMIN_PASSWORD_LOGIN  = "admin_password_login"
SESSION_AUTH_CODE_PENDING     = "auth_code_pending_member_id"
SESSION_AUTH_CODE_VERIFIED    = "auth_code_verified_member_id"
SESSION_AUTH_CODE_VERIFIED_AT = "auth_code_verified_at"
SESSION_AUTH_CODE_FLOW        = "auth_code_flow"


def _verification_is_live(verified_at):
    """True while a verified code is still inside its own hour.

    The set-password page used to be governed by PERMANENT_SESSION_LIFETIME,
    which is derived from the member and admin idle timeouts and had nothing to
    do with this flow: it gave the page 20 minutes while the email promised the
    code was good for an hour. A member who read the page slowly was bounced by
    a session that expired forty minutes before their code did, losing the
    password they had typed. One did exactly that at 16:44 on 19 Aug 2026,
    25 minutes after opening the page.

    The flow's session is no longer permanent (see _start_code_flow), so the
    cookie now lasts as long as the browser is open and this stamp is what ends
    it — at exactly the hour the member was promised, no more and no less.

    A missing stamp is not live. That is deliberate: it costs anyone mid-flow at
    deploy time one bounce with a clear message, and leaves no permanent branch
    where an unstamped session is trusted forever.
    """
    if not verified_at:
        return False
    try:
        stamp = datetime.fromisoformat(verified_at)
    except (TypeError, ValueError):
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp < timedelta(hours=AUTH_CODE_EXPIRY_HOURS)


def _safe_for_log(value, limit=24):
    """One untrusted form value, made safe to write to the log.

    Newlines are stripped so a typed value cannot forge a second log line, and
    the result is truncated: the field is free text from an unauthenticated
    form and nothing downstream bounds its length.
    """
    text = (value or "").strip().replace("\r", " ").replace("\n", " ")
    return text[:limit] + ("…" if len(text) > limit else "")


def _do_login(user, remember=False):
    """Login helper: clears kiosk state, marks session permanent, then calls login_user.

    Steward PIN elevation is dropped as well: a new login must never inherit the
    previous occupant's elevation, and leaving the "elevated at kiosk" marker in
    place would 404 the entire staff panel for whoever logs in next.
    """
    session.pop(SESSION_KIOSK_MEMBER_ID, None)
    clear_steward_elevation()
    session.permanent = True
    # A password login ends any admin lock left in this browser's session.
    session.pop("admin_locked", None)
    session.pop("admin_lock_return_url", None)
    # The admin is never remembered: a remember-me cookie would sign the admin
    # back in on a fresh session, past the screen lock and the idle timeout.
    # load_user answers "admin" only in a session that carries this mark.
    if isinstance(user, AdminUser):
        remember = False
        session[SESSION_ADMIN_PASSWORD_LOGIN] = True
    else:
        session.pop(SESSION_ADMIN_PASSWORD_LOGIN, None)
    login_user(user, remember=remember)


# ---------------------------------------------------------------------------
# Email sender — delegates to the configured provider (app.email.send_email),
# the same path used by all booking notifications. The debug provider prints
# to the terminal and sends nothing.
# ---------------------------------------------------------------------------

def _send_email(to_address, subject, body_text):
    """Send a plain-text activation/reset email via the configured provider."""
    from app.email import send_email
    send_email(to_address, subject, body_text)


# ---------------------------------------------------------------------------
# Email disambiguation check (AJAX)
# ---------------------------------------------------------------------------

@bp.route("/check-email")
def check_email():
    """Return JSON indicating whether the email maps to multiple active accounts.

    Never reveals whether any account exists — only whether disambiguation is
    needed. Called by the login form on blur of the email field.
    """
    email = request.args.get("email", "").strip().lower()
    if not email:
        return jsonify({"needs_disambiguation": False})
    count = Member.query.filter_by(email=email, active=True).count()
    return jsonify({"needs_disambiguation": count > 1})


# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------

@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        membership_number = request.form.get("membership_number", "").strip() or None
        remember = bool(request.form.get("remember_me"))

        # Throttled like the other credentials (login_attempt), checked before
        # the password: per email typed AND source IP, and per IP across all
        # emails. Keyed on the pair, so wrong guesses from elsewhere never keep
        # the owner out on their own device; keyed on the email TYPED rather
        # than the account found, so an unknown email cools down exactly as a
        # member's does and the answer says nothing about who is a member.
        ip       = get_client_ip()
        cooldown = get_login_cooldown_minutes()
        cutoff   = datetime.now(timezone.utc) - timedelta(minutes=cooldown)
        is_admin_email = _is_admin_email(email)
        subject  = login_subject(email)
        if ((ip and login_failures_since(cutoff, "login", ip=ip) >= get_login_max_failures_per_ip())
                or (subject and login_failures_since(cutoff, "login", subject=subject, ip=ip,
                                                     match_null_ip=True) >= get_login_max_failures())):
            current_app.logger.warning(
                f"Login throttle: refused from IP {ip} (admin email {is_admin_email})")
            flash(PIN_COOLDOWN_MESSAGE.format(minutes=cooldown), "danger")
            return render_template("auth/login.html")

        user = _authenticate(email, password, membership_number)
        if user is None:
            named = _login_member(email, membership_number)
            record_login_attempt("login", named.id if named else None, is_admin_email, ip,
                                 success=False, subject=subject)
            flash("Invalid email address or password.", "danger")
            return render_template("auth/login.html")

        # A correct password clears that account's failures (and, for the
        # admin, the unlock failures — the password is what the unlock limit
        # sends the admin back to).
        # Only failures that named this account are cleared. Members sharing
        # one email share its subject, and a failure naming no one of them
        # (no card number given) stays counted, so one member's login cannot
        # wipe guesses made at another's password.
        if isinstance(user, AdminUser):
            LoginAttempt.query.filter(LoginAttempt.is_admin.is_(True),
                                      LoginAttempt.success.is_(False)).delete(synchronize_session=False)
        else:
            _clear_login_failures(user)
        record_login_attempt("login", None if isinstance(user, AdminUser) else user.id,
                             isinstance(user, AdminUser), ip, success=True, subject=subject)

        _do_login(user, remember=remember)

        # A path on this site only: no scheme, no host, one leading slash, and
        # not "/\" (a browser reads that as "//"). "http:evil.example" has a
        # scheme and no host, and was let through by a test of the host alone.
        next_page = request.args.get("next")
        parts = urlsplit(next_page or "")
        if (not next_page or parts.scheme or parts.netloc
                or not next_page.startswith("/") or next_page[1:2] in ("/", "\\")):
            next_page = url_for("main.index")
        return redirect(next_page)

    return render_template("auth/login.html")


@bp.route("/logout")
@login_required
def logout():
    clear_steward_elevation()
    logout_user()
    return redirect(url_for("auth.login"))


@bp.route("/steward-drop", methods=["POST"])
def steward_drop_elevation():
    """Drop the current steward PIN elevation immediately.

    Deliberately unauthenticated. It only ever REMOVES privilege, and only from
    the caller's own session, so there is nothing for a login to protect — but
    requiring one broke the case that matters most: a kiosk session is anonymous,
    so @login_required answered the drop with a 302 to /auth/login. fetch()
    followed the redirect, got a 200 HTML page, and the JS reported success. The
    header reverted, the chip reset and the staff buttons vanished while
    steward_pin_verified_at stayed in the session — a live elevation the steward
    had been told was off, lasting until the grace window or the 30-minute
    ceiling expired. clear_steward_elevation() documents steward-drop as one of
    its five call sites; this is what makes that true.
    """
    clear_steward_elevation()
    session.modified = True
    return jsonify(ok=True)


def _record_pin_attempt(steward_id, ip, success):
    """Write one row to pin_attempt. Committed immediately: a failure must be
    counted even though the request goes on to return an error."""
    db.session.add(PinAttempt(
        steward_id=steward_id,
        ip=ip,
        created_at=datetime.now(timezone.utc),
        success=success,
    ))
    db.session.commit()


def _pin_failures_since(cutoff, steward_id=None, ip=None):
    """Count failed PIN attempts since cutoff, for a steward or from an IP."""
    q = PinAttempt.query.filter(
        PinAttempt.success.is_(False),
        PinAttempt.created_at >= cutoff,
    )
    if steward_id is not None:
        q = q.filter(PinAttempt.steward_id == steward_id)
    if ip is not None:
        q = q.filter(PinAttempt.ip == ip)
    return q.count()


@bp.route("/steward-pin", methods=["POST"])
def steward_pin_verify():
    """Verify a steward PIN and record the grace period start in the session.

    Member-steward path: current_user is a Member with a steward record — PIN is
    looked up from that steward record.
    Kiosk path: no member is logged in; steward_id must be supplied in the payload.

    This route is deliberately unauthenticated on the kiosk path, so the 6-digit
    PIN is the entire credential. Every attempt is therefore counted in
    pin_attempt and throttled — see the [staff] block in system_settings.toml for
    why this is a cooldown rather than a lockout. Error text is uniform so the
    response cannot be used to enumerate which steward ids exist.
    """
    # Function-level import: app.main.routes pulls in the main blueprint, and
    # importing it at module scope would run mid-registration of this one.
    # Matches how booking/routes.py reaches _get_session_times.
    from app.main.routes import _kiosk_access_allowed

    data = request.get_json(silent=True) or {}
    pin  = str(data.get("pin", "")).strip()

    if not pin:
        return jsonify(ok=False, error="PIN required.")

    ip            = get_client_ip()
    cooldown      = get_staff_pin_cooldown_minutes()
    cutoff        = datetime.now(timezone.utc) - timedelta(minutes=cooldown)

    # Per-IP gate first: it needs no steward id, so an attacker walking through
    # steward ids from one machine is stopped without us doing any lookups.
    if ip and _pin_failures_since(cutoff, ip=ip) >= get_staff_pin_max_failures_per_ip():
        current_app.logger.warning(
            f"Steward PIN throttle: IP {ip} refused (per-IP failure limit reached)"
        )
        return jsonify(ok=False, error=PIN_COOLDOWN_MESSAGE.format(minutes=cooldown))

    # Resolve which steward record to check. The kiosk path is exactly the
    # branch where no member is logged in — record that so this elevation is
    # scoped away from the staff panel pages (K3).
    steward = None
    at_kiosk = False
    _user = current_user._get_current_object()
    if current_user.is_authenticated and isinstance(_user, Member):
        steward = Steward.query.filter_by(member_id=_user.id, active=True).first()
    else:
        # Kiosk: steward_id must be provided.
        #
        # This branch is reached by ANY caller who is not a logged-in member, so
        # without the gate below it was reachable from the open internet: a POST
        # of {"steward_id": N, "pin": ...} from anywhere, and on a correct guess
        # the session carries a steward elevation that satisfies
        # _current_is_staff() — proxy-booking as any member, rule overrides,
        # cancelling any booking, and the six kiosk-allowed staff endpoints.
        # The 6-digit PIN was the entire credential, exactly as the docstring
        # says, but the assumption behind that ("the kiosk path is the kiosk")
        # was never enforced. The steward id and name list needed to aim an
        # attack is published in the kiosk page itself, and the throttle only
        # bounds the rate: a common-PIN sweep across nine stewards fits inside
        # it. Gate the kiosk branch on the same check every /kiosk route uses,
        # and 404 so the endpoint is invisible off-network — matching how those
        # routes refuse. The authenticated member-steward path above is
        # untouched, so a steward elevating on their own phone still works.
        if not _kiosk_access_allowed():
            abort(404)
        at_kiosk = True
        sid = data.get("steward_id")
        if not sid:
            return jsonify(ok=False, error="No steward selected.")
        try:
            steward = Steward.query.filter_by(id=int(sid), active=True).first()
        except (TypeError, ValueError):
            steward = None

    # A guess naming a steward that does not exist is still a guess: count it
    # against the IP, and answer exactly as we answer a wrong PIN so the two
    # cases cannot be told apart.
    if not steward:
        _record_pin_attempt(None, ip, success=False)
        current_app.logger.warning(
            f"Steward PIN failure: unknown or inactive steward from IP {ip}"
        )
        return jsonify(ok=False, error=PIN_FAILURE_MESSAGE)

    # Per-steward cooldown. Unlike the uniform failure message above, this one
    # names the situation: by this point the caller has already made several
    # attempts against a steward that exists, so there is nothing left to
    # conceal, and a real steward needs to understand why they are being
    # refused rather than assume the system is broken.
    if _pin_failures_since(cutoff, steward_id=steward.id) >= get_staff_pin_max_failures():
        current_app.logger.warning(
            f"Steward PIN throttle: steward {steward.id} in cooldown, attempt from IP {ip}"
        )
        return jsonify(ok=False, error=PIN_COOLDOWN_MESSAGE.format(minutes=cooldown))

    if not steward.check_pin(pin):
        _record_pin_attempt(steward.id, ip, success=False)
        current_app.logger.warning(
            f"Steward PIN failure: steward {steward.id} from IP {ip}"
        )
        return jsonify(ok=False, error=PIN_FAILURE_MESSAGE)

    # Success clears this steward's recent failures, so a steward who mistyped
    # three times and then got it right is not left one slip from a cooldown.
    PinAttempt.query.filter(
        PinAttempt.steward_id == steward.id,
        PinAttempt.success.is_(False),
    ).delete(synchronize_session=False)
    _record_pin_attempt(steward.id, ip, success=True)

    now = datetime.now(timezone.utc)
    session[SESSION_STEWARD_PIN_VERIFIED_AT] = now.isoformat()
    session[SESSION_STEWARD_ID_ELEVATED]     = steward.id
    # Absolute ceiling: activity refreshes the grace window but never past this.
    session[SESSION_STEWARD_HARD_EXPIRES_AT] = (
        now + timedelta(minutes=get_staff_pin_max_elevation_minutes())
    ).isoformat()
    if at_kiosk:
        session[SESSION_STEWARD_ELEVATED_AT_KIOSK] = True
    session.modified = True
    # The clock the browser counts down, taken from the same function every other
    # response uses. It was grace_minutes straight out of the config, which takes
    # no account of the ceiling set two lines above: with a ceiling shorter than
    # the grace the browser opened on a figure the server had never agreed to, and
    # the countdown lurched when the first response corrected it.
    return jsonify(ok=True, elevation_ms=steward_elevation_remaining_ms())


# ---------------------------------------------------------------------------
# Forced password reset (triggered by card number change via member sync)
# ---------------------------------------------------------------------------

@bp.route("/forced-reset", methods=["GET", "POST"])
def forced_reset():
    """Member must set a new password after their card number was changed.

    The member has already authenticated with their old password, but
    password_reset_required is set so they cannot proceed until they set a
    new one. No email token is involved — identity is carried by the signed
    ticket on submission, by the session on the way in, and confirmed either way
    by membership number entry.
    """
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    # The sibling of set_password, and it died the same way: gated on a session
    # key, so the page expired at PERMANENT_SESSION_LIFETIME (20 minutes) and the
    # password the member had typed went with it. Same fix, same mechanism, a
    # different salt — see the block above _ticket_serializer. This one is
    # reached by a member who has just typed their existing password correctly,
    # so being dumped back at the login screen is if anything harder to make
    # sense of here than there.
    member = None
    if request.method == "POST":
        member = _member_from_password_ticket(
            request.form.get(PASSWORD_TICKET_FIELD), TICKET_FORCED_RESET
        )

    if member is None:
        member_id = session.get("forced_reset_member_id")
        if not member_id:
            flash("That page was open too long, so it timed out before the password "
                  "was saved. Please log in again to continue.", "warning")
            return redirect(url_for("auth.login"))
        member = db.session.get(Member, member_id)

    # Applied to both routes in, so a replayed ticket lands here too: completing
    # the reset clears password_reset_required, which makes this the guard that
    # refuses a second use even before the fingerprint does.
    if not member or not member.active or not member.password_reset_required:
        session.pop("forced_reset_member_id", None)
        flash("That account is not available. Please log in again, or speak to "
              "the club if this keeps happening.", "warning")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        membership_number = request.form.get("membership_number", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        # Both re-renders echo the SUBMITTED ticket rather than minting a fresh
        # one: re-minting would restamp the clock on every rejected attempt and
        # let the page be held open past its hour indefinitely. The `or` covers a
        # form rendered before this deploy, which has no ticket to echo.
        def _again():
            return render_template(
                "auth/set_password.html", mode="forced_reset",
                ticket=(request.form.get(PASSWORD_TICKET_FIELD)
                        or _mint_password_ticket(member, TICKET_FORCED_RESET)),
            )

        if membership_number != member.card_number:
            flash("Membership number does not match.", "danger")
            return _again()

        error = _validate_password(password, confirm)
        if error:
            flash(error, "danger")
            return _again()

        member.set_password(password)
        _clear_login_failures(member)
        member.password_reset_required = False
        db.session.commit()

        session.pop("forced_reset_member_id", None)
        _do_login(member)
        return redirect(url_for("main.index"))

    return render_template(
        "auth/set_password.html", mode="forced_reset",
        ticket=_mint_password_ticket(member, TICKET_FORCED_RESET),
    )


# ---------------------------------------------------------------------------
# Account activation (first login)
# ---------------------------------------------------------------------------

@bp.route("/activate", methods=["GET", "POST"])
def activate_request():
    """Member requests an activation code by entering email and membership number."""
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        membership_number = request.form.get("membership_number", "").strip()
        member = Member.query.filter_by(
            email=email, card_number=membership_number, active=True
        ).first()

        # The response is identical whether or not the details matched — the
        # enter-code page is shown either way, and a code entered with no
        # pending member just fails with the uniform message.
        #
        # Which of the two forms they used decides nothing: the account's own
        # state picks the email — see _code_email_for. The page wording still
        # follows the FORM, deliberately, so the response stays identical
        # either way.
        _start_code_flow(member, flow="activate", send=_code_email_for(member),
                         typed_number=membership_number)
        return redirect(url_for("auth.enter_code"))

    return render_template("auth/activate_request.html")


@bp.route("/enter-code", methods=["GET", "POST"])
def enter_code():
    """Member types the 6-digit code from the activation or reset email.

    The pending member normally comes from the session, set by the request
    form, so the page asks for nothing but the code. Every attempt is counted
    in auth_code_attempt and throttled per member and per IP, mirroring the
    steward PIN route: the code is the entire emailed credential, and a
    million-combination code without a throttle is guessable in bulk.

    Fallback identification: the session is not always the same browser. A
    member who requests a code on a phone and opens the email in a mail app
    whose in-app browser has its own cookie jar — or who is helped to request
    one on somebody else's device — arrives here with no pending member, and
    every code they type is rejected without ever being compared. That is not
    hypothetical: it happened to a member on 12 Aug 2026, 95 seconds after her
    code was issued, and it read to her as "the system says my code is wrong".
    So when there is no pending member the page also asks for the email and
    membership number — the same two fields the request form asks for — and
    resolves the member from those. The code is still required, the failure
    message is still uniform, and both throttles still apply, so this hands an
    attacker nothing: they would need the email, the membership number AND a
    live code.
    """
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    flow = session.get(SESSION_AUTH_CODE_FLOW, "activate")

    def _page(**kwargs):
        """Render the page, asking for identity only when neither the session nor
        a signed ticket says who this is — including after a failure, so the
        member is not made to retype details that were already accepted.

        The ticket is what lets this page outlive the session. A member requests a
        code, leaves the tab open, goes to find the email, and comes back half an
        hour later: the session died at PERMANENT_SESSION_LIFETIME (20 minutes)
        while the code they are holding is good for an hour, and the page then
        demanded their email and membership number again. The fallback works, but
        it is a hurdle placed exactly where the whole club has to get through, and
        the twenty minutes has nothing to do with this flow — same argument, and
        same mechanism, as the two pages after it.

        A SUBMITTED ticket is echoed rather than re-minted, so a mistyped code
        cannot restamp the clock and hold the page open past the hour.
        """
        ticket = request.form.get(PASSWORD_TICKET_FIELD)
        # A ticket that no longer resolves is WORSE than no ticket at all. It
        # would suppress the identity fields — need_identity is false whenever a
        # ticket is held — while being unable to identify anyone, so a member
        # holding a perfectly good code would retry it forever against a page
        # that never asks who they are, and burn a failed attempt against their
        # IP on every try until the per-IP throttle shut them out. Drop it and
        # let the fallback do the job it exists for. Costs one signature check
        # per render.
        if ticket and _member_from_password_ticket(ticket, TICKET_PENDING_CODE) is None:
            ticket = None
        if not ticket:
            pending_id = session.get(SESSION_AUTH_CODE_PENDING)
            pending = db.session.get(Member, pending_id) if pending_id else None
            if pending and pending.active:
                ticket = _mint_password_ticket(pending, TICKET_PENDING_CODE)
        return render_template(
            "auth/enter_code.html", flow=flow,
            need_identity=not ticket,
            ticket=ticket,
            email=request.form.get("email", "").strip(),
            membership_number=request.form.get("membership_number", "").strip(),
            **kwargs,
        )

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        if not code:
            flash("Please enter the 6-digit code.", "danger")
            return _page()

        ip       = get_client_ip()
        cooldown = get_auth_code_cooldown_minutes()
        cutoff   = datetime.now(timezone.utc) - timedelta(minutes=cooldown)

        # Per-IP gate first: needs no member, so a stale-session prober is
        # stopped without any lookups.
        if ip and _code_failures_since(cutoff, ip=ip) >= get_auth_code_max_failures_per_ip():
            current_app.logger.warning(
                f"Auth code throttle: IP {ip} refused (per-IP failure limit reached)"
            )
            flash(CODE_COOLDOWN_MESSAGE.format(minutes=cooldown), "danger")
            return _page()

        # Ticket first: it is the one carrier here that outlives the session.
        member = _member_from_password_ticket(
            request.form.get(PASSWORD_TICKET_FIELD), TICKET_PENDING_CODE
        )

        if member is None:
            member_id = session.get(SESSION_AUTH_CODE_PENDING)
            if member_id:
                member = db.session.get(Member, member_id)
                if member and not member.active:
                    member = None

        # Why no member was found, for the failure log: an empty form and a
        # mistyped one need opposite help. Never the values themselves.
        unidentified_reason = ""

        # No pending member in this browser — fall back to the details typed on
        # the page. Matched exactly as the request forms match them, so a member
        # who can identify themselves there can identify themselves here. Both
        # activation and reset codes are accepted: whichever flow issued the
        # code, verifying it is what the code exists for, and first_login_complete
        # still decides what happens next on the set-password page.
        if member is None:
            fallback_email = request.form.get("email", "").strip().lower()
            fallback_number = request.form.get("membership_number", "").strip()
            if fallback_email and fallback_number:
                member = Member.query.filter_by(
                    email=fallback_email, card_number=fallback_number, active=True
                ).first()
                unidentified_reason = "email and membership number match no active member"
            elif fallback_email or fallback_number:
                unidentified_reason = ("membership number left empty" if fallback_email
                                       else "email left empty")
            else:
                unidentified_reason = "email and membership number both left empty"

        # Per-member cooldown. Requesting a fresh code deliberately does NOT
        # clear this count — only a correct entry does — or guess/re-request
        # would reset the meter forever.
        if member and _code_failures_since(cutoff, member_id=member.id) >= get_auth_code_max_failures():
            current_app.logger.warning(
                f"Auth code throttle: member {member.id} in cooldown, attempt from IP {ip}"
            )
            flash(CODE_COOLDOWN_MESSAGE.format(minutes=cooldown), "danger")
            return _page()

        if member is None or not member.verify_auth_code(code):
            _record_code_attempt(member.id if member else None, ip, success=False)
            current_app.logger.warning(
                f"Auth code failure: member {member.id if member else 'none identified (' + unidentified_reason + ')'} from IP {ip}"
            )
            flash(CODE_FAILURE_MESSAGE, "danger")
            return _page()

        # Success clears this member's recent failures, matching the steward
        # PIN route: a member who mistyped and then got it right is not left
        # one slip from a cooldown.
        AuthCodeAttempt.query.filter(
            AuthCodeAttempt.member_id == member.id,
            AuthCodeAttempt.success.is_(False),
        ).delete(synchronize_session=False)
        _record_code_attempt(member.id, ip, success=True)

        member.clear_auth_code()
        db.session.commit()

        session.pop(SESSION_AUTH_CODE_PENDING, None)
        session[SESSION_AUTH_CODE_VERIFIED] = member.id
        # Stamped here, not read from the Member row: the code is consumed by
        # clear_auth_code() above, so its own expiry is gone by the time
        # set_password runs. This is what gives that page its hour.
        session[SESSION_AUTH_CODE_VERIFIED_AT] = datetime.now(timezone.utc).isoformat()
        session.modified = True
        return redirect(url_for("auth.set_password"))

    return _page()


# ---------------------------------------------------------------------------
# The set-password ticket
#
# A signed, timestamped statement of "this member typed a correct code", carried
# in a hidden field on the set-password form rather than in the session.
#
# The session cannot do this job. Flask enforces PERMANENT_SESSION_LIFETIME when
# it LOADS the cookie -- open_session hands it to itsdangerous as max_age on
# every request, whatever the session's `permanent` flag says
# (flask/sessions.py:330) -- and that lifetime is derived from the member and
# admin idle timeouts, 20 minutes, while the emailed code is good for an hour.
# So a member reading the page slowly had their session refused on submission and
# lost the password they had typed, forty minutes before their code expired; one
# did exactly that at 16:44 on 19 Aug 2026. 89cce53 tried to escape it with
# session.permanent = False and could not: permanence governs saving, never
# loading, so the cookie still died at twenty minutes and the stamp it added
# could only ever shorten the window.
#
# The ticket carries its own hour and does not consult the session at all.
# ---------------------------------------------------------------------------

PASSWORD_TICKET_FIELD = "ticket"

# The two pages that let someone set a password without being logged in. One
# implementation with a purpose rather than two implementations: a rule that
# holds on one page and is missing from its sibling is how most of this
# codebase's real defects have looked, and this page and forced-reset are
# already on their second such divergence.
TICKET_SET_PASSWORD = "set-password"
TICKET_FORCED_RESET = "forced-reset"
# The enter-code page, one step earlier in the same funnel. This ticket does not
# authorise anything on its own — it only says which member this browser asked a
# code for, exactly what the session used to say — and the 6-digit code remains
# the credential, still throttled per member and per IP.
TICKET_PENDING_CODE = "pending-code"

# Both get the code's hour. For set-password that is the hour the email actually
# promised. Forced-reset has no emailed code and so no natural bound of its own,
# and it is deliberately given the same one: the member reached it by typing
# their existing password correctly, so the ticket is never stronger than the
# credential they already hold, and a second number here would only invite the
# two pages to drift apart again.
_TICKET_MAX_AGE_SECONDS = AUTH_CODE_EXPIRY_HOURS * 3600


def _ticket_serializer(purpose):
    """Serializer for one purpose. The purpose is in the SALT, so a ticket minted
    for one page is not a valid ticket for the other."""
    return URLSafeTimedSerializer(
        current_app.config["SECRET_KEY"], salt=f"password-ticket:{purpose}"
    )


def _password_fingerprint(member):
    """Short digest of the member's stored password hash.

    Signed into the ticket and re-checked on submission, so a ticket dies the
    moment the password it authorises is actually set: completing the flow
    changes the hash and every ticket minted against the old one stops
    validating. Without it a ticket would stay good for the rest of its hour and
    could set the password a second time. A digest and not the hash itself —
    no part of a stored credential belongs in a form field, even signed.
    """
    return hashlib.sha256((member.password_hash or "").encode()).hexdigest()[:16]


def _mint_password_ticket(member, purpose):
    """Sign a ticket authorising this member to set a password on one page."""
    return _ticket_serializer(purpose).dumps(
        {"id": member.id, "fp": _password_fingerprint(member)}
    )


def _member_from_password_ticket(raw, purpose):
    """The member a submitted ticket authorises, or None.

    max_age is checked by itsdangerous against the timestamp it signed in — the
    whole point being that this is independent of the session cookie and
    therefore of PERMANENT_SESSION_LIFETIME. SignatureExpired subclasses
    BadSignature, so one except covers both a tampered ticket and an expired
    one; neither deserves a different answer.
    """
    if not raw:
        return None
    try:
        data = _ticket_serializer(purpose).loads(raw, max_age=_TICKET_MAX_AGE_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict):
        return None
    member = db.session.get(Member, data.get("id"))
    if not member or not member.active:
        return None
    if data.get("fp") != _password_fingerprint(member):
        return None
    return member


def _session_names_someone_else(member):
    """True if this browser's code flow belongs to a member other than this one.

    A ticket is deliberately independent of the session, which is what lets the
    set-password page last the hour the email promises. Independent is not the
    same as unconditional: while the session is still there and says a DIFFERENT
    member is partway through a flow in this browser, the older ticket has been
    superseded and must not still open the page.

    Silence is not a mismatch. When neither key is present the session has
    simply gone -- the ordinary case this whole mechanism exists to survive --
    and the ticket stands on its own, as it must.
    """
    for key in (SESSION_AUTH_CODE_VERIFIED, SESSION_AUTH_CODE_PENDING):
        claimed = session.get(key)
        if claimed is not None and claimed != member.id:
            return True
    return False


@bp.route("/set-password", methods=["GET", "POST"])
def set_password():
    """Member sets their password after entering a correct code.

    Gated on the session key written by enter_code. Whether this completes an
    activation or a reset is decided by first_login_complete, exactly as the
    token routes this replaced did. No membership number field: the member
    typed it minutes ago — on the request form, or on the enter-code page if
    they identified themselves there — and the code is the emailed proof, so a
    third entry adds a hurdle, not security.
    """
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    # Both of these used to redirect in silence, which is the worst thing this
    # page can do: the member has typed a correct code, chosen a password, and
    # is dropped at the login screen with no reason given and their typing
    # gone. It fires in ordinary use — the session lasts
    # member_session_timeout_minutes (20) while the code lasts an hour, so a
    # member who reads the page slowly is bounced by a session that expired
    # forty minutes before their code did. One did exactly that at 16:44 on
    # 19 Aug 2026, 25 minutes after opening the page.
    # Two ways in, and the second is the whole point of this page's design.
    #
    # GET: the member typed a correct code seconds ago, so the session says who
    # they are, and the form goes out carrying a signed ticket that says the same
    # thing.
    #
    # POST: the TICKET identifies them, not the session — see the block above
    # _ticket_serializer for why the session provably cannot hold this page open
    # for the hour the email promises. The session is still consulted as a
    # fallback, which matters exactly once: a form rendered before this deploy
    # has no ticket field, and its owner should not be bounced for that.
    member = None
    if request.method == "POST":
        member = _member_from_password_ticket(
            request.form.get(PASSWORD_TICKET_FIELD), TICKET_SET_PASSWORD
        )
        if member is not None and _session_names_someone_else(member):
            # A newer flow has started in this browser and it belongs to a
            # different member. _start_code_flow pops the verified key to
            # guarantee that "a new request must never leave the set-password
            # page unlocked for a previous member" -- its own words -- but that
            # pop only ever reached the SESSION path, and a resolved ticket
            # skips the session path entirely. So the guarantee quietly stopped
            # holding the moment tickets arrived, on exactly the browsers the
            # club shares: the kiosk, the office PC, a household tablet.
            #
            # Refused rather than fallen through: falling through would take
            # the password typed into the OLD member's form and set it on the
            # NEW one, which is worse than either outcome it replaces.
            current_app.logger.warning(
                f"Set-password ticket refused: ticket names member {member.id} but "
                f"this browser has since started a flow for someone else, from IP "
                f"{get_client_ip()}"
            )
            flash("Someone else has since requested a code in this browser, so "
                  "that page is no longer valid. Please request a new code and "
                  "start again.", "warning")
            return redirect(url_for("auth.login"))

    if member is None:
        member_id = session.get(SESSION_AUTH_CODE_VERIFIED)
        if member_id and not _verification_is_live(session.get(SESSION_AUTH_CODE_VERIFIED_AT)):
            session.pop(SESSION_AUTH_CODE_VERIFIED, None)
            session.pop(SESSION_AUTH_CODE_VERIFIED_AT, None)
            member_id = None
        if not member_id:
            flash("That page was open too long, so it timed out before the password "
                  "was saved. Please request a new code and try again — it only "
                  "takes a moment.", "warning")
            return redirect(url_for("auth.login"))

        member = db.session.get(Member, member_id)
        if not member or not member.active:
            session.pop(SESSION_AUTH_CODE_VERIFIED, None)
            session.pop(SESSION_AUTH_CODE_VERIFIED_AT, None)
            flash("That account is not available. Please log in again, or speak to "
                  "the club if this keeps happening.", "warning")
            return redirect(url_for("auth.login"))

    mode = "activate" if not member.first_login_complete else "reset"

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        error = _validate_password(password, confirm)
        if error:
            flash(error, "danger")
            # The SUBMITTED ticket goes back out, not a fresh one. Re-minting
            # here would restamp the clock on every rejected attempt, so a
            # member mistyping their password could hold the page open past the
            # hour indefinitely. The `or` covers a form rendered before this
            # deploy, which has no ticket to echo.
            return render_template(
                "auth/set_password.html", mode=mode,
                ticket=(request.form.get(PASSWORD_TICKET_FIELD)
                        or _mint_password_ticket(member, TICKET_SET_PASSWORD)),
            )

        member.set_password(password)
        _clear_login_failures(member)
        member.password_reset_required = False
        if mode == "activate":
            member.first_login_complete = True
        db.session.commit()

        session.pop(SESSION_AUTH_CODE_VERIFIED, None)
        session.pop(SESSION_AUTH_CODE_VERIFIED_AT, None)
        session.pop(SESSION_AUTH_CODE_FLOW, None)

        if mode == "activate":
            _do_login(member)
            flash("Your account is set up. Welcome!", "success")
            return redirect(url_for("auth.pin_offer"))
        flash("Your password has been updated. Please log in.", "success")
        return redirect(url_for("auth.login"))

    return render_template(
        "auth/set_password.html", mode=mode,
        ticket=_mint_password_ticket(member, TICKET_SET_PASSWORD),
    )


@bp.route("/pin-offer", methods=["GET", "POST"])
@login_required
def pin_offer():
    """Offer the member the option to set a kiosk PIN after activation."""
    if request.method == "POST":
        choice = request.form.get("choice")
        if choice == "skip":
            flash("You can set a kiosk PIN at any time from your account settings.", "info")
            return redirect(url_for("main.index"))
        elif choice == "set":
            return redirect(url_for("auth.set_kiosk_pin"))

    return render_template("auth/pin_offer.html")


@bp.route("/set-kiosk-pin", methods=["GET", "POST"])
@login_required
def set_kiosk_pin():
    """Focused post-activation page to set a kiosk PIN.

    Kept separate from the full account settings page so a member who has just
    set their password during activation isn't also shown the 'Change password'
    form — landing there reads as if a password change is also required. Members
    can still change PIN or password later from account settings.
    """
    if current_user.is_admin:
        return redirect(url_for("main.index"))
    member = current_user._get_current_object()

    if request.method == "POST":
        if request.form.get("choice") == "skip":
            flash("You can set a kiosk PIN at any time from your account settings.", "info")
            return redirect(url_for("main.index"))
        pin     = request.form.get("pin", "").strip()
        confirm = request.form.get("confirm_pin", "").strip()
        error = _validate_pin(pin, confirm, member.card_number)
        if error:
            flash(error, "danger")
            return render_template("auth/set_kiosk_pin.html")
        member.set_kiosk_pin(pin)
        db.session.commit()
        flash("Kiosk PIN set.", "success")
        return redirect(url_for("main.index"))

    return render_template("auth/set_kiosk_pin.html")


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    """Account settings — kiosk PIN management, password change, and (for
    members holding a steward role) steward PIN change."""
    if current_user.is_admin:
        return redirect(url_for("main.index"))

    member  = current_user._get_current_object()
    steward = Steward.query.filter_by(member_id=member.id, active=True).first()

    if request.method == "POST":
        action = request.form.get("action")

        if action == "set_pin":
            pin     = request.form.get("pin", "").strip()
            confirm = request.form.get("confirm_pin", "").strip()
            error = _validate_pin(pin, confirm, member.card_number)
            if error:
                flash(error, "danger")
            else:
                member.set_kiosk_pin(pin)
                db.session.commit()
                flash("Kiosk PIN set.", "success")

        elif action == "remove_pin":
            member.kiosk_pin_hash = None
            db.session.commit()
            flash("Kiosk PIN removed.", "success")

        elif action == "change_password":
            current_pw = request.form.get("current_password", "")
            new_pw     = request.form.get("password", "")
            confirm    = request.form.get("confirm_password", "")
            # The current password is checked on the login counters
            # (login_attempt), so this form cannot be used to walk it.
            ip       = get_client_ip()
            cooldown = get_login_cooldown_minutes()
            cutoff   = datetime.now(timezone.utc) - timedelta(minutes=cooldown)
            if login_failures_since(cutoff, "login", member_id=member.id, ip=ip,
                                    match_null_ip=True) >= get_login_max_failures():
                flash(PIN_COOLDOWN_MESSAGE.format(minutes=cooldown), "danger")
            elif not member.check_password(current_pw):
                record_login_attempt("login", member.id, False, ip, success=False,
                                     subject=login_subject(member.email))
                flash("Current password is incorrect.", "danger")
            else:
                error = _validate_password(new_pw, confirm)
                if error:
                    flash(error, "danger")
                else:
                    member.set_password(new_pw)
                    _clear_login_failures(member)
                    db.session.commit()
                    flash("Password updated.", "success")

        elif action == "change_steward_pin":
            if steward is None:
                flash("You do not hold a steward role.", "danger")
            else:
                current_pin = request.form.get("current_pin", "").strip()
                new_pin     = request.form.get("pin", "").strip()
                confirm     = request.form.get("confirm_pin", "").strip()
                # The current PIN is checked on the same counters as the PIN pad
                # (pin_attempt, per steward and per IP), so this form cannot be
                # used to walk the PIN.
                ip       = get_client_ip()
                cooldown = get_staff_pin_cooldown_minutes()
                cutoff   = datetime.now(timezone.utc) - timedelta(minutes=cooldown)
                if ((ip and _pin_failures_since(cutoff, ip=ip) >= get_staff_pin_max_failures_per_ip())
                        or _pin_failures_since(cutoff, steward_id=steward.id) >= get_staff_pin_max_failures()):
                    current_app.logger.warning(
                        f"Steward PIN throttle: change refused for steward {steward.id} from IP {ip}")
                    flash(PIN_COOLDOWN_MESSAGE.format(minutes=cooldown), "danger")
                elif not steward.check_pin(current_pin):
                    _record_pin_attempt(steward.id, ip, success=False)
                    current_app.logger.warning(
                        f"Steward PIN failure: change for steward {steward.id} from IP {ip}")
                    flash("Current steward PIN is incorrect.", "danger")
                elif not new_pin.isdigit() or len(new_pin) != 6:
                    flash("PIN must be exactly 6 digits.", "danger")
                elif new_pin != confirm:
                    flash("PINs do not match.", "danger")
                else:
                    PinAttempt.query.filter(
                        PinAttempt.steward_id == steward.id,
                        PinAttempt.success.is_(False),
                    ).delete(synchronize_session=False)
                    _record_pin_attempt(steward.id, ip, success=True)
                    steward.set_pin(new_pin)
                    db.session.commit()
                    flash("Steward PIN updated.", "success")

        return redirect(url_for("auth.account"))

    return render_template("auth/account.html", member=member, steward=steward)


# ---------------------------------------------------------------------------
# Password reset (forgotten password)
# ---------------------------------------------------------------------------

@bp.route("/reset", methods=["GET", "POST"])
def reset_request():
    """Member requests a password reset code."""
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        membership_number = request.form.get("membership_number", "").strip()
        member = Member.query.filter_by(
            email=email, card_number=membership_number, active=True
        ).first()

        # The sibling of the activate form, and identical in shape: the
        # account's state picks the email, the form picks the wording. This
        # was the form that was turning members away — see _code_email_for.
        _start_code_flow(member, flow="reset", send=_code_email_for(member),
                         typed_number=membership_number)
        return redirect(url_for("auth.enter_code"))

    return render_template("auth/reset_request.html")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _authenticate(email, password, membership_number=None):
    """Return the authenticated user (AdminUser or Member), or None.

    Tries admin credentials first, then club members.
    For members, if membership_number is provided, filters by both email and
    card_number — handles shared household email addresses.
    Returns None if no matching active account is found or password is wrong.
    """
    cfg = current_app.config["APP_CONFIG"]

    # Admin — credentials in secrets.toml
    if _is_admin_email(email) and password == cfg["ADMIN_PASSWORD"]:
        return AdminUser(cfg["ADMIN_NAME"], cfg["ADMIN_EMAIL"])

    member = _login_member(email, membership_number)
    if member and member.password_hash:
        if member.check_password(password):
            return member
    else:
        _spend_hash_time(password)

    return None


def _is_admin_email(email):
    return email == current_app.config["APP_CONFIG"]["ADMIN_EMAIL"].strip().lower()


def _login_member(email, membership_number=None):
    """The active member a login form names, or None. One lookup for both the
    throttle and the password check, so the two can never disagree."""
    if membership_number:
        member = Member.query.filter_by(
            email=email, card_number=membership_number, active=True
        ).first()
    else:
        candidates = Member.query.filter_by(email=email, active=True).all()
        if len(candidates) == 1:
            member = candidates[0]
        elif len(candidates) > 1:
            # Multiple accounts share this email — membership number required.
            # The client-side JS should have revealed the field; reaching here
            # means it was bypassed, so reject silently.
            return None
        else:
            member = None
    return member


def _clear_login_failures(member):
    """Forget a member's counted wrong passwords: a correct login, or a new
    password set through a code or the account page."""
    LoginAttempt.query.filter(LoginAttempt.kind == "login",
                              LoginAttempt.member_id == member.id,
                              LoginAttempt.success.is_(False)).delete(synchronize_session=False)


_DUMMY_HASH = None


def _spend_hash_time(password):
    """Check the password against a throwaway hash, so a login naming no
    member, or one with no password, takes as long as a real check."""
    global _DUMMY_HASH
    from werkzeug.security import generate_password_hash, check_password_hash
    if _DUMMY_HASH is None:
        _DUMMY_HASH = generate_password_hash("not-a-password")
    check_password_hash(_DUMMY_HASH, password or "")


def login_subject(email):
    """The email a login typed, as a digest: the throttle's key, kept without
    storing the text people type (sometimes a password, in the wrong box)."""
    if not email:
        return None
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


def record_login_attempt(kind, member_id, is_admin, ip, success, subject=None):
    """Write one row to login_attempt. Committed at once: a failure must be
    counted even though the request goes on to return an error."""
    db.session.add(LoginAttempt(
        kind=kind, member_id=member_id, is_admin=bool(is_admin), ip=ip,
        subject=subject, created_at=datetime.now(timezone.utc), success=success,
    ))
    db.session.commit()


def login_failures_since(cutoff, kind, member_id=None, ip=None, admin=False,
                         subject=None, match_null_ip=False):
    """Failed attempts of one kind since cutoff, narrowed by whichever of
    member, IP, admin and subject are given. With match_null_ip, an unknown
    IP counts as one address (None) rather than as no filter at all."""
    q = LoginAttempt.query.filter(
        LoginAttempt.kind == kind,
        LoginAttempt.success.is_(False),
        LoginAttempt.created_at >= cutoff,
    )
    if member_id is not None:
        q = q.filter(LoginAttempt.member_id == member_id)
    if subject is not None:
        q = q.filter(LoginAttempt.subject == subject)
    if ip is not None:
        q = q.filter(LoginAttempt.ip == ip)
    elif match_null_ip:
        q = q.filter(LoginAttempt.ip.is_(None))
    if admin:
        q = q.filter(LoginAttempt.is_admin.is_(True))
    return q.count()


def _code_email_for(member):
    """The code email that fits the ACCOUNT, or None when nothing matched.

    Activation for a member who has not set a password, reset for one who has,
    whichever of the two request forms they arrived on.

    The forms used to enforce their own meaning — activate dropped anyone
    already activated, reset dropped anyone not — and a member who chose the
    wrong one was treated exactly like a member who had mistyped their
    membership number: no email, no code, and a page that said nothing was
    wrong. That is not a choice members can be expected to get right. Somebody
    who has never had a password does not think "I must activate"; they think
    "I have no password" and click "Forgotten your password?", which sits
    directly above the activation link on the login page. On 15-19 Aug 2026 six
    addresses reached the reset form and matched nobody, one of them the club's
    own, while 569 of 688 members had still never activated — the population
    that link was silently turning away.

    Sending the right email instead reveals nothing: it goes to the registered
    address, and the requester had to supply that address to get here. The page
    wording is deliberately NOT chosen this way — see the call sites.
    """
    if member is None:
        return None
    return (_send_reset_code_email if member.first_login_complete
            else _send_activation_code_email)


def _start_code_flow(member, flow, send, typed_number=None):
    """Begin (or restart) a code flow for the enter-code page.

    member is None when the request details did not match — the session pending
    key is cleared rather than set, so any code entered fails uniformly, and
    the redirect target is identical in both cases. A verified key from an
    earlier flow is always dropped: a new request must never leave the
    set-password page unlocked for a previous member.

    Resend cooldown: if a live code was emailed to this member within the last
    auth_code_resend_cooldown_minutes, no second code is minted and no second
    email is sent — the one in their inbox is still valid for the rest of its
    hour. Anyone knowing a member's email and membership number could otherwise
    bomb that inbox at the speed of a script. Suppression is invisible to the
    caller: the pending key is still set, the redirect is unchanged, and the
    enter-code page says the same thing either way, so this reveals nothing
    about whether an account exists.
    """
    # NOT permanent, reversing the earlier choice here. Permanent bound this
    # flow to PERMANENT_SESSION_LIFETIME, which is derived from the member and
    # admin idle timeouts — 20 minutes, against an email promising the code was
    # good for an hour. It bought survival of a browser restart and paid for it
    # with the far commoner case: a member who spends more than 20 minutes
    # reading the page, choosing a password and typing it, then loses the lot.
    # Non-permanent, the cookie lives as long as the browser is open, and
    # _verification_is_live ends the set-password page at the code's own hour
    # instead. The browser-restart case was already covered by the fallback
    # identification on the enter-code page, which is what a member returning in
    # a DIFFERENT browser has always needed.
    session.permanent = False
    session.pop(SESSION_AUTH_CODE_VERIFIED, None)
    session.pop(SESSION_AUTH_CODE_VERIFIED_AT, None)
    if member is not None:
        resend_cooldown = get_auth_code_resend_cooldown_minutes()
        if member.auth_code_sent_within(resend_cooldown):
            current_app.logger.info(
                f"Auth code resend suppressed: member {member.id} was sent a code "
                f"less than {resend_cooldown} minutes ago, request from IP {get_client_ip()}"
            )
        else:
            code = member.generate_auth_code()
            db.session.commit()
            # Logged BEFORE the send, and naming the member rather than the
            # address. send_email's own line masks the recipient to initial and
            # domain -- deliberately, so the log is not a copy of the
            # membership's email addresses -- but that mask can only confirm
            # which of two members a line refers to, never name one, so an
            # attempt in auth_code_attempt could not be tied back to the code
            # that provoked it. A member id can, carries less personal data than
            # the masked address did, and is the per-IP record the issue-rate
            # throttle would need. Before the send because an issued code is
            # valid whether or not the provider took the message: this line then
            # standing alone, with no 'Email sent' beside it, is itself the
            # finding.
            current_app.logger.info(
                f"Auth code issued: member {member.id} ({flow}) to IP {get_client_ip()}"
            )
            # The flow above is the FORM they used, not the email they got —
            # those differ exactly when a member picked the wrong door, which
            # used to be a silent refusal. Logged separately so the frequency
            # can be counted: grep 'cross-flow'. If it stays common, the two
            # links on the login page need rewording, not just this fallback.
            fits = "reset" if member.first_login_complete else "activate"
            if fits != flow:
                current_app.logger.info(
                    f"Auth code cross-flow: member {member.id} used the {flow} "
                    f"form and was sent the {fits} email"
                )
            send(member, code)
        session[SESSION_AUTH_CODE_PENDING] = member.id
    else:
        # Details that matched nobody. The CALLER is still told nothing -- the
        # response is identical either way, which is what stops this endpoint
        # confirming that an account exists -- but the server records the
        # membership number that was typed. Without it this line names an IP
        # and nothing else: through 17-20 Aug 2026 one address failed here six
        # times over four days, was still trying on the morning of the 20th,
        # and could not be identified at all, because a request that matches
        # nobody names nobody. A membership number identifies no one on its own
        # and is not personal data in the way an address is, and a failed one is
        # usually a digit or a transposition away from a real one -- which is
        # what turns this line into an answer rather than a puzzle.
        #
        # The EMAIL is still not recorded, deliberately. It is the identifier
        # here, and a log holding addresses typed by anyone who visits the form
        # is a different object from a log holding club membership numbers.
        # send_email's own line masks it to initial and domain for the same
        # reason. Brackets so a stray space or capital shows up, matching what
        # tools/activation_status.py prints.
        current_app.logger.info(
            f"Auth code request matched nobody ({flow}) from IP {get_client_ip()}, "
            f"membership number typed [{_safe_for_log(typed_number)}]"
        )
        session.pop(SESSION_AUTH_CODE_PENDING, None)
    session[SESSION_AUTH_CODE_FLOW] = flow
    session.modified = True


def _record_code_attempt(member_id, ip, success):
    """Write one row to auth_code_attempt. Committed immediately: a failure must
    be counted even though the request goes on to return an error."""
    db.session.add(AuthCodeAttempt(
        member_id=member_id,
        ip=ip,
        created_at=datetime.now(timezone.utc),
        success=success,
    ))
    db.session.commit()


def _code_failures_since(cutoff, member_id=None, ip=None):
    """Count failed code attempts since cutoff, for a member or from an IP."""
    q = AuthCodeAttempt.query.filter(
        AuthCodeAttempt.success.is_(False),
        AuthCodeAttempt.created_at >= cutoff,
    )
    if member_id is not None:
        q = q.filter(AuthCodeAttempt.member_id == member_id)
    if ip is not None:
        q = q.filter(AuthCodeAttempt.ip == ip)
    return q.count()


def _validate_password(password, confirm):
    """Return an error string, or None if the password is acceptable."""
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if password != confirm:
        return "Passwords do not match."
    return None


def _validate_pin(pin, confirm, card_number):
    """Return an error string, or None if the kiosk PIN is acceptable."""
    if not pin.isdigit() or len(pin) != 6:
        return "PIN must be exactly 6 digits."
    if pin != confirm:
        return "PINs do not match."
    if pin == card_number:
        return "PIN must not be the same as your membership card number."
    return None


# The code emails are deliberately link-free: the incident that prompted the
# code flow was Outlook disabling the link in a junked activation email, and a
# link-free email also scores slightly better with spam filters. The bare site
# address appears as plain text only, for a member who has closed the page.

def _send_activation_code_email(member, code):
    cfg = current_app.config["APP_CONFIG"]
    subject = f"Activate your {cfg['CLUB_SHORT_NAME']} booking account"
    body = (
        f"Hello {member.name},\n\n"
        f"You have been set up with an account on the {cfg['CLUB_NAME']} "
        f"rink booking system.\n\n"
        f"Your activation code is:\n\n"
        f"    {code}\n\n"
        f"Type this code into the code box on the booking site to set your "
        f"password. The code is valid for 1 hour. If you requested more than "
        f"one code, only the newest one works.\n\n"
        f"If you have closed the booking site, go to {cfg['BOOKING_URL']} and "
        f"choose \"Have a code? Enter it here\" to type it in.\n\n"
        f"If you did not request this, you can ignore this email.\n\n"
        + cfg["CLUB_NAME"]
    )
    _send_email(member.email, subject, body)


def _send_reset_code_email(member, code):
    cfg = current_app.config["APP_CONFIG"]
    subject = f"Reset your {cfg['CLUB_SHORT_NAME']} rink booking password"
    body = (
        f"Hello {member.name},\n\n"
        f"A password reset was requested for your booking account.\n\n"
        f"Your reset code is:\n\n"
        f"    {code}\n\n"
        f"Type this code into the code box on the booking site to set a new "
        f"password. The code is valid for 1 hour. If you requested more than "
        f"one code, only the newest one works.\n\n"
        f"If you have closed the booking site, go to {cfg['BOOKING_URL']} and "
        f"choose \"Have a code? Enter it here\" to type it in.\n\n"
        f"If you did not request this, you can ignore this email. "
        f"Your password has not been changed.\n\n"
        + cfg["CLUB_NAME"]
    )
    _send_email(member.email, subject, body)
