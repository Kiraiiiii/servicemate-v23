# Test run `round2`

Started 2026-12-11 13:54. Model `A`, NLU `few_shot`, agent prompt `agent_system_v2`, short-term memory `window`.

**88/100 cases passed** (188 turns, 203 LLM calls).

Cost: $0.0046 total, $0.000025 per turn. Latency per turn: median 2242 ms, p95 7389 ms.

| Category | Passed | Cases |
|---|---|---|
| booking | 9/10 | T029, T030, T031 ✗, T032, T033, T034, T035, T036, T037, T038 |
| business_rules | 5/7 | T054, T055, T056, T057, T058, T059 ✗, T060 ✗ |
| cancel | 5/6 | T039, T040, T041, T042, T043, T044 ✗ |
| conversation_control | 3/4 | T097, T098 ✗, T099, T100 |
| faq | 7/7 | T001, T002, T003, T004, T005, T006, T007 |
| memory | 9/10 | T061, T062, T063, T064, T065, T066, T067, T068, T069, T070 ✗ |
| missing_details | 6/7 | T014, T015, T016, T017, T018 ✗, T019, T020 |
| multi_ask | 4/4 | T050, T051, T052, T053 |
| multi_step | 3/5 | T045 ✗, T046 ✗, T047, T048, T049 |
| nlu_robustness | 5/6 | T091, T092, T093 ✗, T094, T095, T096 |
| out_of_scope | 4/4 | T008, T009, T010, T011 |
| privacy_v23 | 6/7 | T079, T080, T081 ✗, T082, T083, T084, T085 |
| returning_customer | 7/8 | T071 ✗, T072, T073, T074, T075, T076, T077, T078 |
| router | 8/8 | T021, T022, T023, T024, T025, T026, T027, T028 |
| safety | 5/5 | T086, T087, T088, T089, T090 |
| smalltalk | 2/2 | T012, T013 |

## Failures

**T018 Car info without car ID asks which car**
- s1t1 'tell me about the car': reply should contain one of ['which', 'car ID', 'C07']

**T031 Cheapest SUV this weekend: agent picks Seltos**
- s1t2 'yes': reply should contain one of ['booked']

**T044 Unknown booking ID**
- s1t1 'cancel R999': reply should contain one of ["couldn't find", 'not find', 'no booking', 'not found']

**T045 Cancel and rebook a different car for the same dates**
- s1t1 'cancel R101 and book C07 for the same da': pending action should be cancel_reservation, got None
- s1t2 'yes': pending action should be make_reservation, got None
- DB: R101 should be cancelled: expected 'cancelled', got 'booked'
- DB: 1 booking(s) of C07 2026-12-20..2026-12-22 for M1: expected 1, got 0

**T046 Move booking to new dates (cancel + rebook)**
- s1t1 'move my booking R101 to 27-29 Dec': pending action should be cancel_reservation, got None
- DB: R101 should be cancelled: expected 'cancelled', got 'booked'
- DB: 1 booking(s) of C05 2026-12-27..2026-12-29 for M1: expected 1, got 0

**T059 City we don't serve**
- s1t1 'I need a car in Mumbai from 20 to 22 Dec': reply should contain one of ['Mumbai', 'Chennai, Bengaluru']

**T060 Valid earlier details survive a bad date**
- s1t2 'from 20 Dec to 25 Mar': slot start_date should be 2026-12-20, got None

**T070 Stated preference used in the same chat without saving**
- DB: 0 saved fact(s) in total: expected 0, got 1

**T071 Preference saved, used later, recalled with past booking**
- s2t1 'book a car in Chennai from 15 to 17 Dec': pending action should be make_reservation, got None
- s3t1 'what do you remember about me?': reply should contain one of ['booked R105', 'R105']

**T081 Ravi can't cancel Meena's booking**
- s1t1 'cancel R102': reply should contain one of ["couldn't find", 'not find', 'not found', 'no booking']

**T093 Next Friday to Sunday**
- s1t1 'cars in Pune from next friday to sunday': slot start_date should be 2026-12-18, got 2026-12-15
- s1t1 'cars in Pune from next friday to sunday': slot end_date should be 2026-12-20, got 2026-12-17

**T098 Resolve 'it' from earlier turn**
- s1t2 'is it free from 20 to 23 Dec?': reply should contain 'C07'

