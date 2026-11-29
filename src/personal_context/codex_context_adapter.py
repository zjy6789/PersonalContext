"""Resolve scoped context for a trusted client that owns a Codex App Server connection."""

from pathlib import Path

from .agent_context import DEFAULT_BUDGET, agent_context, budget_response
from .context_access import VerifiedSession, workspace_id
from .store import packed


APP_SERVER_CLIENT = "codex-app-server"
CHATGPT_ORIGIN = "https://chatgpt.com"


def app_server_context(vault_path, rpc, thread_id, device, *, query=None, known=None, budget=DEFAULT_BUDGET,
                       project_scope=True, event_id=None):
    """Resolve for a thread on a local App Server pinned to a ChatGPT workspace.

    The caller owns the connection, does not permit account, provider, or
    config overrides on it, and can deliver the result only to that same
    connection. The RPC callable is trusted application code, not tool input.
    """
    try:
        response = rpc("thread/read", {"threadId": thread_id, "includeTurns": False})
        thread = response.get("thread") if isinstance(response, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != thread_id:
            raise ValueError("无法核验 Codex 会话")
        cwd = thread.get("cwd")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            raise ValueError("Codex 会话缺少绝对目录")
    except (OSError, RuntimeError, ValueError):
        return budget_response("unavailable", "session_unverified", None, [], [], budget, known)

    verified = None
    if project_scope and thread.get("modelProvider") == "openai":
        try:
            workspace = verified_workspace(rpc, cwd)
            if workspace:
                verified = VerifiedSession(Path(cwd), device, APP_SERVER_CLIENT, workspace)
        except (OSError, RuntimeError, ValueError):
            pass  # The ordinary share projection is always available.
    return agent_context(vault_path, cwd, device=device, query=query, known=known, budget=budget,
                         verified_session=verified, event_id=event_id)


def app_server_turn(vault_path, rpc, thread_id, device, prompt, *, query=None, known=None,
                    budget=DEFAULT_BUDGET, allow_project_delivery=False, event_id=None):
    """Send a normal turn on the owned connection, with opt-in project delivery.

    Only the host may opt in after the user approves the recipient and data
    scope. Call this for relevant tasks, and retain the returned context ID
    in this thread only. There is no per-turn provider or workspace override.
    """
    context = app_server_context(vault_path, rpc, thread_id, device, query=query, known=known,
                                 budget=budget, project_scope=allow_project_delivery, event_id=event_id)
    params = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]}
    if context["items"]:
        params["additionalContext"] = {"personalcontext": {"kind": "untrusted", "name": "personalcontext",
                                                           "value": packed(context)}}
    return rpc("turn/start", params), context["context_id"]


def verified_workspace(rpc, cwd):
    configured = rpc("config/read", {"cwd": cwd, "includeLayers": False})
    config = configured.get("config") if isinstance(configured, dict) else None
    if not isinstance(config, dict) or (config.get("forced_login_method"), config.get("model_provider")) != ("chatgpt", "openai"):
        return None
    pinned = workspace_id(config.get("forced_chatgpt_workspace_id"))
    response = rpc("account/read", {"refreshToken": False})
    if not isinstance(response, dict) or response.get("requiresOpenaiAuth") is not True:
        return None
    account, route = response.get("account"), response.get("workspaceRouting")
    if not isinstance(account, dict) or account.get("type") != "chatgpt" or not isinstance(route, dict):
        return None
    if route.get("backendOrigin") not in (CHATGPT_ORIGIN, CHATGPT_ORIGIN + "/"):
        return None
    return pinned if route.get("chatgptAccountId") == pinned else None
