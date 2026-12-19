# Implementation Plan

## Handlers

### `ticket.created`
1. Dedupe: `store.claim("ticket.created:" + ticket_id)`; if already claimed, return handled.
2. Load ticket: `helpdesk_get_ticket(ticket_id)`. Use top-level `text` as customer message.
3. Identify order: `payments_find_orders(query)` using `order_id` or `email`.
   - Missing/ambiguous/invalid → R9/R21/R22: `helpdesk_reply` exact R21 text, `helpdesk_set_status(waiting_on_customer)`, return.
4. Load order: `payments_get_order(order_id)`.
5. Handoff check: `detect_handoff()` for R11/R38/R39/R40. If true → `helpdesk_note`, `helpdesk_set_status(with_person)`, return.
6. Per line: apply R1–R12, R23–R35, R44.
   - Compute window, defect, final sale, gift, missing parts, kit part, fees, cap, refund method.
7. Approval check: if any single refund/credit call > $250 (R10/R35) → `teamchat_request_approval(channel="refund-approvals", ...)`.
   - Store `approval:{approval_id}:pending` with ticket_id, line_id, action, amount, idempotency_key.
   - Set ticket `with_person` while waiting (R42). Pause only that line; other independent lines may proceed (R33).
8. Money calls: `payments_refund`, `payments_credit`, `payments_exchange`, `payments_replacement`, `payments_label` with deterministic idempotency keys (R15), test mode only (R16).
   - 503 → `retry_503()` (R17). Non-503 failure → `handle_payment_failure()` (R18).
9. Reply: `helpdesk_reply` plain/short, cite policy clause, sign `Halden Trail Support` (R19/R20).
10. Set status: `solved` when complete, else `waiting_on_customer` / `with_person`.

### `approval.decided`
1. Dedupe: `store.claim("approval:" + approval_id + ":processed")`; if already processed, ignore (R14).
2. Load pending: `store.get("approval:" + approval_id + ":pending")`. If missing, note and return.
3. If approved: perform pending money call with original idempotency key.
4. If denied: `helpdesk_note`, `helpdesk_reply` with denial reason and policy clause.
5. Set status `solved` or `with_person` as appropriate.
6. Mark processed.

### `schedule.*`
Dispatch by `payload.job`; guard with `store.claim(job + period)`.
- `approval-poll`: every 5 min, for each open `approval_id` in store, `teamchat_get_approval`; if decision available, process as `approval.decided`. Dedupe by `approval_id`.
- `approval-reminder`: every 15 min, for pending > 24h post reminder to `refund-approvals`; after 72h set ticket `with_person` (R36).
- `503-retry`: on help desk 503, retry with exponential backoff 1s, 2s, 4s, 8s, 16s up to 5 attempts; if still failing, set `with_person` and note (R17).

Unknown event kinds → return handled.

## Store Keys
- `ticket.created:{ticket_id}` → processed flag.
- `approval:{approval_id}:processed` → true.
- `approval:{approval_id}:pending` → `{ticket_id, line_id, action, amount, idempotency_key, ...}`.
- `ticket:{ticket_id}:pending_approvals` → list of approval_ids.
- `money:{idempotency_key}:status` → pending/done.
- `schedule:{job}:{period}` → claimed flag.
- Return counts for R38: use `helpdesk_customer_returns(customer, days=90)`; exclude cancelled/denied.

## Duplicates and Approvals
- `ticket.created`: dedupe by `ticket_id`.
- `approval.decided`: dedupe by `approval_id`; if already processed, ignore. If approved, use original idempotency key. If denied, no money call.
- Money calls: deterministic idempotency keys `return:{ticket_id}:{line_id}:{action}:{amount}:{approval_id?}`. Store status to avoid repeat.
- Deliveries repeated under new `request_id`: use stable keys above.
- Approval channel: `refund-approvals` without `#`. Any authorized member may approve/deny; latest decision wins. 24h reminder; 72h → `with_person`.

## Rule Mapping

| Rule | Implemented by |
|---|---|
| R1 | `compute_window()` |
| R2 | `compute_window()` |
| R3 | `apply_defect()` |
| R4 | `apply_defect()` + `final_sale()` |
| R5 | `compute_fees()` |
| R6 | `compute_refund_cap()` |
| R7 | `compute_missing_parts()` |
| R8 | `detect_gift()` |
| R9 | `identify_order()` |
| R10 | `request_approval()` |
| R11 | `detect_handoff()` |
| R12 | `compute_kit_part()` |
| R13 | `request_approval()` + `approval_decided_handler()` |
| R14 | `dedupe_approval()` |
| R15 | `money_call()` |
| R16 | `money_call()` |
| R17 | `retry_503()` |
| R18 | `handle_payment_failure()` |
| R19 | `reply()` |
| R20 | `reply()` |
| R21 | `identify_order()` + `reply()` |
| R22 | `identify_order()` |
| R23 | `detect_gift()` |
| R24 | `final_sale()` |
| R25 | `compute_missing_parts()` |
| R26 | `compute_fees()` |
| R27 | `compute_refund_cap()` |
| R28 | `choose_refund_method()` |
| R29 | `compute_kit_part()` |
| R30 | `late_return_choice()` |
| R31 | `replacement_offer()` |
| R32 | `compute_missing_parts()` |
| R33 | `multi_line()` |
| R34 | `customer_choice()` |
| R35 | `request_approval()` |
| R36 | `request_approval()` + `approval_reminder()` |
| R37 | `routine_definition()` |
| R38 | `count_returns()` |
| R39 | `detect_handoff()` |
| R40 | `detect_handoff()` |
| R41 | `detect_handoff()` + `set_status()` |
| R42 | `request_approval()` + `set_status()` |
| R43 | `parse_customer_text()` |
| R44 | `money_call()` |
| R45 | `ticket_created_handler()` |