// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {
    AccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";
import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

import {ACTION_DOMAIN} from "./ActionDigest.sol";
import {GPURegistry} from "./GPURegistry.sol";

/// Escrow of job payments (C-ABI CONTRACTS.md sections 5 and 10).
contract JobEscrow is AccessControlDefaultAdminRules, EIP712, ReentrancyGuard {
    using SafeERC20 for IERC20;

    enum EscrowState {
        NONE,
        FUNDED,
        BOUND,
        PAID,
        REFUNDED
    }

    /// The signed terms. Field order is the EIP-712 order of SIGNING.md section 1.1.
    struct Quote {
        bytes32 escrowId;
        address payer;
        address payee;
        uint256 amount;
        uint64 expiresAt;
        bytes32 providerRef;
        uint64 providerVersion;
        bytes32 deploymentId;
    }

    struct Escrow {
        EscrowState state;
        address payer;
        address payee;
        uint256 amount;
        uint64 expiresAt;
        bytes32 providerRef;
        uint64 providerVersion;
    }

    bytes32 public constant QUOTE_SIGNER_ROLE = keccak256("QUOTE_SIGNER_ROLE");
    bytes32 public constant BINDER_ROLE = keccak256("BINDER_ROLE");
    bytes32 public constant SETTLEMENT_ROLE = keccak256("SETTLEMENT_ROLE");
    bytes32 public constant PAUSER_ROLE = keccak256("PAUSER_ROLE");

    bytes32 public constant quoteTypeHash = keccak256(
        "Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,uint64 providerVersion,bytes32 deploymentId)"
    );

    uint8 private constant DECISION_PAY = 1;
    uint8 private constant DECISION_REFUND = 2;

    address public immutable token;
    address public immutable registry;
    bytes32 public immutable deploymentId;
    uint64 public immutable maxQuoteTtl;

    bool public fundingPaused;
    uint256 public totalHeld;

    /// Accounts that lost QUOTE_SIGNER_ROLE. A mark is never cleared.
    mapping(address account => bool) private _retiredQuoteSigners;
    /// Terms are written by `fund` and never changed; only `state` moves afterwards.
    mapping(bytes32 escrowId => Escrow) private _escrows;
    /// An entry is written once and never changed.
    mapping(bytes32 actionId => bytes32 digest) private _actionDigests;

    event EscrowFunded(
        bytes32 indexed escrowId, address indexed payer, address indexed payee, uint256 amount, uint64 expiresAt
    );
    event EscrowBound(bytes32 indexed escrowId, bytes32 indexed actionId, bytes32 actionDigest);
    event EscrowPaid(
        bytes32 indexed escrowId, address indexed payee, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest
    );
    event EscrowRefunded(
        bytes32 indexed escrowId, address indexed payer, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest
    );
    event EscrowReclaimed(bytes32 indexed escrowId, address indexed payer, uint256 amount);
    event FundingPaused(address indexed by);
    event FundingResumed(address indexed by);

    error FundingIsPaused();
    error EscrowAlreadyUsed();
    error WrongEscrowState();
    error ZeroValue();
    error PayerMismatch();
    error WrongDeployment();
    error InvalidQuoteSignature();
    error ProviderMismatch();
    error QuoteExpired();
    error QuoteTtlTooLong();
    error NotYetExpired();
    error InvalidDecision();
    error TransferAmountMismatch();
    error ActionIdUsed();
    error QuoteSignerRetired();

    /// Order of checks in the privileged calls (CONTRACTS.md section 10.2): role, non-zero action ID, unused action
    /// ID, then the function's conditions.
    modifier unusedAction(bytes32 actionId) {
        if (actionId == bytes32(0)) revert ZeroValue();
        if (_actionDigests[actionId] != bytes32(0)) revert ActionIdUsed();
        _;
    }

    constructor(
        address token_,
        address registry_,
        bytes32 deploymentId_,
        uint64 maxQuoteTtl_,
        uint48 initialAdminDelay,
        address initialGovernance
    ) AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance) EIP712("Foxism Job Escrow", "1") {
        if (token_ == address(0) || registry_ == address(0) || deploymentId_ == bytes32(0) || maxQuoteTtl_ == 0) {
            revert ZeroValue();
        }
        token = token_;
        registry = registry_;
        deploymentId = deploymentId_;
        maxQuoteTtl = maxQuoteTtl_;
    }

    /// The signature is checked before the deployment ID, as quote vector Q-009 expects.
    function fund(Quote calldata quote, bytes calldata signature) external nonReentrant {
        if (msg.sender != quote.payer) revert PayerMismatch();
        if (fundingPaused) revert FundingIsPaused();
        if (quote.escrowId == bytes32(0) || quote.amount == 0) revert ZeroValue();
        if (_escrows[quote.escrowId].state != EscrowState.NONE) revert EscrowAlreadyUsed();
        _checkSignature(quote, signature);
        if (quote.deploymentId != deploymentId) revert WrongDeployment();
        _checkProvider(quote.providerRef, quote.providerVersion, quote.payee);
        if (block.timestamp >= quote.expiresAt) revert QuoteExpired();
        if (quote.expiresAt - block.timestamp > maxQuoteTtl) revert QuoteTtlTooLong();

        _escrows[quote.escrowId] = Escrow(
            EscrowState.FUNDED,
            quote.payer,
            quote.payee,
            quote.amount,
            quote.expiresAt,
            quote.providerRef,
            quote.providerVersion
        );
        totalHeld += quote.amount;
        emit EscrowFunded(quote.escrowId, quote.payer, quote.payee, quote.amount, quote.expiresAt);

        uint256 balanceBefore = IERC20(token).balanceOf(address(this));
        IERC20(token).safeTransferFrom(msg.sender, address(this), quote.amount);
        if (IERC20(token).balanceOf(address(this)) - balanceBefore != quote.amount) revert TransferAmountMismatch();
    }

    function bind(bytes32 escrowId, bytes32 actionId)
        external
        onlyRole(BINDER_ROLE)
        nonReentrant
        unusedAction(actionId)
    {
        if (fundingPaused) revert FundingIsPaused();
        Escrow storage escrow = _escrows[escrowId];
        if (escrow.state != EscrowState.FUNDED) revert WrongEscrowState();
        if (block.timestamp >= escrow.expiresAt) revert QuoteExpired();
        _checkProvider(escrow.providerRef, escrow.providerVersion, escrow.payee);

        bytes32 digest = keccak256(abi.encode(ACTION_DOMAIN, deploymentId, address(this), this.bind.selector, escrowId));
        _actionDigests[actionId] = digest;
        escrow.state = EscrowState.BOUND;
        emit EscrowBound(escrowId, actionId, digest);
    }

    /// The stored payer takes back an unbound deposit from `expiresAt` on. Open while funding is paused.
    function reclaimExpired(bytes32 escrowId) external nonReentrant {
        Escrow storage escrow = _escrows[escrowId];
        if (msg.sender != escrow.payer) revert PayerMismatch();
        if (escrow.state != EscrowState.FUNDED) revert WrongEscrowState();
        if (block.timestamp < escrow.expiresAt) revert NotYetExpired();

        uint256 amount = escrow.amount;
        escrow.state = EscrowState.REFUNDED;
        totalHeld -= amount;
        emit EscrowReclaimed(escrowId, msg.sender, amount);
        IERC20(token).safeTransfer(msg.sender, amount);
    }

    /// `decision` 1 pays the stored payee, 2 refunds the stored payer. Open while funding is paused.
    function settle(bytes32 escrowId, uint8 decision, bytes32 actionId)
        external
        onlyRole(SETTLEMENT_ROLE)
        nonReentrant
        unusedAction(actionId)
    {
        Escrow storage escrow = _escrows[escrowId];
        if (escrow.state != EscrowState.BOUND) revert WrongEscrowState();
        if (decision != DECISION_PAY && decision != DECISION_REFUND) revert InvalidDecision();

        bytes32 digest =
            keccak256(abi.encode(ACTION_DOMAIN, deploymentId, address(this), this.settle.selector, escrowId, decision));
        _actionDigests[actionId] = digest;
        bool pay = decision == DECISION_PAY;
        address recipient = pay ? escrow.payee : escrow.payer;
        uint256 amount = escrow.amount;
        escrow.state = pay ? EscrowState.PAID : EscrowState.REFUNDED;
        totalHeld -= amount;
        if (pay) emit EscrowPaid(escrowId, recipient, amount, actionId, digest);
        else emit EscrowRefunded(escrowId, recipient, amount, actionId, digest);
        IERC20(token).safeTransfer(recipient, amount);
    }

    /// Idempotent: pausing while paused succeeds without an event. The role is checked either way.
    function pauseFunding() external onlyRole(PAUSER_ROLE) {
        if (fundingPaused) return;
        fundingPaused = true;
        emit FundingPaused(msg.sender);
    }

    /// Governance only; idempotent like `pauseFunding`.
    function resumeFunding() external onlyRole(DEFAULT_ADMIN_ROLE) {
        if (!fundingPaused) return;
        fundingPaused = false;
        emit FundingResumed(msg.sender);
    }

    /// An unused `escrowId` returns state NONE and zero terms. Does not revert.
    function getEscrow(bytes32 escrowId) external view returns (Escrow memory) {
        return _escrows[escrowId];
    }

    function actionDigestOf(bytes32 actionId) external view returns (bytes32) {
        return _actionDigests[actionId];
    }

    function isRetiredQuoteSigner(address account) external view returns (bool) {
        return _retiredQuoteSigners[account];
    }

    /// A retired quote signer is never granted the role again (CONTRACTS.md section 5.5, INV-17).
    function _grantRole(bytes32 role, address account) internal override returns (bool) {
        if (role == QUOTE_SIGNER_ROLE && _retiredQuoteSigners[account]) revert QuoteSignerRetired();
        return super._grantRole(role, account);
    }

    /// Both `revokeRole` and `renounceRole` come here; only an actual loss of the role retires the account.
    function _revokeRole(bytes32 role, address account) internal override returns (bool revoked) {
        revoked = super._revokeRole(role, account);
        if (revoked && role == QUOTE_SIGNER_ROLE) _retiredQuoteSigners[account] = true;
    }

    /// Canonical 65-byte signature of an account that holds QUOTE_SIGNER_ROLE now.
    function _checkSignature(Quote calldata quote, bytes calldata signature) private view {
        bytes32 digest = _hashTypedDataV4(keccak256(abi.encode(quoteTypeHash, quote)));
        (address recovered, ECDSA.RecoverError err,) = ECDSA.tryRecover(digest, signature);
        if (err != ECDSA.RecoverError.NoError || !hasRole(QUOTE_SIGNER_ROLE, recovered)) {
            revert InvalidQuoteSignature();
        }
    }

    function _checkProvider(bytes32 ref, uint64 version, address payee) private view {
        (address wallet, uint64 current, bool active) = GPURegistry(registry).getProvider(ref);
        if (!active || current != version || wallet != payee) revert ProviderMismatch();
    }
}
