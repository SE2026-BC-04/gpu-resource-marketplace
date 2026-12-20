"""The payer-side ``fund`` call of ``JobEscrow.fund(Quote quote, bytes signature)`` and its EIP-712 quote typed data.

Pure functions: nothing here signs, sends, reads a clock, a key or a database. ``fund`` is sent by the PAYER wallet
(``msg.sender == quote.payer``), never by a relay lane, so this module builds bytes and JSON for a wallet and has no
``ports.NewAction``. The quote signature is made elsewhere (SIGNING.md section 1.3); this module only checks its shape.

* ``fund_calldata`` is the exact call data: the selector of the frozen ABI, the eight static ``Quote`` words inline,
  then the offset, length and padded body of the 65-byte signature.
* ``quote_typed_data`` is the ``eth_signTypedData_v4`` request (domain ``Foxism Job Escrow`` version ``1``,
  ``primaryType`` ``Quote``, the field order of the contract's ``quoteTypeHash``) for a wallet or a signer to sign.
* ``quote_digest`` is the digest ``JobEscrow._checkSignature`` computes: ``keccak256(0x1901 || domain || struct)``.

The domain comes from the deployment key (chain id and ``JobEscrow`` address). ``Quote.deployment_id`` is signed
content and is NOT compared with the key's ``deployment_id`` here: the contract refuses a mismatch with
``WrongDeployment``, and the caller owns that comparison before it shows a quote to a wallet.
"""

from __future__ import annotations

from dataclasses import dataclass

from gpu_marketplace.common.chain_values import MAX_UINT256, DeploymentKey, require, require_bytes, require_int

from .relay import transaction_hash

MAX_UINT64 = 2**64 - 1
_SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_HALF_N = _SECP256K1_N // 2

_FUND_SELECTOR = transaction_hash(b"fund((bytes32,address,address,uint256,uint64,bytes32,uint64,bytes32),bytes)")[:4]
_DOMAIN_TYPE_HASH = transaction_hash(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
)
_QUOTE_TYPE_HASH = transaction_hash(
    b"Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,"
    b"uint64 providerVersion,bytes32 deploymentId)"
)
DOMAIN_NAME = "Foxism Job Escrow"
DOMAIN_VERSION = "1"

# The field order of the contract's quoteTypeHash (SIGNING.md section 1.1); the typed-data ``types`` repeat it.
_QUOTE_FIELDS = (
    ("escrowId", "bytes32"),
    ("payer", "address"),
    ("payee", "address"),
    ("amount", "uint256"),
    ("expiresAt", "uint64"),
    ("providerRef", "bytes32"),
    ("providerVersion", "uint64"),
    ("deploymentId", "bytes32"),
)
_DOMAIN_FIELDS = (
    ("name", "string"),
    ("version", "string"),
    ("chainId", "uint256"),
    ("verifyingContract", "address"),
)


@dataclass(frozen=True)
class Quote:
    """The eight signed terms of ``JobEscrow.Quote``. Every field is non-zero: the contract refuses a zero id or amount
    and no registered provider, payer or payee is the zero value."""

    escrow_id: bytes
    payer: bytes
    payee: bytes
    amount: int
    expires_at: int
    provider_ref: bytes
    provider_version: int
    deployment_id: bytes

    def __post_init__(self) -> None:
        require_bytes(self.escrow_id, 32, "escrow_id", nonzero=True)
        require_bytes(self.payer, 20, "payer", nonzero=True)
        require_bytes(self.payee, 20, "payee", nonzero=True)
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require_int(self.expires_at, "expires_at", minimum=1, maximum=MAX_UINT64)
        require_bytes(self.provider_ref, 32, "provider_ref", nonzero=True)
        require_int(self.provider_version, "provider_version", minimum=1, maximum=MAX_UINT64)
        require_bytes(self.deployment_id, 32, "deployment_id", nonzero=True)


def _check_quote(quote: object) -> None:
    require(type(quote) is Quote, "quote")


def _check_signature(signature: object) -> None:
    """A canonical 65-byte ``r || s || v`` (SIGNING.md section 1.2): ``v`` 27 or 28, ``0 < r``, ``0 < s <= n/2``."""
    require_bytes(signature, 65, "signature")
    require(signature[64] in (27, 28), "signature")
    require(0 < int.from_bytes(signature[:32], "big") < _SECP256K1_N, "signature")
    require(0 < int.from_bytes(signature[32:64], "big") <= _HALF_N, "signature")


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def _address_word(address: bytes) -> bytes:
    return address.rjust(32, b"\0")


def _quote_words(quote: Quote) -> bytes:
    """``abi.encode(quote)`` of the static tuple: eight 32-byte words."""
    return (
        quote.escrow_id
        + _address_word(quote.payer)
        + _address_word(quote.payee)
        + _word(quote.amount)
        + _word(quote.expires_at)
        + quote.provider_ref
        + _word(quote.provider_version)
        + quote.deployment_id
    )


def fund_calldata(quote: Quote, signature: bytes) -> bytes:
    """``fund.selector || abi.encode(quote, signature)``, the call data the payer wallet submits to ``JobEscrow``."""
    _check_quote(quote)
    _check_signature(signature)
    padded = signature + bytes(-len(signature) % 32)
    # the tuple is static, so the dynamic ``bytes`` head is an offset that points past the eight quote words
    return _FUND_SELECTOR + _quote_words(quote) + _word(9 * 32) + _word(len(signature)) + padded


def _check_domain(deployment: object) -> None:
    require(type(deployment) is DeploymentKey, "deployment")


def quote_domain_separator(deployment: DeploymentKey) -> bytes:
    """The EIP-712 domain separator of the ``JobEscrow`` at ``deployment`` (chain id, contract; no salt)."""
    _check_domain(deployment)
    return transaction_hash(
        _DOMAIN_TYPE_HASH
        + transaction_hash(DOMAIN_NAME.encode())
        + transaction_hash(DOMAIN_VERSION.encode())
        + _word(deployment.chain_id)
        + _address_word(deployment.contract)
    )


def quote_struct_hash(quote: Quote) -> bytes:
    """``keccak256(abi.encode(quoteTypeHash, quote))``."""
    _check_quote(quote)
    return transaction_hash(_QUOTE_TYPE_HASH + _quote_words(quote))


def quote_digest(deployment: DeploymentKey, quote: Quote) -> bytes:
    """``keccak256(0x19 0x01 || domainSeparator || hashStruct(quote))``, the digest ``JobEscrow`` recovers against."""
    _check_domain(deployment)
    _check_quote(quote)
    return transaction_hash(b"\x19\x01" + quote_domain_separator(deployment) + quote_struct_hash(quote))


def _checksum(address: bytes) -> str:
    """EIP-55 mixed-case hex of a 20-byte address."""
    lower = address.hex()
    hashed = transaction_hash(lower.encode()).hex()
    return "0x" + "".join(c.upper() if c.isalpha() and int(h, 16) >= 8 else c for c, h in zip(lower, hashed))


def quote_typed_data(deployment: DeploymentKey, quote: Quote) -> dict:
    """The ``eth_signTypedData_v4`` request for ``quote``: ``types``, ``primaryType``, ``domain`` and ``message``.

    ``uint256`` ``amount`` is a decimal string (it can exceed 2**53); ``chainId``, ``expiresAt`` and ``providerVersion``
    are JSON numbers; addresses are EIP-55 and ``bytes32`` values are lowercase ``0x`` hex. It never signs.
    """
    _check_domain(deployment)
    _check_quote(quote)
    return {
        "types": {
            "EIP712Domain": [{"name": n, "type": t} for n, t in _DOMAIN_FIELDS],
            "Quote": [{"name": n, "type": t} for n, t in _QUOTE_FIELDS],
        },
        "primaryType": "Quote",
        "domain": {
            "name": DOMAIN_NAME,
            "version": DOMAIN_VERSION,
            "chainId": deployment.chain_id,
            "verifyingContract": _checksum(deployment.contract),
        },
        "message": {
            "escrowId": "0x" + quote.escrow_id.hex(),
            "payer": _checksum(quote.payer),
            "payee": _checksum(quote.payee),
            "amount": str(quote.amount),
            "expiresAt": quote.expires_at,
            "providerRef": "0x" + quote.provider_ref.hex(),
            "providerVersion": quote.provider_version,
            "deploymentId": "0x" + quote.deployment_id.hex(),
        },
    }
