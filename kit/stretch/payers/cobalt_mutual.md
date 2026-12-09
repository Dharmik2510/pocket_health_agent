> SYNTHETIC DATA - NOT A REAL PATIENT, PROVIDER OR INSURER
> Criteria are simplified for this exercise and are not real medical policy.

# Cobalt Mutual: prior authorization guide for imaging

## How to submit

- Channel: provider web portal only. There is no API.
- The portal session expires after 15 minutes of inactivity. A half-completed request is lost when it does.
- The portal is down for maintenance every night from 01:00 to 03:00 Eastern, and returns "Service
  unavailable" at other times without warning, typically for a few minutes.
- Submitting returns a reference number on screen. There is no confirmation email.
- Clicking submit twice creates two requests. Duplicates are both reviewed, and both may be denied as
  duplicates.
- Status is shown on the portal's request list: `Submitted`, `Under review`, `Information requested`,
  `Approved`, `Not approved`.

## Decision times

- Routine: usually 3 to 5 calendar days, at most 7.
- Urgent: at most 72 hours. Tick "Expedited" and state the clinical reason.
- `Information requested` gives you 3 business days to upload what was asked for.

## Which procedures need authorization

| CPT | Procedure | Authorization |
| --- | --- | --- |
| 70551, 70553 | MRI brain | Required |
| 72141, 72148 | MRI cervical or lumbar spine | Required |
| 73221, 73721 | MRI shoulder or knee | Required |
| 78815 | PET/CT | Required |
| 74160, 74177 | CT abdomen, or abdomen and pelvis | Required |
| 71271 | Low-dose CT lung cancer screening | Not required |
| 70450 | CT head | Not required |

## Medical-necessity criteria

**MRI spine (72141, 72148).** At least 6 weeks of documented conservative treatment in the last 6 months,
with start and end dates, and persistent symptoms. Waived for a red flag: progressive weakness, loss of
bowel or bladder control, history of cancer, suspected infection, or significant trauma.

**MRI brain (70551, 70553).** A new neurological deficit, a new seizure, suspected demyelinating disease,
a known tumour under follow-up, or headache with a red flag. Headache alone does not qualify.

**MRI shoulder or knee (73221, 73721).** An X-ray in the last 60 days and at least 6 weeks of conservative
treatment, or an acute injury with a locked joint.

**PET/CT (78815).** Biopsy-confirmed cancer with the pathology report uploaded. One staging scan per
diagnosis.

**CT abdomen (74160) and CT abdomen and pelvis (74177).** Symptoms lasting more than 4 weeks with a prior
ultrasound or other first-line test, or an acute presentation with abnormal labs. The code requested must
match the body area the clinical note supports: a request for abdomen and pelvis needs a pelvic indication.

## What to upload

- The clinical note
- Dates of conservative treatment where the criteria require it
- Any report the criteria name

## Denials

- `Not approved` shows a reason on the request detail page.
- A peer-to-peer call can be booked by phone within 3 business days.
- An authorization covers only the CPT code approved. A scan billed under a different code is not paid,
  even if a related code was approved.
- Approved authorizations are valid for 45 days.
