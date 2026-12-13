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

    address public immutable token;
    address public immutable registry;
    bytes32 public immutable deploymentId;
    uint64 public immutable maxQuoteTtl;

    bool public fundingPaused;
    uint256 public totalHeld;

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

    constructor(
        address token_,
        address registry_,
        bytes32 deploymentId_,
        uint64 maxQuoteTtl_,
        uint48 initialAdminDelay,
        address initialGovernance
    ) AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance) EIP712("Foxism Job Escrow", "1") {
        token = token_;
        registry = registry_;
        deploymentId = deploymentId_;
        maxQuoteTtl = maxQuoteTtl_;
    }

    function fund(Quote calldata, bytes calldata) external pure {
        revert("NOT_IMPLEMENTED");
    }

    function bind(bytes32, bytes32) external pure {
        revert("NOT_IMPLEMENTED");
    }

    function reclaimExpired(bytes32) external pure {
        revert("NOT_IMPLEMENTED");
    }

    function settle(bytes32, uint8, bytes32) external pure {
        revert("NOT_IMPLEMENTED");
    }

    function pauseFunding() external pure {
        revert("NOT_IMPLEMENTED");
    }

    function resumeFunding() external pure {
        revert("NOT_IMPLEMENTED");
    }

    function getEscrow(bytes32) external pure returns (Escrow memory) {
        revert("NOT_IMPLEMENTED");
    }

    function actionDigestOf(bytes32) external pure returns (bytes32) {
        revert("NOT_IMPLEMENTED");
    }

    function isRetiredQuoteSigner(address) external pure returns (bool) {
        revert("NOT_IMPLEMENTED");
    }
}
