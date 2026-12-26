"""Azure OpenAI (the OpenAI v1 API on an Azure resource): the client, request parameters per model family, and the
batch files. Knows nothing about tasks or jobs. Secrets: AZURE_OPENAI_ENDPOINT (the
https://<resource>.openai.azure.com/openai/v1 endpoint) and AZURE_API_KEY; request parameters per model family in
config.LLM_MODELS."""
import json

import openai

import config

# Wrong key, endpoint or deployment name: a config problem, so the run stops and no job loses an attempt.
CONFIG_ERRORS = (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError)


class RequestFailed(ValueError):
    """An Azure request the API refused, with what it said. The SDK's own message is only 'Error code: 400' when the
    reply has no JSON body, which hid the cause of the first run's batch failures. A ValueError, so the queue retries it."""


class Unavailable(RequestFailed):
    """Azure couldn't be reached or answered 429/5xx (after the client's own retries): try again later, without using
    an attempt."""


class QuotaFull(RequestFailed):
    """Azure refused a batch: the deployment's enqueued-token limit is reached. Try again once open batches end."""


QUOTA_CODE = "token_limit_exceeded"
CONTENT_FILTER = "content_filter"   # the error code of a refused request, the finish_reason of a cut reply


def describe(e):
    """One line for a failed request: status, the raw response body and Azure's request ids (for a support ticket)."""
    r = getattr(e, "response", None)
    body = (getattr(r, "text", "") or "").strip()[:600] or "(empty body)"
    ids = {k: r.headers[k] for k in ("x-request-id", "apim-request-id", "x-ms-request-id")
           if r is not None and k in r.headers}
    return f"HTTP {getattr(e, 'status_code', '?')}: {body}" + (f" {ids}" if ids else "")


def client():
    endpoint, key = config.secret("AZURE_OPENAI_ENDPOINT"), config.secret("AZURE_API_KEY")
    if not (endpoint and key):
        print("No Azure OpenAI credentials: set AZURE_OPENAI_ENDPOINT and AZURE_API_KEY.")
        return None
    return openai.OpenAI(base_url=endpoint.rstrip("/") + "/", api_key=key, max_retries=3, timeout=180)


def model_params(model):
    """Request parameters for a deployment, from the longest matching LLM_MODELS prefix."""
    for prefix in sorted(config.LLM_MODELS, key=len, reverse=True):
        if model.startswith(prefix):
            return dict(config.LLM_MODELS[prefix])
    raise ValueError(f"No config.LLM_MODELS entry matches model {model}")


def enqueued_limit(model):
    """The deployment's enqueued-token limit (config.LLM_BATCH)."""
    return config.LLM_BATCH["enqueued_tokens"].get(model, config.LLM_BATCH["default_enqueued_tokens"])


def tokens(text):
    """Estimated input tokens of batch request lines (errs high)."""
    return int(len(text) / config.LLM_BATCH["chars_per_token"]) + 1


def quota_full(batch):
    """A batch Azure failed because the deployment's enqueued-token limit was reached."""
    return batch.status == "failed" and any(getattr(e, "code", None) == QUOTA_CODE
                                            for e in (batch.errors.data if batch.errors else []))


def submit_batch(cl, lines):
    """Upload JSONL request lines as a batch file and start a 24 h batch on it. Returns the batch."""
    f = None
    try:
        f = cl.files.create(file=("batch.jsonl", ("\n".join(lines) + "\n").encode()), purpose="batch")
        return cl.batches.create(input_file_id=f.id, endpoint="/chat/completions", completion_window="24h")
    except openai.APIConnectionError as e:   # timeouts included
        if f is not None:
            _delete(cl, f.id)
        raise Unavailable(f"{type(e).__name__}: {e}") from e
    except openai.APIStatusError as e:
        if f is not None:
            _delete(cl, f.id)   # uploaded, but no batch uses it
        if isinstance(e, CONFIG_ERRORS):
            raise   # the caller stops the run
        full = getattr(getattr(e, "response", None), "text", "") or ""
        if QUOTA_CODE in full:
            raise QuotaFull(describe(e)) from e
        raise (Unavailable if e.status_code == 429 or e.status_code >= 500 else RequestFailed)(describe(e)) from e


def file_text(cl, file_id):
    """A batch output or error file's raw text (JSON lines); '' without a file."""
    return cl.files.content(file_id).text if file_id else ""


def parse_lines(text):
    """JSON lines of a batch file as {custom_id: line}."""
    lines = (json.loads(l) for l in text.splitlines() if l.strip())
    return {l["custom_id"]: l for l in lines}


def read_file(cl, file_id):
    """A batch output or error file as {custom_id: line}."""
    return parse_lines(file_text(cl, file_id))


def delete_files(cl, batch):
    """Delete a finished batch's input, output and error files on Azure."""
    for file_id in (batch.input_file_id, batch.output_file_id, batch.error_file_id):
        if file_id:
            _delete(cl, file_id)


def _delete(cl, file_id):
    try:
        cl.files.delete(file_id)
    except openai.APIError:
        pass   # files expire on their own; a failed delete doesn't matter
