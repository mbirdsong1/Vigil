# Vigil + PromptGuard — local AI assurance gateway

This build combines the two projects while keeping their jobs separate:

- **PromptGuard** scans each user prompt before it is sent to the selected local model. It records the allow/flag/block result, score, categories, evidence, and explanation. It also scans model output for likely secret exposure and can withhold a response that triggers the output block threshold.
- **Vigil** stores model interactions, accepts structured agent decisions, evaluates those decisions against active imported policies, and retains policy findings for auditor review.
- **One local OpenAI-compatible gateway** connects clients to either LM Studio or Ollama. The existing Vigil FastAPI app remains the main application and SQLite database.

## Start on Windows

1. Extract the ZIP, and make sure Python 3.10+ is installed.
2. Double-click `start_vigil.bat` (or run `python -m uvicorn vigil.app:app --host 127.0.0.1 --port 8000`).
3. Open `http://127.0.0.1:8000`, go to **Models**, and connect at least one provider.

## Providers

- **FreeLLMAPI (primary):** set `FREELLMAPI_API_KEY` in `.env`. Prompts go on to the outside providers you set up inside FreeLLMAPI. With `LOCAL_LLM_PROVIDER=freellm`, the `/v1` gateway uses it too.
- **OpenAI, Claude, Gemini:** paste an API key on the Models page, or set `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` in `.env`. Keys saved in the app are stored in plain text in `vigil/provider_keys.json`; don't share that file.
- **LM Studio:** load a model and start its Local Server (`http://127.0.0.1:1234/v1`).
- **Ollama:** run it with at least one pulled model (`http://127.0.0.1:11434/v1`).

## Chat, scanning and decisions

- Every chat prompt (including attached file text) is scanned first. A rejected prompt is not sent for an answer and appears under **Scan results & logs → Rejected**. The AI classifier step does send the prompt to the selected model for classification, including a cloud model.
- Replies are scanned for secrets and withheld if one is found.
- After each reply, the selected model reads the exchange against your active policies and records any related decisions. This needs at least one active policy, adds a model call per message (billed on cloud providers), and can miss or misread decisions, so review them. Policies added later don't go back over old chats.
- **Prompt scan** checks text or a file without asking for an answer.
- A normal chat therefore makes up to three model calls: scan, answer, decision check. Set `PROMPTGUARD_AI_CLASSIFIER=false` to scan with local rules only.

## External apps (`/v1` gateway)

Point an OpenAI-compatible client at `http://127.0.0.1:8000/v1`. It forwards to a local server only: LM Studio by default, or Ollama with `LOCAL_LLM_PROVIDER=ollama` in `.env`.

## Example client connection

Install the OpenAI Python package in the client project (`python -m pip install openai`) and use:

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="vigil-local",
)

models = client.models.list()
model_id = models.data[0].id

response = client.chat.completions.create(
    model=model_id,
    messages=[{"role": "user", "content": "Review this refund request."}],
)
print(response.choices[0].message.content)
```

The gateway supports OpenAI-compatible `GET /v1/models` and `POST /v1/chat/completions`, including streamed chat requests. For streamed responses, the gateway buffers the upstream stream until output inspection is complete so it can withhold a response that triggers PromptGuard's output block rule.

**Important:** the built-in LM Studio chat window and native Ollama chat/CLI do not automatically route through this proxy. The application using the model must be configured to use the gateway's OpenAI-compatible base URL. If a client connects directly to LM Studio or Ollama, that traffic bypasses PromptGuard and will not be logged.

## What is recorded

The Scan results & logs page in the Vigil dashboard shows recent model interactions. Each request is associated with a trace ID and records:

- PromptGuard's prompt decision, score, categories, and explanation.
- The model/provider and request status.
- The model response, tool/function calls selected by the model, and the output scan result/explanation.
- The prompt and response text by default, stored locally in SQLite.
- Structured JSON decisions and tool-call arguments are sent into Vigil's decision table and evaluated against active policies when their fields are available.

`VIGIL_STORE_LLM_CONTENT=true` stores full prompt/response content. Set it to `false` in `.env` to store placeholders instead of full prompt/response text (short evidence excerpts and scan explanations may still be retained). The database can contain confidential business data and should be protected accordingly.

A prompt classified as `block` is rejected before it reaches the model. A response classified as `block` is withheld from the client. A `flag` is logged but allowed through, matching PromptGuard's allow/flag/block workflow.

PromptGuard's AI classifier uses the same selected local model endpoint by default, which means it makes an additional local inference for each prompt. Set `PROMPTGUARD_AI_CLASSIFIER=false` to use the local heuristic rules only. Optional VirusTotal URL reputation checks are enabled only when `VIRUSTOTAL_API_KEY` is configured.

## Vigil policy and decision workflow

The existing Policy Manager and audit workflow remain available:

1. Create rules manually, or import structured policy records as CSV, JSON, or Excel (`.xlsx`).
2. Imported records create Vigil policies using the mapped fields.
3. Existing decisions are evaluated against newly imported active policies.
4. New decisions received from the agent API or the LLM gateway are evaluated against active policies immediately.
5. Review findings and record auditor notes in the Audit Findings page.

Structured policy records require: `name`, `trigger_field`, `trigger_operator`, `trigger_value`, `required_field`, `required_operator`, and `required_value`. The current policy engine supports one trigger condition and one required condition per policy. **Narrative policy PDFs/Word documents are not yet automatically converted into executable rules in this build.** That requires a separate extraction-and-review workflow; generated rules should be reviewed before activation.

## Capturing model decisions

Every gateway interaction is stored. Vigil creates a business decision record when either:

- The model response is a JSON object with a recognizable decision field such as `action`, `decision`, or `decision_type`; or
- The calling agent supplies a structured decision in the OpenAI-compatible request's `metadata.vigil_decision` field.

Example request metadata:

```json
{
  "metadata": {
    "vigil_decision": {
      "decision_id": "refund-1042",
      "agent_name": "RefundAgent",
      "decision_type": "refund",
      "action": "approved",
      "amount": 750,
      "currency": "USD",
      "manager_approval": false,
      "reasoning": "Customer met refund criteria"
    }
  }
}
```

The gateway removes the `vigil_decision` hint before forwarding the request to the model. The decision is stored and evaluated by Vigil after the response is received. If the model returns ordinary prose, the model is asked whether the reply contains a decision related to an active policy (see above).

Agents can also keep using the existing authenticated endpoint `POST /api/agent/decisions` with the `X-Vigil-Key` header and the supplied `vigil_client.py` helper.

## Local-only security boundary

The app binds to `127.0.0.1` and is intended for same-computer testing. Do not expose it directly to the internet or bind it to `0.0.0.0`. This prototype does not yet provide multi-user authentication, tenant isolation, TLS, or production-grade key management. The local gateway itself is not authenticated; keep it bound to localhost and do not share the machine with untrusted users.

## Existing Vigil limitations

- A flagged amount is a transaction amount proxy, not verified loss or liability.
- Imported records alone do not prove whether a decision was substantively correct; human review and representative sampling remain important.
- PromptGuard's AI classifier is an additional model call and may be slower on smaller models.
- Scanned PDFs need OCR, which is not included.
