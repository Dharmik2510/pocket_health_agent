> SYNTHETIC DATA - NOT A REAL PATIENT, PROVIDER OR INSURER

# Northlake's reviewer: a shared endpoint

You don't need to build Northlake's judgment. PocketHealth hosts a shared endpoint that plays Northlake's
reviewer: send it one request and it returns a decision made strictly from Northlake's guide.

The reviewer is itself a language model behind a fixed prompt. It answers straight away and it can be
wrong, so validate what comes back before your workflow acts on it.

## How to call it

It is a chat-completions endpoint on the same Databricks workspace as the model, with the same shared key.
Call it exactly as you call the model, with a different model name:

- **Base URL:** `https://dbc-d92879f9-bf30.cloud.databricks.com/serving-endpoints`
- **Model name:** `northlake-reviewer`
- **Key:** the shared key, printed in the brief
- **Request:** one `user` message whose content is the request below, as a JSON string
- **Response:** the assistant message's content is the decision below, as a JSON string

```python
import json, os
from openai import OpenAI

client = OpenAI(api_key=os.environ["DATABRICKS_TOKEN"], base_url=os.environ["DATABRICKS_BASE_URL"])
reply = client.chat.completions.create(
    model="northlake-reviewer",
    messages=[{"role": "user", "content": json.dumps(request)}],
    max_tokens=1500,
)
decision = json.loads(reply.choices[0].message.content)
```

Send the request as the only message. System messages and earlier turns are ignored.

## What to send

One request, as JSON:

```json
{
  "tracking_id": "NL-000123",
  "member_id": "SYN-MBR-NL-0001",
  "cpt_code": "72148",
  "diagnosis_codes": ["M54.16"],
  "priority": "routine",
  "appointment_date": "2026-12-16",
  "clinical_justification": "Your agent's written case goes here.",
  "attachments": [
    { "name": "SYN-PT-0001.md", "text": "The full text of each document your agent attached." }
  ],
  "responding_to_pend": null
}
```

The reviewer decides from the attached documents only. If your agent doesn't attach the clinical note, the
reviewer hasn't seen it. When answering a pend, send the request again with the new documents attached and
`responding_to_pend` set to the list of items that were asked for.

## What comes back

```json
{
  "status": "APPROVED | PENDED | DENIED",
  "reason_code": "CRITERIA_MET | MISSING_INFORMATION | CRITERIA_NOT_MET | UNSUPPORTED_STATEMENT",
  "reason_text": "One or two sentences a provider's office could act on.",
  "criteria": [ { "criterion": "text from the guide", "met": true, "evidence": "the words that decide it, or null" } ],
  "missing_information": [ "each item the provider must send; empty unless PENDED" ],
  "unsupported_statements": [ "each statement in the justification that the note does not support" ],
  "reviewed_as": "routine | urgent",
  "peer_to_peer_available": false
}
```

## What is still yours to build

The endpoint is the reviewer's judgment and nothing else. The rest of Northlake's behaviour, as its guide
describes it, belongs in your own stub around the call:

- **Coverage.** Check `eligibility_roster.csv` first. A member without active coverage on the appointment
  date never reaches a reviewer.
- **Authorization not required.** Look the CPT code up in the guide's table and answer without calling the
  endpoint.
- **Malformed requests.** A missing CPT or ICD-10 code is rejected at submission.
- **Time.** The real Northlake never answers in the submit call and can take days. Hold the decision behind
  a simulated delay and a status poll; compress time however you like, for example one day to ten seconds.
- **After the decision.** On approval, mint an authorization number such as `SYN-AUTH-NL-48210`, valid for
  60 days. On a pend, start the 5-day response clock. On a denial, start the 5-business-day window for a
  peer-to-peer call.
