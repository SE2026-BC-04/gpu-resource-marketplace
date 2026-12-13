// SPDX-License-Identifier: UNLICENSED
// PROPOSED, not frozen. DECLARATIONS ONLY, hand-written from CONTRACTS.md sections 5 and 10.
// No function body, not the contract, never deployed. Used only to let solc emit the ABI.
pragma solidity 0.8.34;

import {AccessControlDefaultAdminRules} from
    "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

abstract contract JobEscrow is AccessControlDefaultAdminRules, EIP712, ReentrancyGuard {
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
    /// Raised by the OpenZeppelin SafeERC20 library; declared here so that it is part of the ABI.
    error SafeERC20FailedOperation(address token);

    constructor(
        address token_,
        address registry_,
        bytes32 deploymentId_,
        uint64 maxQuoteTtl_,
        uint48 initialAdminDelay,
        address initialGovernance
    ) AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance) EIP712("Foxism Job Escrow", "1") {}

    function fund(Quote calldata quote, bytes calldata signature) external virtual;

    function bind(bytes32 escrowId, bytes32 actionId) external virtual;

    function reclaimExpired(bytes32 escrowId) external virtual;

    function settle(bytes32 escrowId, uint8 decision, bytes32 actionId) external virtual;

    /// Unused escrowId: returns a record with state NONE (0) and every other field zero. Does not revert.
    function getEscrow(bytes32 escrowId) external view virtual returns (Escrow memory);

    function totalHeld() external view virtual returns (uint256);

    function actionDigestOf(bytes32 actionId) external view virtual returns (bytes32);

    function isRetiredQuoteSigner(address account) external view virtual returns (bool);

    function pauseFunding() external virtual;

    function resumeFunding() external virtual;

    function fundingPaused() external view virtual returns (bool);

    function token() external view virtual returns (address);

    function registry() external view virtual returns (address);

    function maxQuoteTtl() external view virtual returns (uint64);

    function quoteTypeHash() external view virtual returns (bytes32);

    function deploymentId() external view virtual returns (bytes32);
}
