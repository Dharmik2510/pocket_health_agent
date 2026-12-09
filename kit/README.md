> SYNTHETIC DATA - NOT A REAL PATIENT, PROVIDER OR INSURER

# Prior authorization domain kit

Domain material for the prior authorization case study. It contains no code. The Temporal setup, the
workflow and the agent are yours to build. Northlake's reviewer is provided as a shared endpoint; the
rest of the insurer's behaviour is yours to stub.

Everything here is invented. Patients are identified only by a reference such as `SYN-PT-0001`. The
insurers do not exist and their criteria are simplified. Do not add real patient data.

Treat today as **Tuesday 2026-12-08**. All times are Eastern.

## Model access

Both models are on one Databricks workspace and use the OpenAI-compatible chat completions API.

| | |
| --- | --- |
| Base URL | `https://dbc-d92879f9-bf30.cloud.databricks.com/serving-endpoints` |
| Your agent's model | `buildnight-sonnet` (Claude Sonnet) |
| Northlake's reviewer | `northlake-reviewer` (see `core/payers/northlake_reviewer_endpoint.md`) |
| Key | One shared key, printed in the brief |

Read the key from an environment variable, and keep it out of git and out of what you submit. The key is
for your agent's model calls and the reviewer. Use your own tools for coding help: the budget and rate
limit are shared by the room.

## Start with `core/`

One intake channel (the EHR order feed) and one insurer (Northlake Health Plan).

| Path | What it is |
| --- | --- |
| `core/orders/ehr_orders.json` | Six messages from the EHR order feed, covering five imaging orders |
| `core/chart_notes/` | The clinical note behind each order |
| `core/payers/northlake_health_plan.md` | Northlake's guide: how to submit, decision times, what needs authorization, criteria, denials |
| `core/payers/eligibility_roster.csv` | Coverage dates per member, for stubbing a coverage check |
| `core/payers/northlake_reviewer_endpoint.md` | How to call the shared endpoint that plays Northlake's reviewer, and what is still yours to stub |
| `glossary.md` | Terms you'll meet in the files |

The five orders end five different ways. Some can be automated end to end; others should stop and ask a
person. Deciding which is part of the exercise.

`clinical_note_ref` paths in the feed are relative to the folder the feed sits in.

## `stretch/`, if you have time

| Path | What it is |
| --- | --- |
| `stretch/orders/ehr_orders.json` | Four more EHR orders, for two other insurers |
| `stretch/faxes/` | Four faxed referrals as PDFs. Two have a text layer; two are scanned images. They carry no order ID |
| `stretch/worklist/scheduling_worklist_2026-12-08.csv` | The nightly scheduling export: all fifteen upcoming appointments, core ones included |
| `stretch/chart_notes/` | Clinical notes for the stretch patients who have one on file |
| `stretch/payers/` | Cobalt Mutual (web portal only) and Tamarack Community Care (fax only), plus their coverage roster |

The stretch data is messier: an appointment may appear as an EHR order, as a fax, or as neither, and each
insurer is reached a different way and fails a different way.
