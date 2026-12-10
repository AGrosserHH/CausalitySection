"""One-use, session-bound approval for the exact outgoing completion payload."""
import ipaddress
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ValidationError
from .core import digest, json_ready
from .models import LLMPermit
from .runtime import current_request
from .service import WorkspaceError


class ConsentRequired(Exception):
    def __init__(self, preview):
        super().__init__("Review the outgoing LLM request before sending it.")
        self.preview = preview


def _is_this_machine(host):
    # host.docker.internal is how a container reaches the computer it runs on.
    if host in {"localhost", "host.docker.internal"} or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def llm_destination():
    """Where reviewed requests go, in words a person can check before approving one."""
    parts = urlsplit(settings.OPENAI_BASE_URL)
    host = (parts.hostname or "").lower()
    # Rebuilt from its parts so credentials embedded in a URL are never shown or exported.
    location = f"[{host}]" if ":" in host else host
    if parts.port:
        location = f"{location}:{parts.port}"
    endpoint = f"{parts.scheme}://{location}{parts.path}"
    if host == "api.openai.com":
        return {"kind": "openai", "endpoint": endpoint, "label": "OpenAI API",
            "notice": "store=false is requested. Provider processing, security logs and retention are governed by your provider account terms; this is not a zero-retention guarantee."}
    if _is_this_machine(host):
        return {"kind": "this_machine", "endpoint": endpoint, "label": f"Model server on this machine ({location})",
            "notice": "The request goes to a model server on the computer that runs aitiolin, not to an outside provider. What that server logs or forwards depends on how it is set up."}
    return {"kind": "other", "endpoint": endpoint, "label": f"{location} (OpenAI-compatible endpoint)",
        "notice": f"The request goes to {location}. Whether that is a server you run or an outside provider, and how it processes, logs and retains requests, depends on that service; aitiolin cannot verify it."}


def llm_problem():
    """Why LLM assistance cannot run, or '' when it is configured."""
    if llm_destination()["kind"] == "openai" and not settings.OPENAI_API_KEY:
        return ("OPENAI_API_KEY is not configured on the server. Set it, or point OPENAI_BASE_URL "
                "at a local model server.")
    if not settings.OPENAI_MODEL:
        return "No LLM model is configured on the server. Set OPENAI_MODEL to a model your endpoint serves."
    return ""


def llm_configured():
    return not llm_problem()


def reviewed_completion(client, **kwargs):
    request = current_request.get()
    if request is None or not hasattr(request, "workspace"):
        raise WorkspaceError("LLM calls require a private workspace and explicit payload review.", 403)
    if request.headers.get("X-Aitiolin-LLM-Mode", "off") != "review":
        raise WorkspaceError("LLM access is disabled. Enable reviewed LLM requests in the privacy panel.", 403)
    destination = llm_destination()
    if destination["kind"] == "openai":
        # An OpenAI API option. Other servers may reject a field they do not know.
        kwargs["store"] = False
    outgoing = json_ready(kwargs)
    payload_hash = digest(outgoing)
    token = request.headers.get("X-Aitiolin-LLM-Approval", "")
    permit = None
    if token:
        try:
            permit = LLMPermit.objects.filter(pk=token, workspace=request.workspace,
                operation=request.workspace_operation, payload_hash=payload_hash, used=False,
                expires_at__gt=timezone.now()).first()
        except (ValueError, TypeError, ValidationError):
            permit = None
    if permit and LLMPermit.objects.filter(pk=permit.pk, used=False).update(used=True):
        return client.chat.completions.create(**kwargs)
    LLMPermit.objects.filter(workspace=request.workspace, expires_at__lte=timezone.now()).delete()
    permit = LLMPermit.objects.create(workspace=request.workspace, operation=request.workspace_operation,
        payload_hash=payload_hash, expires_at=timezone.now() + timedelta(minutes=2))
    raise ConsentRequired({"approval_token": str(permit.pk), "payload_sha256": payload_hash,
        "provider": destination["label"], "endpoint": destination["endpoint"],
        "destination_kind": destination["kind"], "payload": outgoing, "expires_in_seconds": 120,
        "policy": "Variable names and supplied modeling context only; the app does not attach dataset rows or profiling statistics. Context and variable names may themselves be sensitive.",
        "provider_notice": destination["notice"]})
