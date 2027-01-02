"""Server-side proof that an Agent turn answers its authenticated sender."""

import logging

logger = logging.getLogger(__name__)


def _fail(reason: str) -> bool:
    logger.info("human_chat_turn verified=false reason=%s", reason)
    return False


async def verified_human_chat_turn(incoming, message, repository, run, *,
                                   sender_user_id, session_id, new_message):
    user = str(sender_user_id or "")
    session = str(session_id or "")
    if not user or user == "default_user":
        return _fail("missing_or_default_user")
    if not session:
        return _fail("missing_session")
    if str(getattr(incoming, "user_id", None) or "") != user:
        return _fail("incoming_user_mismatch")
    if str(getattr(incoming, "session_id", None) or "") != session:
        return _fail("incoming_session_mismatch")
    for key in ("job_id", "step_id", "attempt_id", "strict_project_scope"):
        if getattr(incoming, key, None):
            return _fail(f"incoming_{key}_present")
    message_id = str(getattr(message, "id", None) or "")
    if not message_id:
        return _fail("missing_message")
    if str(getattr(message, "session_id", None) or "") != session:
        return _fail("message_session_mismatch")
    if getattr(message, "role", None) != "user":
        return _fail("message_role_not_user")
    if getattr(message, "sender_type", None) != "user":
        return _fail("message_sender_type_not_user")
    if str(getattr(message, "sender_id", None) or "") != user:
        return _fail("message_sender_id_mismatch")
    if not isinstance(run, dict):
        return _fail("missing_run")
    if str(run.get("user_id") or "") != user:
        return _fail("run_user_mismatch")
    if str(run.get("session_id") or "") != session:
        return _fail("run_session_mismatch")
    if run.get("run_type") != "chat_turn":
        return _fail("run_type_not_chat_turn")
    for key in ("parent_run_id", "job_id", "step_id", "attempt_id", "work_item_id", "work_item_attempt"):
        if run.get(key):
            return _fail(f"run_{key}_present")
    trigger = str(run.get("trigger_message_id") or "")
    if trigger and trigger != message_id:
        return _fail("run_trigger_message_mismatch")
    if not trigger and not new_message:
        return _fail("missing_run_trigger_message")
    if not bool(await repository.user_has_session_access(session, user)):
        return _fail("session_access_denied")
    logger.info("human_chat_turn verified=true")
    return True
