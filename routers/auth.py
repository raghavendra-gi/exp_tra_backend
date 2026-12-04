import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

import password_reset
from deps import get_db, get_current_user, CurrentUser, clear_user_cache
from mailer import send_reset_email, send_password_changed_email
from security import verify_password, create_access_token, hash_password
from schemas import (
    LoginRequest, TokenResponse, UserOut,
    ForgotPasswordRequest, ResetPasswordRequest, MessageOut,
)
import models

log = logging.getLogger("uvicorn.error")

router = APIRouter()

# NOTE: the public /register endpoint was removed. It let anyone on the internet create
# an employee account. Users are now created only by the Accounts team (POST /api/users).


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    # Letter case is ignored ("Accounts" == "accounts"). The token keeps the stored spelling.
    uname = payload.username.strip().lower()
    user = db.query(models.User).filter(func.lower(models.User.username) == uname).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect username or password")

    token = create_access_token({"sub": user.username, "role": user.role})
    return TokenResponse(access_token=token, user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(current_user: CurrentUser = Depends(get_current_user)):
    return current_user


# ───────── Forgot password: e-mailed 6-digit code AND link ─────────
# Both public (no sign-in). Failures are always 400, never 401, because the frontend treats
# any 401 as "session expired" and signs the person out.

@router.post("/forgot-password", response_model=MessageOut)
def forgot_password(
    payload: ForgotPasswordRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Always answers the same text, whether or not the account exists or has an e-mail address,
    so this cannot be used to find out which usernames are real.
    """
    user = password_reset.find_user(db, payload.identifier)
    # The person always gets the same answer. The REASON nothing was sent goes to the server log only
    # (masked, never the code), so whoever runs the server can find out why an e-mail did not arrive.
    if not user:
        log.info("[reset] request for '%s': no account has that username or e-mail - nothing sent",
                 password_reset.mask_identifier(payload.identifier))
    elif not user.email:
        log.info("[reset] request for account #%s: the account has no e-mail address saved - nothing sent", user.id)
    else:
        issued = password_reset.issue(db, user)        # None = asked too often: send nothing
        if not issued:
            log.info("[reset] account #%s: asked too often (one e-mail per %s s, at most %s per hour) - nothing sent",
                     user.id, password_reset.RESEND_COOLDOWN_SECONDS, password_reset.MAX_REQUESTS_PER_HOUR)
        else:
            code, link_token = issued
            log.info("[reset] account #%s: code created, e-mailing %s", user.id, password_reset.mask_identifier(user.email))
            # After the response is sent, so the answer is not slowed down by the mail call.
            background.add_task(send_reset_email, user.email, user.display_name, code, link_token)
    return MessageOut(message=password_reset.GENERIC_REQUEST_MESSAGE)


@router.post("/reset-password", response_model=MessageOut)
def reset_password(
    payload: ResetPasswordRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # Check the password first: a typo here must not use up the person's code.
    problem = password_reset.password_problem(payload.new_password)
    if problem:
        raise HTTPException(status_code=400, detail=problem)

    if payload.token:
        user = password_reset.claim_with_link(db, payload.token)
    elif payload.identifier and payload.code:
        code = "".join(ch for ch in payload.code if ch.isdigit())     # "123 456" and "123-456" work too
        user = password_reset.claim_with_code(db, payload.identifier, code)
    else:
        raise HTTPException(status_code=400, detail="Enter the code from the e-mail, or use the link")

    if not user:
        raise HTTPException(status_code=400, detail=password_reset.INVALID_MESSAGE)

    # The request is already marked used (not yet saved); save it together with the new password.
    user.password_hash = hash_password(payload.new_password)
    password_reset.void_all_for(db, user.id)
    db.commit()
    clear_user_cache()

    if user.email:
        background.add_task(send_password_changed_email, user.email, user.display_name)
    return MessageOut(message="Password updated. You can now sign in with the new password.")
