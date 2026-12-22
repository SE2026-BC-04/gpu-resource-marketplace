"""C-ESCROW (C02C/C04B): the payer-side ``fund`` builder and quote typed data against the REAL ``JobEscrow`` on Anvil.

Test only. No PostgreSQL, no relay and no signer custody. It reuses the disposable-Anvil harness of
``test_builders_anvil_native`` (the exact ``ComputeToken``, ``GPURegistry``, ``JobEscrow`` and ``ResultAnchor`` artifacts
from ``contracts/out``, the pinned ``deploymentId`` and chain id 31337, governance impersonated, every other holder a
random in-memory key of the run). What is played, and where:

* The quote signer is a random TEST key that holds ``QUOTE_SIGNER_ROLE``, granted by the impersonated governance
  account in the harness. There is no custody code: the test signs the digest that ``fund.quote_digest`` returns with
  ``coincurve``, which stands in for the API quote signer (``escrow_intents/quote_signing.py``) and for a wallet.
* The payer is a random key that sends the builder's calldata as a type-2 transaction ("the payer wallet"). The
  approve is raw calldata of the harness.
* A refusal is checked twice: the dry run reverts with the exact custom-error selector, and the mined transaction has
  status 0x0. After it, the token balances of payer, payee and escrow, ``totalHeld`` and the escrow state are
  unchanged. Only the sender's ETH (gas) and nonce move.

Every amount, time and fee here is a test value; PENDING_PARAMS stays pending.

Skipped with the shared NOT_RUN reason of ``test_builders_anvil_native`` unless ``GPU_MARKETPLACE_ANVIL_BINARY`` names
the anvil executable and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

import pytest
from test_builders_anvil_native import (  # noqa: F401 - the chain fixture
    _ENABLED,
    _STATE,
    ETHER,
    NOT_RUN_REASON,
    QUOTE_LIFETIME,
    Chain,
    Key,
    address_word,
    chain,
    log_words,
    random_id,
    role,
    selector,
    topic,
    word,
)

from gpu_marketplace.chain_relay.fund import Quote, fund_calldata, quote_digest, quote_typed_data
from gpu_marketplace.chain_relay.relay import transaction_hash

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

AMOUNT = 10 * ETHER
_FUNDED_TOPIC = topic("EscrowFunded(bytes32,address,address,uint256,uint64)")
_ERROR = {
    name: selector(f"{name}()")
    for name in (
        "InvalidQuoteSignature",
        "QuoteExpired",
        "QuoteTtlTooLong",
        "PayerMismatch",
        "EscrowAlreadyUsed",
        "WrongDeployment",
        "ProviderMismatch",
        "ZeroValue",
        "FundingIsPaused",
        "QuoteSignerRetired",
    )
}


def signature_of(key: Key, chain: Chain, quote: Quote) -> bytes:
    """A test signature of ``quote`` over the digest of the pure builder: canonical 65 bytes, ``v`` 27 or 28."""
    raw = key.secret.sign_recoverable(quote_digest(chain.escrow, quote), hasher=None)
    return raw[:64] + bytes([raw[64] + 27])


def quote_of(chain: Chain, **changes: object) -> Quote:
    """A fresh quote of the harness provider, payer and payee, expiring ``QUOTE_LIFETIME`` after the head block."""
    quote = Quote(
        escrow_id=random_id(),
        payer=chain.keys["payer"].address,
        payee=chain.keys["payee"].address,
        amount=AMOUNT,
        expires_at=chain.head_time() + QUOTE_LIFETIME,
        provider_ref=chain.registry_ref,
        provider_version=1,
        deployment_id=chain.deployment_id,
    )
    return dataclasses.replace(quote, **changes)


def approve(chain: Chain, amount: int = 5 * AMOUNT) -> None:
    payer = chain.keys["payer"]
    chain.send_ok(
        payer,
        chain.addresses["ComputeToken"],
        selector("approve(address,uint256)") + address_word(chain.addresses["JobEscrow"]) + word(amount),
    )


@dataclass(frozen=True)
class Snapshot:
    payer: int
    payee: int
    escrow_contract: int
    held: int
    supply: int


def snapshot(chain: Chain) -> Snapshot:
    return Snapshot(
        chain.balance_of(chain.keys["payer"].address),
        chain.balance_of(chain.keys["payee"].address),
        chain.balance_of(chain.addresses["JobEscrow"]),
        chain.total_held(),
        chain.total_supply(),
    )


def refuse(chain: Chain, data: bytes, error: str, sender: Key | None = None, escrow_id: bytes | None = None) -> None:
    """``data`` reverts with the exact custom error on a dry run and as a mined transaction; nothing else changes."""
    sender = sender or chain.keys["payer"]
    escrow = chain.addresses["JobEscrow"]
    before = snapshot(chain)
    assert chain.reverts_with(escrow, data, sender.address) == _ERROR[error]
    assert chain.send(sender, escrow, data)["status"] == "0x0"
    assert snapshot(chain) == before
    if escrow_id is not None:
        assert chain.escrow_state(escrow_id) == _STATE["NONE"]


def test_01_the_builders_calldata_is_accepted_and_moves_exactly_the_quoted_amount(chain: Chain) -> None:
    approve(chain)
    quote = quote_of(chain)
    signature = signature_of(chain.keys["quote_signer"], chain, quote)
    before = snapshot(chain)
    receipt = chain.send_ok(chain.keys["payer"], chain.addresses["JobEscrow"], fund_calldata(quote, signature))
    after = snapshot(chain)
    assert chain.escrow_state(quote.escrow_id) == _STATE["FUNDED"]
    assert (after.payer, after.escrow_contract, after.held) == (
        before.payer - AMOUNT,
        before.escrow_contract + AMOUNT,
        before.held + AMOUNT,
    )
    assert (after.payee, after.supply) == (before.payee, before.supply)
    assert after.escrow_contract == after.held  # nothing but escrow deposits sits in the contract
    funded = [e for e in receipt["logs"] if e["topics"][0] == _FUNDED_TOPIC]
    assert len(funded) == 1
    assert bytes.fromhex(funded[0]["topics"][1][2:]) == quote.escrow_id
    assert quote.escrow_id in log_words(receipt)
    stored = chain.call(chain.addresses["JobEscrow"], selector("getEscrow(bytes32)") + quote.escrow_id)
    assert stored == (
        word(_STATE["FUNDED"])
        + address_word(quote.payer)
        + address_word(quote.payee)
        + word(quote.amount)
        + word(quote.expires_at)
        + quote.provider_ref
        + word(quote.provider_version)
    )


def test_02_the_digest_of_the_builder_is_the_one_the_contract_recovers_against(chain: Chain) -> None:
    # EIP-712 on chain: the typed data the wallet would sign and the digest the contract computes agree, so a signature
    # over the typed-data digest of ANY registered signer funds, and the typed data carries the deployment's domain.
    typed = quote_typed_data(chain.escrow, quote_of(chain))
    assert typed["domain"] == {
        "name": "Foxism Job Escrow",
        "version": "1",
        "chainId": 31337,
        "verifyingContract": typed["domain"]["verifyingContract"],
    }
    assert typed["domain"]["verifyingContract"].lower() == "0x" + chain.addresses["JobEscrow"].hex()
    domain = chain.call(chain.addresses["JobEscrow"], selector("eip712Domain()"))
    assert (
        domain[0] == 0x0F
    )  # bytes1 fields, left-aligned: name, version, chainId, verifyingContract (no salt, no extensions)
    approve(chain)
    for _ in range(2):
        quote = quote_of(chain)
        chain.send_ok(
            chain.keys["payer"],
            chain.addresses["JobEscrow"],
            fund_calldata(quote, signature_of(chain.keys["quote_signer"], chain, quote)),
        )


def test_03_a_wrong_signature_is_refused_and_changes_nothing(chain: Chain) -> None:
    approve(chain)
    quote = quote_of(chain)
    good = signature_of(chain.keys["quote_signer"], chain, quote)
    flipped = (
        good[:32] + bytes([good[32] ^ 0x01]) + good[33:]
    )  # still canonical in shape: a different recovered address
    refuse(chain, fund_calldata(quote, flipped), "InvalidQuoteSignature", escrow_id=quote.escrow_id)
    other_digest = signature_of(chain.keys["quote_signer"], chain, quote_of(chain))  # a good signature of ANOTHER quote
    refuse(chain, fund_calldata(quote, other_digest), "InvalidQuoteSignature", escrow_id=quote.escrow_id)
    # the same quote with the good signature is then accepted: the refusals consumed nothing
    chain.send_ok(chain.keys["payer"], chain.addresses["JobEscrow"], fund_calldata(quote, good))
    assert chain.escrow_state(quote.escrow_id) == _STATE["FUNDED"]


def test_04_an_expired_quote_is_refused_and_changes_nothing(chain: Chain) -> None:
    approve(chain)
    quote = quote_of(chain, expires_at=chain.head_time() - 10)
    refuse(
        chain,
        fund_calldata(quote, signature_of(chain.keys["quote_signer"], chain, quote)),
        "QuoteExpired",
        escrow_id=quote.escrow_id,
    )
    ttl = int.from_bytes(chain.call(chain.addresses["JobEscrow"], selector("maxQuoteTtl()")), "big")
    too_long = quote_of(chain, expires_at=chain.head_time() + ttl + 3600)
    refuse(
        chain,
        fund_calldata(too_long, signature_of(chain.keys["quote_signer"], chain, too_long)),
        "QuoteTtlTooLong",
        escrow_id=too_long.escrow_id,
    )


def test_05_a_signer_without_the_role_is_refused_and_changes_nothing(chain: Chain) -> None:
    approve(chain)
    stranger = Key()
    assert not chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", stranger.address)
    quote = quote_of(chain)
    refuse(
        chain,
        fund_calldata(quote, signature_of(stranger, chain, quote)),
        "InvalidQuoteSignature",
        escrow_id=quote.escrow_id,
    )
    # holders of OTHER roles do not sign quotes either
    for name in ("binder", "settlement", "pauser", "registrar"):
        refuse(
            chain,
            fund_calldata(quote, signature_of(chain.keys[name], chain, quote)),
            "InvalidQuoteSignature",
            escrow_id=quote.escrow_id,
        )


def test_06_a_retired_signer_is_refused_for_every_quote_it_signed_and_cannot_return(chain: Chain) -> None:
    approve(chain)
    retired = Key()
    grant = selector("grantRole(bytes32,address)") + role("QUOTE_SIGNER_ROLE") + address_word(retired.address)
    chain.governed("JobEscrow", grant)
    quote = quote_of(chain)
    signature = signature_of(retired, chain, quote)  # signed while the role was held, not yet funded
    chain.governed(
        "JobEscrow",
        selector("revokeRole(bytes32,address)") + role("QUOTE_SIGNER_ROLE") + address_word(retired.address),
    )
    assert not chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", retired.address)
    assert chain.call(
        chain.addresses["JobEscrow"], selector("isRetiredQuoteSigner(address)") + address_word(retired.address)
    ) == word(1)
    refuse(chain, fund_calldata(quote, signature), "InvalidQuoteSignature", escrow_id=quote.escrow_id)
    # the retirement is permanent: governance cannot grant the role to the same address again
    assert chain.reverts_with(chain.addresses["JobEscrow"], grant, chain.governance) == _ERROR["QuoteSignerRetired"]
    refuse(chain, fund_calldata(quote, signature), "InvalidQuoteSignature", escrow_id=quote.escrow_id)
    # the standing signer is unaffected
    fresh = quote_of(chain)
    chain.send_ok(
        chain.keys["payer"],
        chain.addresses["JobEscrow"],
        fund_calldata(fresh, signature_of(chain.keys["quote_signer"], chain, fresh)),
    )


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("escrow_id", b"\xe1" * 32, "InvalidQuoteSignature"),
        ("payee", b"\xe2" * 20, "InvalidQuoteSignature"),
        ("amount", AMOUNT + 1, "InvalidQuoteSignature"),
        ("expires_at", None, "InvalidQuoteSignature"),
        ("provider_ref", b"\xe3" * 32, "InvalidQuoteSignature"),
        ("provider_version", 2, "InvalidQuoteSignature"),
        ("deployment_id", b"\xe4" * 32, "InvalidQuoteSignature"),  # signature is checked before the deployment id
        ("payer", b"\xe5" * 20, "PayerMismatch"),  # msg.sender != quote.payer is the first check
    ],
)
def test_07_a_changed_field_is_refused_and_changes_nothing(chain: Chain, field: str, value: object, error: str) -> None:
    approve(chain)
    original = quote_of(chain)
    signature = signature_of(chain.keys["quote_signer"], chain, original)
    changed = dataclasses.replace(original, **{field: original.expires_at + 1 if value is None else value})
    assert changed != original
    refuse(chain, fund_calldata(changed, signature), error, escrow_id=changed.escrow_id)
    # the original terms with the same signature are still fundable
    chain.send_ok(chain.keys["payer"], chain.addresses["JobEscrow"], fund_calldata(original, signature))
    assert chain.escrow_state(original.escrow_id) == _STATE["FUNDED"]


def test_08_the_other_contract_checks_leave_the_builder_free_of_policy(chain: Chain) -> None:
    # facts the contract decides and the builder does not: sender, replay, deployment, provider, pause
    approve(chain)
    signer = chain.keys["quote_signer"]
    quote = quote_of(chain)
    data = fund_calldata(quote, signature_of(signer, chain, quote))
    refuse(chain, data, "PayerMismatch", sender=chain.keys["stranger"], escrow_id=quote.escrow_id)

    wrong_deployment = quote_of(
        chain, deployment_id=b"\xe4" * 32
    )  # validly signed for a deployment that is not this one
    refuse(
        chain,
        fund_calldata(wrong_deployment, signature_of(signer, chain, wrong_deployment)),
        "WrongDeployment",
        escrow_id=wrong_deployment.escrow_id,
    )
    unknown_provider = quote_of(chain, provider_ref=b"\xe3" * 32)
    refuse(
        chain,
        fund_calldata(unknown_provider, signature_of(signer, chain, unknown_provider)),
        "ProviderMismatch",
        escrow_id=unknown_provider.escrow_id,
    )
    wrong_payee = quote_of(chain, payee=chain.keys["stranger"].address)  # the registry wallet is the payee key
    refuse(
        chain,
        fund_calldata(wrong_payee, signature_of(signer, chain, wrong_payee)),
        "ProviderMismatch",
        escrow_id=wrong_payee.escrow_id,
    )

    chain.send_ok(chain.keys["payer"], chain.addresses["JobEscrow"], data)
    assert chain.escrow_state(quote.escrow_id) == _STATE["FUNDED"]
    before = snapshot(chain)
    assert (
        chain.reverts_with(chain.addresses["JobEscrow"], data, chain.keys["payer"].address)
        == _ERROR["EscrowAlreadyUsed"]
    )
    assert chain.send(chain.keys["payer"], chain.addresses["JobEscrow"], data)["status"] == "0x0"
    assert snapshot(chain) == before

    chain.send_ok(chain.keys["pauser"], chain.addresses["JobEscrow"], selector("pauseFunding()"))
    paused = quote_of(chain)
    refuse(
        chain,
        fund_calldata(paused, signature_of(signer, chain, paused)),
        "FundingIsPaused",
        escrow_id=paused.escrow_id,
    )


def test_09_the_builder_only_hashes_what_the_contract_hashes(chain: Chain) -> None:
    # the type hash of the contract is the one the module encodes (field order, names, types)
    assert chain.call(chain.addresses["JobEscrow"], selector("quoteTypeHash()")) == transaction_hash(
        b"Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,"
        b"uint64 providerVersion,bytes32 deploymentId)"
    )
