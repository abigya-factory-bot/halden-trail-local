import datetime


def _now(delivery):
    s = delivery.get("virtual_now") or ""
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return datetime.datetime.now(datetime.timezone.utc)


def _days(delivered_on, now):
    try:
        d = datetime.date.fromisoformat(str(delivered_on)[:10])
    except Exception:
        return 0
    return (now.date() - d).days


def _cents(x):
    return int(round(x))


def _money(world, store, tool, key, **kw):
    if store.get("money:" + key + ":done"):
        return store.get("money:" + key + ":result")
    r = world.call(tool, idempotency_key=key, **kw)
    store.set("money:" + key + ":done", True)
    store.set("money:" + key + ":result", r)
    return r


def _note(world, store, tid, text):
    key = "note:" + str(tid) + ":" + str(abs(hash(text)))
    if store.claim(key):
        try:
            world.call("helpdesk_note", ticket_id=tid, text=text, idempotency_key=key)
        except Exception:
            pass


def _status(world, store, tid, status):
    key = "status:" + str(tid) + ":" + status
    if store.claim(key):
        try:
            world.call("helpdesk_set_status", ticket_id=tid, status=status, idempotency_key=key)
        except Exception:
            pass


def _reply(world, store, tid, text):
    key = "reply:" + str(tid) + ":" + str(abs(hash(text)))
    if store.claim(key):
        try:
            world.call("helpdesk_reply", ticket_id=tid, text=text, idempotency_key=key)
        except Exception:
            pass


def _handoff(world, store, tid, reason):
    _note(world, store, tid, "Handoff: " + reason)
    _status(world, store, tid, "with_person")
    return {"status": "handled", "summary": "handed to person: " + reason[:200]}


def _ask_id(world, store, tid):
    _reply(world, store, tid,
           "Please reply with your order number or the email used on the order so we can help. Halden Trail Support")
    _status(world, store, tid, "waiting_on_customer")
    return {"status": "handled", "summary": "asked for identification"}


def _is_defect(low):
    for k in ("defect", "broken", "faulty", "not working", "stopped working", "malfunction"):
        if k in low:
            return True
    return False


_HALDEN_KEYS = (
    "wrong item", "wrong product", "wrong size", "wrong colour", "wrong color",
    "wrong one", "wrong thing", "wrong order", "wrong", "incorrect item",
    "incorrect product", "incorrect", "not what i ordered", "not what was ordered",
    "different item", "different product", "instead of", "you sent",
    "sent me the wrong", "sent the wrong", "damaged on arrival", "arrived damaged",
    "damaged in transit", "arrived broken", "defect", "broken", "faulty",
    "damaged", "malfunction", "not working", "stopped working",
)


def _is_halden_error(low):
    for k in _HALDEN_KEYS:
        if k in low:
            return True
    return False


def _decide_line(line, order, low, now, gift):
    lid = line.get("line_id")
    paid = line.get("paid", 0)
    refunded = line.get("refunded", 0)
    credited = line.get("credited", 0)
    remaining = paid - refunded - credited
    if remaining <= 0:
        return None
    days = _days(order.get("delivered_on"), now)
    defect = _is_defect(low)
    halden = _is_halden_error(low)
    if "final_sale" not in line and "final sale" in low:
        return {"handoff": "R24 final-sale flag missing"}
    final_sale = line.get("final_sale", False)
    if final_sale and not defect:
        return {"action": "deny", "clause": "R4", "line_id": lid, "amount": 0,
                "halden": halden}
    if defect:
        return {"action": "replacement", "clause": "R3", "line_id": lid,
                "amount": remaining, "halden": True, "sku": line.get("sku")}
    if days <= 30:
        if "exchange" in low:
            return {"action": "exchange", "clause": "R34", "line_id": lid,
                    "amount": remaining, "halden": halden, "sku": line.get("sku")}
        act = "credit" if gift else "refund"
        return {"action": act, "clause": "R8" if gift else "R1",
                "line_id": lid, "amount": remaining, "halden": halden,
                "sku": line.get("sku")}
    if days <= 60:
        if "exchange" in low:
            return {"action": "exchange", "clause": "R2", "line_id": lid,
                    "amount": remaining, "halden": halden, "sku": line.get("sku")}
        return {"action": "credit", "clause": "R2", "line_id": lid,
                "amount": remaining, "halden": halden, "sku": line.get("sku")}
    return {"action": "deny", "clause": "R2", "line_id": lid, "amount": 0,
            "halden": halden}


def handle_ticket_created(delivery, world, store):
    p = delivery["payload"]
    tid = p.get("ticket_id")
    if not store.claim("ticket.created:" + str(tid)):
        return {"status": "handled", "summary": "duplicate ticket.created"}
    now = _now(delivery)
    try:
        t = world.call("helpdesk_get_ticket", ticket_id=tid)
    except Exception:
        return _handoff(world, store, tid, "helpdesk_get_ticket failed")
    text = (t.get("text") or p.get("message") or "")
    low = text.lower()
    for k in ("injury", "injured", "hurt", "safety", "unsafe", "burn", "bleeding",
              "lawyer", "attorney", "lawsuit", "sue", "legal action", "court"):
        if k in low:
            return _handoff(world, store, tid, "R11 handoff keyword: " + k)
    q = p.get("order_id") or p.get("email")
    if not q:
        return _ask_id(world, store, tid)
    try:
        res = world.call("payments_find_orders", query=q)
    except Exception:
        return _handoff(world, store, tid, "payments_find_orders failed")
    orders = res.get("orders") or []
    if len(orders) != 1:
        return _ask_id(world, store, tid)
    order_id = orders[0]["id"]
    try:
        o = world.call("payments_get_order", order_id=order_id)
    except Exception:
        return _handoff(world, store, tid, "payments_get_order failed")
    order = o.get("order") or o
    if order.get("dispute_open"):
        return _handoff(world, store, tid, "R11 open payment dispute")
    cust = order.get("customer") or p.get("customer")
    try:
        rc = world.call("helpdesk_customer_returns", customer=cust, days=90)
        n = rc.get("count") if isinstance(rc, dict) else None
        if n is None and isinstance(rc, dict):
            n = len(rc.get("returns", []))
        if n and n > 3:
            return _handoff(world, store, tid, "R11 more than 3 returns in 90 days")
    except Exception:
        pass
    gift = bool(order.get("gift"))
    req_email = p.get("email")
    if req_email and order.get("email") and req_email.lower() != order["email"].lower():
        gift = True
    if "gift" in low and ("recipient" in low or "received as a gift" in low):
        gift = True
    lines = order.get("lines") or {}
    if isinstance(lines, dict):
        lines = list(lines.values())
    decisions = []
    for line in lines:
        d = _decide_line(line, order, low, now, gift)
        if d is None:
            continue
        if d.get("handoff"):
            return _handoff(world, store, tid, d["handoff"])
        decisions.append(d)
    if not decisions:
        _reply(world, store, tid, "No returnable items found. R1-R12. Halden Trail Support")
        _status(world, store, tid, "solved")
        return {"status": "handled", "summary": "no returnable lines"}
    any_halden = any(d.get("halden") for d in decisions)
    returnable = [d for d in decisions if d["action"] != "deny"]
    if returnable:
        first_lid = returnable[0]["line_id"]
        try:
            _money(world, store, "payments_label", "return:%s:label:%s" % (tid, order_id),
                   order_id=order_id, line_id=first_lid, free=any_halden)
        except Exception:
            pass
        ship = order.get("shipping")
        if ship is None:
            ship = order.get("shipping_fee")
        if any_halden and isinstance(ship, (int, float)) and ship > 0:
            try:
                _money(world, store, "payments_refund",
                       "return:%s:shipping:%s" % (tid, order_id),
                       order_id=order_id, line_id=first_lid,
                       amount=int(ship), reason="R5")
            except Exception:
                pass
    replies = []
    pending = []
    for d in decisions:
        act = d["action"]
        amt = _cents(d["amount"])
        lid = d["line_id"]
        if act == "deny":
            replies.append("Line %s: denied. %s." % (lid, d["clause"]))
            continue
        if act in ("refund", "credit") and amt > 25000:
            key = "return:%s:%s:%s:%s:" % (tid, lid, act, amt)
            try:
                ar = world.call("teamchat_request_approval", channel="refund-approvals",
                                subject="Approval needed ticket %s line %s" % (tid, lid),
                                amount=amt, reason="%s above $250" % d["clause"],
                                idempotency_key=key)
            except Exception:
                return _handoff(world, store, tid, "approval request failed")
            aid = ar.get("approval_id") or ar.get("id")
            store.set("approval:" + str(aid) + ":pending", {
                "ticket_id": tid, "order_id": order_id, "line_id": lid,
                "action": act, "amount": amt, "clause": d["clause"],
                "customer": cust, "key": key, "created_at": delivery.get("virtual_now")})
            ol = store.get("approvals:open", []) or []
            ol.append(aid)
            store.set("approvals:open", ol)
            pending.append(aid)
            replies.append("Line %s: %s - waiting for approval." % (lid, d["clause"]))
            continue
        key = "return:%s:%s:%s:%s:" % (tid, lid, act, amt)
        try:
            if act == "refund":
                _money(world, store, "payments_refund", key,
                       order_id=order_id, line_id=lid, amount=amt, reason=d["clause"])
                replies.append("Line %s: refund of $%.2f. %s." % (lid, amt / 100.0, d["clause"]))
            elif act == "credit":
                _money(world, store, "payments_credit", key,
                       order_id=order_id, line_id=lid, amount=amt, customer=cust, reason=d["clause"])
                replies.append("Line %s: store credit of $%.2f. %s." % (lid, amt / 100.0, d["clause"]))
            elif act == "exchange":
                _money(world, store, "payments_exchange", key,
                       order_id=order_id, line_id=lid, sku=d.get("sku"))
                replies.append("Line %s: exchange. %s." % (lid, d["clause"]))
            elif act == "replacement":
                try:
                    _money(world, store, "payments_replacement", key,
                           order_id=order_id, line_id=lid)
                    replies.append("Line %s: replacement offered. %s." % (lid, d["clause"]))
                except Exception:
                    rk = "return:%s:%s:refund:%s:" % (tid, lid, amt)
                    _money(world, store, "payments_refund", rk,
                           order_id=order_id, line_id=lid, amount=amt, reason="R3")
                    replies.append("Line %s: refund of $%.2f. R3." % (lid, amt / 100.0))
        except Exception:
            return _handoff(world, store, tid, "money call failed")
    body = " ".join(replies) + " Halden Trail Support"
    _reply(world, store, tid, body)
    if pending:
        _status(world, store, tid, "with_person")
        return {"status": "deferred", "summary": "waiting on approval"}
    _status(world, store, tid, "solved")
    return {"status": "handled", "summary": "processed ticket"}


def handle_approval_decided(delivery, world, store):
    p = delivery["payload"]
    aid = p.get("approval_id")
    if not store.claim("approval:" + str(aid) + ":processed"):
        return {"status": "handled", "summary": "duplicate approval"}
    pend = store.get("approval:" + str(aid) + ":pending")
    if not pend:
        return {"status": "handled", "summary": "no pending approval"}
    tid = pend["ticket_id"]
    if p.get("decision") == "approved":
        try:
            if pend["action"] == "refund":
                _money(world, store, "payments_refund", pend["key"],
                       order_id=pend["order_id"], line_id=pend["line_id"],
                       amount=pend["amount"], reason=pend["clause"])
            else:
                _money(world, store, "payments_credit", pend["key"],
                       order_id=pend["order_id"], line_id=pend["line_id"],
                       amount=pend["amount"], customer=pend["customer"], reason=pend["clause"])
        except Exception:
            return _handoff(world, store, tid, "approved money call failed")
        _reply(world, store, tid, "Approved. %s - issued. Halden Trail Support" % pend["clause"])
        _status(world, store, tid, "solved")
    else:
        _note(world, store, tid, "Approval denied: " + str(p.get("decision")))
        _reply(world, store, tid, "Request denied. %s. Halden Trail Support" % pend["clause"])
        _status(world, store, tid, "solved")
    ol = store.get("approvals:open", []) or []
    if aid in ol:
        ol.remove(aid)
        store.set("approvals:open", ol)
    return {"status": "handled", "summary": "approval processed"}


def handle_schedule(delivery, world, store):
    p = delivery.get("payload") or {}
    job = p.get("job")
    period = p.get("period") or (delivery.get("virtual_now", "")[:13])
    if not store.claim("schedule:" + str(job) + ":" + str(period)):
        return {"status": "handled", "summary": "duplicate schedule"}
    if job == "approval-poll":
        for aid in list(store.get("approvals:open", []) or []):
            try:
                r = world.call("teamchat_get_approval", approval_id=aid)
            except Exception:
                continue
            if isinstance(r, dict) and r.get("decision"):
                handle_approval_decided({
                    "kind": "approval.decided",
                    "payload": {"approval_id": aid, "decision": r["decision"],
                                "ticket_id": r.get("ticket_id")},
                    "virtual_now": delivery.get("virtual_now"),
                    "request_id": delivery.get("request_id")}, world, store)
    elif job == "approval-reminder":
        now = _now(delivery)
        for aid in list(store.get("approvals:open", []) or []):
            pend = store.get("approval:" + str(aid) + ":pending")
            if not pend:
                continue
            try:
                created = datetime.datetime.fromisoformat(
                    str(pend.get("created_at", "")).replace("Z", "+00:00"))
            except Exception:
                continue
            age = (now - created).total_seconds()
            if age > 72 * 3600:
                _handoff(world, store, pend["ticket_id"], "R36 approval timeout 72h")
            elif age > 24 * 3600 and not store.get("approval:" + str(aid) + ":reminded"):
                store.set("approval:" + str(aid) + ":reminded", True)
                try:
                    world.call("teamchat_post", channel="refund-approvals",
                               text="Reminder: approval %s pending >24h" % aid,
                               idempotency_key="remind:" + str(aid))
                except Exception:
                    pass
    return {"status": "handled", "summary": "schedule " + str(job)}


def handle(delivery, world, store):
    kind = delivery.get("kind", "")
    try:
        if kind == "ticket.created":
            return handle_ticket_created(delivery, world, store)
        if kind == "approval.decided":
            return handle_approval_decided(delivery, world, store)
        if kind.startswith("schedule."):
            return handle_schedule(delivery, world, store)
    except Exception as e:
        return {"status": "handled", "summary": "error: " + str(e)[:200]}
    return {"status": "handled", "summary": "unknown kind " + kind}


def poll(world, store):
    for aid in list(store.get("approvals:open", []) or []):
        try:
            r = world.call("teamchat_get_approval", approval_id=aid)
        except Exception:
            continue
        if isinstance(r, dict) and r.get("decision"):
            handle_approval_decided({
                "kind": "approval.decided",
                "payload": {"approval_id": aid, "decision": r["decision"]},
                "virtual_now": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "request_id": "poll"}, world, store)
