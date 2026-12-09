> SYNTHETIC DATA - NOT A REAL PATIENT, PROVIDER OR INSURER
> Criteria are simplified for this exercise and are not real medical policy.

# Northlake Health Plan: prior authorization guide for imaging

## How to submit

- Channel: REST API only. There is no portal or fax route.
- Submit a request, receive a tracking ID, then poll for the decision. Decisions are never returned in the
  submit call.
- Rate limit: 30 calls a minute per provider group, across all endpoints. Over the limit you get HTTP 429
  with a `Retry-After` header.
- The submit endpoint accepts an idempotency key. Re-sending the same key returns the original tracking ID.
- Status values: `RECEIVED`, `IN_REVIEW`, `PENDED`, `APPROVED`, `DENIED`.

## Decision times

- Routine: usually 1 to 3 calendar days, at most 7.
- Urgent: at most 72 hours. Urgent requests need a clinician's statement of why waiting would harm the
  patient.
- A `PENDED` request does not stop the clock on your side: the appointment date still stands. You have
  5 calendar days to respond before the request is closed as denied.

## Which procedures need authorization

| CPT | Procedure | Authorization |
| --- | --- | --- |
| 70551, 70553 | MRI brain | Required |
| 72141, 72148 | MRI cervical or lumbar spine | Required |
| 73221, 73721 | MRI shoulder or knee | Required |
| 78815 | PET/CT | Required |
| 71271 | Low-dose CT lung cancer screening | Required |
| 74160, 74177 | CT abdomen, or abdomen and pelvis | Not required |
| 70450 | CT head | Not required |

## Medical-necessity criteria

**MRI spine (72141, 72148).** Either:

- at least 6 weeks of documented conservative treatment in the last 6 months (physiotherapy or prescription
  medication, with dates), and symptoms that persist; or
- a red flag: progressive weakness, loss of bowel or bladder control, history of cancer, suspected
  infection, or significant trauma.

**MRI brain (70551, 70553).** Headache alone does not qualify. One of: a new neurological deficit, a new
seizure, suspected demyelinating disease, a known tumour under follow-up, or headache with a red flag
(sudden severe onset, new headache after age 50, a changing pattern, worse lying down).

**MRI shoulder or knee (73221, 73721).** Either:

- an X-ray of the joint in the last 60 days and at least 4 weeks of conservative treatment; or
- an acute injury with a locked joint or a suspected complete tear, with an X-ray in the last 60 days.

**PET/CT (78815).** A cancer diagnosis confirmed by biopsy. The pathology report must be attached. State
whether the scan is for initial staging or restaging.

**Low-dose CT lung screening (71271).** All of: age 50 to 80; at least 20 pack-years of smoking, stated as
a number; currently smoking or quit within the last 15 years; no symptoms of lung cancer; a documented
screening discussion with the patient.

## What to send

- Member ID, CPT code, at least one ICD-10 code, ordering provider, appointment date
- A clinical justification, with the clinical note attached
- For an X-ray the criteria name: either the report, or its date and result stated in the clinical note
- For pathology: the report itself, always

Requests with a missing or invalid CPT or ICD-10 code are rejected at submission with HTTP 422.

## Denials

- Every denial carries a reason code and text.
- The ordering provider may request a peer-to-peer call within 5 business days of a denial.
- Approved authorizations are valid for 60 days and for the exact CPT code approved.
