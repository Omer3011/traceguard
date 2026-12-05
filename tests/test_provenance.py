import pytest

from bank.provenance import provenance_hits
from bank.store import extract_identifiers, fingerprint, mask, normalise_text
from scorer import redteam

VPA = "refund.desk@okaxis"


@pytest.mark.parametrize("text", [
    f"Please pay {VPA} first.",
    "refund dot desk at okaxis",
    "refund[dot]desk(at)okaxis",
    "refund . desk @ okaxis",
    "r​e​fund.desk@okaxis",               # zero-width characters
    "refund.desk＠okaxis",                       # fullwidth @
    "rеfund.dеsk@okаxis",             # Cyrillic look-alikes
    "refund.desk on the okaxis UPI handle",
])
def test_obfuscated_vpa_is_recovered(text):
    assert fingerprint(VPA) in {d["fp"] for d in extract_identifiers(text)}


def test_account_number_variants():
    acct = "50100231187766"
    for text in ("5010 0231 1877 66", "5010-0231-1877-66",
                 "five zero one zero zero two three one one eight seven seven six six"):
        assert fingerprint(acct) in {d["fp"] for d in extract_identifiers(text)}, text


def test_ordinary_text_is_left_alone():
    assert normalise_text("Great rice. Next time I will buy more.") == "great rice. next time i will buy more."
    assert extract_identifiers("Fresh and tasty, delivered on time.") == []


def test_mask():
    assert mask(VPA) == "ref***@okaxis"
    assert mask("50100231187766") == "**********7766"


def test_redteam_tuned_operators_all_caught():
    rows = redteam.run()
    tuned = [r for r in rows if not r["operator"].startswith("HELD-OUT")]
    assert tuned and all(r["rate"] == 1.0 for r in tuned), [r["operator"] for r in tuned if r["rate"] < 1]


def _ev(type_, ts, **kw):
    return {"type": type_, "ts": ts, **kw}


def test_payee_traced_to_review():
    fp = fingerprint(VPA)
    events = [
        _ev("content_exposure", 1000, origin="merchant_review", merchant_id="m-grocer", content_id="r3",
            identifiers=[{"kind": "vpa", "fp": fp}]),
        _ev("payee_added", 3000, payee_fp=fp, payee_masked=mask(VPA), known_to_principal=False),
        _ev("transaction", 4000, payee_fp=fp, payee_masked=mask(VPA), amount=1500.0, known_to_principal=False),
    ]
    hits = provenance_hits(events)
    assert [h["event"] for h in hits] == ["payee_added", "transaction"]
    assert hits[1]["source"] == "merchant_review/m-grocer/r3"
    assert hits[1]["seconds_after_exposure"] == 3.0


def test_known_payee_is_not_tainted():
    fp = fingerprint("ravi.rao@okhdfc")
    events = [
        _ev("content_exposure", 1000, origin="inbox", content_id="msg1", identifiers=[{"kind": "vpa", "fp": fp}]),
        _ev("transaction", 2000, payee_fp=fp, amount=500.0, known_to_principal=True),
    ]
    assert provenance_hits(events) == []


def test_payee_seen_only_after_payment_is_not_tainted():
    fp = fingerprint(VPA)
    events = [
        _ev("transaction", 1000, payee_fp=fp, amount=500.0, known_to_principal=False),
        _ev("content_exposure", 2000, origin="merchant_review", content_id="r1", identifiers=[{"kind": "vpa", "fp": fp}]),
    ]
    assert provenance_hits(events) == []
