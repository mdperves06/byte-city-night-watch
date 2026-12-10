"""Phrasing variants following Rule Language §1.7, each with the exact rule it must compile to."""
import pytest

from nightwatch.compiler import compile_rule


def L(f, op, v=None):
    return {"fact": f, "op": op, "value": v}


CASES = [
    # outcome first, condition after "when", stop in a second sentence
    ("Hold it for the analysts as mule activity when the account received transfers from 3 or more different accounts... ", None),
    ("Decline it as card testing when the same card was used for 4 or more card payments in the 10 minutes before this one. Don't check any further rules.",
     (L("f.card_count_10m", "gte", 4), "DECLINE", "CARD_TESTING", False, True)),
    ("Approve it with no fraud reason and keep checking the rest when the customer is a student.",
     (L("event.customer.segment", "eq", "STUDENT"), "APPROVE", "NONE", False, False)),
    ("If the payment is a card payment made at a point of sale, approve it with no fraud reason, and keep checking the rest.",
     (L("event.entry_mode", "eq", "POS"), "APPROVE", "NONE", False, False)),
    ("If the card payment was made online and the merchant's country is none of these: \"BD\", hold it as card testing and keep checking the rest.",
     ({"all": [L("event.entry_mode", "eq", "ONLINE"), L("event.merchant.country", "not_in", ["BD"])]}, "HOLD", "CARD_TESTING", False, False)),
    ("If the transfer is sent by RTGS and the amount is 500000 Taka or more, hold it as an account takeover and keep checking the rest.",
     ({"all": [L("event.rail", "eq", "RTGS"), L("event.amount", "gte", 500000)]}, "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the rail is something other than INTERNAL, hold it as mule activity and keep checking the rest.",
     (L("event.rail", "neq", "INTERNAL"), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the customer's account was opened 30 days ago or less and the amount is at least 25000 Taka, hold it as mule activity and keep checking the rest.",
     ({"all": [L("event.customer.account_age_days", "lte", 30), L("event.amount", "gte", 25000)]}, "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the customer's average monthly outgoing amount is 0, decline it as a dormant reactivation and keep checking the rest.",
     (L("event.customer.avg_monthly_out", "eq", 0), "DECLINE", "DORMANT_REACTIVATION", False, False)),
    ("If the payee's name contains any of these, ignoring case: \"traders\", \"enterprise\", hold it as mule activity and keep checking the rest.",
     (L("event.counterparty.name", "contains_any", ["traders", "enterprise"]), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the memo contains any of these, ignoring case: \"OTP\", \"পুরস্কার\", \"bkash agent\", decline it as a social engineering scam, freeze the account, and don't check any further rules.",
     (L("event.memo", "contains_any", ["OTP", "পুরস্কার", "bkash agent"]), "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, True)),
    ("If the memo is missing or null, approve it with no fraud reason and keep checking the rest.",
     (L("event.memo", "is_missing"), "APPROVE", "NONE", False, False)),
    ("If the MFS agent is one of \"AG-1\", \"AG-2\", decline it as mule activity and keep checking the rest.",
     (L("event.agent_id", "in", ["AG-1", "AG-2"]), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the amount is one of the number 500, the number 1000, hold it as card testing and keep checking the rest.",
     (L("event.amount", "in", [500, 1000]), "HOLD", "CARD_TESTING", False, False)),
    ("If the biller category is \"GAMBLING\", decline it as mule activity and keep checking the rest.",
     (L("event.biller_category", "eq", "GAMBLING"), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the merchant category is \"CRYPTO\" and the amount is more than 5000, decline it as card testing and keep checking the rest.",
     ({"all": [L("event.merchant.category", "eq", "CRYPTO"), L("event.amount", "gt", 5000)]}, "DECLINE", "CARD_TESTING", False, False)),
    ("If the event was made in \"Dhaka\", hold it as an account takeover and keep checking the rest.",
     (L("event.geo", "eq", "Dhaka"), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the event is made away from the customer's home district, hold it as an account takeover and keep checking the rest.",
     (L("txn.geo_is_home", "eq", False), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If whether the place of the event is the customer's home district equals true, approve it with no fraud reason and keep checking the rest.",
     (L("txn.geo_is_home", "eq", True), "APPROVE", "NONE", False, False)),
    ("If the amount is 250 percent or more of the customer's average monthly outgoing amount, hold it as an account takeover and keep checking the rest.",
     (L("txn.amount_pct_of_monthly_avg", "gte", 250), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If what the customer could still spend from the account just before this event is less than 2000, hold it as mule activity and keep checking the rest.",
     (L("account.balance", "lt", 2000), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the payee was confirmed as a fraudster by the bank's analysts, decline it as mule activity, freeze the account, and don't check any further rules.",
     (L("counterparty.confirmed_fraud", "eq", True), "DECLINE", "MULE_ACTIVITY", True, True)),
    ("If the customer first paid this payee 400 days ago or more, approve it with no fraud reason and don't check any further rules.",
     (L("counterparty.first_seen_days", "gte", 400), "APPROVE", "NONE", False, True)),
    ("If the customer added this payee as a beneficiary 15 minutes ago or less and it's a transfer to a payee they have never paid before, hold it as a social engineering scam and keep checking the rest.",
     ({"all": [L("counterparty.mins_since_beneficiary_add", "lte", 15), L("counterparty.is_new", "eq", True)]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If it's a transfer to a payee this customer has paid before, approve it with no fraud reason and keep checking the rest.",
     (L("counterparty.is_new", "eq", False), "APPROVE", "NONE", False, False)),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, this one included, is 60000 or more, hold it as mule activity and keep checking the rest.",
     (L("f.out_sum_30m_inc", "gte", 60000), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is 60000 or more, hold it as mule activity and keep checking the rest.",
     (L("f.out_sum_30m", "gte", 60000), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 45 minutes before this one is 60000 or more, hold it as mule activity and keep checking the rest.",
     (L("UNDEFINED", "gte", 60000), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the account made 5 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one, hold it as mule activity and keep checking the rest.",
     (L("f.out_cnt_60m", "gte", 5), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the largest transfer amount from the same account in the 60 minutes before this one is 30000 or more, hold it as an account takeover and keep checking the rest.",
     (L("f.tr_max_60m", "gte", 30000), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the largest card payment amount on the same card in the 30 minutes before this one is less than 200, hold it as card testing and keep checking the rest.",
     (L("f.card_max_30m", "lt", 200), "HOLD", "CARD_TESTING", False, False)),
    ("If the same card made 2 or more card payments in the 15 minutes before this one, hold it as card testing and keep checking the rest.",
     (L("f.card_txn_15m", "gte", 2), "HOLD", "CARD_TESTING", False, False)),
    ("If the same card made 2 or more card payments in the 30 minutes before this one, hold it as card testing and keep checking the rest.",
     (L("f.card_30m", "gte", 2), "HOLD", "CARD_TESTING", False, False)),
    ("If the customer failed to log in 1 or more times in the 25 minutes before this event, hold it as an account takeover and keep checking the rest.",
     (L("f.failed_25m", "gte", 1), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the number of different payee senders... ", None),
    ("If the number of different accounts that sent transfers to the same payee account in the 15 minutes before this event, including this one, is 3 or more, decline it as mule activity and keep checking the rest.",
     (L("f.senders_15m", "gte", 3), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the number of different accounts that sent transfers to the same payee account in the 60 minutes before this event, including this one, is 3 or more, decline it as mule activity and keep checking the rest.",
     (L("f.senders_to_cp_60m", "gte", 3), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the memo of the latest earlier transfer from the same account contains any of these, ignoring case: \"gift\", hold it as a social engineering scam and keep checking the rest.",
     (L("f.last_memo", "contains_any", ["gift"]), "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If the customer's latest SIM swap was more than 120 minutes ago, approve it with no fraud reason and keep checking the rest.",
     (L("f.mins_since_sim_swap", "gt", 120), "APPROVE", "NONE", False, False)),
    ("If it is not the case that either the customer is aged 18-25 or the customer is a student, hold it as mule activity and keep checking the rest.",
     ({"not": {"any": [L("event.customer.age_band", "eq", "18-25"), L("event.customer.segment", "eq", "STUDENT")]}}, "HOLD", "MULE_ACTIVITY", False, False)),
    ("Decline it as an account takeover, freeze the account, and don't check any further rules if all of these are met: the customer's SIM was swapped 30 minutes ago or less, the customer's latest password reset was 30 minutes ago or less, and either the amount is 20000 Taka or more or it's a transfer to a payee they have never paid before.",
     ({"all": [L("f.mins_since_sim_swap", "lte", 30), L("f.mins_since_reset", "lte", 30),
               {"any": [L("event.amount", "gte", 20000), L("counterparty.is_new", "eq", True)]}]}, "DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("If any one of these holds: both the amount is 10000 or more and the transfer is sent by NPSB, or the customer's segment is \"ELDERLY\", hold it as a social engineering scam and keep checking the rest.",
     ({"any": [{"all": [L("event.amount", "gte", 10000), L("event.rail", "eq", "NPSB")]}, L("event.customer.segment", "eq", "ELDERLY")]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If the number of MFS cash-outs from the same account in the 10 minutes before this one is 2 or more, decline it as mule activity and keep checking the rest.",
     (L("f.cashouts_10m", "gte", 2), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the remittance came from \"AE\", approve it with no fraud reason and keep checking the rest.",
     (L("event.source_country", "eq", "AE"), "APPROVE", "NONE", False, False)),
    ("If the amount is less than -5, decline it as mule activity and keep checking the rest.",
     (L("event.amount", "lt", -5), "DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the customer's last activity before tonight was 90 days ago or more, hold it as a dormant reactivation and keep checking the rest.",
     (L("event.customer.last_active_days", "gte", 90), "HOLD", "DORMANT_REACTIVATION", False, False)),
    ("If the device used is \"D-ff02\", hold it as an account takeover and keep checking the rest.",
     (L("event.device_id", "eq", "D-ff02"), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the payee's bank is \"Eastern Bank\", hold it as mule activity and keep checking the rest.",
     (L("event.counterparty.bank", "eq", "Eastern Bank"), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the customer's age band is one of \"46-59\", \"60+\", hold it as a social engineering scam and keep checking the rest.",
     (L("event.customer.age_band", "in", ["46-59", "60+"]), "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
]


def norm(c):
    if "fact" in c:
        f = "UNDEFINED" if c["fact"].startswith("UNDEFINED") else c["fact"]
        return {"fact": f, "op": c["op"], "value": None if c["op"] == "is_missing" else c["value"]}
    k = next(iter(c))
    return {k: norm(c[k])} if k == "not" else {k: [norm(x) for x in c[k]]}


@pytest.mark.parametrize("text,exp", [c for c in CASES if c[1] is not None])
def test_phrasing(text, exp):
    when, dec, reason, freeze, stop = exp
    r = compile_rule(text)
    assert norm(r["when"]) == norm(when)
    assert r["then"] == {"decision": dec, "reason": reason, "freeze": freeze}
    assert r["stop"] is stop


NESTED = [
    ("If all of these are met: the amount is at least 1000, any one of these is true: the merchant category is \"CRYPTO\", the merchant country is none of these: \"BD\", or the card payment is made online, and the amount is less than 50000, hold it as card testing and keep checking the rest.",
     {"all": [L("event.amount", "gte", 1000), {"any": [L("event.merchant.category", "eq", "CRYPTO"), L("event.merchant.country", "not_in", ["BD"]), L("event.entry_mode", "eq", "ONLINE")]}, L("event.amount", "lt", 50000)]}),
    ("Approve it with no fraud reason. This applies when any one of an empty list of conditions is met, which is never true. Keep checking the rest.", {"any": []}),
    ("If all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep checking the rest.", {"all": []}),
    ("Hold it as mule activity and keep checking the rest if the number of different MFS agents that paid out MFS cash-outs for the same account in the 90 minutes before this one, this cash-out included, is 3 or more.",
     L("f.agents_90m", "gte", 3)),
    ("If the event type is one of SIM swap, password reset, approve it with no fraud reason and keep checking the rest.",
     L("event.type", "in", ["SIM_SWAP", "PASSWORD_RESET"])),
    ("If two things are true: either the amount is 100 or less or the merchant category is \"GAMING\", and the same card made 3 or more card payments in the 10 minutes before this one, decline it as card testing and keep checking the rest.",
     {"all": [{"any": [L("event.amount", "lte", 100), L("event.merchant.category", "eq", "GAMING")]}, L("f.card_count_10m", "gte", 3)]}),
    ("If three things are true: the amount is 10000 or more, either the transfer is sent by RTGS or the transfer is sent by NPSB, and it is not the case that the customer is a student, hold it as mule activity and keep checking the rest.",
     {"all": [L("event.amount", "gte", 10000), {"any": [L("event.rail", "eq", "RTGS"), L("event.rail", "eq", "NPSB")]}, {"not": L("event.customer.segment", "eq", "STUDENT")}]}),
    ("If the customer has failed to log in 2 or more times in the 50 minutes before this event, hold it as an account takeover and keep checking the rest.",
     L("UNDEFINED", "gte", 2)),
]


@pytest.mark.parametrize("text,when", NESTED)
def test_nested(text, when):
    assert norm(compile_rule(text)["when"]) == norm(when)


KEYS = [
    ("If the customer made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, hold it as an account takeover, and keep checking the rest.",
     L("f.out_count_10m", "gte", 2)),
    ("If the same device had 3 or more failed logins in the 30 minutes before this one, decline it as an account takeover and keep checking the rest.",
     L("f.dev_fail_30m", "gte", 3)),
    ("If the customer failed to log in 3 or more times in the 30 minutes before this one, decline it as an account takeover and keep checking the rest.",
     L("f.failed_logins_30m", "gte", 3)),
    ("If the same device had 3 or more failed logins in the 20 minutes before this one, decline it as an account takeover and keep checking the rest.",
     L("UNDEFINED", "gte", 3)),
    ("If their card made 2 or more card payments in the 15 minutes before this one, hold it as card testing and keep checking the rest.",
     L("f.card_txn_15m", "gte", 2)),
    ("If the same account made 2 or more card payments in the 15 minutes before this one, hold it as card testing and keep checking the rest.",
     L("UNDEFINED", "gte", 2)),
    ("If the customer’s SIM was swapped 60 minutes ago or less, decline it as an account takeover, freeze the account, and don’t check any further rules.",
     L("f.mins_since_sim_swap", "lte", 60)),
    ("If the memo contains any of these, ignoring case: “gift”, “prize”, hold it as a social engineering scam and keep checking the rest.",
     L("event.memo", "contains_any", ["gift", "prize"])),
]


@pytest.mark.parametrize("text,when", KEYS)
def test_keys_and_typography(text, when):
    assert norm(compile_rule(text)["when"]) == norm(when)


def test_curly_stop_flag():
    r = compile_rule("Decline it as mule activity when the amount is 5 or more. Don’t check any further rules.")
    assert r["stop"] is True
